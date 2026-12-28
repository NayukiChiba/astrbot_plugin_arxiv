"""Schedule arXiv updates and prepare deliveries for subscribed sessions."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import datetime

from apscheduler.triggers.cron import CronTrigger
from astrbot.api import logger
from astrbot.api.event import MessageChain
from astrbot.api.star import Context

from . import arxiv_client, formatter
from .history import SentHistory
from .paper_processor import PaperProcessor
from .send_options import PreparedPaper, ProcessedPaper, SendOptions


def daily_trigger(config: dict) -> CronTrigger:
    """Build the daily schedule.

    Args:
        config: Push time and IANA time zone from the active settings.

    Returns:
        Trigger for the configured hour and minute.
    """
    hour, _, minute = config.get("push_time", "09:00").strip().partition(":")
    return CronTrigger(
        hour=int(hour),
        minute=int(minute or 0),
        timezone=config.get("push_timezone", "Asia/Shanghai"),
    )


async def run_schedule(
    config: Callable[[], dict],
    changed: asyncio.Event,
    handler: Callable[[], Awaitable[None]],
) -> None:
    """Wait for the next local push time or for a schedule change.

    Args:
        config: Read the current push settings.
        changed: Signal to recalculate the next run without interrupting delivery.
        handler: Deliver the daily batch.
    """
    while True:
        changed.clear()
        try:
            trigger = daily_trigger(config())
            now = datetime.now(trigger.timezone)
            due = trigger.get_next_fire_time(None, now)
        except (ValueError, TypeError, KeyError, AttributeError):
            logger.exception("Invalid daily schedule. Waiting for updated settings.")
            await changed.wait()
            continue

        try:
            await asyncio.wait_for(changed.wait(), due.timestamp() - now.timestamp())
        except TimeoutError:
            try:
                await handler()
            except Exception:
                logger.exception("Scheduled arXiv delivery failed.")


async def session_results(
    target_sessions: list[str],
    history: SentHistory,
    arxiv: dict,
    processor: PaperProcessor,
    *,
    base_options: SendOptions,
    options_for_session: Callable[[str], SendOptions],
) -> AsyncIterator[tuple[str, SendOptions, list[ProcessedPaper]]]:
    """Prepare each unseen paper once and render it for every destination.

    Args:
        target_sessions: Configured destinations in delivery order.
        history: Live delivery history for per-session deduplication.
        arxiv: Paper categories, keywords and result limit.
        processor: Resources for this run.
        base_options: Global content switches used before per-bot formatting.
        options_for_session: Resolve current settings for a destination.

    Yields:
        A session ID, its effective options and successfully processed papers.
    """
    categories = arxiv.get("categories", ["cs.AI"])
    tags = arxiv.get("tags", [])
    max_results = arxiv.get("max_results", 1)
    timeout = processor.network.get("timeout_seconds", 30)
    try:
        papers = await arxiv_client.get_latest_papers(
            categories=categories,
            tags=tags,
            max_results=max_results,
            timeout=timeout,
        )
    except Exception:
        logger.exception("ArXiv 定时推送：获取论文失败。")
        return
    # 各会话未发论文的并集（去重按会话）
    union: dict[str, arxiv_client.ArxivPaper] = {}
    for session in target_sessions:
        for paper in papers:
            if not history.is_sent(session, paper.arxiv_id):
                union.setdefault(paper.arxiv_id, paper)
    if not union:
        logger.info("ArXiv 定时推送：所有会话均无新论文。")
        return
    # 平台无关产物仅处理一次，跨会话复用
    prepared_map: dict[str, PreparedPaper] = {}
    for arxiv_id, paper in union.items():
        try:
            prepared_map[arxiv_id] = await processor.prepare(paper, base_options)
        except Exception:
            logger.exception("准备论文 %s 失败，跳过。", arxiv_id)
    # Apply presentation overrides only after shared preparation.
    for session in target_sessions:
        unsent = [p for p in papers if not history.is_sent(session, p.arxiv_id)]
        if not unsent:
            continue
        options = options_for_session(session)
        results: list[ProcessedPaper] = []
        for i, paper in enumerate(unsent, 1):
            prepared = prepared_map.get(paper.arxiv_id)
            if not prepared:
                continue
            try:
                results.append(
                    await processor.format_prepared(prepared, options, index=i)
                )
            except Exception:
                logger.exception("格式化论文 %s 失败，跳过。", paper.arxiv_id)
        yield session, options, results


async def send_chains(
    context: Context, session: str, chains: list[MessageChain], options: SendOptions
) -> None:
    """Send a batch, keeping file attachments outside forwarded messages.

    Args:
        context: Host providing message delivery.
        session: Destination UMO.
        chains: Messages in presentation order.
        options: Effective settings for the destination bot.
    """
    if options.use_forward:
        forwardMsg, fileChains = formatter.build_forward_nodes(
            chains,
            bot_name=options.bot_name,
        )
        # 先发合并转发消息
        try:
            await context.send_message(session, forwardMsg)
        except Exception:
            logger.exception("ArXiv 合并转发消息发送失败。")
        # 再单独发送被提取出来的 File 链（PDF 附件）
        for fileChain in fileChains:
            try:
                await context.send_message(session, fileChain)
            except Exception:
                logger.exception("PDF 文件发送失败 (%s)。", session)
    else:
        for chain in chains:
            try:
                await context.send_message(session, chain)
            except Exception:
                logger.exception("论文消息发送失败 (%s)。", session)
