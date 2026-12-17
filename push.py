"""Schedule arXiv updates and prepare deliveries for subscribed sessions."""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable

from astrbot.api import logger
from astrbot.api.event import MessageChain
from astrbot.api.star import Context

from . import arxiv_client, formatter
from .history import SentHistory
from .paper_processor import PaperProcessor
from .send_options import PreparedPaper, ProcessedPaper, SendOptions

_CRON_JOB_NAME = "arxiv_daily_push"


def _time_to_cron(time_str: str) -> str:
    """将 HH:MM 格式的时间字符串转换为 cron 表达式。

    例如 '09:00' -> '0 9 * * *', '14:30' -> '30 14 * * *'
    """
    try:
        parts = time_str.strip().split(":")
        hour = int(parts[0])
        minute = int(parts[1]) if len(parts) > 1 else 0
        return f"{minute} {hour} * * *"
    except (ValueError, IndexError):
        logger.warning("无法解析推送时间 '%s'，使用默认 09:00。", time_str)
        return "0 9 * * *"


async def _cleanup_duplicate_jobs(context: Context) -> None:
    """删除数据库中同名的历史推送任务，避免出现多个未来任务。

    AstrBot 每次 add_basic_job 都会新增一行记录（不按名称去重）。
    若上次进程异常退出导致 terminate() 未执行，旧记录会遗留在
    数据库中，WebUI 的「未来任务」页面会将其全部列出。
    """
    try:
        jobs = await context.cron_manager.list_jobs("basic")
    except Exception:
        logger.exception("查询历史定时任务失败，跳过同名任务清理。")
        return

    for job in jobs:
        if job.name != _CRON_JOB_NAME:
            continue
        try:
            await context.cron_manager.delete_job(job.job_id)
            logger.info("已清理旧的 ArXiv 定时任务 %s。", job.job_id)
        except Exception:
            logger.exception("清理旧的 ArXiv 定时任务 %s 失败。", job.job_id)


async def register_job(
    context: Context, config: dict, handler: Callable[[], Awaitable[None]]
) -> str | None:
    """Replace earlier daily jobs for this plugin.

    Args:
        context: Host managing scheduled jobs.
        config: Push schedule and time zone.
        handler: Callback to run at the scheduled time.

    Returns:
        The new job ID, or None if registration failed.
    """
    await _cleanup_duplicate_jobs(context)
    push_time = config.get("push_time", "09:00")
    timezone = config.get("push_timezone", "Asia/Shanghai")
    cron_expr = _time_to_cron(push_time)

    try:
        job = await context.cron_manager.add_basic_job(
            name=_CRON_JOB_NAME,
            cron_expression=cron_expr,
            handler=handler,
            description=f"ArXiv 每日论文推送 ({push_time})",
            timezone=timezone,
            enabled=True,
            persistent=False,
        )
        logger.info(
            "ArXiv 定时推送已注册: %s (%s)",
            push_time,
            timezone,
        )
        return job.job_id
    except Exception:
        logger.exception("Failed to register the daily arXiv job.")
        return None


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
