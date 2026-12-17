from nonebot import on_command
from nonebot.adapters.dingtalk_dws import Bot, GroupMessageEvent
from nonebot.adapters.dingtalk_dws.message import Markdown

ping = on_command("ping")
status = on_command("status")


@ping.handle()
async def handle_ping() -> None:
    await ping.finish("pong")


@status.handle()
async def handle_status(bot: Bot, event: GroupMessageEvent) -> None:
    await bot.send(event, Markdown("Status", "**Online**"))
