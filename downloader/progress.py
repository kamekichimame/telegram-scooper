import time
import logging

from config import PROGRESS_LOG_INTERVAL

logger = logging.getLogger("downloader")

# Global progress tracker
progress_data = {}  # {file_name: {'current': 0, 'total': 0, 'start_time': float}}
last_overall_log_time = 0

def log_file_progress(file_name):
    """Log individual file progress."""
    if file_name not in progress_data or progress_data[file_name]['total'] == 0:
        return
    data = progress_data[file_name]
    percent = (data['current'] / data['total']) * 100
    received_mb = data['current'] / (1024 * 1024)
    total_mb = data['total'] / (1024 * 1024)
    logger.info(f"Progress for {file_name}: {percent:.1f}% ({received_mb:.1f}/{total_mb:.1f} MB)")

def log_all_active_progresses():
    """Log all active downloads synchronously based on interval."""
    global last_overall_log_time
    current_time = time.time()
    if current_time - last_overall_log_time < PROGRESS_LOG_INTERVAL or len(progress_data) == 0:
        return
    
    logger.info(f"=== Progress Update at {time.strftime('%H:%M:%S')} ===")
    for file_name in list(progress_data.keys()):
        log_file_progress(file_name)
    logger.info("=== End Progress Update ===")
    last_overall_log_time = current_time

async def progress_hook(current, total, file_name):
    """Telethon progress callback."""
    if file_name not in progress_data:
        progress_data[file_name] = {'current': 0, 'total': 0, 'start_time': time.time()}
    
    progress_data[file_name]['current'] = current
    if total > 0:
        progress_data[file_name]['total'] = total
    
    if current == 0:
        log_file_progress(file_name)
    
    log_all_active_progresses()
    
    if total > 0 and current >= total:
        logger.info(f"Progress for {file_name}: Download complete!")
        del progress_data[file_name]

def cleanup_progress(file_name):
    """Clean up tracking data if download fails or cancels."""
    if file_name in progress_data:
        del progress_data[file_name]

def reset_overall_log_time_if_empty():
    """Reset the overall log timer if all downloads are finished."""
    global last_overall_log_time
    if len(progress_data) == 0:
        last_overall_log_time = 0
