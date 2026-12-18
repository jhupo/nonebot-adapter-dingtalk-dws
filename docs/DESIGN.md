# 钉钉外部群双向通信设计

## 1. 目标与成立条件

以群为隔离单位。一个已登录的 DWS 用户可以读取多个指定外部群；每群一台独立的 NoneBot Bot，代表该群只能发送消息的普通自定义机器人。没有 Stream 连接、企业应用凭据、临时 sessionWebhook、私聊或用户代发。适配器只负责群通信。

外部群并不是一种自动拥有接口权限的群。部署前逐群确认：

1. 登录用户是群成员，能通过 DWS 读取该群消息和实际需要的资源。仅能在客户端浏览不算通过。
2. 群管理员能在目标群使用自定义机器人 Webhook。钉钉文档有产品下线提示，不推断所有租户均可新建；禁用时本方案没有发送通道，不改用企业机器人或个人账号。
3. 对照群机器人列表、人工发送的 @ 样本及管理员授权的一次机器人回送，确认发送者 ID、被提及 ID 及 Webhook 所属群。Webhook 是不透明凭据，不能仅靠配置校验推断所属群。禁止自动发探测消息。换凭据后重新验收。
4. 若普通机器人不在 @ 选择器或消息没有可验证的提及目标，不能启用仅 @；无法识别自身时省略 `robot_id`，仅接收已确认的用户消息。不能把普通昵称、关键词或登录用户的 @ 当成机器人 @。

## 2. 配置和路由

以下为 NoneBot 配置示例，凭据值均为占位符。由 NoneBot 加载 `.env` 并展开变量，Pydantic 解析群列表并以 `SecretStr` 保存凭据。

```dotenv
DINGTALK_DWS_POLL_INTERVAL=5
DING_A_TOKEN=REPLACE_ACCESS_TOKEN_A
DING_A_SECRET=REPLACE_SIGNING_SECRET_A
DING_B_TOKEN=REPLACE_ACCESS_TOKEN_B
DINGTALK_DWS_GROUPS='[
  {"group_id":"cidA","receive":"all","token":"${DING_A_TOKEN}","secret":"${DING_A_SECRET}"},
  {"group_id":"cidB","receive":"at","robot_id":"botB","token":"${DING_B_TOKEN}"}
]'
```

| 字段 | 约束与消费方 |
|---|---|
| `group_id` | 必填，真实 openConversationId，保留大小写。轮询和发信路由的唯一群键。 |
| `receive` | 每群必选 `all` 或 `at`。过滤发生在事件分发前，不保证 CLI 不读取普通消息。 |
| `robot_id` | 可选，以回流消息中可比对的机器人发送者 ID 为准。若提及使用不同命名空间，另填 `mention_id`，仅用于比较提及目标。 |
| `token` | 必填，该群自定义机器人的 access_token 值；不接受任意 URL。 |
| `secret` | 机器人启用加签时必填。采用关键词或出口 IP 限制时，由群管理端配置并验证；不静默改写正文补关键词。 |
| `dingtalk_dws_poll_interval` | 全局正数，单位秒，默认 5。按群错峰，不累积未执行轮次。 |

省略 `robot_id` 时只接收 `senderType=user` 的消息，机器人和未知身份均过滤；配置后仅排除该机器人，其他机器人消息可以进入事件流。`mention_id` 优先于 `robot_id` 作为提及目标；两者都没有时 `is_tome()` 为假，不能配置 `at`。

启动时拒绝空列表、重复群、重复机器人或解析后相同的 token、缺失凭据、非法模式。只以 `dingtalk_dws` 注册 Adapter，`self_id = dingtalk_dws/<group_id>` 是本地逻辑身份，与机器人真实 ID 分离；换机器人不改变逻辑身份。按群连接和断开 Bot，不设默认群。`bot.send(event, ...)` 同时检查事件归属和群 ID；`bot.send(message)` 只发本 Bot 的群。主动任务按目标选 Bot，不从正文、引用或业务入参接收 Webhook。配置删除即停止该群任务，保留进度。

## 3. DWS 命令封装

目标为独立版 DWS v1.0.73。`DINGTALK_DWS_CLI_PATH` 默认 `dws`，可指定绝对路径。`cli.py` 内部按群绑定，以下命令均追加 `--format json`。接口返回解析后的页、资源或群信息，不向插件开放通用命令执行。

| 方法 | `dws chat` 后的参数 | 用途 |
|---|---|---|
| `messages(start, end)` | `+chat-messages --group G --start S --end E --order asc --page-all --page-limit 500` | 增量拉取；历史查询复用但不修改同步进度 |
| `messages(start, end, topic)` | `+thread-replies --group G --thread-id P --start S --end E --order asc --page-all --page-limit 500` | 读取已知话题回复 |
| `bots()` | `group bots --group G` | 配置核对；不能靠名称自动选机器人 |
| `members()` | `group members --id G` | 按需分页查询成员，不能由昵称推导用户 ID |
| `download(mid, media, path)` | `message download-media --type mediaId --resource-id R --message-id M --open-conversation-id G --output F` | 只下载本群已解析出的资源，输出路径由适配器生成 |

`asyncio.create_subprocess_exec` 传独立参数，禁用交互，限制并发、运行时间、输出大小。分开读取 stdout/stderr；只解析 stdout，不能把会议插件警告当作业务失败。检查退出状态、业务状态、页结构和字段。未知响应不是空页。取消、超时均终止并等待子进程退出。认证过期告警并暂停账号轮询；单群无权只暂停该群；临时错误按群退避。禁止调用全会话查询、个人发送、`send-by-bot` 或不带群约束的通用下载。

`message list-mentions` 查的是登录用户，不用于过滤机器人。`message send-by-webhook` 虽存在，但本机帮助只列 token、标题、正文和 @ 参数，没有加签参数，且 token 会进入进程参数。故发送统一使用 NoneBot HTTP 客户端，不保留第二条 CLI 发送路径。

## 4. 轮询、一致性与事件

1. 单实例运行。群和话题游标、短期去重 ID 仅保存在进程内存中，无数据库依赖，不保存聊天正文。首次启动和每次重启均从当前时间开始，停机期间的消息不会自动补拉。话题状态随本次进程运行保留，数量随发现的话题数增长。
2. 每群单飞，群间有限并行。主线和话题的 `--start`、`--end` 均按 UTC+8 输出带毫秒的 ISO 8601 时间，保留左闭右开区间，固定本轮上界。主线用 `--page-all` 由 CLI 按毫秒游标翻页并去重，读取顶层 `messages` 而非嵌套 `result`。仅接受 `complete=true`、`hasMore=false` 且无失败、截断或部分结果的响应。主线和话题均使用 CLI 自动分页，遇到 `hasMore=true` 停止本轮并保留游标。
3. 群内按 `(createTime, messageId)` 稳定分发，去重键为 `(group_id, messageId)`。先核对群归属、排除自身，再解析结构化 @。`all` 分发普通消息和 @；`at` 仅分发显式提及本群绑定机器人的消息。@ 全体、仅 @ 别人、引用、同名文本均不算。登录用户自己的发言仍可触发。过滤掉的消息也完成消费，切换模式不重放。
4. 调用 NoneBot `handle_event(bot, event)`，返回后记录分发结果，完整窗口成功才推进游标。中断时重读并跳过已记录 ID，清理只覆盖已越过重叠区的记录。框架分发完成不代表每个业务成功；进程重启会丢弃未处理窗口，重要业务以群、消息和操作做幂等。不自动重发结果未知的 Webhook 请求。
5. 对 `openConvThreadId` 保存话题发现记录并独立续拉，与群主线共用去重键。运行期间保留已知话题，进程重启后重新发现。旧话题若既未出现在主线也无发现入口，不能承诺能发现新回复；验收应单测旧话题。历史查询只读，不分发、不推进实时进度。`at` 群不对业务开放绕过过滤的原始历史或附件查询。
6. 关闭时取消轮询，释放子进程和临时文件，清空内存状态并断开 Bot。重启后重新建立接收起点，不恢复未完成窗口或已知话题。

`GroupMessageEvent` 实现 `message.group`，含 `group_id`、`message_id`、`user_id`、`time`、`message`、`original_message`、`to_me`，按原始数据保留发送者、话题与引用信息。会话按群和发送者隔离。仅当结构化提及唯一且指向本机器人时，从命令副本清理开头的显示名；多目标时不猜测昵称对应关系，保留其他 @ 与原消息。未知段保留类型和必要元数据，不拼成可触发命令的文字。缺少必要身份或消息 ID 时记录脱敏诊断，不能用昵称或时间伪造身份。

## 5. 发送与附件

`webhook.py` 只向 `https://oapi.dingtalk.com/robot/send` POST，使用 NoneBot 支持 HTTP 请求的 Driver，禁止重定向。加签使用毫秒时间戳，密钥为 secret，原文为 `timestamp + "\n" + secret`，HMAC-SHA256 后 Base64，由查询参数编码一次。校验 HTTP 和 `errcode`，按机器人独立限流，区分限流、配置错误、内容拒绝和结果未知。结果只表示接口受理，不伪造消息 ID、已读或撤回能力。日志、异常、HTTP 调试输出不得泄露 URL 查询、签名、消息内容和下载链接。

| 内容 | 接收与业务访问 | 普通 Webhook 发送 |
|---|---|---|
| 文本、富文本、Markdown | 按顺序保留文字、格式、图片和提及 | text / markdown；自动标题取正文首个非空行，纯图使用本地化标题 |
| @ | 保留真实目标 ID 与类型 | 只用已验证可用的 userId 或手机号并带正文标记；不把 openDingTalkId 当 userId，无法映射时报错 |
| 图片、表情 | 有 mediaId 时按需下载，保留图文顺序 | 已获授权且客户端可访问的 HTTPS 图片用 Markdown；不自动公开本地图片或私有下载地址 |
| 文件、语音、视频 | 有可下载资源时提供流或临时文件；只有文件卡片时提供名称、大小、原始权限链接或不可下载原因 | 只发送调用方明确提供的可分享链接；不假装上传二进制，不自动转存 |
| 引用、话题 | 保留源消息和话题 ID，不越群取原文 | 不承诺原生引用、线程回复。明确要求原生能力时报不支持，业务可自行构造文本摘要 |
| 链接、卡片 | 结构化保留标题、摘要和安全链接 | 支持 link、ActionCard、FeedCard 的独立合法载荷；不兼容组合发送前整体报错，不静默丢段 |

附件消息段通过弱引用关联来源 Bot，不将 Bot 写入消息数据。`attachment.open()` 复用 `bot.open_attachment(attachment)`；`read()` 读取为字节，`save(path)` 独占创建目标文件并流式复制。每次按需下载，不缓存。`bot.open_attachment(attachment)` 为异步上下文管理器：校验与当前 Bot 及消息归属一致，调用方显式请求时才调用 CLI；限制并发、单文件大小、下载时长和临时目录占用，不信任原文件名或扩展名。下载期间监控大小，结束后复核；退出、异常、取消均清理。不会自动执行、解压或上传。没有可用 `mediaId` 时不猜测下载接口。业务若需要永久存储，可使用 `save(path)`，并自行负责路径选择、访问控制和清理。

## 6. 唯一发送入口与 NoneBot2 边界

对照 `adapter-ding` v0.5.2 的消息段类名和 NoneBot2 2.5.0 的调用约定。一个 Bot 只有一个目的群，所以不另设群发、私发、按类型发送的方法，也不要求调用者提供群 ID。以下为本地安装后的调用示例：

```python
from nonebot.adapters.dingtalk_dws.message import File, Image, Markdown, Text

await bot.send(Text("Hello"))
await bot.send(Markdown("Status", "**Ready**"))
await bot.send(Image("https://example.org/status.png"))
await bot.send(File("https://example.org/report.pdf", name="report.pdf"))

await bot.send(event, Text("Received"))
await bot.send(event=event, message="Received")
await matcher.finish(Text("Done"))
```

`send` 支持两种调用形态：`send(message)` 主动发到本群，`send(event, message, **kwargs)` 保留框架契约。实现保留 `event`、`message` 形参名，区分省略参数和显式空值，单个消息位置参数与 `message=` 走同一路径。带事件时必须是本 Bot、本群的事件；错误事件不降级成主动发送。不接受目标覆盖、未知选项或空消息。`Matcher.send`、`finish` 和插件直接发送最终使用同一套编码和错误语义。无需构造假事件，也不从全局上下文寻找默认 Bot。

`Text`、`Markdown`、`Image`、`File` 本身就是本适配器的 `MessageSegment` 子类，不是另建的发送 DTO。不增加 `MD` 别名和 `MessageSegment.text()` 等平行工厂。字符串、单段和组合 `Message` 交给 NoneBot 的消息构造机制归一化。`Image` 的 HTTPS 来源编码为 Markdown 图片，`File` 的分享 URL 编码为带文件名的链接，均不等于上传。只含入站资源标识的附件、二进制和本地路径不能直接回发；整条消息在请求前校验，无法无损表达时明确失败，不拆成多次请求。

| NoneBot2 已负责 | 本适配器只实现 |
|---|---|
| `get_plugin_config` 和 Driver 生命周期 | 声明群配置，注册启动和关闭回调，管理 DWS 任务及子进程 |
| `Adapter.bot_connect`、`bot_disconnect`、`bots`、`get_bot` | 为每个群构造稳定的 Bot，使用现有注册表，不维护第二套 Bot 目录 |
| `handle_event`、Matcher、依赖注入、命令和 `to_me()` 规则 | 解析群事件和真实 @，实现 `is_tome()`；不自己匹配指令、业务或权限 |
| `Message` 构造、拼接、纯文本提取，`Event.get_plaintext()` | 定义平台段、字符串构造和文本语义，保留图文顺序；不复制通用容器逻辑 |
| `Matcher.send` 用状态渲染模板，再按 `event=...`、`message=...` 调用 Bot | 接收渲染结果，不另写模板引擎或 Matcher 回复方法 |
| `Bot.call_api` 和 API 前后钩子、Driver 的 `get_session()` 和 `Session.request()` | 发送经 `call_api("send", ...)` 进入 `_call_api`，后者调用内部 Webhook 编码与请求逻辑，不回调公开 `send`。不重写钩子、客户端或暴露任意命令 |

业务开关、权限、角色、插件路由、第三方会话与通用消息插件的适配均由外部项目负责。仅安装适配器及其运行依赖、配置 NoneBot HTTPX Driver、DWS 和群机器人即可收发。多语言只参考 Alconna 的资源组织，不加载其插件。

## 7. 模块、语言与运维

包名 `nonebot.adapters.dingtalk_dws`，发行名 `nonebot-adapter-dingtalk-dws`。`adapter.py` 管理连接、生命周期与事件分发；`config.py` 解析路由；`cli.py` 只处理上述 DWS 读命令；`polling.py` 管理进程内进度、重试与去重；`event.py`、`message.py` 表达事件与消息段；`bot.py` 绑定群能力；`webhook.py` 编码和发送。无需新增调度框架、事件总线或完整钉钉 SDK。

多语言按 Alconna 的 `i18n/.config.json`、`zh-CN.json`、`en-US.json`、生成的 `model.py` 与 `__init__.py` 组织，使用 `tarina.lang` 加载，命名空间 `nba-dingtalk-dws`，默认中文，跟随宿主语言。键按 `config`、`cli`、`polling`、`webhook`、`attachment` 分类。两种语言的键和占位符一致。代码、注释、Docstring 使用英文；用户可见报错与帮助使用语言资源，原消息不翻译。不按消息修改全局语言。

同步调试日志记录时间边界、滞后、分发、过滤和重复数量，失败日志使用配置序号定位群。禁止原始群消息日志和凭据回显。停用群时同步清理部署凭据。重新接入同一群时从当前时间开始接收。

## 8. 验收矩阵

| 验收场景 | 可观察结果 |
|---|---|
| A 为 all，B 为 at，C 未配置 | A 普通与 @ 都到达，B 只收显式 @ 本机器人，C 不发起群查询；混入其他群的记录不分发 |
| A、B 同一人并发发指令，凭据重复或事件传错 Bot | 正常情况各回各群，重复配置启动失败，错 Bot 拒发；机器人回流不再次触发 |
| 普通机器人不可 @、自发 ID 不可辨识、群禁用 Webhook | 给出具体不满足的条件，不用昵称判断或个人账号代发 |
| 直接发单段、组合消息、`Matcher.finish` 和模板回复 | 每次只发一个本群请求；钩子一次；错群、无效附件和不支持的组合均零请求 |
| 同秒多页、乱序、断网、分页无进展、重启 | 核对原始消息 ID 集合，完整窗口才推进，异常有告警，单群失败不拖累其他群 |
| 话题回复与主线重复、历史查询、接收模式变化 | 同一消息只分发一次，查询不改变游标，模式变化不回放已过滤指令 |
| 图文混排、无资源 ID、超大文件、取消、跨群附件 | 顺序不变；拒绝时不泄露链接；临时文件回收；跨群请求不启动下载 |
| 加签、关键词、限流、HTTP 200 业务失败、超时 | 检查签名向量与实际错误，未知结果不盲重试；日志不含凭据 |
| 中文、英文，原钉钉 Adapter 同时加载 | 文案与参数一致；两个适配器的 Bot 身份和消息类型互不冲突 |

离线自动化覆盖见 [测试目录](../tests/)，以下外部条件仍需实际验收。真实联调只在管理员指定的测试群、授权账号及脱敏样本下进行，单独确认发送行为。若不具备 Webhook 或稳定识别能力，记录该群不支持的具体模式，不将限制包装成可配置功能。

## 9. 依据与核验边界

- [DWS 官方 CLI 与技能](https://github.com/DingTalk-Real-AI/dingtalk-workspace-cli/tree/main/skills/multi/dingtalk-chat)：结合本机帮助核对命令，空 `--mock` 不能证明真实消息字段。
- [钉钉自定义机器人接入](https://open.dingtalk.com/document/robots/custom-robot-access)、[Webhook 机器人开发说明](https://open-dingtalk.github.io/developerpedia/docs/learn/bot/webhook/overview/)：核对可用性、安全策略与消息载荷。
- [adapter-ding](https://github.com/jhupo/adapter-ding/tree/1b7774093f945bafdb1f878ccdc2cf286512bb86)：参考 Bot、事件、消息段和附件接口，不沿用企业凭据或会话 Webhook。
- NoneBot2 2.5.0：本机 `nonebot/internal/adapter/{adapter,bot,event,message}.py` 和 `nonebot/internal/matcher/matcher.py`，核对注册、API 调用、消息容器及回复签名。
- [Alconna](https://github.com/nonebot/plugin-alconna)：仅参考 i18n 资源组织。
