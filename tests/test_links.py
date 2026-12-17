"""Chat links must resolve to paper IDs without triggering on unrelated text."""

import pytest

from astrbot.api.event import AstrMessageEvent
from astrbot.api.message_components import Plain
from astrbot.api.platform import (
    AstrBotMessage,
    MessageMember,
    MessageType,
    PlatformMetadata,
)

from .. import arxiv_client, formatter
from ..arxiv_client import ARXIV_LINK, ArxivPaper, extractArxivId
from ..main import ArxivPlugin


def test_link_ids_keep_versions_and_legacy_archive_names():
    text = (
        "参考 [论文](https://arxiv.org/html/1706.03762v7#S1)，"
        "以及 http://export.arxiv.org/pdf/hep-th/9901001v2.pdf?download=1 "
        "和 arxiv.org/abs/0704.0001。"
    )
    assert ARXIV_LINK.findall(text) == ["1706.03762v7", "hep-th/9901001v2", "0704.0001"]
    assert (
        extractArxivId("https://arxiv.org/pdf/hep-th/9901001v2.pdf")
        == "hep-th/9901001v2"
    )
    assert extractArxivId(" 1706.03762 ") == "1706.03762"


def test_unrelated_text_and_malformed_links_do_not_trigger():
    text = (
        "1706.03762 https://notarxiv.org/abs/1706.03762 "
        "https://example.org/arxiv.org/pdf/1706.03762 "
        "https://arxiv.org/list/cs.AI/recent https://arxiv.org/abs/1706.037621 "
        "https://arxiv.org/pdf/1706.03762.pdf.exe arxiv.org/abs/1706.03762/other"
    )
    assert not ARXIV_LINK.search(text)


@pytest.fixture
def event():
    text = (
        "https://arxiv.org/abs/1706.03762 和 https://arxiv.org/pdf/1706.03762.pdf "
        "https://arxiv.org/html/2303.08774v1"
    )
    message = AstrBotMessage()
    message.type = MessageType.GROUP_MESSAGE
    message.message = [Plain(text)]
    message.sender = MessageMember("reader")
    message.self_id = "bot"
    return AstrMessageEvent(
        text, message, PlatformMetadata("webchat", "", "bot"), "chat"
    )


@pytest.mark.asyncio
async def test_auto_fetch_deduplicates_and_continues_after_a_timeout(
    event, monkeypatch
):
    requested = []

    async def fetch(arxiv_id, *, timeout):
        requested.append(arxiv_id)
        if arxiv_id == "1706.03762":
            raise TimeoutError
        return ArxivPaper(arxiv_id=arxiv_id, title="Second paper", abstract="Hidden")

    monkeypatch.setattr(arxiv_client, "get_paper_by_id", fetch)
    plugin = ArxivPlugin(None, {"send_config": {"send_abstract": False}})
    replies = [result.chain[0].text async for result in plugin.on_arxiv_link(event)]
    assert requested == ["1706.03762", "2303.08774v1"]
    assert len(replies) == 2
    assert "1706.03762" in replies[0]
    assert "Second paper" in replies[1] and "Hidden" not in replies[1]


@pytest.mark.asyncio
async def test_disabled_listener_bot_echo_and_parsed_command_are_ignored(
    event, monkeypatch
):
    async def unexpected(*args, **kwargs):
        pytest.fail("Ignoring a message must not contact arXiv")

    monkeypatch.setattr(arxiv_client, "get_paper_by_id", unexpected)
    settings = {"auto_fetch_links": False}
    plugin = ArxivPlugin(None, {"arxiv_config": settings})
    assert not [r async for r in plugin.on_arxiv_link(event)]
    settings["auto_fetch_links"] = True
    event.message_obj.self_id = "reader"
    assert not [r async for r in plugin.on_arxiv_link(event)]
    event.message_obj.self_id = "bot"
    original = event.message_str
    paper = ArxivPaper(abs_url="https://arxiv.org/abs/1706.03762")
    for markdown in (False, True):
        event.message_str = formatter.format_paper_text(paper, markdown=markdown)
        assert not [r async for r in plugin.on_arxiv_link(event)]
    event.message_str = original
    event.set_extra(
        "handlers_parsed_params", {"cmd_get": {"arxiv_id": event.message_str}}
    )
    assert not [r async for r in plugin.on_arxiv_link(event)]
