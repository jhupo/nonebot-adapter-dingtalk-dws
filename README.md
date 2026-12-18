# nonebot-adapter-dingtalk-dws

面向钉钉群聊的 NoneBot2 独立适配器。DWS CLI 以登录用户身份读取指定群，每个群通过自己的自定义机器人 Webhook 发送消息。支持多群、仅接收 @、运行期间增量接收和按需下载附件。

已有 NoneBot 项目可参考[根目录多群配置模板](.env.example)；运行下面的单群示例请使用[示例配置模板](examples/group_bot/.env.example)。

## 运行示例

准备 Python 3.11+、已登录的独立版 DWS CLI（实测 v1.0.73） 和一个允许使用自定义机器人的测试群。从仓库根目录在虚拟环境中执行：

```powershell
python -m pip install .
cd examples/group_bot
Copy-Item .env.example .env
```

编辑 `.env`，将 `REPLACE_GROUP_ID` 换成群 ID。示例只接收用户消息，无需填写机器人 ID。若 PATH 中还有悟空内置版，把 `DINGTALK_DWS_CLI_PATH` 改为独立版可执行文件的绝对路径。在同一份 `.env` 中先填写 `DING_TOKEN` 和 `DING_SECRET`，再用 `${DING_TOKEN}` 和 `${DING_SECRET}` 引用。未启用加签时省略 `DING_SECRET` 和 `secret` 字段。详见[配置说明](docs/setup.md)。

```powershell
python main.py
```

启动后，在测试群发送 `/ping`，机器人应回复 `pong`；发送 `/status`，应收到 Markdown 状态消息。示例会真实读取群消息并回复指令，不会在启动时主动发送测试消息。不要在多个进程中同时轮询同一群。

## 文档与示例

- [安装、多群配置与运维](docs/setup.md)
- [消息发送、附件与群查询](docs/messages.md)
- [架构设计与验收矩阵](docs/DESIGN.md)
- [示例入口](examples/group_bot/main.py) · [配置模板](examples/group_bot/.env.example) · [命令插件](examples/group_bot/plugins/commands.py)

## 附件读取

图片、文件、语音和视频按需下载。使用 `await attachment.read()` 获取字节，`async with attachment.open() as path:` 获取临时路径，或 `await attachment.save("downloads/report.pdf")` 保存为新文件。详见[附件示例](docs/messages.md)。

## 状态存储

无需数据库。群和话题游标、短期去重 ID 保存在内存中，重启后从当前时间开始接收，不会自动补拉停机期间的消息。去重记录定期清理，已发现的话题保留至进程结束。
