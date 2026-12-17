"""Regression coverage for settings shared by commands and the console."""

import json
from pathlib import Path

import pytest

from astrbot.api import AstrBotConfig
from astrbot.api.message_components import Image

from .. import llm_service, pdf_handler
from ..arxiv_client import ArxivPaper
from ..main import ArxivPlugin
from ..send_options import SendOptions


def test_upgrade_survives_schema_cleanup_and_second_load(tmp_path):
    path = tmp_path / "config.json"
    schema = json.loads((Path(__file__).parents[1] / "_conf_schema.json").read_text())
    old = {
        "arxiv_config": {"timeout_seconds": 42, "pdf_mirrors": []},
        "send_config": {"abstract_as_image": True, "screenshot_dpi": 201},
        "llm_config": {"llm_summarize": True},
        "platform_config": {
            "send_as_image": True,
            "image_template": "news",
            "instances": [{"session": "bot:GroupMessage:1", "use_forward": False}],
        },
    }
    path.write_text(json.dumps(old))
    for _ in range(2):
        cfg = AstrBotConfig(config_path=str(path), schema=schema)
        plugin = ArxivPlugin(None, cfg)
        plugin._migrate_config()
        assert cfg["network_config"]["timeout_seconds"] == 42
        assert cfg["network_config"]["pdf_mirrors"] == []
        assert cfg["network_config"]["screenshot_dpi"] == 201
        assert cfg["send_config"]["llm_summarize"]
        defaults = cfg["platform_config"]["default"]
        assert defaults["abstract_as_image"] and defaults["send_as_image"]
        assert defaults["image_template"] == "news"
        instance = cfg["platform_config"]["instances"][0]
        assert instance["__template_key"] == "instance"
        assert instance["forward_mode"] == "off"


def test_instance_overrides_only_selected_fields_and_respects_platform_limits():
    platform = {
        "default": {"send_as_image": False, "image_template": "base"},
        "qqofficial": {"display_mode": "card", "text_format": "markdown"},
        "instances": [
            {
                "session": "bot:GroupMessage:1",
                "display_mode": "text",
                "text_format": "inherit",
                "image_template": "",
                "forward_mode": "on",
            }
        ],
    }
    plugin = ArxivPlugin(None, {"platform_config": platform})
    assert plugin._platform_settings("qqofficial_webhook", "other")["send_as_image"]
    assert plugin._platform_settings("qq_official", "other")["send_as_image"]
    assert plugin._platform_settings(
        "qq_official_webhook", "bot"
    ) == plugin._platform_settings("qqofficial_webhook", "bot")
    settings = plugin._platform_settings("qqofficial_webhook", "bot")
    assert not settings["send_as_image"]
    assert settings["image_template"] == "base"
    assert settings["text_format"] == "markdown"
    assert not settings["use_forward"]
    platform["instances"][0]["text_format"] = "markdown"
    onebot = plugin._platform_settings("aiocqhttp", "bot")
    assert onebot["text_format"] == "plain" and onebot["use_forward"]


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
    plugin = ArxivPlugin(None, {"send_config": {"llm_summarize": True}})
    paper = ArxivPaper(arxiv_id="1234.56789", pdf_url="https://example.org/paper.pdf")
    chains, artifacts = await plugin._process_single_paper(
        paper, options=SendOptions(screenshot_pdf=False, attach_pdf=False)
    )
    assert artifacts.llm_summary == "summary"
    assert not artifacts.screenshot_path
    assert not any(isinstance(item, Image) for chain in chains for item in chain.chain)
