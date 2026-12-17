from __future__ import annotations

import asyncio
import time

from nonebot.message import handle_event

from nonebot import logger

from .bot import Bot
from .event import timestamp
from .exception import DWSError
from .i18n import tr

OVERLAP = 5000


def now_ms() -> int:
    return time.time_ns() // 1_000_000


class Poller:
    def __init__(self):
        self.auth_failed = False
        self.cursors: dict[tuple[str, str], tuple[int, int]] = {}
        self.seen: dict[tuple[str, str], int] = {}

    async def register(self, gid: str) -> None:
        key = (gid, "")
        if key not in self.cursors:
            start = now_ms()
            self.cursors[key] = (start, start)

    async def sync(self, bot: Bot) -> None:
        gid = bot.group_id
        await self.register(gid)
        end = now_ms()
        main_key = (gid, "")
        origin, position = self.cursors[main_key]
        if end <= position:
            return

        rows = await bot._cli.messages(max(origin, position - OVERLAP), end)
        for row in rows:
            topic = row.get("openConvThreadId")
            key = (gid, topic) if topic else None
            if topic and key not in self.cursors:
                floor = max(origin, timestamp(row))
                self.cursors[key] = (floor, floor)

        for topic in {key[1] for key in self.cursors if key[0] == gid and key[1]}:
            floor, cursor = self.cursors[(gid, topic)]
            rows.extend(await bot._cli.messages(max(floor, cursor - OVERLAP), end, topic))

        dispatched = filtered = duplicates = 0
        for row in sorted(rows, key=lambda item: (timestamp(item), item["messageId"])):
            mid = row["messageId"]
            seen_key = (gid, mid)
            if seen_key in self.seen:
                duplicates += 1
                continue
            event = bot._event(row)
            if event:
                await handle_event(bot, event)
                dispatched += 1
            else:
                filtered += 1
            self.seen[seen_key] = timestamp(row)

        for key, (floor, _) in list(self.cursors.items()):
            if key[0] == gid:
                self.cursors[key] = (floor, end)
        cutoff = end - OVERLAP
        self.seen = {key: sent for key, sent in self.seen.items() if key[0] != gid or sent >= cutoff}
        logger.debug(
            "DWS sync complete dispatched={} filtered={} duplicates={}",
            dispatched,
            filtered,
            duplicates,
        )

    async def run(self, bot: Bot, interval: float, index: int, count: int) -> None:
        await asyncio.sleep(interval * index / count)
        delay = interval
        while not self.auth_failed:
            try:
                await self.sync(bot)
                delay = interval
            except Exception as exc:
                reason = exc.reason if isinstance(exc, DWSError) else None
                logger.error(tr.poll(route=index + 1, error=reason or type(exc).__name__))
                if reason in {"auth", "denied"}:
                    if reason == "auth":
                        self.auth_failed = True
                    return
                delay = min(max(interval, 60), delay * 2)
            await asyncio.sleep(delay)
