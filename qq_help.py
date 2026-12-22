"""QQ command buttons and editable Markdown commands for arXiv replies."""

from html import escape
from urllib.parse import quote

from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent, MessageChain
from astrbot.api.message_components import Json, Plain

from .settings import QQ_V2_PLATFORMS

# Match the V2 adapter's explicit Markdown and keyboard refusals.
_MARKDOWN_DENIED = {304036, 40034127}
_KEYBOARD_DENIED = {305007, 40034029}
_V2_TEXT_LIMIT = 4096

HELP_ROWS = (
    (("search", "搜索论文"), ("get", "按 ID 获取")),
    (("latest", "最新论文"), ("categories", "学科分类"), ("status", "插件状态")),
    (("add_session", "加入推送"), ("remove_session", "退出推送")),
)
NAVIGATION = ((("search", "搜索论文"), ("latest", "最新论文"), ("help", "主菜单")),)


def prepare_chains(
    chains: list[MessageChain], platform: str, *, markdown: bool
) -> list[MessageChain]:
    """Apply the selected V2 text format and split long abstracts before sending.

    Args:
        chains: Paper messages in delivery order.
        platform: AstrBot adapter type, independent of the configured bot ID.
        markdown: Whether the text was formatted as Markdown.

    Returns:
        Text chunks and unchanged media chains, or the original list for other adapters.
    """
    if platform not in QQ_V2_PLATFORMS:
        return chains

    result = []
    for chain in chains:
        if len(chain.chain) != 1 or not isinstance(chain.chain[0], Plain):
            result.append(chain)
            continue
        text = chain.chain[0].text
        start = 0
        while start < len(text):
            end = min(start + _V2_TEXT_LIMIT, len(text))
            # V2 escapes plain text before checking the character limit.
            if not markdown:
                size = 0
                for i in range(start, end):
                    size += len(escape(text[i], quote=False))
                    if size > _V2_TEXT_LIMIT:
                        end = i
                        break
            if end < len(text):
                boundary = max(
                    text.rfind(" ", start, end), text.rfind("\n", start, end)
                )
                if boundary > (start + end) // 2:
                    end = boundary + 1
            chunk = text[start:end]
            if chunk.strip():
                result.append(chain.derive([Plain(chunk)]).use_markdown(markdown))
            start = end
    return result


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
        seq: Reply number for botpy. V2 allocates its own sequence per source.

    Returns:
        True if QQ accepted a menu, False to use the ordinary text reply.
    """
    v2 = event.get_platform_name() in QQ_V2_PLATFORMS
    if v2:
        scene = event.route.scene
        if scene not in {"group", "c2c"}:
            return False
        private = scene == "c2c"
    else:
        from botpy.errors import ForbiddenError, ServerError
        from botpy.message import C2CMessage, GroupMessage

        source = getattr(event.message_obj, "raw_message", None)
        if not isinstance(source, (C2CMessage, GroupMessage)):
            return False
        private = isinstance(source, C2CMessage)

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
                        "enter": private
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
    card = {
        "msg_type": 2,
        "markdown": {"content": content},
        "keyboard": {"content": {"rows": rows}},
    }
    inline = "\n".join([content, *links])
    if v2:
        # A single Json component keeps the keyboard and text in one ledger entry.
        # Never issue another write if the outcome of the first is uncertain.
        for message in (
            MessageChain([Json(card)]),
            MessageChain([Plain(inline)]).use_markdown(True),
        ):
            try:
                await event.send(message)
            except RuntimeError as exc:
                if getattr(exc, "phase", None) != "rejected":
                    raise
                code = getattr(exc, "business_code", None)
                if code in _MARKDOWN_DENIED:
                    return False
                if code not in _KEYBOARD_DENIED:
                    raise
                if len(inline) > _V2_TEXT_LIMIT:
                    return False
            else:
                event.should_call_llm(True)
                return True
        return False

    try:
        response = await source.reply(msg_seq=seq, **card)
    except (ForbiddenError, ServerError):
        logger.info("QQ declined the custom keyboard. Trying inline commands.")
        try:
            response = await source.reply(
                msg_type=2,
                msg_seq=seq,
                markdown={"content": inline},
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
