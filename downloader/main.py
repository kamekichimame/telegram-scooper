import asyncio
import logging
import sys
from pathlib import Path
from telethon import TelegramClient, events
from telethon.tl.types import MessageMediaPhoto, MessageMediaDocument

from config import (
    API_ID, API_HASH, PHONE, CHAT_ID, SESSION_PATH_DIR, USE_IPV6,
    RETRY_GIVEUP_DURATION, RETRY_INTERVAL_DURATION, SCAN_RANGE_DURATION,
    DOTENV_PATH, DOTENV_LOADED, DOWNLOAD_DIR, STATE_PATH_DIR,
)
from db import Database, ITEM_SKIPPED, ITEM_SUCCESS, STATUS_IGNORED
from url_handler import parse_telegram_url, fetch_target_messages
from media_downloader import process_media_group
from notifier import send_completion_notification
from scanner import scan_loop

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


async def handle_unit(client, db, messages, source="event"):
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
        await _handle_unit(client, db, messages, source)
    finally:
        inflight.difference_update(ids)


async def _handle_unit(client, db, messages, source):
    first = messages[0]
    media_msgs = [m for m in messages if is_media(m)]
    
    if media_msgs:
        kind = "album" if getattr(first, 'grouped_id', None) else "media"
        for message in media_msgs:
            db.upsert_seen(message, kind)
        
        targets = [(m.id, m) for m in media_msgs if not db.is_processed(m.id)]
        if not targets:
            return
        
        logger.info(f"Message received (id: {first.id}) - {kind} detected ({len(targets)} media, {source})")
        await _download_and_report(
            client, db, targets,
            first_msg=targets[0][1],
            url_message=None,
            original_url=None
        )
        return
    
    # Text message: only the ones carrying a Telegram URL are actionable
    url_info = parse_telegram_url(first.text) if first.text else None
    if not url_info:
        db.upsert_seen(first, "text")
        db.mark_status(first.id, STATUS_IGNORED)
        logger.info(f"Message received (id: {first.id}) - No media or URL in message")
        return
    
    db.upsert_seen(first, "url")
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
    
    await _download_and_report(
        client, db,
        [(first.id, m) for m in messages_to_process],
        first_msg=messages_to_process[0],
        url_message=first,
        original_url=first.text
    )


async def _download_and_report(client, db, targets, *, first_msg, url_message, original_url):
    """
    Downloads every media of the unit, records the outcome, notifies and
    deletes the destination chat messages that are fully done.
    """
    order_ids = [order_id for order_id, _ in targets]
    completed, skipped, failed, items = await process_media_group(
        client, targets, db.completed_items(order_ids)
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
    """Deletes destination chat messages whose media are all downloaded."""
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


def log_configuration():
    logger.info(f"Config: {DOTENV_PATH}" + ("" if DOTENV_LOADED else " (not found)"))
    logger.info(f"Downloads: {DOWNLOAD_DIR}")
    logger.info(f"Session: {SESSION_PATH_DIR}")
    logger.info(f"State: {STATE_PATH_DIR}")
    if not API_ID or not API_HASH:
        logger.error(
            f"API_ID / API_HASH are missing. Put them in {DOTENV_PATH}, or point "
            f"DOTENV_PATH at your .env file."
        )


async def main():
    log_configuration()
    
    session_dir = Path(SESSION_PATH_DIR)
    session_path = session_dir / 'tgclient.session'
    session_dir.mkdir(parents=True, exist_ok=True)
    
    db = Database()
    db.connect()
    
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
        await handle_unit(client, db, [event.message])
                
    @client.on(events.Album(chats=CHAT_ID))
    async def album_handler(event):
        messages = list(event.messages)
        if not messages or messages[0].grouped_id is None:
            return
        await handle_unit(client, db, messages)
   
    scan_task = asyncio.create_task(scan_loop(client, db, handle_unit))
    try:
        await client.run_until_disconnected()
    finally:
        scan_task.cancel()
        db.close()

if __name__ == '__main__':
    asyncio.run(main())
