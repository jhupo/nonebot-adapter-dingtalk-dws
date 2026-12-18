from __future__ import annotations

import asyncio
import shutil
from collections.abc import Callable, Iterable
from contextlib import AbstractAsyncContextManager
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypeVar
from weakref import ReferenceType

from nonebot.adapters import Message as BaseMessage
from nonebot.adapters import MessageSegment as BaseSegment

from .i18n import tr

if TYPE_CHECKING:
    from .bot import Bot

_T = TypeVar("_T")


def _save_file(source: Path, target: Path) -> Path:
    target.parent.mkdir(parents=True, exist_ok=True)
    with source.open("rb") as src:
        dst = target.open("xb")
        try:
            with dst:
                shutil.copyfileobj(src, dst)
        except OSError:
            target.unlink(missing_ok=True)
            raise
    return target


class MessageSegment(BaseSegment["Message"]):
    @classmethod
    def get_message_class(cls) -> type[Message]:
        return Message

    def is_text(self) -> bool:
        return self.type == "text"

    def __str__(self) -> str:
        return self.data["text"] if self.is_text() else f"[{self.type}]"


class Text(MessageSegment):
    def __init__(self, text: str):
        super().__init__("text", {"text": text})


class Markdown(MessageSegment):
    def __init__(self, title: str, text: str):
        super().__init__("markdown", {"title": title, "text": text})


class At(MessageSegment):
    def __init__(
        self,
        user_id: str | None = None,
        *,
        mobile: str | None = None,
        open_id: str | None = None,
    ):
        super().__init__("at", {"user_id": user_id, "mobile": mobile, "open_id": open_id})


class Attachment(MessageSegment):
    kind = "attachment"
    _bot_ref: ReferenceType[Bot] | None = None

    def __init__(self, source: str | None = None, *, name: str | None = None, **metadata: Any):
        super().__init__(self.kind, {"source": source, "name": name, **metadata})

    def open(self) -> AbstractAsyncContextManager[Path]:
        """Download to a temporary path valid only inside the async context."""
        bot = self._bot_ref() if self._bot_ref else None
        if bot is None:
            raise ValueError(tr.attachment())
        return bot.open_attachment(self)

    async def _use_file(self, operation: Callable[[Path], _T]) -> _T:
        async with self.open() as path:
            task = asyncio.create_task(asyncio.to_thread(operation, path))
            try:
                return await asyncio.shield(task)
            except asyncio.CancelledError:
                # Keep the temporary directory alive until the worker closes the file.
                await task
                raise

    async def read(self) -> bytes:
        """Download and return the attachment contents."""
        return await self._use_file(Path.read_bytes)

    async def save(self, path: str | Path) -> Path:
        """Save to a new file, creating parents without overwriting existing files."""
        target = Path(path)
        return await self._use_file(lambda source: _save_file(source, target))


class Image(Attachment):
    kind = "image"


class File(Attachment):
    kind = "file"


class Audio(Attachment):
    kind = "audio"


class Video(Attachment):
    kind = "video"


class Link(MessageSegment):
    def __init__(self, title: str, text: str, url: str, *, image: str = ""):
        super().__init__("link", {"title": title, "text": text, "messageUrl": url, "picUrl": image})


class ActionCard(MessageSegment):
    def __init__(self, title: str, text: str, buttons: list[tuple[str, str]]):
        super().__init__(
            "actionCard",
            {
                "title": title,
                "text": text,
                "btns": [{"title": n, "actionURL": u} for n, u in buttons],
            },
        )


class FeedCard(MessageSegment):
    def __init__(self, links: list[tuple[str, str, str]]):
        super().__init__(
            "feedCard",
            {"links": [{"title": n, "messageURL": u, "picURL": p} for n, u, p in links]},
        )


class Message(BaseMessage[MessageSegment]):
    @classmethod
    def get_segment_class(cls) -> type[MessageSegment]:
        return MessageSegment

    @staticmethod
    def _construct(msg: str) -> Iterable[MessageSegment]:
        yield Text(msg)
