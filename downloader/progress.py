import time
import logging

from config import PROGRESS_LOG_INTERVAL

logger = logging.getLogger("downloader")

# Global progress tracker
# {file_name: {'current': int, 'total': int, 'start_time': float, 'stage': 'downloading'|'uploading', 'message_id': int|None}}
progress_data = {}
last_overall_log_time = 0


def log_file_progress(file_name):
    """Log individual file progress."""
    if file_name not in progress_data or progress_data[file_name]['total'] == 0:
        return
    data = progress_data[file_name]
    percent = (data['current'] / data['total']) * 100
    received_mb = data['current'] / (1024 * 1024)
    total_mb = data['total'] / (1024 * 1024)
    stage = data.get('stage', 'downloading')
    logger.info(
        f"Progress [{stage}] for {file_name}: {percent:.1f}% ({received_mb:.1f}/{total_mb:.1f} MB)"
    )


def log_all_active_progresses():
    """Log all active transfers synchronously based on interval."""
    global last_overall_log_time
    current_time = time.time()
    if current_time - last_overall_log_time < PROGRESS_LOG_INTERVAL or len(progress_data) == 0:
        return

    for file_name in list(progress_data.keys()):
        log_file_progress(file_name)
    last_overall_log_time = current_time


async def progress_hook(current, total, file_name, stage="downloading", message_id=None):
    """Progress callback for both Telethon downloads and rclone uploads."""
    if file_name not in progress_data or progress_data[file_name].get('stage') != stage:
        progress_data[file_name] = {
            'current': current,
            'total': total,
            'start_time': time.time(),
            'stage': stage,
            'message_id': message_id,
        }
    else:
        progress_data[file_name]['current'] = current
        if total > 0:
            progress_data[file_name]['total'] = total
        if message_id is not None:
            progress_data[file_name]['message_id'] = message_id

    if current == 0:
        log_file_progress(file_name)

    log_all_active_progresses()

    if total > 0 and current >= total:
        logger.info(f"Progress [{stage}] for {file_name}: complete!")
        progress_data.pop(file_name, None)


def cleanup_progress(file_name):
    """Clean up tracking data if transfer fails or cancels."""
    progress_data.pop(file_name, None)


def reset_overall_log_time_if_empty():
    """Reset the overall log timer if all transfers are finished."""
    global last_overall_log_time
    if len(progress_data) == 0:
        last_overall_log_time = 0


def get_progress_snapshot():
    """JSON-serializable snapshot of active downloads/uploads for the WebUI."""
    now = time.time()
    items = []
    for file_name, data in list(progress_data.items()):
        total = data.get('total') or 0
        current = data.get('current') or 0
        elapsed = max(0.001, now - data.get('start_time', now))
        percent = (current / total * 100.0) if total > 0 else 0.0
        items.append({
            'file_name': file_name,
            'stage': data.get('stage', 'downloading'),
            'message_id': data.get('message_id'),
            'current': current,
            'total': total,
            'percent': round(min(100.0, percent), 1),
            'speed_bps': int(current / elapsed),
        })
    return items
