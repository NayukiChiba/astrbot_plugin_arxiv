"""QQ command buttons and editable Markdown commands for the help menu."""

from urllib.parse import quote

from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent

# Keep mutations out of the keyboard. All actions go through normal command
# parsing and permission checks when the QQ client sends the resulting text.
_ROWS = (
    (("search", "搜索论文"), ("get", "按 ID 获取")),
    (("latest", "最新论文"), ("categories", "学科分类"), ("status", "插件状态")),
)


async def send_help(event: AstrMessageEvent) -> bool:
    """Reply through the QQ SDK with an editable command menu.

    Args:
        event: Incoming QQ Official help command.

    Returns:
        True if QQ accepted a menu, False to use the ordinary text help.
    """
    from botpy.errors import ForbiddenError, ServerError
    from botpy.message import C2CMessage, GroupMessage

    source = getattr(event.message_obj, "raw_message", None)
    if not isinstance(source, (C2CMessage, GroupMessage)):
        return False

    prefix = event.get_extra("_consumed_wake_prefix", "/")
    base = f"{prefix}arxiv"
    title = "## arXiv 论文助手"
    instructions = f"搜索：{base} search 关键词\n获取：{base} get 论文 ID 或链接"
    subscription = f"定时推送：加入 {base} add_session ｜ 退出 {base} remove_session"
    rows = []
    links = []
    for row in _ROWS:
        buttons = []
        tags = []
        for name, label in row:
            needs_input = name in ("search", "get")
            command = f"{base} {name}" + (" " if needs_input else "")
            buttons.append(
                {
                    "id": f"arxiv_{name}",
                    "render_data": {
                        "label": label,
                        "visited_label": label,
                        "style": 1 if needs_input else 0,
                    },
                    "action": {
                        "type": 2,
                        "permission": {"type": 2},
                        "data": command,
                        "enter": not needs_input and isinstance(source, C2CMessage),
                        "unsupport_tips": f"请发送 {command.strip()}",
                    },
                }
            )
            tags.append(
                f'<qqbot-cmd-input text="{quote(command, safe="")}" '
                f'show="{quote(label)}" reference="false" />'
            )
        rows.append({"buttons": buttons})
        links.append("　".join(tags))

    # AstrBot's portable buttons expose callbacks and URLs only. QQ type 2
    # pre-fills the native composer and also works on hosts without ActionRow.
    try:
        response = await source.reply(
            msg_type=2,
            markdown={"content": "\n".join([title, instructions, subscription])},
            keyboard={"content": {"rows": rows}},
        )
    except (ForbiddenError, ServerError):
        logger.info("QQ declined the custom keyboard. Trying inline commands.")
        try:
            response = await source.reply(
                msg_type=2,
                markdown={
                    "content": "\n".join([title, *links, instructions, subscription])
                },
            )
        except (ForbiddenError, ServerError):
            logger.warning("QQ declined inline commands. Falling back to text help.")
            return False

    # qq-botpy can return None on timeout without raising an exception.
    if response is None:
        return False

    # An SDK reply bypasses event.send(). Suppress the host's default LLM reply.
    event.should_call_llm(True)
    return True
