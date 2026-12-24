import asyncio
import logging
import sys
from pathlib import Path
from telethon import TelegramClient, events
from telethon.tl.types import MessageMediaPhoto, MessageMediaDocument

from config import (
    API_ID, API_HASH, PHONE, CHAT_ID, SESSION_PATH_DIR, USE_IPV6,
    RETRY_GIVEUP_DURATION, RETRY_INTERVAL_DURATION, SCAN_RANGE_DURATION,
    DOTENV_PATH, DOTENV_LOADED, DOWNLOAD_DIR, STAGING_DIR, STATE_PATH_DIR,
    RCLONE_REMOTE, WEBUI_ENABLED, WEBUI_HOST, WEBUI_PORT, WEBUI_ONLY,
)
from db import Database, ITEM_SKIPPED, ITEM_SUCCESS, STATUS_IGNORED
from forward_info import get_forward_display_name, get_source_link
from url_handler import parse_telegram_url, fetch_target_messages
from utils import serialize_entities
from media_downloader import process_media_group
from notifier import send_completion_notification
from rclone_manager import RcloneManager, remote_sync_loop
from scanner import scan_loop, scan_once

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
    handlers=[
        logging.StreamHandler(sys.stdout)
    ],
    force=True
)
logger = logging.getLogger("downloader")

# Disable verbose logging from telethon (only show WARNING and higher)
logging.getLogger("telethon").setLevel(logging.WARNING)

MEDIA_TYPES = (MessageMediaPhoto, MessageMediaDocument)

# Destination chat message ids being processed right now.
# Guards against the live handler and the periodic scan picking up the same message.
inflight = set()


def is_media(message):
    """Media excluding webpage link previews."""
    return bool(message.media) and isinstance(message.media, MEDIA_TYPES)


async def handle_unit(client, db, messages, source="event", rclone_manager=None):
    """
    Single entry point for both the live handlers and the periodic scan.
    messages is one message, or every part of one album.
    """
    if not messages:
        return

    ids = [m.id for m in messages]
    if any(msg_id in inflight for msg_id in ids):
        logger.info(f"Message(s) {ids} are already being processed, skipping ({source})")
        return

    inflight.update(ids)
    try:
        await _handle_unit(client, db, messages, source, rclone_manager=rclone_manager)
    finally:
        inflight.difference_update(ids)


async def _handle_unit(client, db, messages, source, rclone_manager=None):
    first = messages[0]
    media_msgs = [m for m in messages if is_media(m)]

    if media_msgs:
        kind = "album" if getattr(first, 'grouped_id', None) else "media"
        forward_from = await get_forward_display_name(media_msgs[0])
        source_link = await get_source_link(media_msgs[0], None)
        for message in media_msgs:
            msg_link = await get_source_link(message, None) or source_link
            db.upsert_seen(
                message,
                kind,
                forward_from=forward_from,
                source_link=msg_link,
                text_entities=serialize_entities(getattr(message, 'entities', None)),
            )

        targets = [(m.id, m) for m in media_msgs if not db.is_processed(m.id)]
        if not targets:
            return

        logger.info(f"Message received (id: {first.id}) - {kind} detected ({len(targets)} media, {source})")
        await _download_and_report(
            client, db, targets,
            first_msg=targets[0][1],
            url_message=None,
            original_url=None,
            rclone_manager=rclone_manager,
        )
        return

    # Text message: only the ones carrying a Telegram URL are actionable
    url_info = parse_telegram_url(first.text) if first.text else None
    if not url_info:
        db.upsert_seen(first, "text")
        db.mark_status(first.id, STATUS_IGNORED)
        logger.info(f"Message received (id: {first.id}) - No media or URL in message")
        return

    db.upsert_seen(
        first,
        "url",
        source_link=first.text.strip(),
        text_entities=serialize_entities(getattr(first, 'entities', None)),
    )
    if db.is_processed(first.id):
        return

    logger.info(f"Message received (id: {first.id}) - URL detected ({url_info['type']}, {source})")
    messages_to_process, error = await fetch_target_messages(client, url_info)
    if error:
        logger.error(f"Error fetching URL targets: {error}")
        notify = not db.was_notified(first.id, 'notified_first_failure')
        db.record_attempt(first.id, [], success=False, error=error)
        if notify:
            await client.send_message(CHAT_ID, f"Error: {error}\n`{first.text}`", parse_mode='md')
            db.mark_notified(first.id, 'notified_first_failure')
        return

    if not messages_to_process:
        return

    forward_from = await get_forward_display_name(messages_to_process[0])
    if not forward_from and url_info.get('channel'):
        ch = url_info['channel']
        forward_from = f"@{ch}" if url_info.get('is_public') else f"channel_{ch}"
    db.update_message_meta(first.id, forward_from=forward_from, source_link=first.text.strip())

    await _download_and_report(
        client, db,
        [(first.id, m) for m in messages_to_process],
        first_msg=messages_to_process[0],
        url_message=first,
        original_url=first.text,
        rclone_manager=rclone_manager,
    )


async def _download_and_report(
    client, db, targets, *, first_msg, url_message, original_url, rclone_manager=None
):
    """
    Downloads (and optionally uploads via rclone) every media of the unit,
    records the outcome, notifies and deletes destination chat messages that are fully done.
    """
    order_ids = [order_id for order_id, _ in targets]
    completed, skipped, failed, items = await process_media_group(
        client,
        targets,
        completed=db.completed_items(order_ids),
        downloaded=db.downloaded_items(order_ids),
        rclone_manager=rclone_manager,
    )
    total_media = len(targets)

    items_by_order = {}
    for item in items:
        items_by_order.setdefault(item['order_id'], []).append(item)

    finished_ids = []
    for order_id, order_items in items_by_order.items():
        success = all(i['status'] in (ITEM_SUCCESS, ITEM_SKIPPED) for i in order_items)
        db.record_attempt(order_id, order_items, success=success)
        if success:
            finished_ids.append(order_id)

    # Failures are announced on the first attempt only; the give-up notice comes from the scanner
    first_failure = bool(failed) and any(
        not db.was_notified(order_id, 'notified_first_failure') for order_id in items_by_order
    )
    if not failed or completed or first_failure:
        retry_note = None
        if failed:
            retry_note = (f"{RETRY_INTERVAL_DURATION}分後に再試行します"
                          f"（{RETRY_GIVEUP_DURATION}分経過で打ち切り）")
        await send_completion_notification(
            client, completed, skipped, failed, total_media,
            first_msg=first_msg, original_url=original_url, retry_note=retry_note
        )
        if failed:
            for order_id in items_by_order:
                db.mark_notified(order_id, 'notified_first_failure')
    else:
        logger.info(f"Retry still failing ({len(failed)}/{total_media}), notification suppressed")

    await _delete_finished(targets, finished_ids, url_message)


async def _delete_finished(targets, finished_ids, url_message):
    """Deletes destination chat messages whose media are all downloaded (and uploaded)."""
    if url_message is not None:
        # Keep the URL message until every media behind it is downloaded, so it can be retried
        to_delete = [url_message] if url_message.id in finished_ids else []
    else:
        by_id = {order_id: message for order_id, message in targets}
        to_delete = [by_id[order_id] for order_id in finished_ids if order_id in by_id]

    for message in to_delete:
        try:
            await message.delete()
            logger.info(f"Deleted message {message.id}")
        except Exception as e:
            logger.error(f"Failed to delete message {message.id}: {e}")


def log_configuration(rclone_manager):
    logger.info(f"Config: {DOTENV_PATH}" + ("" if DOTENV_LOADED else " (not found)"))
    if rclone_manager.enabled:
        logger.info(f"Storage: rclone ({rclone_manager.remote}), Staging: {STAGING_DIR}")
    else:
        logger.info(f"Storage: local ({DOWNLOAD_DIR})")
    logger.info(f"Session: {SESSION_PATH_DIR}")
    logger.info(f"State: {STATE_PATH_DIR}")
    if WEBUI_ENABLED or WEBUI_ONLY:
        logger.info(f"WebUI: http://{WEBUI_HOST}:{WEBUI_PORT}" + (" (WebUI-only mode)" if WEBUI_ONLY else ""))
    if not WEBUI_ONLY and (not API_ID or not API_HASH):
        logger.error(
            f"API_ID / API_HASH are missing. Put them in {DOTENV_PATH}, or point "
            f"DOTENV_PATH at your .env file."
        )


async def main():
    rclone_manager = RcloneManager()
    log_configuration(rclone_manager)

    db = Database()
    db.connect()

    if rclone_manager.enabled and (WEBUI_ENABLED or WEBUI_ONLY):
        await rclone_manager.start_serve_http()

    if WEBUI_ONLY:
        from webui import create_app, run_webui_server

        app = create_app(
            db,
            rclone_manager=rclone_manager,
            download_dir=DOWNLOAD_DIR,
            is_telegram_connected=lambda: False,
        )
        sync_task = asyncio.create_task(remote_sync_loop(db, rclone_manager))
        try:
            await run_webui_server(app, host=WEBUI_HOST, port=WEBUI_PORT)
        finally:
            sync_task.cancel()
            await rclone_manager.stop_serve_http()
            db.close()
        return

    session_dir = Path(SESSION_PATH_DIR)
    session_path = session_dir / 'tgclient.session'
    session_dir.mkdir(parents=True, exist_ok=True)

    if SCAN_RANGE_DURATION <= RETRY_GIVEUP_DURATION:
        logger.warning(
            f"SCAN_RANGE_DURATION ({SCAN_RANGE_DURATION}) is not larger than "
            f"RETRY_GIVEUP_DURATION ({RETRY_GIVEUP_DURATION}): messages may leave the "
            f"scan range before they are retried long enough"
        )

    if USE_IPV6:
        client = TelegramClient(str(session_path), API_ID, API_HASH, use_ipv6=True)
    else:
        client = TelegramClient(str(session_path), API_ID, API_HASH)
    await client.start(phone=PHONE)

    logger.info("Monitoring Saved Messages for new media... (Press Ctrl+C to stop)")

    @client.on(events.NewMessage(chats=CHAT_ID, func=lambda e: e.grouped_id is None))
    async def single_handler(event):
        await handle_unit(client, db, [event.message], rclone_manager=rclone_manager)

    @client.on(events.Album(chats=CHAT_ID))
    async def album_handler(event):
        messages = list(event.messages)
        if not messages or messages[0].grouped_id is None:
            return
        await handle_unit(client, db, messages, rclone_manager=rclone_manager)

    async def _trigger_scan():
        return await scan_once(client, db, handle_unit, rclone_manager=rclone_manager)

    async def _trigger_retry(message_id):
        try:
            msg = await client.get_messages(CHAT_ID, ids=message_id)
            if isinstance(msg, list):
                msg = msg[0] if msg else None
            if not msg:
                logger.warning(f"Manual retry: message {message_id} no longer exists in chat")
                return
            await handle_unit(client, db, [msg], source="webui_retry", rclone_manager=rclone_manager)
        except Exception:
            logger.exception(f"Manual retry failed for message {message_id}")

    bg_tasks = [
        asyncio.create_task(scan_loop(client, db, handle_unit, rclone_manager=rclone_manager)),
        asyncio.create_task(remote_sync_loop(db, rclone_manager)),
    ]

    if WEBUI_ENABLED:
        from webui import create_app, run_webui_server

        app = create_app(
            db,
            rclone_manager=rclone_manager,
            download_dir=DOWNLOAD_DIR,
            trigger_scan=_trigger_scan,
            trigger_retry=_trigger_retry,
            is_telegram_connected=client.is_connected,
        )
        bg_tasks.append(asyncio.create_task(run_webui_server(app, host=WEBUI_HOST, port=WEBUI_PORT)))

    try:
        await client.run_until_disconnected()
    finally:
        for task in bg_tasks:
            task.cancel()
        await rclone_manager.stop_serve_http()
        db.close()


if __name__ == '__main__':
    asyncio.run(main())
