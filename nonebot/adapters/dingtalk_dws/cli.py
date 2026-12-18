from __future__ import annotations

import asyncio
import json
import os
from contextlib import suppress
from datetime import datetime
from pathlib import Path

from .event import SHANGHAI, timestamp
from .exception import DWSError
from .i18n import tr

MAX_FILE = 50 * 1024 * 1024


async def _read(stream: asyncio.StreamReader, limit: int) -> bytes:
    data = bytearray()
    while chunk := await stream.read(65536):
        data.extend(chunk)
        if len(data) > limit:
            raise DWSError()
    return bytes(data)


async def _execute(
    args: tuple[str, ...],
    output: Path | None,
    excluded: frozenset[str],
    executable: str = "dws",
) -> bytes:
    proc = await asyncio.create_subprocess_exec(
        executable,
        "chat",
        *args,
        "--format",
        "json",
        env={k: v for k, v in os.environ.items() if k.upper() not in excluded},
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    assert proc.stdout and proc.stderr
    readers = [
        asyncio.create_task(_read(proc.stdout, 8 << 20)),
        asyncio.create_task(_read(proc.stderr, 256 << 10)),
    ]
    try:
        async with asyncio.timeout(45):
            while proc.returncode is None:
                for reader in readers:
                    if reader.done():
                        reader.result()
                if output and output.exists() and output.stat().st_size > MAX_FILE:
                    raise DWSError("attachment")
                await asyncio.sleep(0.05)
            stdout, stderr = await asyncio.gather(*readers)
            if proc.returncode:
                raise _failure(stdout + stderr, proc.returncode)
            return stdout
    finally:
        if proc.returncode is None:
            with suppress(ProcessLookupError):
                proc.kill()
        await asyncio.gather(*readers, return_exceptions=True)
        await asyncio.gather(proc.stdout.read(), proc.stderr.read())
        await proc.wait()


def _failure(data: bytes, returncode: int | None = None) -> DWSError:
    if returncode == 3:
        return DWSError("validation")
    with suppress(ValueError):
        payload = json.loads(data)
        error = payload.get("error") if isinstance(payload, dict) else None
        if isinstance(error, dict) and error.get("category") == "validation":
            return DWSError("validation")
    text = data.decode(errors="replace").lower()
    errors = tr.diagnostics
    if any(marker in text for marker in ("unauthenticated", "unauthorized", "login required")):
        return DWSError("auth")
    # The CLI locale is independent of the host application's locale.
    for locale in ("en-US", "zh-CN"):
        if errors.not_logged_in(locale) in text or errors.token_expired(locale) in text:
            return DWSError("auth")
        if errors.access_denied(locale) in text or errors.no_permission(locale) in text:
            return DWSError("denied")
    return DWSError("command")


class DWS:
    def __init__(
        self,
        group_id: str,
        slots: asyncio.Semaphore,
        excluded: frozenset[str] = frozenset(),
        executable: str = "dws",
    ):
        self.executable = executable
        self.excluded = excluded
        self.group_id = group_id
        self.slots = slots

    async def _run(self, *args: str, output: Path | None = None) -> dict:
        async with self.slots:
            try:
                raw = await _execute(args, output, self.excluded, self.executable)
                if output:
                    if raw.lstrip().startswith(b"{") and json.loads(raw).get("success") is False:
                        raise _failure(raw)
                    if not output.is_file() or output.stat().st_size > MAX_FILE:
                        raise DWSError("attachment")
                    return {}
                data = json.loads(raw)
            except TimeoutError:
                raise DWSError("timeout") from None
            except (json.JSONDecodeError, UnicodeDecodeError):
                raise DWSError("invalid_json") from None
            except (OSError, ValueError):
                raise DWSError("command") from None
        if (
            not isinstance(data, dict)
            or data.get("_mock")
            or data.get("success", True) is not True
            or data.get("error")
        ):
            raise _failure(raw)
        if args and args[0] in ("+chat-messages", "+thread-replies"):
            return data
        result = data.get("result", data.get("data", data))
        if isinstance(result, list):
            return {**data, "items": result}
        if not isinstance(result, dict) or result.get("success", True) is not True or result.get("error"):
            raise _failure(raw)
        return {
            **{k: data[k] for k in ("hasMore", "nextCursor") if k in data},
            **result,
        }

    async def messages(self, start: int, end: int, topic: str | None = None) -> list[dict]:
        start_at = datetime.fromtimestamp(start / 1000, SHANGHAI).isoformat(timespec="milliseconds")
        end_at = datetime.fromtimestamp(end / 1000, SHANGHAI).isoformat(timespec="milliseconds")
        command = "+thread-replies" if topic else "+chat-messages"
        args = (
            "--group",
            self.group_id,
            "--start",
            start_at,
            "--end",
            end_at,
            "--order",
            "asc",
            "--page-all",
            "--page-limit",
            "500",
        )
        if topic:
            args += ("--thread-id", topic)
        page = await self._run(command, *args)
        if page.get("complete") is not True or page.get("paginationKnown") is False:
            raise DWSError("page")
        if page.get("hasMore") is not False or any(
            page.get(k) for k in ("partial", "truncated", "failedCount", "failures")
        ):
            raise DWSError("page")
        items = page.get("messages", page.get("replies", page.get("items")))
        if not isinstance(items, list):
            raise DWSError()
        rows = []
        for item in items:
            if not isinstance(item, dict):
                raise DWSError()
            if (
                item.get("conversationId", self.group_id) != self.group_id
                or item.get("openConversationId", self.group_id) != self.group_id
            ):
                raise DWSError("route")
            if topic:
                item.setdefault("messageId", item.get("openMessageId"))
                if item.get("openConvThreadId", topic) != topic:
                    raise DWSError("route")
            if not isinstance(item.get("messageId"), str) or not item["messageId"]:
                raise DWSError()
            if start <= timestamp(item) < end:
                rows.append(item)
        return rows

    async def members(self) -> list[dict]:
        members = []
        seen = set()
        cursor = "0"
        while cursor not in seen:
            seen.add(cursor)
            page = await self._run("group", "members", "--id", self.group_id, "--cursor", cursor)
            items = page.get("members", page.get("items", page.get("list")))
            if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
                raise DWSError()
            members.extend(items)
            following = page.get("nextCursor")
            if page.get("hasMore") is False or (following in (None, "") and not page.get("hasMore")):
                return members
            if following in (None, ""):
                break
            cursor = str(following)
        raise DWSError("page")

    async def info(self) -> dict:
        return await self._run("conversation-info", "--conversation-id", self.group_id)

    async def bots(self) -> dict:
        return await self._run("group", "bots", "--group", self.group_id)

    async def download(self, mid: str, media: str, path: Path) -> None:
        await self._run(
            "message",
            "download-media",
            "--type",
            "mediaId",
            "--resource-id",
            media,
            "--message-id",
            mid,
            "--open-conversation-id",
            self.group_id,
            "--output",
            str(path),
            output=path,
        )
