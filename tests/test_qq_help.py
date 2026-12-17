"""Exercise QQ's native command protocol without a live bot or network."""

from types import SimpleNamespace

import pytest
from botpy.api import BotAPI
from botpy.errors import ForbiddenError
from botpy.message import C2CMessage, GroupMessage

from astrbot.api.event import AstrMessageEvent
from astrbot.api.platform import (
    AstrBotMessage,
    MessageMember,
    MessageType,
    PlatformMetadata,
)

from .. import arxiv_client
from ..main import ArxivPlugin


def _event(platform, requests, *, private=False, rejections=0):
    async def request(route, *, json):
        requests.append(json)
        if len(requests) <= rejections:
            raise ForbiddenError("Permission denied")
        return {"id": "reply"}

    message = AstrBotMessage()
    message.sender = MessageMember("reader")
    message.message = []
    message.type = MessageType.FRIEND_MESSAGE if private else MessageType.GROUP_MESSAGE
    message.raw_message = (C2CMessage if private else GroupMessage)(
        BotAPI(SimpleNamespace(request=request)),
        "event",
        {
            "id": "original",
            "group_openid": "group",
            "author": {"user_openid": "reader"},
        },
    )
    return AstrMessageEvent(
        "arxiv help", message, PlatformMetadata(platform, "", "bot"), "chat"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("platform", "private"), [("qq_official", False), ("qq_official_webhook", True)]
)
async def test_qq_help_keeps_search_and_get_editable(platform, private):
    requests = []
    event = _event(platform, requests, private=private)
    plugin = ArxivPlugin(None, {})
    assert not [r async for r in plugin.cmd_help(event)]
    (payload,) = requests
    assert payload["msg_id"] == "original"
    assert payload["msg_type"] == 2
    assert payload["openid" if private else "group_openid"] == (
        "reader" if private else "group"
    )
    rows = payload["keyboard"]["content"]["rows"]
    actions = [b["action"] for row in rows for b in row["buttons"]]
    assert all(a["type"] == 2 for a in actions)
    assert {a["data"]: a["enter"] for a in actions} == {
        "/arxiv search ": False,
        "/arxiv get ": False,
        "/arxiv latest": private,
        "/arxiv categories": private,
        "/arxiv status": private,
        "/arxiv add_session": False,
        "/arxiv remove_session": False,
    }


@pytest.mark.asyncio
async def test_qq_permission_failures_fall_back_to_editable_commands_then_text():
    plugin = ArxivPlugin(None, {})
    requests = []
    event = _event("qq_official", requests, rejections=1)
    event.set_extra("_consumed_wake_prefix", "!")
    assert not [r async for r in plugin.cmd_help(event)]
    inline = requests[1]
    assert inline["keyboard"] is None
    assert (
        '<qqbot-cmd-input text="%21arxiv%20search%20"' in inline["markdown"]["content"]
    )

    event = _event("qq_official", [], rejections=2)
    (text,) = [r async for r in plugin.cmd_help(event)]
    assert "/arxiv search" in text.chain[0].text
    assert not text.use_markdown_ and not text.use_t2i_


@pytest.mark.asyncio
async def test_onebot_and_plain_qq_instance_keep_text_help():
    requests = []
    plugin = ArxivPlugin(
        None,
        {
            "platform_config": {
                "qqofficial": {"text_format": "markdown"},
                "instances": [
                    {"session": "bot:GroupMessage:1", "text_format": "plain"}
                ],
            }
        },
    )
    for platform in ("qq_official_webhook", "aiocqhttp"):
        event = _event(platform, requests)
        (text,) = [r async for r in plugin.cmd_help(event)]
        assert "/arxiv latest" in text.chain[0].text
    assert not requests


@pytest.mark.asyncio
@pytest.mark.parametrize("latest", [False, True])
async def test_result_buttons_keep_paper_id_and_reply_sequence(monkeypatch, latest):
    ids = ["1706.03762v7", "hep-th/9901001v2"]

    async def papers(*args, **kwargs):
        return [arxiv_client.ArxivPaper(arxiv_id=i, title=i) for i in ids]

    monkeypatch.setattr(arxiv_client, "search_papers", papers)
    monkeypatch.setattr(arxiv_client, "get_latest_papers", papers)
    plugin = ArxivPlugin(None, {})
    requests = []
    event = _event("qq_official", requests, private=True)
    replies = (
        plugin.cmd_latest(event) if latest else plugin.cmd_search(event, "attention 2")
    )
    assert not [r async for r in replies]
    assert [r["msg_seq"] for r in requests] == [1, 2]
    for paper_id, payload in zip(ids, requests, strict=True):
        text = payload["markdown"]["content"]
        assert paper_id in text and "/arxiv get" not in text
        button = payload["keyboard"]["content"]["rows"][0]["buttons"][0]
        assert button["render_data"]["label"] == "获取 PDF"
        assert button["action"]["data"] == f"/arxiv get {paper_id}"
        assert button["action"]["enter"]
