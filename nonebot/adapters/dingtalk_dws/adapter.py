from __future__ import annotations

import asyncio
import logging
import os
from typing import Any

from nonebot.drivers import Driver, HTTPClientMixin
from nonebot.drivers.httpx import Session
from nonebot.exception import ApiNotAvailable

from nonebot import get_plugin_config
from nonebot.adapters import Adapter as BaseAdapter

from .bot import Bot
from .config import Config
from .i18n import tr
from .message import Message
from .polling import Poller
from .webhook import ENDPOINT


def _safe_log(record: logging.LogRecord) -> bool:
    text = record.getMessage()
    return ENDPOINT not in text and "/robot/send?access_token=" not in text


class Adapter(BaseAdapter):
    @classmethod
    def get_name(cls) -> str:
        return "dingtalk_dws"

    def __init__(self, driver: Driver, **kwargs: Any):
        super().__init__(driver, **kwargs)
        self.settings = get_plugin_config(Config)
        if not isinstance(driver, HTTPClientMixin) or not isinstance(session := driver.get_session(), Session):
            raise TypeError(tr.driver())
        self.session = session
        # Do not pass group JSON or exported Webhook credentials to the CLI.
        credentials = {
            value.get_secret_value()
            for group in self.settings.dingtalk_dws_groups
            for value in (group.token, group.secret)
            if value is not None
        }
        self.webhook_env = frozenset(
            key.upper()
            for key, value in os.environ.items()
            if key.upper().startswith("DINGTALK_DWS_GROUPS") or value.strip() in credentials
        )
        self.slots = asyncio.Semaphore(4)
        self.download_slots = asyncio.Semaphore(2)
        self.tasks: list[asyncio.Task] = []
        self.poller: Poller | None = None
        self.on_ready(self._start)
        driver.on_shutdown(self._stop)

    async def _start(self) -> None:
        groups = self.settings.dingtalk_dws_groups
        for name in ("httpx", "httpcore.http11", "httpcore.http2"):
            logging.getLogger(name).addFilter(_safe_log)
        try:
            await self.session.setup()
            self.session.client.follow_redirects = False
            self.poller = Poller()
            for i, group in enumerate(groups):
                bot = Bot(self, group)
                await self.poller.register(bot.group_id)
                self.bot_connect(bot)
                self.tasks.append(
                    asyncio.create_task(self.poller.run(bot, self.settings.dingtalk_dws_poll_interval, i, len(groups)))
                )
        except BaseException:
            await self._stop()
            raise

    async def _stop(self) -> None:
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        self.tasks.clear()
        for bot in list(self.bots.values()):
            self.bot_disconnect(bot)
        self.poller = None
        await self.session.close()
        for name in ("httpx", "httpcore.http11", "httpcore.http2"):
            logging.getLogger(name).removeFilter(_safe_log)

    async def _call_api(self, bot: Bot, api: str, **data: Any) -> Any:
        if api != "send":
            raise ApiNotAvailable(self.get_name(), api)
        if data.keys() != {"message"} or not isinstance(data["message"], Message):
            raise TypeError(tr.message())
        return await bot._webhook.send(self.session, data["message"])
