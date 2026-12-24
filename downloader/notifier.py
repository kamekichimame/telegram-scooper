import logging
from config import MESSAGE_PREFIX, CHAT_ID
from forward_info import get_source_link

logger = logging.getLogger("downloader")


def _code_block(title, lines):
    return f"\n```{title}\n" + "\n".join(lines) + "\n```"

def _with_prefix(body):
    return f"[{MESSAGE_PREFIX}]\n{body}" if MESSAGE_PREFIX else body

async def send_completion_notification(client, completed, skipped, failed, total_media,
                                       first_msg=None, original_url=None, retry_note=None):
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
    notify_text = _with_prefix(f"{emoji} {process_result}")
    if completed:
        notify_text += _code_block("Completed", completed)

    if skipped:
        notify_text += _code_block("Skipped", skipped)

    if failed:
        notify_text += _code_block("Failed", failed)

    if retry_note:
        notify_text += f"\n🔁 {retry_note}"

    # URL context when all succeeded
    if num_failed == 0:
        link = await get_source_link(first_msg, original_url)
        if link:
            notify_text += f"\nOriginal message: {link}"

    await client.send_message(CHAT_ID, notify_text, parse_mode='md')
    logger.info(
        f"Notification sent for group (completed: {num_completed}, skipped: {num_skipped}, "
        f"failed: {num_failed}/{total_media})"
    )


async def send_final_failure_notification(client, failed, total_media, first_msg=None, original_url=None):
    """
    Sent once when a message is given up on after the retry period.
    """
    notify_text = _with_prefix(f"🛑 Retry gave up ({len(failed)}/{total_media})")
    if failed:
        notify_text += _code_block("Failed", failed)

    link = await get_source_link(first_msg, original_url)
    if link:
        notify_text += f"\nOriginal message: {link}"

    await client.send_message(CHAT_ID, notify_text, parse_mode='md')
    logger.info(f"Final failure notification sent ({len(failed)}/{total_media})")
