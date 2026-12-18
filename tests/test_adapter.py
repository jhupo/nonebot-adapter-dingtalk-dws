import asyncio
import base64
import hashlib
import hmac
import json
from datetime import datetime
from threading import Event
from unittest.mock import AsyncMock

import pytest
from nonebot.drivers import Response
from nonebot.exception import ActionFailed, NetworkError
from nonebot.message import handle_event

import nonebot
from nonebot.adapters.dingtalk_dws import Adapter, Bot, Message, polling
from nonebot.adapters.dingtalk_dws.cli import DWS
from nonebot.adapters.dingtalk_dws.config import Config, Group
from nonebot.adapters.dingtalk_dws.exception import DWSError
from nonebot.adapters.dingtalk_dws.message import ActionCard, At, File, Image, Link, Markdown, Text
from nonebot.adapters.dingtalk_dws.webhook import encode

START = 1800000000000


def row(mid="msg", **values):
    return {
        "messageId": mid,
        "openConversationId": "A",
        "sender": "user",
        "senderId": "U",
        "senderType": "user",
        "messageType": "text",
        "text": "/ping",
        "createTime": START,
        **values,
    }


@pytest.fixture(scope="session", autouse=True)
def init():
    nonebot.init(driver="~httpx")


@pytest.fixture
def adapter(monkeypatch):
    groups = [
        dict(group_id="A", robot_id="R", receive="all", token="aa", secret="sec"),
        dict(group_id="B", robot_id="S", receive="at", token="bb"),
    ]
    monkeypatch.setenv("DINGTALK_DWS_GROUPS", json.dumps(groups))
    return Adapter(nonebot.get_driver())


@pytest.fixture
def bot(adapter):
    return Bot(adapter, adapter.settings.dingtalk_dws_groups[0])


def test_nonebot_dotenv(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text(
        "DING_TOKEN=test-token\nDING_SECRET=test-secret\n"
        "DINGTALK_DWS_GROUPS='[\n"
        '{"group_id":"A","receive":"all","token":"${DING_TOKEN}","secret":"${DING_SECRET}"}'
        "\n]'\n",
        encoding="utf-8",
    )
    monkeypatch.delenv("DINGTALK_DWS_GROUPS", raising=False)
    monkeypatch.setattr(nonebot.get_driver().config, "_env_file", env)
    group = nonebot.get_plugin_config(Config).dingtalk_dws_groups[0]
    assert group.token.get_secret_value() == "test-token"
    assert group.secret.get_secret_value() == "test-secret"
    assert "test-token" not in repr(group) and "test-secret" not in repr(group)


@pytest.mark.parametrize("field", ["token", "secret"])
@pytest.mark.parametrize("value", ["", "   ", "${UNRESOLVED}"])
def test_invalid_credentials(field, value):
    group = dict(group_id="A", receive="all", token="test-token", secret="test-secret")
    group[field] = value
    with pytest.raises(ValueError) as error:
        Config(dingtalk_dws_groups=[group])
    assert "test-token" not in str(error.value) and "test-secret" not in str(error.value)


def test_cli_excludes_exported_credentials(monkeypatch):
    monkeypatch.setenv("CUSTOM_TOKEN", "test-token")
    monkeypatch.setenv("CUSTOM_SECRET", "test-secret")
    group = dict(group_id="A", receive="all", token="test-token", secret="test-secret")
    monkeypatch.setenv("DINGTALK_DWS_GROUPS", json.dumps([group]))
    adapter = Adapter(nonebot.get_driver())
    assert {"CUSTOM_TOKEN", "CUSTOM_SECRET", "DINGTALK_DWS_GROUPS"} <= adapter.webhook_env


def test_config(adapter):
    groups = adapter.settings.dingtalk_dws_groups
    with pytest.raises(ValueError):
        Config(dingtalk_dws_groups=[groups[0], groups[0]])
    duplicate = groups[1].model_copy(update={"token": groups[0].token})
    with pytest.raises(ValueError):
        Config(dingtalk_dws_groups=[groups[0], duplicate])
    with pytest.raises(ValueError):
        Group(group_id="", robot_id="b", token="token", receive="at")


def test_event(bot, adapter):
    assert bot._event(row(senderId="R", senderType="robot")) is None
    assert bot._event(row(openConversationId="B")) is None
    other = Bot(adapter, adapter.settings.dingtalk_dws_groups[1])
    assert (
        other._event(row(openConversationId="B", text="@S", atAll=True, quotedMessage={"atOpenDingTalkIds": ["S"]}))
        is None
    )
    e = other._event(row(openConversationId="B", atOpenDingTalkIds=["S"], text="@Bot   /ping"))
    assert e.is_tome() and e.get_plaintext() == "/ping" and e.original_message[0].type == "at"
    assert e.get_session_id() != bot._event(row()).get_session_id()
    assert e.get_user_id() == "U" and e.get_type() == "message"
    assert bot._event(row(messageType="other")).get_plaintext() == ""


async def test_rich_attachment(bot, monkeypatch):
    event = bot._event(
        row(
            messageType="richText",
            text="@Robot hello[image](mediaId=m)",
            atOpenDingTalkIds=["R"],
            resourceRefs=[{"resourceId": "m", "resourceIdType": "mediaId", "name": "../a.png"}],
        )
    )
    assert event.get_plaintext() == "hello" and event.to_me
    image = event.message["image", 0]

    async def download(mid, media, path):
        assert (mid, media) == ("msg", "m")
        path.write_bytes(b"abc")

    monkeypatch.setattr(bot._cli, "download", download)
    async with bot.open_attachment(image) as path:
        assert path.read_bytes() == b"abc" and path.name == "attachment.bin"
    assert not path.exists()
    image.data["media_id"] = "another"
    with pytest.raises(ValueError):
        async with image.open():
            pytest.fail()


@pytest.mark.parametrize("kind", ["image", "file", "audio", "video"])
async def test_attachment_operations(bot, monkeypatch, tmp_path, kind):
    paths = []

    async def download(mid, media, path):
        paths.append(path)
        path.write_bytes(b"content")

    monkeypatch.setattr(bot._cli, "download", download)
    event = bot._event(row(messageType=kind, resourceRefs=[{"resourceId": "m", "resourceIdType": "mediaId"}]))
    attachment = event.message.copy()[kind, 0]
    assert not paths
    assert await attachment.read() == b"content"
    async with event.original_message[kind, 0].open() as path:
        assert path.read_bytes() == b"content"
    assert not path.exists()
    target = tmp_path / "new" / "result.bin"
    assert await attachment.save(str(target)) == target
    assert target.read_bytes() == b"content"
    target.write_bytes(b"original")
    with pytest.raises(FileExistsError):
        await attachment.save(target)
    assert target.read_bytes() == b"original"
    assert all(not path.exists() for path in paths)


async def test_cancel_attachment_read(bot, monkeypatch):
    started = asyncio.Event()
    release = Event()
    loop = asyncio.get_running_loop()
    paths = []

    async def download(mid, media, path):
        path.write_bytes(b"abc")
        paths.append(path)

    def read(path):
        loop.call_soon_threadsafe(started.set)
        assert release.wait(5)
        assert path.exists()
        return b"abc"

    monkeypatch.setattr(bot._cli, "download", download)
    event = bot._event(row(messageType="image", resourceRefs=[{"resourceId": "m", "resourceIdType": "mediaId"}]))
    task = asyncio.create_task(event.message[0]._use_file(read))
    try:
        await asyncio.wait_for(started.wait(), 5)
        task.cancel()
        await asyncio.sleep(0)
        assert paths[0].exists()
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not paths[0].exists()


async def test_unavailable_attachment(bot, monkeypatch):
    download = AsyncMock()
    monkeypatch.setattr(bot._cli, "download", download)
    event = bot._event(row(messageType="file", resourceRefs=[{"resourceId": "f", "resourceIdType": "fileId"}]))
    for attachment in (event.message[0], Image("https://example.org/a.png")):
        with pytest.raises(ValueError):
            await attachment.read()
    download.assert_not_awaited()


def test_encode():
    assert encode(At("123") + Text(" hello"))["at"] == {"atUserIds": ["123"]}
    assert encode(Message(Image("https://example.org/p")))["markdown"]["text"].startswith("![")
    assert (
        encode(Message(File("https://example.org/f", name="file")))["markdown"]["text"]
        == "[file](https://example.org/f)"
    )
    assert encode(Message(ActionCard("T", "C", [("open", "https://example.org")])))["msgtype"] == "actionCard"
    for msg in [
        Message(At(open_id="u")),
        Message(Image("local")),
        Link("t", "c", "https://example.org") + Text("a"),
        Message(""),
    ]:
        with pytest.raises(ValueError):
            encode(msg)


async def test_send(bot, monkeypatch):
    request = AsyncMock(return_value=Response(200, content=b'{"errcode":0}'))
    monkeypatch.setattr(bot.adapter.session, "request", request)
    event = bot._event(row())
    await bot.send("Hello")
    await bot.send(message=Text("Hi"))
    await bot.send(event, Markdown("Title", "Body"))
    await bot.send(event=event, message=Message.template("template"))
    assert request.await_count == 4
    req = request.await_args.args[0]
    params = req.url.query
    assert params["access_token"] == "aa"
    assert (
        params["sign"]
        == base64.b64encode(
            hmac.new(b"sec", (params["timestamp"] + "\nsec").encode(), hashlib.sha256).digest()
        ).decode()
    )
    event.group_id = "B"
    with pytest.raises(ValueError):
        await bot.send(event, "x")
    with pytest.raises(TypeError):
        await bot.send("x", group_id="B")
    assert request.await_count == 4
    request.return_value = Response(200, content=b'{"errcode":310000}')
    with pytest.raises(ActionFailed):
        await bot.send("Bad")
    request.side_effect = TimeoutError("sensitive")
    with pytest.raises(NetworkError) as error:
        await bot.send("Unknown")
    assert "sensitive" not in str(error.value) and request.await_count == 6


async def test_lifecycle_matcher(adapter, monkeypatch):
    async def wait(*args):
        await asyncio.Event().wait()

    monkeypatch.setattr(polling.Poller, "run", wait)
    request = AsyncMock(return_value=Response(200, content=b'{"errcode":0}'))
    monkeypatch.setattr(adapter.session, "request", request)
    await adapter._start()
    matcher = nonebot.on_command("ping")

    @matcher.handle()
    async def respond():
        await matcher.finish(Text("pong"))

    try:
        assert not adapter.session.client.follow_redirects
        bot = nonebot.get_bot("dingtalk_dws/A")
        await handle_event(bot, bot._event(row()))
        assert request.await_count == 1
        assert request.await_args.args[0].json["text"]["content"] == "pong"
    finally:
        matcher.destroy()
        await adapter._stop()
    assert not adapter.bots and not adapter.tasks and not nonebot.get_bots()


async def test_pagination(bot, monkeypatch):
    page = {"messages": [row(), row("second"), row("late", createTime=START + 10)], "complete": True, "hasMore": False}
    run = AsyncMock(return_value=page)
    monkeypatch.setattr(bot._cli, "_run", run)
    events = await bot.get_group_messages(
        datetime.fromtimestamp(START / 1000), datetime.fromtimestamp((START + 10) / 1000)
    )
    assert [e.message_id for e in events] == ["msg", "second"]
    assert run.await_count == 1 and "--page-all" in run.await_args.args and "asc" in run.await_args.args
    for bad in (
        {"complete": False},
        {"partial": True},
        {"truncated": True},
        {"hasMore": True},
        {"failedCount": 1},
        {"paginationKnown": False},
    ):
        run.return_value = page | bad
        with pytest.raises(DWSError):
            await bot._cli.messages(START, START + 1000)


async def test_memory_state_and_failure(bot, monkeypatch):
    clock = iter([START, START + 50, START + 100, START + 150, START + 200])
    monkeypatch.setattr(polling, "now_ms", lambda: next(clock))
    poller = polling.Poller()
    await poller.register("A")
    main = [
        row("2", createTime=START + 1),
        row("1", openConvThreadId="topic"),
        row("3", senderId="R", senderType="robot"),
    ]
    query = AsyncMock(side_effect=[main, [row("1")], main, [row("1")], main, [row("1")]])
    monkeypatch.setattr(bot._cli, "messages", query)
    dispatch = AsyncMock(side_effect=[None, RuntimeError(), None])
    monkeypatch.setattr(polling, "handle_event", dispatch)
    with pytest.raises(RuntimeError):
        await poller.sync(bot)
    assert poller.cursors[("A", "")][1] == START
    await poller.sync(bot)
    await poller.sync(bot)
    assert [call.args[1].message_id for call in dispatch.await_args_list] == ["1", "2", "2"]
    assert poller.cursors[("A", "")][1] == START + 150
    assert query.await_args.args[-1] == "topic"
    restarted = polling.Poller()
    await restarted.register("A")
    assert restarted.cursors[("A", "")][0] == START + 200


@pytest.mark.parametrize("width", [1, 400])
@pytest.mark.parametrize("topic", [None, "thread"])
async def test_subsecond_window(bot, monkeypatch, width, topic):
    start = START + 123
    end = start + width
    run = AsyncMock(
        return_value={
            "complete": True,
            "hasMore": False,
            "items": [row(createTime=start), row("end", createTime=end)],
        }
    )
    monkeypatch.setattr(bot._cli, "_run", run)
    rows = await bot._cli.messages(start, end, topic)
    assert [item["messageId"] for item in rows] == ["msg"]
    args = run.await_args.args
    for flag, expected in (("--start", start), ("--end", end)):
        value = args[args.index(flag) + 1]
        assert value.endswith(f".{expected % 1000:03d}+08:00")
        assert round(datetime.fromisoformat(value).timestamp() * 1000) == expected


@pytest.mark.parametrize(
    ("result", "reason"),
    [
        (b'{"error":{"category":"validation","code":3}}', "validation"),
        (b'{"success":false}', "command"),
        (b"not-json", "invalid_json"),
        (b"\xff", "invalid_json"),
        (FileNotFoundError(), "command"),
        (TimeoutError(), "timeout"),
    ],
)
async def test_command_failure_reasons(bot, monkeypatch, result, reason):
    from nonebot.adapters.dingtalk_dws import cli

    monkeypatch.setattr(cli, "_execute", AsyncMock(side_effect=[result]))
    with pytest.raises(DWSError) as error:
        await bot._cli.messages(START, START + 1)
    assert error.value.reason == reason


def test_validation_exit_code():
    from nonebot.adapters.dingtalk_dws.cli import _failure

    assert _failure(b"diagnostic", 3).reason == "validation"
    assert _failure(b"diagnostic", 1).reason == "command"


async def test_cli_envelope(monkeypatch):
    from nonebot.adapters.dingtalk_dws import cli

    run = AsyncMock(return_value=json.dumps({"hasMore": False, "complete": True, "messages": [row()]}).encode())
    monkeypatch.setattr(cli, "_execute", run)
    dws = DWS("A", asyncio.Semaphore(1))
    assert await dws.messages(START, START + 1) == [row()]
    assert run.await_args.args[0][:3] == ("+chat-messages", "--group", "A")
    for bad in (b"not-json", b'{"success":false}', b'{"_mock":true}', b'{"result":{"messages":[]}}'):
        run.return_value = bad
        with pytest.raises(DWSError):
            await dws.messages(START, START + 1)


async def test_native_hooks_and_quota(bot, monkeypatch):
    before, after = AsyncMock(), AsyncMock()
    monkeypatch.setattr(Bot, "_calling_api_hook", {before})
    monkeypatch.setattr(Bot, "_called_api_hook", {after})
    request = AsyncMock(return_value=Response(200, content=b'{"errcode":0}'))
    monkeypatch.setattr(bot.adapter.session, "request", request)
    await bot.send("hi")
    assert before.await_count == after.await_count == 1
    assert before.await_args.args[1] == "send"
    for _ in range(19):
        await bot.send("hi")
    with pytest.raises(ActionFailed):
        await bot.send("over quota")
    assert request.await_count == 20


async def test_cancel_subprocess(monkeypatch):
    import sys

    from nonebot.adapters.dingtalk_dws.cli import _execute

    spawn = asyncio.create_subprocess_exec
    ready = asyncio.Event()
    children = []

    async def fake(*args, **kwargs):
        child = await spawn(sys.executable, "-c", "import time;time.sleep(60)", **kwargs)
        children.append(child)
        ready.set()
        return child

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake)
    task = asyncio.create_task(_execute(("message", "list"), None, frozenset()))
    await asyncio.wait_for(ready.wait(), 5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 5)
    assert children[0].returncode is not None


async def test_member_pages_and_auth(bot, monkeypatch):
    from nonebot.adapters.dingtalk_dws import cli

    execute = AsyncMock(
        side_effect=[
            b'{"result":{"members":[],"nextCursor":"c1"}}',
            b'{"result":{"members":[{"openDingTalkId":"u"}],"hasMore":false}}',
            b'{"success":false,"error":"unauthorized"}',
        ]
    )
    monkeypatch.setattr(cli, "_execute", execute)
    assert await bot.get_group_member("u") == {"openDingTalkId": "u"}
    assert execute.await_args.args[0][-1] == "c1"
    with pytest.raises(DWSError) as error:
        await bot.get_group_info()
    assert error.value.reason == "auth"


def test_locales():
    from nonebot.adapters.dingtalk_dws.i18n import tr

    assert tr.event("en-US") == "DingTalk group message"
    assert tr.event("zh-CN") and tr.event("zh-CN") != tr.event("en-US")
    assert "A" in tr.poll("en-US", route="A", error="error")


async def test_driver_redirect_and_redaction(adapter, monkeypatch, caplog):
    import logging

    import httpx

    async def wait(*args):
        await asyncio.Event().wait()

    monkeypatch.setattr(polling.Poller, "run", wait)
    seen = []

    async def transport(self, request):
        seen.append(request)
        return httpx.Response(307, headers={"location": "https://example.org/redirect"}, request=request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", transport)
    caplog.set_level(logging.INFO, logger="httpx")
    await adapter._start()
    try:
        with pytest.raises(NetworkError):
            await adapter.bots["dingtalk_dws/A"].send("hello")
        assert len(seen) == 1 and seen[0].url.params["access_token"] == "aa"
        assert "access_token=" not in caplog.text
    finally:
        await adapter._stop()


@pytest.mark.parametrize("locale", ["zh-CN", "en-US"])
def test_cli_diagnostics(locale):
    from nonebot.adapters.dingtalk_dws.cli import _failure
    from nonebot.adapters.dingtalk_dws.i18n import tr

    errors = tr.diagnostics
    for marker in (errors.not_logged_in, errors.token_expired):
        assert _failure(marker(locale).encode()).reason == "auth"
    for marker in (errors.access_denied, errors.no_permission):
        assert _failure(marker(locale).encode()).reason == "denied"


def test_identity_options(adapter):
    bare = Group(group_id="A", receive="all", token="aa")
    bot = Bot(adapter, bare)
    assert bot._event(row(senderType="robot")) is None
    assert bot._event(row(senderType=None)) is None
    assert bot._event(row()).sender_type == "user"
    with pytest.raises(ValueError):
        Group(group_id="A", receive="at", token="aa")
    bot = Bot(adapter, Group(group_id="A", receive="at", mention_id="X", token="aa"))
    assert bot._event(row(atOpenDingTalkIds=["X"], text="@Name /ping")).get_plaintext() == "/ping"
    assert bot._event(row(text="@Name /ping")) is None
    assert bot._event(row(senderType="robot", atOpenDingTalkIds=["X"])) is None


def test_structured_data(bot):
    quote = {"openMessageId": "q", "messageType": "text", "content": "/secret", "atOpenDingTalkIds": ["R"]}
    reply = bot._event(row(messageType="reply", quotedMessage=quote, text="hello"))
    assert reply.reply_id == "q" and reply.quoted_message == quote and not reply.to_me
    assert reply.get_plaintext() == "hello"
    for kind in ("interactiveCard", "link"):
        event = bot._event(row(messageType=kind, text="/ping", senderType="robot"))
        assert event.message[0].type == kind and event.get_plaintext() == ""
    refs = [{"resourceId": k, "resourceIdType": "mediaId"} for k in ("b", "a")]
    event = bot._event(row(messageType="richText", text="[a](mediaId=a)hi[b](mediaId=b)", resourceRefs=refs))
    assert [s.type for s in event.message] == ["image", "text", "image"]
    assert [s.data["media_id"] for s in event.message["image"]] == ["a", "b"]
    image = bot._event(row(messageType="image", text="[preview](mediaId=b)", resourceRefs=refs))
    assert len(image.message) == 1 and image.message[0].data["media_id"] == "b"
    file = bot._event(row(messageType="file", resourceRefs=[{"resourceId": "x", "resourceIdType": "fileId"}]))
    assert file.message[0].type == "file" and not file.message[0].data["media_id"]


async def test_partial_page_preserves_cursor(bot, monkeypatch):
    poller = polling.Poller()
    monkeypatch.setattr(polling, "now_ms", lambda: START)
    await poller.register("A")
    monkeypatch.setattr(polling, "now_ms", lambda: START + 100)
    monkeypatch.setattr(
        bot._cli, "_run", AsyncMock(return_value={"complete": False, "messages": [row()], "hasMore": True})
    )
    with pytest.raises(DWSError):
        await poller.sync(bot)
    assert poller.cursors[("A", "")][1] == START


async def test_thread_and_cli_path(monkeypatch):
    from nonebot.adapters.dingtalk_dws import cli

    raw = row()
    raw["openMessageId"] = raw.pop("messageId")
    execute = AsyncMock(return_value=json.dumps({"replies": [raw], "hasMore": False, "complete": True}).encode())
    monkeypatch.setattr(cli, "_execute", execute)
    dws = DWS("A", asyncio.Semaphore(1), executable="/tools/dws")
    replies = await dws.messages(START, START + 1, "thread")
    assert replies[0]["messageId"] == "msg"
    args = execute.await_args.args
    assert args[0][0] == "+thread-replies" and "--thread-id" in args[0] and args[-1] == "/tools/dws"
    assert "--page-all" in args[0]
    execute.return_value = b'{"replies":[],"hasMore":true,"complete":true}'
    with pytest.raises(DWSError):
        await dws.messages(START, START + 1, "thread")


def test_shanghai_clock_and_quote_boundary(bot):
    event = bot._event(
        row(createTime="2026-12-17 16:26:24", quotedMessage={"openConversationId": "B", "openMessageId": "q"})
    )
    assert event.time == int(datetime.fromisoformat("2026-12-17T08:26:24+00:00").timestamp() * 1000)
    assert event.quoted_message is None


async def test_memory_cleanup_is_group_scoped(bot, monkeypatch):
    poller = polling.Poller()
    monkeypatch.setattr(polling, "now_ms", lambda: START)
    await poller.register("A")
    poller.seen[("A", "old")] = START
    poller.seen[("B", "pending")] = START
    monkeypatch.setattr(polling, "now_ms", lambda: START + polling.OVERLAP + 100)
    monkeypatch.setattr(bot._cli, "messages", AsyncMock(return_value=[]))
    await poller.sync(bot)
    assert ("A", "old") not in poller.seen
    assert ("B", "pending") in poller.seen


async def test_group_and_instance_state_isolation(bot, adapter, monkeypatch):
    poller = polling.Poller()
    monkeypatch.setattr(polling, "now_ms", lambda: START)
    await poller.register("A")
    await poller.register("B")
    monkeypatch.setattr(polling, "now_ms", lambda: START + 100)
    monkeypatch.setattr(bot._cli, "messages", AsyncMock(return_value=[row()]))
    dispatch = AsyncMock()
    monkeypatch.setattr(polling, "handle_event", dispatch)
    await poller.sync(bot)
    assert poller.cursors[("B", "")][1] == START
    other = Bot(adapter, adapter.settings.dingtalk_dws_groups[1])
    monkeypatch.setattr(
        other._cli, "messages", AsyncMock(return_value=[row(openConversationId="B", atOpenDingTalkIds=["S"])])
    )
    await poller.sync(other)
    assert dispatch.await_count == 2
    assert dispatch.await_args.args[1].group_id == "B"
    assert not polling.Poller().cursors and not polling.Poller().seen


async def test_thread_failure_keeps_all_cursors(bot, monkeypatch):
    poller = polling.Poller()
    monkeypatch.setattr(polling, "now_ms", lambda: START)
    await poller.register("A")
    monkeypatch.setattr(polling, "now_ms", lambda: START + 100)
    query = AsyncMock(side_effect=[[row(openConvThreadId="topic")], DWSError("page")])
    monkeypatch.setattr(bot._cli, "messages", query)
    dispatch = AsyncMock()
    monkeypatch.setattr(polling, "handle_event", dispatch)
    with pytest.raises(DWSError):
        await poller.sync(bot)
    assert poller.cursors[("A", "")][1] == START
    assert poller.cursors[("A", "topic")][1] == START
    assert not poller.seen
    dispatch.assert_not_awaited()
