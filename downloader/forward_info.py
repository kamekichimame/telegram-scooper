import logging

from telethon.tl.types import PeerChannel, PeerUser

logger = logging.getLogger("downloader")

# Resolved usernames / channel titles live for the whole process: an album of 10 files
# forwarded from the same bot or channel only needs a single lookup.
_username_cache = {}
_channel_label_cache = {}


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


async def get_forward_display_name(message):
    """
    Human-readable source/forwarder label for display in WebUI and filtering.
    """
    forward = getattr(message, 'forward', None)
    if not forward:
        return None

    from_name = getattr(forward, 'from_name', None)
    if from_name:
        return from_name

    post_author = getattr(forward, 'post_author', None)
    if post_author:
        return f"@{post_author}" if not post_author.startswith('@') else post_author

    from_id = getattr(forward, 'from_id', None)
    if isinstance(from_id, PeerChannel):
        cid = abs(from_id.channel_id)
        if cid in _channel_label_cache:
            return _channel_label_cache[cid]
        label = f"channel_{cid}"
        try:
            chat = await forward.get_chat()
            title = getattr(chat, 'title', None)
            uname = getattr(chat, 'username', None)
            if title and uname:
                label = f"{title} (@{uname})"
            elif title:
                label = title
            elif uname:
                label = f"@{uname}"
        except Exception as e:
            logger.debug(f"Could not resolve channel {cid} title: {e}")
        _channel_label_cache[cid] = label
        return label

    if isinstance(from_id, PeerUser):
        username = await get_forward_username(message)
        if username:
            return f"@{username}"
        try:
            sender = await forward.get_sender()
            first = getattr(sender, 'first_name', '') or ''
            last = getattr(sender, 'last_name', '') or ''
            full = f"{first} {last}".strip()
            if full:
                return full
        except Exception:
            pass
        return f"user_{from_id.user_id}"

    return None


async def get_source_link(first_msg, original_url=None):
    """Link back to the original message, when it can be determined."""
    if original_url:
        return original_url

    forward = getattr(first_msg, 'forward', None) if first_msg else None
    from_id = getattr(forward, 'from_id', None) if forward else None
    msg_id = get_forward_message_id(first_msg) if first_msg else None
    if not from_id or not msg_id:
        return None

    if hasattr(from_id, 'channel_id'):
        return f"https://t.me/c/{abs(from_id.channel_id)}/{msg_id}"

    # Forwarded from a user or a bot: the link needs their @username
    username = await get_forward_username(first_msg)
    return f"https://t.me/{username}/{msg_id}" if username else None
