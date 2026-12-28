"""Split long QQ replies using the adapter's escaped text budget."""

from html import escape

from astrbot.api.event import MessageChain
from astrbot.api.message_components import Plain

from .settings import QQ_V2_PLATFORMS

_V2_TEXT_LIMIT = 4096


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
