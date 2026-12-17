"""QQ command buttons and editable Markdown commands for arXiv replies."""

from urllib.parse import quote

from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent

HELP_ROWS = (
    (("search", "搜索论文"), ("get", "按 ID 获取")),
    (("latest", "最新论文"), ("categories", "学科分类"), ("status", "插件状态")),
    (("add_session", "加入推送"), ("remove_session", "退出推送")),
)
NAVIGATION = ((("search", "搜索论文"), ("latest", "最新论文"), ("help", "主菜单")),)


async def send_menu(
    event: AstrMessageEvent,
    content: str,
    actions: tuple[tuple[tuple[str, str], ...], ...],
    *,
    seq: int = 1,
) -> bool:
    """Reply through the QQ SDK with an editable command menu.

    Args:
        event: Incoming QQ Official command.
        content: Markdown body preceding the buttons.
        actions: Rows of command arguments and labels.
        seq: Unique reply number for this incoming message.

    Returns:
        True if QQ accepted a menu, False to use the ordinary text reply.
    """
    from botpy.errors import ForbiddenError, ServerError
    from botpy.message import C2CMessage, GroupMessage

    source = getattr(event.message_obj, "raw_message", None)
    if not isinstance(source, (C2CMessage, GroupMessage)):
        return False

    prefix = event.get_extra("_consumed_wake_prefix", "/")
    base = f"{prefix}arxiv"
    rows = []
    links = []
    for row in actions:
        buttons = []
        tags = []
        for args, label in row:
            name = args.split(" ", 1)[0]
            needs_input = args in ("search", "get")
            command = f"{base} {args}" + (" " if needs_input else "")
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
                        # Require explicit confirmation for subscription changes.
                        "enter": isinstance(source, C2CMessage)
                        and not needs_input
                        and name not in ("add_session", "remove_session"),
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
            msg_seq=seq,
            markdown={"content": content},
            keyboard={"content": {"rows": rows}},
        )
    except (ForbiddenError, ServerError):
        logger.info("QQ declined the custom keyboard. Trying inline commands.")
        try:
            response = await source.reply(
                msg_type=2,
                msg_seq=seq,
                markdown={"content": "\n".join([content, *links])},
            )
        except (ForbiddenError, ServerError):
            logger.warning("QQ declined inline commands. Falling back to text.")
            return False

    # qq-botpy can return None on timeout without raising an exception.
    if response is None:
        return False

    # An SDK reply bypasses event.send(). Suppress the host's default LLM reply.
    event.should_call_llm(True)
    return True
