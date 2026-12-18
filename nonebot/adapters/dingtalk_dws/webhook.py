from __future__ import annotations

import asyncio
import base64
import hmac
import json
import time
from collections import deque
from urllib.parse import urlencode, urlsplit

from nonebot.drivers import URL, Request
from nonebot.drivers.httpx import Session
from nonebot.exception import ActionFailed, NetworkError

from .config import Group
from .i18n import tr
from .message import ActionCard, At, Attachment, FeedCard, Image, Link, Markdown, Message, Text

ENDPOINT = "https://oapi.dingtalk.com/robot/send"


def _url(value: str) -> str:
    if (
        isinstance(value, str)
        and value.startswith("https://")
        and urlsplit(value).hostname
        and not any(c in value for c in "\r\n\t ")
    ):
        return value
    raise ValueError(tr.message())


def encode(message: Message) -> dict:
    if len(message) == 1 and isinstance(message[0], (Link, ActionCard, FeedCard)):
        segment = message[0]
        data = segment.data
        if isinstance(segment, Link):
            _url(data["messageUrl"])
            if data["picUrl"]:
                _url(data["picUrl"])
        elif isinstance(segment, ActionCard):
            if not data["btns"]:
                raise ValueError(tr.message())
            for button in data["btns"]:
                _url(button["actionURL"])
                if not button["title"]:
                    raise ValueError(tr.message())
        else:
            if not data["links"]:
                raise ValueError(tr.message())
            for link in data["links"]:
                _url(link["messageURL"])
                _url(link["picURL"])
                if not link["title"]:
                    raise ValueError(tr.message())
        if not isinstance(segment, FeedCard) and not (data["title"] and data["text"]):
            raise ValueError(tr.message())
        return {"msgtype": segment.type, segment.type: data}
    parts = []
    at: dict[str, list[str]] = {}
    title = None
    markdown = False
    for part in message:
        data = part.data
        if isinstance(part, Text):
            parts.append(data["text"])
        elif isinstance(part, At):
            user, mobile = data["user_id"], data["mobile"]
            if bool(user) == bool(mobile) or data["open_id"]:
                raise ValueError(tr.message())
            at.setdefault("atUserIds" if user else "atMobiles", []).append(user or mobile)
            parts.append(f"@{user or mobile}")
        elif isinstance(part, Markdown):
            if title is not None or not data["text"]:
                raise ValueError(tr.message())
            title = data["title"]
            markdown = True
            parts.append(data["text"])
        elif isinstance(part, Attachment):
            url = _url(data["source"]).replace("(", "%28").replace(")", "%29")
            name = (
                (data["name"] or (tr.image() if isinstance(part, Image) else part.type))
                .replace("\\", "\\\\")
                .replace("[", "\\[")
                .replace("]", "\\]")
            )
            parts.append(f"{'!' if isinstance(part, Image) else ''}[{name}]({url})")
            markdown = True
        else:
            raise ValueError(tr.message())
    body = "".join(parts)
    if not body.strip():
        raise ValueError(tr.message())
    if markdown:
        title = title or (tr.image() if isinstance(message[0], Image) else body.strip().splitlines()[0][:64])
        payload = {"msgtype": "markdown", "markdown": {"title": title, "text": body}}
    else:
        payload = {"msgtype": "text", "text": {"content": body}}
    if at:
        payload["at"] = at
    return payload


class Webhook:
    def __init__(self, group: Group):
        self.token, self.secret = group.token, group.secret
        self.sent: deque[float] = deque()

    def request(self, payload: dict) -> Request:
        params = {"access_token": self.token.get_secret_value()}
        if self.secret:
            secret = self.secret.get_secret_value()
            stamp = str(time.time_ns() // 1_000_000)
            digest = hmac.digest(secret.encode(), f"{stamp}\n{secret}".encode(), "sha256")
            params.update(timestamp=stamp, sign=base64.b64encode(digest).decode())
        return Request("POST", URL(ENDPOINT + "?" + urlencode(params), encoded=True), json=payload, timeout=15)

    async def send(self, session: Session, message: Message) -> None:
        payload = encode(message)
        now = time.monotonic()
        while self.sent and self.sent[0] <= now - 60:
            self.sent.popleft()
        if len(self.sent) >= 20:
            raise ActionFailed("dingtalk_dws", tr.rate())
        self.sent.append(now)
        try:
            async with asyncio.timeout(20):
                response = await session.request(self.request(payload))
        except Exception:
            # Driver exceptions may contain the complete signed URL.
            raise NetworkError("dingtalk_dws", tr.unknown()) from None
        if response.status_code == 429:
            raise ActionFailed("dingtalk_dws", tr.rate())
        if response.status_code != 200:
            raise NetworkError("dingtalk_dws", tr.webhook(code=response.status_code))
        try:
            data = json.loads(response.content or b"")
        except ValueError:
            raise NetworkError("dingtalk_dws", tr.unknown()) from None
        if not isinstance(data, dict) or type(data.get("errcode")) is not int:
            raise NetworkError("dingtalk_dws", tr.unknown())
        if data["errcode"]:
            raise ActionFailed("dingtalk_dws", tr.webhook(code=data["errcode"]))
