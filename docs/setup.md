# 安装与配置

需要 Python 3.11+、独立版 DWS CLI（实测 v1.0.73）和可用的群自定义机器人。请在运行 NoneBot 的同一操作系统账户完成 DWS 登录。目标群必须允许该用户读取消息、允许该机器人使用 Webhook。不要把企业应用 robotCode 当作普通机器人身份。

从仓库根目录安装到机器人的虚拟环境，使用普通安装而非 editable 安装，以便与 NoneBot 的 `nonebot.adapters` 包合并：

```bash
python -m pip install .
```

在 NoneBot 项目的 `.env` 中配置群列表：

```dotenv
DRIVER=~httpx
DINGTALK_DWS_CLI_PATH=dws
DINGTALK_DWS_POLL_INTERVAL=5
DING_A_TOKEN=REPLACE_ACCESS_TOKEN_A
DING_A_SECRET=REPLACE_SIGNING_SECRET_A
DING_B_TOKEN=REPLACE_ACCESS_TOKEN_B
DINGTALK_DWS_GROUPS='[
  {"group_id":"cidA","receive":"all","token":"${DING_A_TOKEN}","secret":"${DING_A_SECRET}"},
  {"group_id":"cidB","receive":"at","robot_id":"botB","token":"${DING_B_TOKEN}"}
]'
```

`token` 填写 Webhook 地址中 `access_token` 的值，不是整个 URL。启用加签时填写 `secret`，否则省略该字段。变量放在同一份 `.env` 的群列表之前，名称可自定。也可以直接在 JSON 中填写实际值。若通过进程环境直接传入整个 `DINGTALK_DWS_GROUPS`，请传入已展开的 JSON。

从 v0.2.0 迁移时，将 `"token_env":"DING_A_TOKEN"` 改为 `"token":"${DING_A_TOKEN}"`，`secret_env` 同理。旧字段不再接受。无需另建凭据文件或调用 `load_dotenv()`。不要提交 `.env`，也不要打印原始配置。

已有 HTTP 服务的项目可组合 `~fastapi+~httpx`，需自行安装对应服务驱动。使用 HTTPX 会话以禁用 Webhook 重定向。

`DINGTALK_DWS_CLI_PATH` 默认是 `dws`。若 PATH 同时包含悟空内置版，填写独立版绝对路径，并使用同一可执行文件执行 `auth status` 确认登录。

群同步失败时查看日志中的错误类别：`validation` 表示参数校验失败，`command` 表示命令启动或执行失败，`timeout` 表示命令超时，`invalid_json` 表示返回内容无法解析为 JSON。`auth` 和 `denied` 分别表示登录失效和权限不足。日志不会输出原始命令响应。

逐群人工核对：`group_id` 是 openConversationId，`robot_id` 是机器人消息回流的发送者标识。用 `dws chat group bots --group <group_id> --format json` 辅助查验。Webhook 本身不提供可验证的群 ID，部署前需在获授权的测试群核对回流和目的群，适配器不会自动发探测消息。群、机器人和 token 都不能重复。

省略 `robot_id` 时只接收 `senderType=user` 的消息，机器人和未知身份均过滤；配置后仅排除该机器人，其他机器人消息可以进入事件流。`mention_id` 优先于 `robot_id` 作为提及目标；两者都没有时 `is_tome()` 为假，不能配置 `at`。

- `all` 分发本群支持的消息，过滤自身回流。`at` 还要求结构化提及当前机器人，不把 @全体、昵称或引用视为 @。两种模式都需要 CLI 读取群消息。
- 当提及 ID 和回流身份不同，在该群填写 `mention_id`。若普通机器人不能被 @ 或 DWS 不返回目标 ID，不能使用 `at`。`at` 必须设置 `mention_id` 或 `robot_id`。
- 单进程运行。轮询游标、话题游标和短期去重 ID 仅保存在进程内存中。首次启动和每次重启都从当前时间开始，不会补拉停机期间的消息。异常中断可能重复投递，重要业务应自行幂等。

## 注册适配器

在宿主入口注册：

```python
import nonebot
from nonebot.adapters.dingtalk_dws import Adapter

nonebot.init()
nonebot.get_driver().register_adapter(Adapter)
nonebot.load_plugins("plugins")
nonebot.run()
```

`plugins/ping.py` 无需依赖适配器：

```python
from nonebot import on_command

ping = on_command("ping")


@ping.handle()
async def handle_ping():
    await ping.finish("pong")
```

## 运维与验证

每群独立轮询，5 秒重叠去重。发现话题后会继续查询该话题；无法自动发现未出现在主线的旧话题。主线依赖 CLI 原生 `--page-all`，结果截断、部分失败或分页状态不明时保留游标并报错。话题同样使用 CLI 自动分页，未完整读取时保留本群游标。DWS 返回结构不明时不当作空页。登录失效或群权限被拒绝时，恢复授权后重启。框架层的业务异常不保证由轮询重投。不要在生产环境记录原始 CLI 输出、HTTP 请求 URL 或事件正文。

从仓库根目录运行：

```bash
uv sync --extra test --no-install-project
uv run --no-sync pytest -q
uv run --no-sync ruff check nonebot tests examples
uv build
```

离线测试使用模拟 DWS 和 Webhook，覆盖 NoneBot 指令、API 钩子、签名、分页、跨群隔离、附件及恢复。接入真实群前仍需核对该 CLI 版本的分页、@、回流 ID、群资源权限和 Webhook 配置。详见 [设计与验收矩阵](DESIGN.md)。
