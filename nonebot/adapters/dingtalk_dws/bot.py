from __future__ import annotations

import hmac
import json
import secrets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING, Any
from weakref import ref

from nonebot.adapters import Bot as BaseBot
from nonebot.adapters import Event, MessageTemplate

from .cli import DWS, MAX_FILE
from .config import Group
from .event import GroupMessageEvent, parse_event, timestamp
from .i18n import tr
from .message import Attachment, Message, MessageSegment
from .webhook import Webhook

if TYPE_CHECKING:
    from .adapter import Adapter

Content = str | Message | MessageSegment | MessageTemplate


class Bot(BaseBot):
    adapter: Adapter

    def __init__(self, adapter: Adapter, group: Group):
        super().__init__(adapter, f"dingtalk_dws/{group.group_id}")
        self.group = group
        self.group_id = group.group_id
        self._cli = DWS(self.group_id, adapter.slots, adapter.webhook_env, adapter.settings.dingtalk_dws_cli_path)
        self._webhook = Webhook(group)
        self._attachment_key = secrets.token_bytes(32)

    async def send(self, event: Event | Content | None = None, message: Content | None = None, **kwargs: Any) -> None:
        if isinstance(event, Event):
            if (
                not isinstance(event, GroupMessageEvent)
                or event.self_id != self.self_id
                or event.group_id != self.group_id
            ):
                raise ValueError(tr.route())
        elif event is not None:
            if message is not None:
                raise TypeError(tr.message())
            message = event
        if isinstance(message, MessageTemplate):
            message = message.format()
        if kwargs or not isinstance(message, (str, Message, MessageSegment)):
            raise TypeError(tr.message())
        return await self.call_api("send", message=Message(message))

    def _signature(self, attachment: Attachment) -> str:
        data = attachment.data
        source = json.dumps([self.group_id, data["message_id"], data["media_id"]]).encode()
        return hmac.digest(self._attachment_key, source, "sha256").hex()

    def _event(self, row: dict) -> GroupMessageEvent | None:
        event = parse_event(self.group, row)
        if event:
            for message in (event.message, event.original_message):
                for segment in message:
                    if isinstance(segment, Attachment) and segment.data.get("media_id"):
                        segment._bot_ref = ref(self)
                        segment.data["signature"] = self._signature(segment)
        return event

    @asynccontextmanager
    async def open_attachment(self, attachment: Attachment) -> AsyncIterator[Path]:
        data = attachment.data
        if not data.get("media_id") or not data.get("message_id"):
            raise ValueError(tr.attachment())
        if data.get("group_id") != self.group_id or not hmac.compare_digest(
            self._signature(attachment), data.get("signature", "")
        ):
            raise ValueError(tr.route())
        if isinstance(data.get("size"), int) and data["size"] > MAX_FILE:
            raise ValueError(tr.attachment())
        async with self.adapter.download_slots:
            with TemporaryDirectory() as directory:
                path = Path(directory) / "attachment.bin"
                await self._cli.download(data["message_id"], data["media_id"], path)
                yield path

    async def get_group_info(self) -> dict:
        return await self._cli.info()

    async def get_group_bots(self) -> dict:
        return await self._cli.bots()

    async def get_group_members(self) -> list[dict]:
        return await self._cli.members()

    async def get_group_member(self, user_id: str) -> dict | None:
        return next((item for item in await self.get_group_members() if item.get("openDingTalkId") == user_id), None)

    async def get_group_messages(self, start_time: datetime, end_time: datetime) -> list[GroupMessageEvent]:
        start, end = int(start_time.timestamp() * 1000), int(end_time.timestamp() * 1000)
        if start >= end:
            raise ValueError(tr.message())
        rows = await self._cli.messages(start, end)
        return [
            event for row in sorted(rows, key=lambda r: (timestamp(r), r["messageId"])) if (event := self._event(row))
        ]
