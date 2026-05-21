import re
import logging
from telethon.tl.types import PeerChannel
from telethon.tl.functions.channels import GetFullChannelRequest
from utils import MessageWithFakeForward

logger = logging.getLogger("downloader")

def parse_telegram_url(text):
    """
    Parse a Telegram URL and return a dictionary with its components.
    Returns None if no matching URL is found.
    """
    if not text:
        return None
    text = text.strip()

    # [1] Comment Private
    comment_private_match = re.match(r'https://t\.me/c/(\d+)/(\d+)\?comment=(\d+)', text)
    if comment_private_match:
        return {
            'type': 'comment',
            'channel': int(comment_private_match.group(1)),
            'post_id': int(comment_private_match.group(2)),
            'comment_id': int(comment_private_match.group(3)),
            'is_public': False
        }

    # [2] Comment Public
    comment_public_match = re.match(r'https://t\.me/([\w]+)/(\d+)\?comment=(\d+)', text)
    if comment_public_match:
        return {
            'type': 'comment',
            'channel': comment_public_match.group(1),
            'post_id': int(comment_public_match.group(2)),
            'comment_id': int(comment_public_match.group(3)),
            'is_public': True
        }

    # [3] Normal Private
    private_match = re.match(r'https://t\.me/c/(\d+)/(\d+)$', text)
    if private_match:
        return {
            'type': 'normal',
            'channel': int(private_match.group(1)),
            'msg_id': int(private_match.group(2)),
            'is_public': False
        }

    # [4] Normal Public
    public_match = re.match(r'https://t\.me/([\w]+)/(\d+)$', text)
    if public_match:
        return {
            'type': 'normal',
            'channel': public_match.group(1),
            'msg_id': int(public_match.group(2)),
            'is_public': True
        }

    return None

async def fetch_target_messages(client, url_info):
    """
    Fetches the target messages (including all album parts if applicable) based on the URL info.
    Returns: (messages_to_process, error_message)
    """
    is_public = url_info['is_public']
    channel_id = url_info['channel']

    try:
        if url_info['type'] == 'comment':
            comment_id = url_info['comment_id']
            entity = await client.get_entity(channel_id if is_public else PeerChannel(channel_id))
            
            full_channel = await client(GetFullChannelRequest(entity))
            linked_chat_id = full_channel.full_chat.linked_chat_id
            
            if not linked_chat_id:
                return None, "このチャンネルにはディスカッショングループが設定されていません"
                
            discussion_entity = await client.get_entity(PeerChannel(linked_chat_id))
            result = await client.get_messages(discussion_entity, ids=comment_id)
            target_message = result[0] if isinstance(result, list) else result
            
            if target_message is None or not target_message.media:
                return None, "コメントが見つからないか、メディアがありません"
                
            username = channel_id if is_public else f"@channel_{channel_id}"
            if is_public and not str(username).startswith('@'):
                username = f"@{username}"
                
            wrap_func = lambda m: MessageWithFakeForward(m, username)
            target_entity = discussion_entity

        else: # normal
            msg_id = url_info['msg_id']
            entity = await client.get_entity(channel_id if is_public else PeerChannel(channel_id))
            result = await client.get_messages(entity, ids=msg_id)
            if result is None:
                return None, f"Message not found: {channel_id}/{msg_id}"
                
            target_message = result[0] if isinstance(result, list) else result
            if not target_message or not target_message.media:
                return None, "メッセージが見つからないか、メディアがありません"
                
            if is_public:
                username = channel_id if str(channel_id).startswith('@') else f"@{channel_id}"
                wrap_func = lambda m: MessageWithFakeForward(m, username)
            else:
                wrap_func = lambda m: m # Do not wrap for private normal URLs
                
            target_entity = entity

        # Check for album
        messages_to_process = [wrap_func(target_message)]
        if getattr(target_message, 'grouped_id', None):
            album_raw = await client.get_messages(
                target_entity,
                min_id=target_message.id - 20,
                max_id=target_message.id + 20,
                limit=50
            )
            all_album_msgs = [
                m for m in album_raw
                if m.grouped_id == target_message.grouped_id and m.media
            ]
            if all_album_msgs:
                messages_to_process = [wrap_func(m) for m in all_album_msgs]

        return messages_to_process, None

    except Exception as e:
        logger.exception("Error processing URL")
        return None, f"URL処理エラー: {e}"
