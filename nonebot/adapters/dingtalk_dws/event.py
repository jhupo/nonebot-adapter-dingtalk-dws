from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Any

from nonebot.adapters import Event

from .config import Group
from .exception import DWSError
from .i18n import tr
from .message import (
    At,
    Audio,
    File,
    Image,
    Markdown,
    Message,
    MessageSegment,
    Text,
    Video,
)

SHANGHAI = timezone(timedelta(hours=8))


class GroupMessageEvent(Event):
    self_id: str
    group_id: str
    message_id: str
    user_id: str
    sender: dict[str, Any]
    time: int
    message: Message
    original_message: Message
    to_me: bool
    topic_id: str | None = None
    sender_type: str
    quoted_message: dict[str, Any] | None = None

    @property
    def reply_id(self) -> str | None:
        quote = self.quoted_message or {}
        return quote.get("messageId") or quote.get("openMessageId")

    def get_type(self) -> str:
        return "message"

    def get_event_name(self) -> str:
        return "message.group"

    def get_event_description(self) -> str:
        return tr.event()

    def get_message(self) -> Message:
        return self.message

    def get_user_id(self) -> str:
        return self.user_id

    def get_session_id(self) -> str:
        return f"{len(self.group_id)}:{self.group_id}:{self.user_id}"

    def is_tome(self) -> bool:
        return self.to_me


def timestamp(row: dict) -> int:
    value = row.get("createTime")
    if isinstance(value, int) or (isinstance(value, str) and value.isdecimal()):
        number = int(value)
        return number * 1000 if number < 10**11 else number
    try:
        dt = datetime.fromisoformat(value)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=SHANGHAI)
        return int(dt.timestamp() * 1000)
    except (ValueError, TypeError, OverflowError, OSError):
        raise DWSError() from None


_MEDIA = {
    "image": Image,
    "picture": Image,
    "file": File,
    "audio": Audio,
    "voice": Audio,
    "video": Video,
}
_MARKER = re.compile(r"!?\[[^\]\n]*\]\((mediaId|fileId)=([^()\s]+)\)")


def _segments(row: dict, group: str):
    kind = row.get("messageType")
    text = row.get("text", row.get("content"))
    if not isinstance(text, str):
        text = ""
    if kind not in (*_MEDIA, "richText", "reply"):
        if kind == "text":
            yield Text(text)
        elif kind == "markdown":
            yield Markdown(row.get("title", ""), text)
        elif kind in ("link", "interactiveCard", "actionCard", "feedCard"):
            yield MessageSegment(kind, {"text": text, "content": row.get("content")})
        else:
            yield MessageSegment("unknown", {"kind": kind})
        return

    refs = {}
    for ref in [*(row.get("resourceRefs") or []), *(row.get("resources") or [])]:
        rid = ref.get("resourceId")
        if not isinstance(rid, str) or not rid:
            continue
        info = refs.setdefault(rid, {})
        for key in ("resourceIdType", "resourceType", "name", "size"):
            if ref.get(key):
                info[key] = ref[key]
        if ref.get("download", {}).get("ready") is False:
            info["unavailable"] = True

    def attachment(rid: str, label: str):
        info = refs[rid]
        resource_type = info.get("resourceIdType")
        cls = _MEDIA.get(kind) or _MEDIA.get(info.get("resourceType")) or (Image if label == "mediaId" else File)
        return cls(
            name=info.get("name"),
            size=info.get("size"),
            group_id=group,
            message_id=row.get("openMessageId") or row["messageId"],
            resource_id=rid,
            media_id=(rid if resource_type == label == "mediaId" and not info.get("unavailable") else None),
        )

    if kind in _MEDIA:
        # DWS may expose extra references for previews or quoted content.
        matches = [m for m in _MARKER.finditer(text) if m[2] in refs]
        if matches:
            yield attachment(matches[0][2], matches[0][1])
        else:
            primary = [rid for rid, info in refs.items() if info.get("resourceType") == kind]
            if len(primary) == 1 or len(refs) == 1:
                rid = primary[0] if primary else next(iter(refs))
                yield attachment(rid, refs[rid].get("resourceIdType"))
            else:
                yield _MEDIA[kind]()
        return
    start = 0
    for match in _MARKER.finditer(text):
        if match[2] not in refs:
            continue
        if match.start() > start:
            yield Text(text[start : match.start()])
        yield attachment(match[2], match[1])
        start = match.end()
    if start < len(text) or not start:
        yield Text(text[start:])


def parse_event(group: Group, row: dict) -> GroupMessageEvent | None:
    gid = group.group_id
    if any(row.get(key, gid) != gid for key in ("conversationId", "openConversationId")):
        return None
    sender_type = row.get("senderType") or row.get("sendType")
    if not group.robot_id and sender_type != "user":
        return None
    uid = row.get("senderOpenDingTalkId") or row.get("senderId")
    mid = row.get("messageId")
    if not all(isinstance(value, str) and value for value in (uid, mid)):
        raise DWSError()
    if group.robot_id and group.robot_id in (uid, row.get("senderId")):
        return None
    targets = row.get("atOpenDingTalkIds") or []
    if not isinstance(targets, list) or not all(isinstance(x, str) and x for x in targets):
        raise DWSError()
    target = group.mention_id or group.robot_id
    to_me = target in targets
    if group.receive == "at" and not to_me:
        return None
    original = Message([*(At(open_id=x) for x in targets), *_segments(row, gid)])
    message = original.copy()
    if to_me:
        message = Message(s for s in message if not (isinstance(s, At) and s.data["open_id"] == target))
        if len(targets) == 1 and message and message[0].is_text():
            text = message[0].data["text"].lstrip()
            text = re.sub(r"^@[^\s@]+(?:\s+|$)", "", text, count=1)
            message[0] = Text(text)
    quote = row.get("quotedMessage")
    if not isinstance(quote, dict) or any(quote.get(k, gid) != gid for k in ("openConversationId", "conversationId")):
        quote = None
    return GroupMessageEvent(
        self_id=f"dingtalk_dws/{gid}",
        group_id=gid,
        message_id=mid,
        user_id=uid,
        sender={"name": row.get("sender"), "openDingTalkId": uid},
        sender_type=sender_type or "unknown",
        time=timestamp(row),
        message=message,
        original_message=original,
        to_me=to_me,
        topic_id=row.get("openConvThreadId"),
        quoted_message=quote,
    )
