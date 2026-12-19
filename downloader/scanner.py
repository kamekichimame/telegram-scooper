import asyncio
import logging
from datetime import timedelta

from config import CHAT_ID, SCAN_INTERVAL_DURATION, SCAN_RANGE_DURATION
from db import STATUS_FAILED, utcnow
from media_downloader import cleanup_partial_files
from notifier import send_final_failure_notification

logger = logging.getLogger("downloader")


def group_units(messages):
    """Groups album parts into a single processing unit, keeping the original order."""
    units = []
    albums = {}
    for message in messages:
        grouped_id = getattr(message, 'grouped_id', None)
        if grouped_id is None:
            units.append([message])
        elif grouped_id in albums:
            albums[grouped_id].append(message)
        else:
            unit = [message]
            albums[grouped_id] = unit
            units.append(unit)
    return units


async def _finalize_expired(client, db, unit):
    """
    Marks messages as permanently failed once the give-up period has elapsed.
    Returns True when the unit must not be retried anymore.
    """
    expired = [m for m in unit if db.is_expired(m.id)]
    if not expired:
        return False

    errors = []
    cleanup_names = []
    for message in expired:
        errors.extend(db.failed_errors(message.id))
        cleanup_names.extend(db.item_filenames(message.id))

    already_notified = any(db.was_notified(m.id, 'notified_final_failure') for m in expired)
    for message in expired:
        db.mark_status(message.id, STATUS_FAILED)

    if cleanup_names:
        cleanup_partial_files(cleanup_names)

    logger.error(f"Giving up on message(s) {[m.id for m in expired]} after the retry period")

    if not already_notified:
        try:
            await send_final_failure_notification(client, errors, len(unit), first_msg=unit[0])
        except Exception:
            logger.exception("Failed to send the final failure notification")
        for message in expired:
            db.mark_notified(message.id, 'notified_final_failure')

    return True


async def scan_once(client, db, handle_unit, rclone_manager=None):
    """
    Re-reads the recent history of the destination chat to pick up messages the
    live event handlers missed, and to retry the ones that failed before.
    Messages are deleted on success, so anything still there is unprocessed.
    """
    cutoff = utcnow() - timedelta(minutes=SCAN_RANGE_DURATION)
    messages = []
    async for message in client.iter_messages(CHAT_ID):
        if message.date < cutoff:
            break
        messages.append(message)
    messages.reverse()  # oldest first, i.e. the order they were sent

    units = group_units(messages)
    processed = 0
    for unit in units:
        if await _finalize_expired(client, db, unit):
            continue
        if all(db.is_processed(m.id) for m in unit):
            continue
        if not any(db.should_retry(m.id) for m in unit):
            continue
        await handle_unit(client, db, unit, source="scan", rclone_manager=rclone_manager)
        processed += 1

    db.prune()
    logger.info(f"Scan finished: {len(messages)} message(s) in range, {processed} unit(s) processed")
    return {"in_range": len(messages), "processed": processed}


async def scan_loop(client, db, handle_unit, rclone_manager=None):
    """Runs a scan right away, then every SCAN_INTERVAL_DURATION minutes."""
    logger.info(
        f"Periodic scan enabled: every {SCAN_INTERVAL_DURATION} min "
        f"over the last {SCAN_RANGE_DURATION} min"
    )
    while True:
        try:
            await scan_once(client, db, handle_unit, rclone_manager=rclone_manager)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Periodic scan failed")
        await asyncio.sleep(SCAN_INTERVAL_DURATION * 60)
