import logging
from config import SYSTEM_NAME, CHAT_ID

logger = logging.getLogger("downloader")

async def send_completion_notification(client, completed, skipped, failed, total_media, first_msg=None, original_url=None):
    """
    Sends a download completion notification formatted as Markdown.
    """
    num_failed = len(failed)
    num_skipped = len(skipped)
    num_completed = len(completed)
    
    if num_failed == 0 and num_skipped == 0:
        process_result = f"Download completed ({num_completed}/{total_media})"
        emoji = "✅"
    elif num_failed == 0 and num_skipped > 0:
        process_result = f"Partially skipped ({num_completed}/{total_media})"
        emoji = "ℹ️"
    elif num_failed > 0 and (num_completed + num_skipped) > 0:
        process_result = f"Partially failed ({num_completed}/{total_media})"
        emoji = "⚠️"
    else:
        process_result = f"Download failed ({num_failed}/{total_media})"
        emoji = "❌"
    
    notify_text = f"[{SYSTEM_NAME}]\n{emoji} {process_result}"
    
    if completed:
        notify_text += "\n```Completed\n" + "\n".join(completed) + "\n```"
    
    if skipped:
        notify_text += "\n```Skipped\n" + "\n".join(skipped) + "\n```"
    
    if failed:
        notify_text += "\n```Failed\n" + "\n".join(failed) + "\n```"
    
    # URL context when all succeeded
    if num_failed == 0:
        if original_url:
            notify_text += f"\nOriginal message: {original_url}"
        elif first_msg and first_msg.forward and first_msg.forward.from_id and hasattr(first_msg.forward.from_id, 'channel_id'):
            channel_id = abs(first_msg.forward.from_id.channel_id)
            forward_msg_id = first_msg.forward.channel_post
            url = f"https://t.me/c/{channel_id}/{forward_msg_id}"
            notify_text += f"\nOriginal message: {url}"
    
    await client.send_message(CHAT_ID, notify_text, parse_mode='md')
    logger.info(f"Notification sent for group (completed: {num_completed}, skipped: {num_skipped}, failed: {num_failed}/{total_media})")
