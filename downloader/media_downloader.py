import os
import asyncio
import logging
from telethon.tl.types import MessageMediaPhoto, MessageMediaDocument

from config import DOWNLOAD_DIR
from utils import get_filename
from progress import progress_hook, cleanup_progress

logger = logging.getLogger("downloader")

async def download_single_media(client, message, max_retries=3):
    """
    Downloads a single media file with retries.
    Returns: (file_name, error_message, status)
    status is one of: "success", "skipped", "failed"
    """
    if not message.media:
        return None, None, "skipped"
    
    os.makedirs(DOWNLOAD_DIR, exist_ok=True)
    
    file_name = get_filename(message.media, message)
    file_path = os.path.join(DOWNLOAD_DIR, file_name)
    
    # 既存ファイルチェック: 存在したらスキップ
    if os.path.exists(file_path):
        logger.info(f"File already exists, skipping: {file_name}")
        return file_name, None, "skipped"
    
    for attempt in range(1, max_retries + 1):
        try:
            # Create a wrapper for the progress callback
            def make_progress_callback(fname):
                def p_hook(current, total):
                    asyncio.create_task(progress_hook(current, total, fname))
                return p_hook
 
            await message.download_media(
                file=file_path, 
                progress_callback=make_progress_callback(file_name)
            )
            return file_name, None, "success"
        except Exception as e:
            logger.warning(f"Download attempt {attempt}/{max_retries} failed for message {message.id}: {e}")
            cleanup_progress(file_name)
            if attempt < max_retries:
                await asyncio.sleep(30)
            else:
                error_msg = f"message {message.id} - {str(e)}"
                logger.error(f"Download failed permanently for message {message.id}: {e}")
                return None, error_msg, "failed"
    
    return None, None, "failed"

async def process_media_group(client, messages):
    """
    Processes a group of media messages concurrently.
    Returns: (completed_files, skipped_files, failed_files, successful_messages)
    """
    completed_files = []
    skipped_files = []
    failed_files = []
    successful_messages = []
   
    download_tasks = []
    for msg in messages:
        if msg.media and isinstance(msg.media, (MessageMediaPhoto, MessageMediaDocument)):
            task = download_single_media(client, msg)
            download_tasks.append((msg, task))
   
    results = await asyncio.gather(*[task for _, task in download_tasks], return_exceptions=True)
   
    for (msg, _), result in zip(download_tasks, results):
        if isinstance(result, Exception):
            failed_files.append(f"message {msg.id} - Unexpected error: {str(result)}")
        else:
            file_name, error, status = result
            if status == "success":
                completed_files.append(file_name)
                successful_messages.append(msg)
            elif status == "skipped":
                skipped_files.append(file_name)
                successful_messages.append(msg) # consider skipped as successful to allow deletion
            elif status == "failed":
                failed_files.append(error)
   
    # Overall log time reset happens in progress_hook/cleanup naturally, 
    # but we can explicitly reset it if needed.
    from progress import reset_overall_log_time_if_empty
    reset_overall_log_time_if_empty()
   
    return completed_files, skipped_files, failed_files, successful_messages
