"""Regression coverage for settings shared by commands and the console."""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from astrbot.api import AstrBotConfig
from astrbot.api.message_components import Image

from .. import image_render, llm_service, pdf_handler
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
        assert instance["bot_id"] == "bot" and "session" not in instance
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
    manager = SimpleNamespace(
        platforms_config=[
            {"id": "bot", "type": "qq_official_webhook"},
            {"id": "other", "type": "qq_official"},
        ]
    )
    plugin = ArxivPlugin(
        SimpleNamespace(platform_manager=manager), {"platform_config": platform}
    )
    plugin._migrate_config()
    assert not plugin._platform_settings("qq_official", "new")["send_as_image"]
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


def test_migration_isolates_two_onebot_instances_after_reload(tmp_path):
    schema = json.loads((Path(__file__).parents[1] / "_conf_schema.json").read_text())
    path = tmp_path / "config.json"
    path.write_text(
        json.dumps(
            {
                "platform_config": {
                    "aiocqhttp": {"use_forward": True, "bot_name": "Lab"},
                    "instances": [
                        {"session": "one:GroupMessage:12", "forward_mode": "off"},
                        {"session": "one:FriendMessage:34", "display_mode": "card"},
                    ],
                }
            }
        )
    )
    manager = SimpleNamespace(
        platforms_config=[{"id": bot, "type": "aiocqhttp"} for bot in ["one", "two"]]
    )
    ctx = SimpleNamespace(
        platform_manager=manager,
        get_platform_inst=lambda _: SimpleNamespace(
            meta=lambda: SimpleNamespace(name="aiocqhttp")
        ),
    )
    for _ in range(2):
        cfg = AstrBotConfig(config_path=str(path), schema=schema)
        plugin = ArxivPlugin(ctx, cfg)
        plugin._migrate_config()
        instances = cfg["platform_config"]["instances"]
        assert len(instances) == 2
        first = plugin._settings_for_session("one:GroupMessage:42")
        second = plugin._settings_for_session("two:GroupMessage:42")
        assert first["send_as_image"] and not first["use_forward"]
        assert second["bot_name"] == "Lab" and second["use_forward"]
        assert not second["send_as_image"]
        assert not plugin._settings_for_session("new:GroupMessage:42").get(
            "use_forward"
        )
        instances[0]["bot_name"] = "Other"
        assert plugin._settings_for_session("two:GroupMessage:42")["bot_name"] == "Lab"


def test_default_and_fallback_use_arxiv_without_enabling_card_delivery(tmp_path):
    schema = json.loads((Path(__file__).parents[1] / "_conf_schema.json").read_text())
    cfg = AstrBotConfig(config_path=str(tmp_path / "new.json"), schema=schema)
    defaults = cfg["platform_config"]["default"]
    assert defaults["image_template"] == "arxiv"
    assert not defaults["send_as_image"]
    assert ArxivPlugin._send_options({}).image_template == "arxiv"
    assert (
        image_render.load_template(tmp_path, "missing")
        == (image_render.BUILTIN_TEMPLATE_DIR / "arxiv.html").read_text()
    )


@pytest.mark.parametrize("custom", [False, True])
def test_only_unmodified_builtin_card_is_upgraded(tmp_path, custom):
    directory = tmp_path / "templates"
    directory.mkdir()
    legacy = directory / "default.html"
    sunrise = (image_render.BUILTIN_TEMPLATE_DIR / "sunrise.html").read_bytes()
    legacy.write_bytes(sunrise + (b"<!-- custom -->" if custom else b""))
    other = directory / "other.html"
    other.write_bytes(sunrise)
    config = {
        "default": {"image_template": "default", "send_as_image": True},
        "instances": [
            {"bot_id": "one", "image_template": "default"},
            {"bot_id": "two", "image_template": "minimal"},
        ],
    }
    for _ in range(2):
        plugin = ArxivPlugin(None, {"platform_config": config})
        plugin._data_dir = tmp_path
        image_render.install_builtin_templates(directory)
        plugin._migrate_config()
        expected = "default" if custom else "arxiv"
        assert config["default"]["image_template"] == expected
        assert config["default"]["send_as_image"]
        assert (
            plugin._platform_settings("aiocqhttp", "one")["image_template"] == expected
        )
        assert (
            plugin._platform_settings("aiocqhttp", "two")["image_template"] == "minimal"
        )
        assert (directory / "sunrise.html").read_bytes() == sunrise
        assert other.read_bytes() == sunrise
        assert legacy.exists() == custom
        if custom:
            assert legacy.read_bytes() == sunrise + b"<!-- custom -->"
        else:
            assert "default" not in plugin.list_card_templates()


def test_one_time_options_respect_adapter_limits_and_expire_after_send():
    context = SimpleNamespace(
        get_platform_inst=lambda _: SimpleNamespace(
            meta=lambda: SimpleNamespace(name="aiocqhttp")
        )
    )
    plugin = ArxivPlugin(
        context,
        {
            "send_config": {"attach_pdf": True, "screenshot_pdf": False},
            "platform_config": {
                "default": {"image_template": "arxiv"},
                "instances": [
                    {
                        "bot_id": "lab",
                        "image_template": "minimal",
                        "display_mode": "card",
                    }
                ],
            },
        },
    )
    session = "lab:GroupMessage:42"
    before = plugin._options_for_session(session)
    assert before.send_as_image and before.image_template == "minimal"
    once = plugin._options_for_session(
        session,
        {
            "text_format": "markdown",
            "image_template": "sunrise",
            "attach_pdf": False,
            "screenshot_pdf": None,
        },
    )
    assert once.text_format == "plain"
    assert once.send_as_image and once.image_template == "sunrise"
    assert not once.attach_pdf and not once.screenshot_pdf
    assert plugin._options_for_session(session) == before
    assert before.attach_pdf
    assert plugin._options_for_session("news:GroupMessage:42").image_template == "arxiv"
