import json
import os
import mimetypes
from telethon.tl.types import (
    DocumentAttributeFilename,
    MessageMediaDocument,
    MessageMediaPhoto,
)

from config import FILENAME_ID_PAD
from forward_info import get_forward_message_id

_ENTITY_TYPE_MAP = {
    "MessageEntityBold": "bold",
    "MessageEntityItalic": "italic",
    "MessageEntityUnderline": "underline",
    "MessageEntityStrike": "strike",
    "MessageEntityCode": "code",
    "MessageEntityPre": "pre",
    "MessageEntitySpoiler": "spoiler",
    "MessageEntityBlockquote": "blockquote",
    "MessageEntityUrl": "url",
    "MessageEntityTextUrl": "text_url",
    "MessageEntityHashtag": "hashtag",
    "MessageEntityMention": "mention",
    "MessageEntityCashtag": "cashtag",
    "MessageEntityEmail": "email",
}


def serialize_entities(entities):
    """
    Serializes Telethon message.entities into a compact JSON string for the WebUI.
    Telegram offsets and lengths are in UTF-16 code units, matching JS String.slice().
    """
    if not entities:
        return None
    out = []
    for ent in entities:
        kind = _ENTITY_TYPE_MAP.get(type(ent).__name__)
        if not kind:
            continue
        item = {
            "t": kind,
            "o": int(getattr(ent, "offset", 0)),
            "l": int(getattr(ent, "length", 0)),
        }
        if kind == "text_url":
            url = getattr(ent, "url", None)
            if url:
                item["url"] = url
        elif kind == "pre":
            lang = getattr(ent, "language", None)
            if lang:
                item["lang"] = lang
        elif kind == "blockquote":
            if getattr(ent, "collapsed", False):
                item["collapsed"] = True
        out.append(item)
    return json.dumps(out, ensure_ascii=False) if out else None

class MessageWithFakeForward:
    """Wrapper to force set forward.post_author or other properties."""
    def __init__(self, message, fake_username):
        self._msg = message
        self._fake_username = fake_username[1:] if fake_username.startswith('@') else fake_username

    def __getattr__(self, name):
        return getattr(self._msg, name)

    @property
    def forward(self):
        if not hasattr(self._msg, 'forward') or self._msg.forward is None:
            from telethon.tl.types import MessageFwdHeader
            return MessageFwdHeader(
                from_id=None,
                date=None,
                channel_post=None,
                post_author=self._fake_username,
                saved_from_peer=None,
                saved_from_msg_id=None
            )
        else:
            class PatchedForward:
                def __init__(self, orig, username):
                    self._orig = orig
                    self._username = username
                def __getattr__(self, name):
                    return getattr(self._orig, name)
                @property
                def post_author(self):
                    return self._username
            return PatchedForward(self._msg.forward, self._fake_username)

def get_file_extension(media):
    """Estimate file extension based on media type."""
    if isinstance(media, MessageMediaPhoto):
        return '.jpg'
    elif isinstance(media, MessageMediaDocument):
        mime = media.document.mime_type.lower()
        mime_to_ext = {
            'audio/mpeg': '.mp3',
            'audio/wav': '.wav',
            'audio/ogg': '.ogg',
            'audio/mp3': '.mp3',
            'video/mp4': '.mp4',
            'video/avi': '.avi',
            'video/mp2t': '.ts',
            'application/pdf': '.pdf',
            'application/zip': '.zip',
            'application/x-zip-compressed': '.zip',
            'text/plain': '.txt',
            'image/jpeg': '.jpg',
            'image/png': '.png',
        }
        if mime in mime_to_ext:
            return mime_to_ext[mime]
            
        ext = mimetypes.guess_extension(media.document.mime_type)
        if ext:
            return ext
            
        if 'wav' in mime: return '.wav'
        if 'mp3' in mime: return '.mp3'
        if 'pdf' in mime: return '.pdf'
        if 'ts' in mime or 'mp2t' in mime: return '.ts'
        return '.bin'
    return '.bin'

def get_order_prefix(order_id):
    """
    Sortable prefix built from the destination chat message id.
    That id increases monotonically with arrival, so sorting file names by
    name yields the order the media was sent to the destination chat.
    """
    if order_id is None:
        return ''
    if FILENAME_ID_PAD > 0:
        return f"{int(order_id):0{FILENAME_ID_PAD}d}-"
    return f"{int(order_id)}-"

def get_filename(media, message, order_id=None, forward_username=None):
    """
    Generate a unique filename using forwarding info or fallback to IDs.
    forward_username is the resolved @username of a user/bot sender, see forward_info.
    """
    if message.forward and message.forward.post_author:
        username = message.forward.post_author.strip()
        if not username.startswith('@'):
            username = '@' + username
        prefix = f"{username}_{get_forward_message_id(message) or message.id}"
    
    elif message.forward and message.forward.from_id:
        from_id = message.forward.from_id
        msg_id = get_forward_message_id(message) or message.id
        if hasattr(from_id, 'channel_id'):
            prefix = f"channel_{abs(from_id.channel_id)}_{msg_id}"
        elif forward_username:
            prefix = f"@{forward_username}_{msg_id}"
        elif hasattr(from_id, 'user_id'):
            prefix = f"user_{from_id.user_id}_{msg_id}"
        else:
            prefix = f"saved_{message.id}"
    
    else:
        prefix = f"saved_{message.id}"
    
    order_prefix = get_order_prefix(order_id)
    ext = get_file_extension(media)

    original_base = None
    if isinstance(media, MessageMediaDocument):
        for attr in media.document.attributes:
            if isinstance(attr, DocumentAttributeFilename):
                full_name = attr.file_name
                original_base, file_ext = os.path.splitext(full_name)
                if file_ext:
                    ext = file_ext
                else:
                    original_base = full_name
                break
                
    if original_base:
        return f"{order_prefix}{prefix}_{original_base}{ext}"
    else:
        return f"{order_prefix}{prefix}_{message.id}{ext}"
