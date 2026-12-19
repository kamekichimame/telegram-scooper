import asyncio
import logging
import os
from telethon.errors import FileReferenceExpiredError, FloodWaitError
from telethon.tl.types import MessageMediaDocument, MessageMediaPhoto

from config import (
    DOWNLOAD_CONCURRENCY,
    DOWNLOAD_DIR,
    DOWNLOAD_MAX_RETRIES,
    DOWNLOAD_RETRY_BASE_DELAY,
    STAGING_DIR,
)
from db import (
    ITEM_DOWNLOADED,
    ITEM_FAILED,
    ITEM_SKIPPED,
    ITEM_SUCCESS,
    STORAGE_LOCAL,
    STORAGE_RCLONE,
)
from forward_info import get_forward_username
from progress import cleanup_progress, progress_hook, reset_overall_log_time_if_empty
from utils import get_filename, serialize_entities

logger = logging.getLogger("downloader")

# 512 KB chunk size (multiple of Telegram MTProto's 4KB alignment requirement)
CHUNK_SIZE = 512 * 1024

_download_semaphore = None


def _get_download_semaphore():
    global _download_semaphore
    if _download_semaphore is None:
        _download_semaphore = asyncio.Semaphore(max(1, DOWNLOAD_CONCURRENCY))
    return _download_semaphore


def _get_mime_type(media):
    if isinstance(media, MessageMediaPhoto):
        return "image/jpeg"
    if isinstance(media, MessageMediaDocument) and getattr(media, "document", None):
        return getattr(media.document, "mime_type", None)
    return None


def _get_expected_size(media):
    if isinstance(media, MessageMediaDocument) and getattr(media, "document", None):
        return getattr(media.document, "size", None) or 0
    return 0


def _source_chat(message):
    chat_id = getattr(message, "chat_id", None)
    return str(chat_id) if chat_id is not None else None


def _source_text(message):
    text = getattr(message, "message", None)
    return text if text else None


def _source_entities(message):
    return serialize_entities(getattr(message, "entities", None))


def cleanup_partial_files(file_names):
    """Removes leftover .part and staging files when a message permanently gives up."""
    for fname in file_names:
        if not fname:
            continue
        for base_dir in (STAGING_DIR, DOWNLOAD_DIR):
            for candidate in (
                os.path.join(base_dir, f"{fname}.part"),
                os.path.join(STAGING_DIR, fname),
            ):
                try:
                    if os.path.exists(candidate):
                        os.remove(candidate)
                        logger.info(f"Cleaned up leftover partial/staging file: {candidate}")
                except OSError as e:
                    logger.warning(f"Failed to remove leftover file {candidate}: {e}")


async def _refresh_message(client, message):
    """Re-fetches a message to obtain a fresh file_reference when expired."""
    chat_id = getattr(message, "chat_id", None)
    msg_id = getattr(message, "id", None)
    if chat_id is None or msg_id is None:
        return message
    refreshed = await client.get_messages(chat_id, ids=msg_id)
    if isinstance(refreshed, list):
        refreshed = refreshed[0] if refreshed else None
    return refreshed or message


async def _download_document_resumable(client, message, temp_path, file_name, order_id):
    """
    Streams a MessageMediaDocument to temp_path using chunk-aligned offsets so
    interrupted transfers resume from the existing .part file instead of restarting.
    """
    total_size = _get_expected_size(message.media)
    offset = 0
    if os.path.exists(temp_path):
        existing_size = os.path.getsize(temp_path)
        offset = (existing_size // CHUNK_SIZE) * CHUNK_SIZE
        if offset > 0:
            logger.info(
                f"Resuming {file_name} from {offset / (1024 * 1024):.1f} MB "
                f"(aligned from {existing_size} bytes)"
            )

    mode = "r+b" if os.path.exists(temp_path) and offset > 0 else "wb"
    written = offset
    await progress_hook(written, total_size, file_name, stage="downloading", message_id=order_id)

    with open(temp_path, mode) as f:
        if mode == "r+b":
            f.truncate(offset)
            f.seek(offset)
        async for chunk in client.iter_download(
            message.media,
            offset=offset,
            request_size=CHUNK_SIZE,
        ):
            f.write(chunk)
            written += len(chunk)
            await progress_hook(
                written,
                total_size or written,
                file_name,
                stage="downloading",
                message_id=order_id,
            )

    await progress_hook(
        written,
        total_size or written,
        file_name,
        stage="downloading",
        message_id=order_id,
    )


async def _download_to_path(client, message, target_path, file_name, order_id, max_retries):
    """
    Downloads a single Telegram media to target_path with resume, FloodWait handling,
    FileReferenceExpiredError refresh, and exponential backoff.
    """
    os.makedirs(os.path.dirname(target_path), exist_ok=True)
    temp_path = f"{target_path}.part"
    current_msg = message

    async with _get_download_semaphore():
        for attempt in range(1, max_retries + 1):
            try:
                if isinstance(current_msg.media, MessageMediaDocument):
                    await _download_document_resumable(
                        client, current_msg, temp_path, file_name, order_id
                    )
                else:
                    def make_progress_callback(fname, mid):
                        def p_hook(current, total):
                            asyncio.create_task(
                                progress_hook(current, total, fname, stage="downloading", message_id=mid)
                            )
                        return p_hook

                    await current_msg.download_media(
                        file=temp_path,
                        progress_callback=make_progress_callback(file_name, order_id),
                    )

                os.replace(temp_path, target_path)
                return os.path.getsize(target_path), None
            except FileReferenceExpiredError as e:
                logger.warning(
                    f"File reference expired for message {current_msg.id} "
                    f"(attempt {attempt}/{max_retries}); refreshing message..."
                )
                cleanup_progress(file_name)
                try:
                    current_msg = await _refresh_message(client, current_msg)
                except Exception as refresh_err:
                    logger.warning(f"Failed to refresh message {current_msg.id}: {refresh_err}")
                if attempt >= max_retries:
                    return None, f"message {current_msg.id} - {e}"
            except FloodWaitError as e:
                wait_sec = min(int(getattr(e, "seconds", 30)) + 1, 300)
                logger.warning(
                    f"FloodWait ({e.seconds}s) for message {current_msg.id} "
                    f"(attempt {attempt}/{max_retries}); waiting {wait_sec}s..."
                )
                cleanup_progress(file_name)
                if attempt < max_retries:
                    await asyncio.sleep(wait_sec)
                else:
                    return None, f"message {current_msg.id} - FloodWait ({e.seconds}s)"
            except Exception as e:
                delay = DOWNLOAD_RETRY_BASE_DELAY * (2 ** (attempt - 1))
                logger.warning(
                    f"Download attempt {attempt}/{max_retries} failed for message {current_msg.id}: {e}"
                )
                cleanup_progress(file_name)
                # Keep .part for resumable documents; remove partial photo files
                if not isinstance(current_msg.media, MessageMediaDocument):
                    try:
                        if os.path.exists(temp_path):
                            os.remove(temp_path)
                    except OSError:
                        pass
                if attempt < max_retries:
                    await asyncio.sleep(delay)
                else:
                    logger.error(f"Download failed for message {current_msg.id}: {e}")
                    return None, f"message {current_msg.id} - {e}"

    return None, f"message {current_msg.id} - unknown error"


async def download_single_media(
    client,
    message,
    order_id,
    *,
    rclone_manager=None,
    already_downloaded=None,
    max_retries=DOWNLOAD_MAX_RETRIES,
):
    """
    Downloads a single media file (with resume) and, if rclone is enabled,
    moves it from STAGING_DIR to the rclone remote.
    Returns a dict ready to be stored in media_items.
    """
    use_rclone = bool(rclone_manager and rclone_manager.enabled)
    storage_type = STORAGE_RCLONE if use_rclone else STORAGE_LOCAL
    dest_dir = STAGING_DIR if use_rclone else DOWNLOAD_DIR
    os.makedirs(dest_dir, exist_ok=True)

    # Reuse the previously resolved filename if resuming an upload from staging
    if already_downloaded and already_downloaded.get("file_name"):
        file_name = already_downloaded["file_name"]
    else:
        forward_username = await get_forward_username(message)
        file_name = get_filename(message.media, message, order_id, forward_username)

    target_path = os.path.join(dest_dir, file_name)
    mime_type = _get_mime_type(message.media)
    src_text = _source_text(message)
    src_chat = _source_chat(message)

    item = {
        "order_id": order_id,
        "source_message_id": message.id,
        "source_chat": src_chat,
        "source_text": src_text,
        "source_entities": _source_entities(message),
        "mime_type": mime_type,
        "storage_type": storage_type,
        "remote_path": None,
        "file_name": file_name,
        "file_size": None,
        "error": None,
        "status": ITEM_FAILED,
    }

    # Step 1: Download from Telegram unless staged file is already present
    if use_rclone and os.path.isfile(target_path):
        file_size = os.path.getsize(target_path)
        logger.info(f"Reusing staged file for upload: {file_name} ({file_size} bytes)")
    else:
        file_size, dl_error = await _download_to_path(
            client, message, target_path, file_name, order_id, max_retries
        )
        if dl_error:
            item["error"] = dl_error
            item["status"] = ITEM_FAILED
            return item

    item["file_size"] = file_size

    # Step 2: Upload via rclone moveto if enabled
    if use_rclone:
        try:
            remote_rel = await rclone_manager.upload_file(
                target_path,
                file_name,
                progress_key=file_name,
                message_id=order_id,
            )
            item["remote_path"] = remote_rel
            item["status"] = ITEM_SUCCESS
            return item
        except Exception as e:
            logger.error(f"rclone upload failed for {file_name} (kept in staging): {e}")
            item["status"] = ITEM_DOWNLOADED
            item["error"] = f"upload {file_name} - {e}"
            return item

    item["status"] = ITEM_SUCCESS
    return item


async def process_media_group(client, targets, completed=None, downloaded=None, rclone_manager=None):
    """
    Processes media concurrently.
    targets:    [(order_id, message)] where order_id is the destination chat message id
    completed:  {(order_id, source_message_id): file_name} already completed before
    downloaded: {(order_id, source_message_id): dict} already downloaded to staging
    Returns: (completed_files, skipped_files, failed_files, items)
    """
    completed = completed or {}
    downloaded = downloaded or {}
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
                "order_id": order_id,
                "source_message_id": message.id,
                "source_chat": _source_chat(message),
                "source_text": _source_text(message),
                "source_entities": _source_entities(message),
                "mime_type": _get_mime_type(message.media),
                "storage_type": STORAGE_RCLONE if (rclone_manager and rclone_manager.enabled) else STORAGE_LOCAL,
                "remote_path": None,
                "status": ITEM_SKIPPED,
                "file_name": file_name,
                "file_size": None,
                "error": None,
            })
            continue
        pending.append((order_id, message, downloaded.get(key)))

    results = await asyncio.gather(
        *[
            download_single_media(
                client,
                message,
                order_id,
                rclone_manager=rclone_manager,
                already_downloaded=prev_dl,
            )
            for order_id, message, prev_dl in pending
        ],
        return_exceptions=True,
    )

    for (order_id, message, _), result in zip(pending, results):
        if isinstance(result, Exception):
            err = f"message {message.id} - Unexpected error: {result}"
            item = {
                "order_id": order_id,
                "source_message_id": message.id,
                "source_chat": _source_chat(message),
                "source_text": _source_text(message),
                "source_entities": _source_entities(message),
                "mime_type": _get_mime_type(message.media),
                "storage_type": STORAGE_RCLONE if (rclone_manager and rclone_manager.enabled) else STORAGE_LOCAL,
                "remote_path": None,
                "status": ITEM_FAILED,
                "file_name": None,
                "file_size": None,
                "error": err,
            }
            failed_files.append(err)
        else:
            item = result
            if item["status"] == ITEM_SUCCESS:
                completed_files.append(item["file_name"])
            else:
                failed_files.append(item["error"] or f"message {message.id} - failed")
        items.append(item)

    reset_overall_log_time_if_empty()

    return completed_files, skipped_files, failed_files, items
