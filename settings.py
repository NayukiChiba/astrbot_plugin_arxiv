"""Resolve per-bot presentation settings and migrate older plugin configurations."""

from __future__ import annotations

from pathlib import Path

from . import image_render

QQ_V2_PLATFORMS = {"qq_official_v2", "qq_official_v2_webhook"}
QQ_OFFICIAL_PLATFORMS = QQ_V2_PLATFORMS | {
    "qq_official",
    "qq_official_webhook",
    "qqofficial",
    "qqofficial_webhook",
}


def resolve_bot_settings(
    config: dict,
    platform_name: str,
    platform_id: str = "",
    *,
    overrides: dict | None = None,
) -> dict:
    """Resolve a delivery without mutating the stored settings.

    Args:
        config: Live plugin configuration, including content and display defaults.
        platform_name: Adapter type used to enforce platform capabilities.
        platform_id: Bot ID used to select presentation overrides.
        overrides: One-time options from the Web console.

    Returns:
        Effective content and display settings for one destination.
    """
    platform = config.get("platform_config", {})
    defaults = platform.get("default", {})
    settings = {
        key: defaults[key]
        for key in (
            "send_as_image",
            "image_template",
            "text_format",
            "abstract_as_image",
            "bot_name",
            "use_forward",
        )
        if key in defaults
    }
    send = config.get("send_config", {})
    for field in ("attach_pdf", "screenshot_pdf", "send_abstract"):
        settings[field] = send.get(field, True)

    for entry in platform.get("instances", []):
        if not platform_id or entry.get("bot_id") != platform_id:
            continue
        for field in ("image_template", "bot_name"):
            if entry.get(field):
                settings[field] = entry[field]
        if entry.get("text_format") in ("plain", "markdown"):
            settings["text_format"] = entry["text_format"]
        if entry.get("display_mode") in ("text", "card"):
            settings["send_as_image"] = entry["display_mode"] == "card"
        if entry.get("abstract_display") in ("text", "image"):
            settings["abstract_as_image"] = entry["abstract_display"] == "image"
        if entry.get("forward_mode") in ("on", "off"):
            settings["use_forward"] = entry["forward_mode"] == "on"

    # Only these request fields may override saved options for one send.
    if overrides:
        for field in ("send_as_image", "attach_pdf", "screenshot_pdf", "send_abstract"):
            if overrides.get(field) is not None:
                settings[field] = bool(overrides[field])
        if template := str(overrides.get("image_template") or "").strip():
            settings["image_template"] = template
        if overrides.get("text_format") in ("plain", "markdown"):
            settings["text_format"] = overrides["text_format"]

    # Adapter constraints also apply to explicit one-time overrides.
    if settings.get("text_format", "auto") == "auto":
        settings["text_format"] = (
            "markdown" if platform_name in QQ_OFFICIAL_PLATFORMS else "plain"
        )
    elif settings["text_format"] not in ("plain", "markdown"):
        settings["text_format"] = "plain"
    if platform_name == "aiocqhttp":
        settings["text_format"] = "plain"
        settings.setdefault("use_forward", False)
    else:
        settings["use_forward"] = False
    if not settings.get("image_template"):
        settings["image_template"] = image_render.DEFAULT_TEMPLATE_NAME
    return settings


def migrate_config(config: dict, bots: dict[str, str], template_dir: Path) -> None:
    """Move legacy values before initializing services.

    AstrBot removes unknown fields before loading the plugin. Hidden schema
    fields with null defaults distinguish absent keys from explicit False.

    Args:
        config: Live configuration to update.
        bots: Known platform IDs and adapter types.
        template_dir: Installed templates including user changes.
    """
    platform = config.setdefault("platform_config", {})
    defaults = platform.setdefault("default", {})
    send = config.setdefault("send_config", {})
    network = config.setdefault("network_config", {})
    for source, target, keys in (
        (config.get("arxiv_config", {}), network, ("pdf_mirrors", "timeout_seconds")),
        (send, network, ("screenshot_dpi", "max_pdf_size_mb")),
        (config.get("llm_config", {}), send, ("llm_summarize",)),
        (platform, defaults, ("send_as_image", "image_template")),
        (
            send,
            defaults,
            ("send_as_image", "image_template", "abstract_as_image", "text_format"),
        ),
        (send, platform.setdefault("aiocqhttp", {}), ("use_forward", "bot_name")),
        (
            send,
            config.setdefault("push_config", {}),
            (
                "push_time",
                "push_timezone",
                "target_sessions",
                "history_retention_days",
            ),
        ),
        (
            send,
            config.setdefault("storage_config", {}),
            ("store_papers", "paper_retention_days"),
        ),
    ):
        for key in keys:
            value = source.pop(key, None)
            if value is None or (key == "text_format" and value == "auto"):
                continue
            target[key] = value

    _migrate_bot_settings(platform, bots)

    # A remaining default.html belongs to the user, so keep its references.
    legacy = template_dir / "default.html"
    if not legacy.exists() and not legacy.is_symlink():
        for layer in (defaults, *platform["instances"]):
            if layer.get("image_template") == "default":
                layer["image_template"] = image_render.DEFAULT_TEMPLATE_NAME


def _migrate_bot_settings(platform: dict, bots: dict[str, str]) -> None:
    """Apply legacy adapter defaults to known bots."""
    previous = platform.get("instances", [])
    entries = {}
    for row in previous:
        bot_id = (
            row.get("bot_id") or (row.get("session") or "").split(":", 1)[0]
        ).strip()
        if not bot_id:
            continue
        # Old configurations could have several chat rows for a single bot.
        entry = entries.setdefault(
            bot_id, {"__template_key": "instance", "bot_id": bot_id}
        )
        for key, value in row.items():
            if key in ("session", "bot_id", "__template_key"):
                continue
            if key == "use_forward":
                key, value = "forward_mode", "on" if value else "off"
            if key not in entry or value not in ("inherit", "", None):
                entry[key] = value

    old = {}
    for key in ("aiocqhttp", "qqofficial"):
        layer = platform.pop(key, None) or {}
        old[key] = {k: v for k, v in layer.items() if v not in (None, "", "inherit")}
    if any(old.values()):
        defaults = platform["default"]
        if (
            defaults.get("text_format") == "plain"
            and old["qqofficial"].get("text_format") == "markdown"
        ):
            defaults["text_format"] = "auto"

        for bot_id, name in bots.items():
            key = "qqofficial" if name in QQ_OFFICIAL_PLATFORMS else name
            layer = old.get(key, {}).copy()
            if layer.pop("use_forward", False):
                layer["forward_mode"] = "on"
            if layer.get("bot_name") == "ArXiv Bot":
                layer.pop("bot_name")
            if (
                layer.get("text_format") == "markdown"
                and defaults.get("text_format", "auto") == "auto"
            ):
                layer.pop("text_format")
            if not layer:
                continue
            entry = entries.setdefault(
                bot_id, {"__template_key": "instance", "bot_id": bot_id}
            )
            for field, value in layer.items():
                if entry.get(field) in (None, "", "inherit"):
                    entry[field] = value

    platform["instances"] = list(entries.values())
