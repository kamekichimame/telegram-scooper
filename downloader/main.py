import asyncio
import logging
import sys
from pathlib import Path
from telethon import TelegramClient, events
from telethon.tl.types import MessageMediaPhoto, MessageMediaDocument

from config import API_ID, API_HASH, PHONE, CHAT_ID, SESSION_PATH_DIR, USE_IPV6
from url_handler import parse_telegram_url, fetch_target_messages
from media_downloader import process_media_group
from notifier import send_completion_notification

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


async def process_messages(client, messages, url_message=None, original_url=None):
    """
    Main pipeline for processing downloaded media and sending notifications.
    Deletes the original messages upon success.
    """
    if not messages:
        return
        
    media_msgs = [m for m in messages if m.media and isinstance(m.media, (MessageMediaPhoto, MessageMediaDocument))]
    if not media_msgs:
        logger.info("No media in messages")
        return
        
    completed, skipped, failed, successful_msgs = await process_media_group(client, media_msgs)
    total_media = len(media_msgs)
    
    if url_message:
        # If triggered via a URL message, we want to delete the URL message itself
        # provided at least one file was successfully processed (downloaded or skipped)
        msgs_to_delete = [url_message] if successful_msgs else []
    else:
        msgs_to_delete = successful_msgs
        
    await send_completion_notification(
        client, 
        completed, 
        skipped, 
        failed, 
        total_media, 
        first_msg=media_msgs[0], 
        original_url=original_url
    )
    
    # Delete successful messages
    for msg in msgs_to_delete:
        try:
            await msg.delete()
            logger.info(f"Deleted message {msg.id}")
        except Exception as e:
            logger.error(f"Failed to delete message {msg.id}: {e}")

async def main():
    session_dir = Path(SESSION_PATH_DIR)
    session_path = session_dir / 'tgclient.session'
    session_dir.mkdir(parents=True, exist_ok=True)
    
    if USE_IPV6:
        client = TelegramClient(str(session_path), API_ID, API_HASH, use_ipv6=True)
    else:
        client = TelegramClient(str(session_path), API_ID, API_HASH)
    await client.start(phone=PHONE)
   
    logger.info("Monitoring Saved Messages for new media... (Press Ctrl+C to stop)")
   
    @client.on(events.NewMessage(chats=CHAT_ID, func=lambda e: e.grouped_id is None))
    async def single_handler(event):
        message = event.message
        
        # Check for single media (excluding webpage link previews)
        if message.media and isinstance(message.media, (MessageMediaPhoto, MessageMediaDocument)):
            logger.info(f"Message received (id: {message.id}) - Single media detected")
            await process_messages(client, [message])
        
        # Check for URL string (handles URL messages with link previews as well)
        elif message.text:
            url_info = parse_telegram_url(message.text)
            if url_info:
                logger.info(f"Message received (id: {message.id}) - URL detected ({url_info['type']})")
                
                messages_to_process, error = await fetch_target_messages(client, url_info)
                if error:
                    logger.error(f"Error fetching URL targets: {error}")
                    await client.send_message(CHAT_ID, f"Error: {error}\n`{message.text}`", parse_mode='md')
                    return
                
                if messages_to_process:
                    await process_messages(
                        client, 
                        messages_to_process, 
                        url_message=message, 
                        original_url=message.text
                    )
            else:
                logger.info(f"Message received (id: {message.id}) - No media or URL in message")
                
    @client.on(events.Album(chats=CHAT_ID))
    async def album_handler(event):
        messages = event.messages
        if not messages or messages[0].grouped_id is None:
            return
            
        logger.info(f"Message received (id: {messages[0].id}) - Album detected")
        await process_messages(client, messages)
   
    await client.run_until_disconnected()

if __name__ == '__main__':
    asyncio.run(main())
