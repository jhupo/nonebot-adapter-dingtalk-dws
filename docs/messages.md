# 发送和读取

在异步处理器内使用注入的 `bot: Bot` 和 `event: GroupMessageEvent`，或通过 `nonebot.get_bot("dingtalk_dws/cidA")` 选择主动发送的 Bot。

```python
from nonebot.adapters.dingtalk_dws import Bot, GroupMessageEvent
from nonebot.adapters.dingtalk_dws.message import At, File, Image, Markdown, Text


async def examples(bot: Bot, event: GroupMessageEvent):
    await bot.send(event, Text("Received"))
    await bot.send(Markdown("Status", "**Ready**"))
    await bot.send(At(user_id="123") + Text(" Hello"))
    await bot.send(Image("https://example.org/status.png"))
    await bot.send(File("https://example.org/report.pdf", name="report.pdf"))
```

`send` 是唯一发送入口。支持字符串、消息段、组合 `Message` 及模板。`At` 需要 Webhook 可识别的 userId 或 `mobile=`，不自动把入站 openDingTalkId 当成 userId。`Link`、`ActionCard`、`FeedCard` 单独发送。图片为 Markdown 外链，文件、音频和视频为分享链接；不上传本地文件，不自动公开私有资源，不支持原生引用回复。成功返回 `None` 表示接口受理，不代表已读。每个机器人本地限制每 60 秒 20 次尝试，结果未知时不重发。

## 接收事件和附件

`event.sender_type` 表示发送者类型；`event.quoted_message` 保存同群引用上下文，不把原文混入指令或把引用中的 @ 当作当前提及。`resourceRefs` 和 `resources` 提供资源标识，图文顺序按正文标记恢复，`fileId` 不作为 `mediaId` 下载。

`event.message` 是命令解析副本，`event.original_message` 保留原始消息段，`event.time` 为毫秒时间戳。`event.topic_id` 和 `event.reply_id` 分别表示话题和引用 ID。需要附件时按需下载：

```python
from nonebot.adapters.dingtalk_dws import Bot, GroupMessageEvent


async def inspect_image(bot: Bot, event: GroupMessageEvent):
    for image in event.message["image"]:
        if image.data.get("media_id"):
            async with bot.open_attachment(image) as path:
                print(path.stat().st_size)
```

仅支持当前 Bot 解析出的可下载资源，默认上限 50 MiB，最多两个并发临时文件，退出上下文即清理。缺少 mediaId 的文件卡片不保证可下载。

## 群查询

读取接口：`get_group_info()`、`get_group_bots()`、`get_group_members()`、`get_group_member(user_id)`、`get_group_messages(start_time, end_time)`。历史查询传入两个 `datetime`，按左闭右开区间返回过滤后的事件，不分发、不影响同步进度。DWS 无时区时间按 UTC+8 解释，建议传入带时区时间。
