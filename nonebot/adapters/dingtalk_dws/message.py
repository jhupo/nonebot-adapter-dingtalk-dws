from collections.abc import Iterable
from typing import Any

from nonebot.adapters import Message as BaseMessage
from nonebot.adapters import MessageSegment as BaseSegment


class MessageSegment(BaseSegment["Message"]):
    @classmethod
    def get_message_class(cls) -> type["Message"]:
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

    def __init__(self, source: str | None = None, *, name: str | None = None, **metadata: Any):
        super().__init__(self.kind, {"source": source, "name": name, **metadata})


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
