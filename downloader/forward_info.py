import logging

from telethon.tl.types import PeerUser

logger = logging.getLogger("downloader")

# Resolved usernames live for the whole process: an album of 10 files
# forwarded from the same bot only needs a single lookup.
_username_cache = {}

def get_forward_message_id(message):
    """Message id on the source side, or None when Telegram did not provide one."""
    forward = getattr(message, 'forward', None)
    if not forward:
        return None
    return (getattr(forward, 'channel_post', None) or
            getattr(forward, 'saved_from_msg_id', None))

def get_forward_user_id(message):
    """user_id when the media was forwarded from a user or a bot, else None."""
    forward = getattr(message, 'forward', None)
    from_id = getattr(forward, 'from_id', None) if forward else None
    return from_id.user_id if isinstance(from_id, PeerUser) else None

async def get_forward_username(message):
    """
    Username (without '@') of the user or bot the media was forwarded from.
    Returns None for channels, hidden senders and unresolvable entities:
    callers fall back to their id based naming.
    """
    user_id = get_forward_user_id(message)
    if user_id is None:
        return None
    if user_id in _username_cache:
        return _username_cache[user_id]
    
    username = None
    try:
        # Uses the entities that came with the update / the session cache when possible
        sender = await message.forward.get_sender()
        username = getattr(sender, 'username', None)
    except Exception as e:
        logger.warning(f"Could not resolve the username of user {user_id}: {e}")
    
    _username_cache[user_id] = username
    return username
