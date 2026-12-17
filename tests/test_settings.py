"""Regression coverage for settings shared by commands and the console."""

import pytest

from astrbot.api.message_components import Image

from .. import llm_service, pdf_handler
from ..arxiv_client import ArxivPaper
from ..main import ArxivPlugin
from ..send_options import SendOptions


@pytest.mark.asyncio
async def test_summary_screenshot_stays_private_when_sending_is_disabled(
    tmp_path, monkeypatch
):
    async def download(*args, **kwargs):
        return tmp_path / "paper.pdf"

    async def summarize(context, screenshot, **kwargs):
        assert screenshot == str(tmp_path / "page.png")
        return "summary"

    monkeypatch.setattr(pdf_handler, "download_pdf", download)
    monkeypatch.setattr(
        pdf_handler, "screenshot_first_page", lambda *a, **kw: tmp_path / "page.png"
    )
    monkeypatch.setattr(llm_service, "summarize_paper_vision", summarize)
    plugin = ArxivPlugin(None, {"llm_config": {"llm_summarize": True}})
    paper = ArxivPaper(arxiv_id="1234.56789", pdf_url="https://example.org/paper.pdf")
    chains, artifacts = await plugin._process_single_paper(
        paper, options=SendOptions(screenshot_pdf=False, attach_pdf=False)
    )
    assert artifacts.llm_summary == "summary"
    assert not artifacts.screenshot_path
    assert not any(isinstance(item, Image) for chain in chains for item in chain.chain)
