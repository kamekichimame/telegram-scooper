import os
import asyncio
import logging
from telethon.tl.types import MessageMediaPhoto, MessageMediaDocument

from config import DOWNLOAD_DIR
from db import ITEM_FAILED, ITEM_SKIPPED, ITEM_SUCCESS
from forward_info import get_forward_username
from utils import get_filename
from progress import progress_hook, cleanup_progress, reset_overall_log_time_if_empty

logger = logging.getLogger("downloader")

async def download_single_media(client, message, order_id, max_retries=3):
    """
    Downloads a single media file with short-term retries.
    Long-term retries are driven by the periodic scan instead.
    Returns: (file_name, file_size, error_message, status)
    """
    os.makedirs(DOWNLOAD_DIR, exist_ok=True)

    # Resolved once, outside the retry loop, so the name stays stable across attempts
    forward_username = await get_forward_username(message)
    file_name = get_filename(message.media, message, order_id, forward_username)
    file_path = os.path.join(DOWNLOAD_DIR, file_name)
    # Download to a temporary name so a failed attempt never leaves a usable-looking file
    temp_path = f"{file_path}.part"

    for attempt in range(1, max_retries + 1):
        try:
            # Create a wrapper for the progress callback
            def make_progress_callback(fname):
                def p_hook(current, total):
                    asyncio.create_task(progress_hook(current, total, fname))
                return p_hook

            await message.download_media(
                file=temp_path,
                progress_callback=make_progress_callback(file_name)
            )
            os.replace(temp_path, file_path)
            return file_name, os.path.getsize(file_path), None, ITEM_SUCCESS
        except Exception as e:
            logger.warning(f"Download attempt {attempt}/{max_retries} failed for message {message.id}: {e}")
            cleanup_progress(file_name)
            _remove_partial(temp_path)
            if attempt < max_retries:
                await asyncio.sleep(30)
            else:
                logger.error(f"Download failed for message {message.id}: {e}")
                return file_name, None, f"message {message.id} - {e}", ITEM_FAILED

    return file_name, None, f"message {message.id} - unknown error", ITEM_FAILED

def _remove_partial(temp_path):
    try:
        if os.path.exists(temp_path):
            os.remove(temp_path)
    except OSError as e:
        logger.warning(f"Failed to remove partial file {temp_path}: {e}")

def _source_chat(message):
    chat_id = getattr(message, 'chat_id', None)
    return str(chat_id) if chat_id is not None else None

async def process_media_group(client, targets, completed=None):
    """
    Processes media concurrently.
    targets:   [(order_id, message)] where order_id is the destination chat message id
    completed: {(order_id, source_message_id): file_name} already downloaded before
    Returns: (completed_files, skipped_files, failed_files, items)
    items are per-media dicts ready to be stored in media_items.
    """
    completed = completed or {}
    completed_files = []
    skipped_files = []
    failed_files = []
    items = []

    pending = []
    for order_id, message in targets:
        if not (message.media and isinstance(message.media, (MessageMediaPhoto, MessageMediaDocument))):
            continue
        key = (order_id, message.id)
        if key in completed:
            file_name = completed[key]
            logger.info(f"Already downloaded, skipping: {file_name}")
            skipped_files.append(file_name)
            items.append({
                'order_id': order_id,
                'source_message_id': message.id,
                'source_chat': _source_chat(message),
                'status': ITEM_SKIPPED,
                'file_name': file_name,
                'file_size': None,
                'error': None,
            })
            continue
        pending.append((order_id, message))

    results = await asyncio.gather(
        *[download_single_media(client, message, order_id) for order_id, message in pending],
        return_exceptions=True
    )

    for (order_id, message), result in zip(pending, results):
        item = {
            'order_id': order_id,
            'source_message_id': message.id,
            'source_chat': _source_chat(message),
            'file_name': None,
            'file_size': None,
            'error': None,
        }
        if isinstance(result, Exception):
            item['status'] = ITEM_FAILED
            item['error'] = f"message {message.id} - Unexpected error: {result}"
            failed_files.append(item['error'])
        else:
            file_name, file_size, error, status = result
            item['status'] = status
            item['file_size'] = file_size
            item['error'] = error
            if status == ITEM_SUCCESS:
                item['file_name'] = file_name
                completed_files.append(file_name)
            else:
                failed_files.append(error)
        items.append(item)

    # Overall log time reset happens in progress_hook/cleanup naturally,
    # but we can explicitly reset it if needed.
    reset_overall_log_time_if_empty()

    return completed_files, skipped_files, failed_files, items
