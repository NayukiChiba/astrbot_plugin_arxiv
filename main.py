"""AstrBot ArXiv 论文推送插件。

支持定时推送、搜索、LLM 摘要翻译、PDF 处理、合并转发等。
"""

from __future__ import annotations

import asyncio
import base64
from pathlib import Path

from packaging.version import Version

from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import AstrMessageEvent, MessageChain, filter
from astrbot.api.message_components import File, Image, Plain
from astrbot.api.star import Context, Star, StarTools
from astrbot.core.config.default import VERSION
from astrbot.core.message.message_event_result import MessageEventResult
from astrbot.core.star.filter.command import GreedyStr

from . import (
    arxiv_client,
    formatter,
    image_render,
    llm_service,
    pdf_handler,
    qq_help,
    text_render,
)
from .arxiv_client import extractArxivId
from .history import SentHistory
from .paper_store import PaperStore
from .send_options import (
    PaperArtifacts,
    PreparedPaper,
    ProcessedPaper,
    SendOptions,
)

# 定时任务在 AstrBot 数据库中的唯一名称，用于去重
_CRON_JOB_NAME = "arxiv_daily_push"
_QQ_OFFICIAL_PLATFORMS = {
    "qq_official",
    "qq_official_webhook",
    "qqofficial",
    "qqofficial_webhook",
}


def _normalize_text_format(fmt: str) -> str:
    """规范化文本格式配置值。

    Args:
        fmt: 配置项 text_format 的值。

    Returns:
        "plain" 或 "markdown"，非法值回退为 "plain"。
    """
    return fmt if fmt in ("plain", "markdown") else "plain"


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


class ArxivPlugin(Star):
    """ArXiv 论文推送插件主类。"""

    def __init__(self, context: Context, config: AstrBotConfig) -> None:
        super().__init__(context)
        self.config = config
        self._data_dir: Path = Path()
        self._temp_dir: Path = Path()
        self._history: SentHistory | None = None
        self._paper_store: PaperStore | None = None
        self._cron_job_id: str = ""
        self._bestMirror: str = ""
        self._chat_lookup_lock = asyncio.Lock()

    # ── 便捷配置访问 ──────────────────────────────────────────

    @property
    def _arxiv_cfg(self) -> dict:
        """获取 arXiv 论文配置。"""
        return self.config.get("arxiv_config", {})

    @property
    def _send_cfg(self) -> dict:
        """获取发送内容配置。"""
        return self.config.get("send_config", {})

    @property
    def _push_cfg(self) -> dict:
        """获取定时推送配置。"""
        return self.config.get("push_config", {})

    @property
    def _storage_cfg(self) -> dict:
        """获取论文库存储配置。"""
        return self.config.get("storage_config", {})

    @property
    def _llm_cfg(self) -> dict:
        """获取 LLM 赋能配置。"""
        return self.config.get("llm_config", {})

    @property
    def _network_cfg(self) -> dict:
        return self.config.get("network_config", {})

    @property
    def _platform_cfg(self) -> dict:
        """Return presentation defaults and overrides."""
        return self.config.get("platform_config", {})

    @property
    def _paper_store_enabled(self) -> bool:
        """是否持久化存储已发送论文与 PDF（供 WebUI 浏览）。"""
        return self._storage_cfg.get("store_papers", True)

    def _platform_settings(self, platform_name: str, platform_id: str = "") -> dict:
        """Resolve defaults and overrides by bot ID, then enforce adapter limits."""
        settings = dict(self._platform_cfg.get("default", {}))
        for entry in self._platform_cfg.get("instances", []):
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

        if settings.get("text_format", "auto") == "auto":
            settings["text_format"] = (
                "markdown" if platform_name in _QQ_OFFICIAL_PLATFORMS else "plain"
            )
        if platform_name == "aiocqhttp":
            settings["text_format"] = "plain"
            settings.setdefault("use_forward", False)
        else:
            settings["use_forward"] = False
        return settings

    def _settings_for_event(self, event: AstrMessageEvent) -> dict:
        """获取事件所属平台实例的生效发送设置。"""
        return self._platform_settings(
            event.get_platform_name(),
            event.get_platform_id(),
        )

    def _settings_for_session(self, session: str, text_format: str = "auto") -> dict:
        """Resolve the instance and apply any permitted one-time text format."""
        name = self._resolve_platform_name(session) if session else ""
        settings = self._platform_settings(name, session.split(":", 1)[0])
        if name != "aiocqhttp" and text_format in ("plain", "markdown"):
            settings["text_format"] = text_format
        return settings

    def text_format_for_session(self, session: str, override: str = "auto") -> str:
        """Resolve the text format for a destination.

        Args:
            session: Target UMO.
            override: Optional single-send format, or auto to inherit.

        Returns:
            The effective format, always plain for aiocqhttp.
        """
        settings = self._settings_for_session(session, override)
        return _normalize_text_format(settings.get("text_format", "plain"))

    # ── 配置迁移 ─────────────────────────────────────────────

    def _migrate_config(self) -> None:
        """Move legacy values before initializing services.

        AstrBot removes unknown fields before loading the plugin. Hidden schema
        fields with null defaults distinguish absent keys from explicit False.
        """
        platform = self.config.setdefault("platform_config", {})
        defaults = platform.setdefault("default", {})
        send = self.config.setdefault("send_config", {})
        network = self.config.setdefault("network_config", {})
        moved = False
        for source, target, keys in (
            (self._arxiv_cfg, network, ("pdf_mirrors", "timeout_seconds")),
            (send, network, ("screenshot_dpi", "max_pdf_size_mb")),
            (self._llm_cfg, send, ("llm_summarize",)),
            (platform, defaults, ("send_as_image", "image_template")),
            (
                send,
                defaults,
                ("send_as_image", "image_template", "abstract_as_image", "text_format"),
            ),
            (send, platform.setdefault("aiocqhttp", {}), ("use_forward", "bot_name")),
            (
                send,
                self.config.setdefault("push_config", {}),
                (
                    "push_time",
                    "push_timezone",
                    "target_sessions",
                    "history_retention_days",
                ),
            ),
            (
                send,
                self.config.setdefault("storage_config", {}),
                ("store_papers", "paper_retention_days"),
            ),
        ):
            for key in keys:
                value = source.pop(key, None)
                if value is None or (key == "text_format" and value == "auto"):
                    continue
                target[key] = value
                moved = True

        if self._migrate_bot_settings(platform):
            moved = True

        # A remaining default.html belongs to the user, so keep its references.
        legacy = self._data_dir / "templates" / "default.html"
        if not legacy.exists() and not legacy.is_symlink():
            for layer in (defaults, *platform["instances"]):
                if layer.get("image_template") == "default":
                    layer["image_template"] = image_render.DEFAULT_TEMPLATE_NAME
                    moved = True

        if moved and hasattr(self.config, "save_config"):
            self.config.save_config()
            logger.info("Migrated arXiv plugin configuration.")

    def _migrate_bot_settings(self, platform: dict) -> bool:
        """Snapshot legacy adapter settings for existing bots, including offline bots."""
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
            old[key] = {
                k: v for k, v in layer.items() if v not in (None, "", "inherit")
            }
        if any(old.values()):
            defaults = platform["default"]
            if (
                defaults.get("text_format") == "plain"
                and old["qqofficial"].get("text_format") == "markdown"
            ):
                defaults["text_format"] = "auto"

            # Plugins can initialize before AstrBot starts the adapters.
            manager = getattr(self.context, "platform_manager", None)
            bots = {
                item["id"]: item["type"]
                for item in getattr(manager, "platforms_config", [])
                if item.get("id") and item.get("type")
            }
            for instance in getattr(manager, "platform_insts", []):
                meta = instance.meta()
                bots[meta.id] = meta.name
            for bot_id, name in bots.items():
                key = "qqofficial" if name in _QQ_OFFICIAL_PLATFORMS else name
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
        return bool(any(old.values()) or previous != platform["instances"])

    # ── 生命周期 ──────────────────────────────────────────────

    async def initialize(self) -> None:
        """插件初始化：迁移配置、加载历史、设置定时任务、测速选择最优镜像。"""
        # 初始化数据目录
        self._data_dir = StarTools.get_data_dir("astrbot_plugin_arxiv")
        self._temp_dir = self._data_dir / "temp"
        self._temp_dir.mkdir(parents=True, exist_ok=True)

        # 安装内置卡片模板到用户模板目录（不覆盖用户已有模板）
        image_render.install_builtin_templates(self._data_dir / "templates")
        self._migrate_config()

        # 初始化已发送历史
        retention = self._push_cfg.get("history_retention_days", 30)
        self._history = SentHistory(self._data_dir, retention_days=retention)

        # 初始化论文库（WebUI 浏览已发送论文与 PDF）。
        # 数据保存在 data/plugin_data/astrbot_plugin_arxiv/papers/ 下。
        paper_retention = self._storage_cfg.get("paper_retention_days", 7)
        self._paper_store = PaperStore(self._data_dir, retention_days=paper_retention)
        if self._paper_store_enabled:
            removed_papers = self._paper_store.cleanup_old()
            if removed_papers > 0:
                logger.info("已清理 %d 条过期的论文库记录。", removed_papers)
        else:
            # 关闭存储时清空已存储的论文与 PDF
            cleared = self._paper_store.clear_all()
            if cleared > 0:
                logger.info("论文存储已关闭，已清空 %d 条论文库记录。", cleared)

        # 清理过期记录
        removed = self._history.cleanup_old()
        if removed > 0:
            logger.info("已清理 %d 条过期的论文发送记录。", removed)

        # Earlier hosts have no plugin pages. Keep chat and scheduled delivery independent.
        if Version(VERSION) >= Version("4.24.1"):
            from .web_api import register_web_routes

            register_web_routes(self)

        # 测速选择最优 PDF 镜像站
        mirrors = self._network_cfg.get("pdf_mirrors", ["https://arxiv.org"])
        logger.info("正在测速 %d 个 PDF 镜像站...", len(mirrors))
        self._bestMirror = await pdf_handler.pickBestMirror(mirrors)

        # 注册定时任务
        await self._register_cron_job()

        logger.info("ArXiv 论文推送插件已初始化。")

    async def _cleanup_duplicate_jobs(self) -> None:
        """删除数据库中同名的历史推送任务，避免出现多个未来任务。

        AstrBot 每次 add_basic_job 都会新增一行记录（不按名称去重）。
        若上次进程异常退出导致 terminate() 未执行，旧记录会遗留在
        数据库中，WebUI 的「未来任务」页面会将其全部列出。
        """
        try:
            jobs = await self.context.cron_manager.list_jobs("basic")
        except Exception:
            logger.exception("查询历史定时任务失败，跳过同名任务清理。")
            return

        for job in jobs:
            if job.name != _CRON_JOB_NAME:
                continue
            try:
                await self.context.cron_manager.delete_job(job.job_id)
                logger.info("已清理旧的 ArXiv 定时任务 %s。", job.job_id)
            except Exception:
                logger.exception("清理旧的 ArXiv 定时任务 %s 失败。", job.job_id)

    async def _register_cron_job(self) -> None:
        """注册定时推送任务。

        注册前先清理同名历史任务，保证任何时刻全局只有一个推送任务。
        """
        await self._cleanup_duplicate_jobs()

        push_time = self._push_cfg.get("push_time", "09:00")
        timezone = self._push_cfg.get("push_timezone", "Asia/Shanghai")
        cron_expr = _time_to_cron(push_time)

        try:
            job = await self.context.cron_manager.add_basic_job(
                name=_CRON_JOB_NAME,
                cron_expression=cron_expr,
                handler=self._scheduled_push,
                description=f"ArXiv 每日论文推送 ({push_time})",
                timezone=timezone,
                enabled=True,
                persistent=False,
            )
            self._cron_job_id = job.job_id
            logger.info(
                "ArXiv 定时推送已注册: %s (%s)",
                push_time,
                timezone,
            )
        except Exception:
            logger.exception("注册 ArXiv 定时任务失败。")

    # ── 定时推送逻辑 ─────────────────────────────────────────────

    async def _scheduled_push(self) -> None:
        """定时推送入口：获取最新论文并发送到所有目标会话。

        论文的平台无关产物（LLM 翻译/总结、PDF 下载、截图）只处理一次，
        跨会话复用，避免多会话时重复调用 LLM 与重复下载 PDF；各会话按
        展示设置分别格式化并投递。
        """
        target_sessions: list[str] = self._push_cfg.get("target_sessions", [])
        if not target_sessions:
            logger.info("ArXiv 定时推送：未配置目标会话，跳过。")
            return
        if not self._history:
            return

        categories = self._arxiv_cfg.get("categories", ["cs.AI"])
        tags = self._arxiv_cfg.get("tags", [])
        max_results = self._arxiv_cfg.get("max_results", 1)
        timeout = self._network_cfg.get("timeout_seconds", 30)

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
                if not self._history.is_sent(session, paper.arxiv_id):
                    union.setdefault(paper.arxiv_id, paper)
        if not union:
            logger.info("ArXiv 定时推送：所有会话均无新论文。")
            return

        # 平台无关产物仅处理一次，跨会话复用
        base_options = SendOptions()
        prepared_map: dict[str, PreparedPaper] = {}
        for arxiv_id, paper in union.items():
            try:
                prepared_map[arxiv_id] = await self._prepare_paper(paper, base_options)
            except Exception:
                logger.exception("准备论文 %s 失败，跳过。", arxiv_id)

        # Apply presentation overrides only after shared preparation.
        for session in target_sessions:
            unsent = [
                p for p in papers if not self._history.is_sent(session, p.arxiv_id)
            ]
            if not unsent:
                continue
            options = self._send_options(self._settings_for_session(session))
            results: list[ProcessedPaper] = []
            for i, paper in enumerate(unsent, 1):
                prepared = prepared_map.get(paper.arxiv_id)
                if not prepared:
                    continue
                try:
                    results.append(
                        await self._format_prepared(prepared, options, index=i)
                    )
                except Exception:
                    logger.exception("格式化论文 %s 失败，跳过。", paper.arxiv_id)
            await self._deliver_results(session, results)

    async def _deliver_results(
        self,
        session: str,
        results: list[ProcessedPaper],
    ) -> None:
        """投递处理结果，并按成功处理的论文标记去重与记录论文库。

        处理失败的论文不在 results 中，因此不会占用去重记录（下次推送
        会重试），也不会产生缺产物的库记录。
        """
        if not results or not self._history:
            return
        chains = [chain for r in results for chain in r.chains]
        await self._deliver_chains(session, chains)

        self._history.mark_sent_batch(session, [r.paper.arxiv_id for r in results])
        for r in results:
            self._store_record(r.paper, session, r.artifacts)
        logger.info("ArXiv 推送至 %s：成功发送 %d 篇论文。", session, len(results))

    async def _send_papers_to_session(
        self,
        session: str,
        papers: list[arxiv_client.ArxivPaper],
    ) -> None:
        """向指定会话发送论文（完整处理 + 投递，自动去重）。"""
        if not self._history:
            return

        # 过滤已发送的论文
        unsent_papers = [
            p for p in papers if not self._history.is_sent(session, p.arxiv_id)
        ]
        if not unsent_papers:
            logger.info("ArXiv 推送至 %s：无新论文。", session)
            return

        # Resolve the target presentation before processing.
        options = self._send_options(self._settings_for_session(session))
        results = await self._process_papers(unsent_papers, options)
        await self._deliver_results(session, results)

    def _store_record(
        self,
        paper: arxiv_client.ArxivPaper,
        session: str,
        artifacts: PaperArtifacts,
    ) -> None:
        """把处理产物（截图/卡片）持久化到论文库并写入元数据（开启存储时）。

        Args:
            paper: 论文元数据。
            session: 目标会话 UMO。
            artifacts: 处理产物（本地文件路径与 LLM 结果文本）。
        """
        if not (self._paper_store and self._paper_store_enabled):
            return
        screenshot_file = (
            self._paper_store.save_screenshot(
                paper.arxiv_id, Path(artifacts.screenshot_path)
            )
            if artifacts.screenshot_path
            else ""
        )
        card_file = (
            self._paper_store.save_card(paper.arxiv_id, Path(artifacts.card_path))
            if artifacts.card_path
            else ""
        )
        self._paper_store.record(
            paper,
            session,
            screenshot_file=screenshot_file,
            card_file=card_file,
            abstract_zh=artifacts.abstract_zh,
            llm_summary=artifacts.llm_summary,
        )

    async def _deliver_chains(self, session: str, chains: list[MessageChain]) -> None:
        """按目标会话所属平台的配置（合并转发或逐条）发送消息链。"""
        platform_cfg = self._settings_for_session(session)
        use_forward = platform_cfg.get("use_forward", False)
        if use_forward:
            bot_name = platform_cfg.get("bot_name", "ArXiv Bot")
            forwardMsg, fileChains = formatter.build_forward_nodes(
                chains,
                bot_name=bot_name,
            )
            # 先发合并转发消息
            try:
                await self.context.send_message(session, forwardMsg)
            except Exception:
                logger.exception("ArXiv 合并转发消息发送失败。")
            # 再单独发送被提取出来的 File 链（PDF 附件）
            for fileChain in fileChains:
                try:
                    await self.context.send_message(session, fileChain)
                except Exception:
                    logger.exception("PDF 文件发送失败 (%s)。", session)
        else:
            for chain in chains:
                try:
                    await self.context.send_message(session, chain)
                except Exception:
                    logger.exception("论文消息发送失败 (%s)。", session)

    @staticmethod
    def _make_result(chain: MessageChain) -> MessageEventResult:
        """创建一个强制关闭 t2i 的 MessageEventResult。"""
        mer = MessageEventResult()
        mer.chain = chain.chain
        mer.use_t2i_ = False
        return mer

    def _resolve_platform_name(self, umo: str) -> str:
        """从 UMO 解析平台类型名（如 aiocqhttp、qq_official_webhook）。

        UMO 第一段是平台实例 ID（可被用户改名），优先通过
        context.get_platform_inst 反查平台类型；反查失败时直接返回该 ID。
        """
        platform_id = umo.split(":", 1)[0]
        try:
            inst = self.context.get_platform_inst(platform_id)
            name = inst.meta().name if inst else ""
            if name:
                return name
        except Exception:
            logger.debug("反查平台类型失败: %s", platform_id)
        return platform_id

    @staticmethod
    def _send_options(settings: dict) -> SendOptions:
        """Resolve display options once for a target platform or instance."""
        return SendOptions(
            text_format=_normalize_text_format(settings.get("text_format", "plain")),
            send_as_image=settings.get("send_as_image", False),
            image_template=settings.get("image_template")
            or image_render.DEFAULT_TEMPLATE_NAME,
            abstract_as_image=settings.get("abstract_as_image", False),
        )

    def list_card_templates(self) -> list[str]:
        """列出可用的卡片模板名（用户目录与内置目录的并集）。"""
        names: set[str] = set()
        for directory in (
            self._data_dir / "templates",
            image_render.BUILTIN_TEMPLATE_DIR,
        ):
            if directory.is_dir():
                names.update(p.stem for p in directory.glob("*.html"))
        return sorted(names)

    async def _process_papers(
        self,
        papers: list[arxiv_client.ArxivPaper],
        options: SendOptions,
    ) -> list[ProcessedPaper]:
        """处理论文列表，返回成功处理的论文（消息链 + 产物）。

        单篇失败仅记录日志并跳过，不影响其余论文。

        Args:
            papers: 论文列表。
            options: 发送覆盖选项。

        Returns:
            成功处理的论文列表，每项含消息链与处理产物。
        """
        logger.info("开始处理 %d 篇论文。", len(papers))
        results: list[ProcessedPaper] = []

        for i, paper in enumerate(papers, 1):
            try:
                logger.info("处理论文 [%d/%d]: %s", i, len(papers), paper.title)
                chains, artifacts = await self._process_single_paper(
                    paper, index=i, options=options
                )
                results.append(
                    ProcessedPaper(paper=paper, chains=chains, artifacts=artifacts)
                )
                logger.info(
                    "论文 %s 处理完成，生成 %d 条消息。",
                    paper.arxiv_id,
                    len(chains),
                )
            except Exception:
                logger.exception("处理论文 %s 失败，跳过。", paper.arxiv_id)

        logger.info("论文处理完毕，成功 %d/%d 篇。", len(results), len(papers))
        return results

    async def _process_single_paper(
        self,
        paper: arxiv_client.ArxivPaper,
        *,
        index: int = 0,
        options: SendOptions,
    ) -> tuple[list[MessageChain], PaperArtifacts]:
        """处理单篇论文：翻译摘要、下载 PDF、截图、总结、渲染输出。

        等价于 ``_prepare_paper``（平台无关产物）+ ``_format_prepared``
        （按选项格式化），供单篇处理（/arxiv get、WebUI 手动发送）使用。

        Returns:
            (消息链列表, 处理产物)。产物含截图/卡片本地路径与 LLM 结果文本。
        """
        prepared = await self._prepare_paper(paper, options)
        processed = await self._format_prepared(prepared, options, index=index)
        return processed.chains, processed.artifacts

    async def _prepare_paper(
        self,
        paper: arxiv_client.ArxivPaper,
        options: SendOptions,
    ) -> PreparedPaper:
        """准备论文的平台无关产物（LLM 翻译、PDF、截图、总结）。

        这些操作（尤其 LLM 调用与 PDF 下载）成本最高且与目标平台无关，
        多会话推送时只执行一次，各会话再用 ``_format_prepared`` 按需格式化。

        Args:
            paper: 论文元数据。
            options: 发送覆盖选项，值为 None 的字段跟随配置。

        Returns:
            平台无关产物，供 ``_format_prepared`` 使用。
        """
        logger.info("[%s] 开始处理: %s", paper.arxiv_id, paper.title)
        abstract_text = ""
        summary_text = ""
        screenshot_path = ""
        pdf_path_str = ""
        # 覆盖参数为 None 时跟随配置，否则使用调用方覆盖值（WebUI 测试用）
        attach_pdf = options.attach_pdf
        if attach_pdf is None:
            attach_pdf = self._send_cfg.get("attach_pdf", True)
        screenshot_pdf = options.screenshot_pdf
        if screenshot_pdf is None:
            screenshot_pdf = self._send_cfg.get("screenshot_pdf", True)
        send_abstract = options.send_abstract
        if send_abstract is None:
            send_abstract = self._send_cfg.get("send_abstract", True)

        timeout = self._network_cfg.get("timeout_seconds", 30)
        max_pdf_size = self._network_cfg.get("max_pdf_size_mb", 20)

        # 摘要处理
        abstract_zh = ""
        if send_abstract:
            abstract_mode = self._llm_cfg.get("abstract_mode", "original")
            if abstract_mode == "llm_chinese" and paper.abstract:
                provider_id = self._llm_cfg.get("translate_provider_id", "")
                logger.info("[%s] 使用 LLM 翻译摘要...", paper.arxiv_id)
                abstract_text = await llm_service.translate_abstract(
                    self.context,
                    paper.abstract,
                    provider_id=provider_id,
                )
                # 翻译成功（返回值与原文不同）时记入论文库，供 WebUI 展示
                if abstract_text != paper.abstract:
                    abstract_zh = abstract_text
                logger.info("[%s] 摘要翻译完成。", paper.arxiv_id)
            else:
                abstract_text = paper.abstract

        # 是否需要下载 PDF（截图、附件、LLM 总结都需要 PDF）
        summarize = self._send_cfg.get("llm_summarize", False)
        need_pdf = screenshot_pdf or attach_pdf or summarize

        downloaded_pdf: Path | None = None
        pdf_skip_reason: str = ""
        if need_pdf and paper.pdf_url:
            logger.info("[%s] 下载 PDF: %s", paper.arxiv_id, paper.pdf_url)
            # 开启存储时 PDF 下载到论文库目录持久化保存，供 WebUI 在线查看；
            # 关闭时下载到临时目录，随插件卸载清理
            download_dir = (
                self._paper_store.papers_dir
                if self._paper_store and self._paper_store_enabled
                else self._temp_dir
            )
            try:
                downloaded_pdf = await pdf_handler.download_pdf(
                    paper.pdf_url,
                    download_dir,
                    timeout=timeout,
                    max_size_mb=max_pdf_size,
                    best_mirror=self._bestMirror,
                )
            except pdf_handler.PdfSizeExceededError as e:
                logger.warning("[%s] %s", paper.arxiv_id, e)
                pdf_skip_reason = f"⚠️ PDF 大小超出限制（{max_pdf_size} MB），跳过下载。"
            if downloaded_pdf:
                logger.info("[%s] PDF 下载成功: %s", paper.arxiv_id, downloaded_pdf)
            elif not pdf_skip_reason:
                logger.warning("[%s] PDF 下载失败。", paper.arxiv_id)
                pdf_skip_reason = "⚠️ PDF 下载失败（网络超时或服务器错误），已跳过。"

        # PDF 首页截图（screenshot_pdf 或 LLM 总结开启时需要）
        need_screenshot = screenshot_pdf or summarize
        if downloaded_pdf and need_screenshot:
            dpi = self._network_cfg.get("screenshot_dpi", 150)
            screenshot = pdf_handler.screenshot_first_page(
                downloaded_pdf,
                self._temp_dir,
                dpi=dpi,
            )
            if screenshot:
                screenshot_path = str(screenshot)
                logger.info("[%s] PDF 首页截图成功。", paper.arxiv_id)
            else:
                logger.warning("[%s] PDF 首页截图失败。", paper.arxiv_id)

        # LLM 总结（优先使用视觉模型 + PDF 截图）
        if downloaded_pdf and summarize:
            provider_id = self._llm_cfg.get("summarize_provider_id", "")
            custom_prompt = self._llm_cfg.get("llm_summary_prompt", "")

            if screenshot_path:
                summary_text = await llm_service.summarize_paper_vision(
                    self.context,
                    screenshot_path,
                    provider_id=provider_id,
                    custom_prompt=custom_prompt,
                )
            else:
                # 截图失败时回退文本模式
                pdf_text = pdf_handler.extract_text(downloaded_pdf)
                if pdf_text:
                    summary_text = await llm_service.summarize_paper(
                        self.context,
                        pdf_text,
                        provider_id=provider_id,
                        custom_prompt=custom_prompt,
                    )

        # PDF 附件
        if downloaded_pdf and attach_pdf:
            pdf_path_str = str(downloaded_pdf)

        return PreparedPaper(
            paper=paper,
            abstract_text=abstract_text,
            abstract_zh=abstract_zh,
            summary_text=summary_text,
            screenshot_path=screenshot_path if screenshot_pdf else "",
            pdf_path_str=pdf_path_str,
            pdf_skip_reason=pdf_skip_reason,
        )

    async def _format_prepared(
        self,
        prepared: PreparedPaper,
        options: SendOptions,
        *,
        index: int = 0,
    ) -> ProcessedPaper:
        """把平台无关产物格式化为消息链（按图或文本），返回处理结果。

        Args:
            prepared: ``_prepare_paper`` 的产物。
            options: 发送覆盖选项，值为 None 的字段跟随配置。
            index: 论文序号（0 表示无序号）。

        Returns:
            处理结果（消息链 + 产物）。
        """
        paper = prepared.paper
        send_abstract = options.send_abstract
        if send_abstract is None:
            send_abstract = self._send_cfg.get("send_abstract", True)
        text_format = options.text_format

        artifacts = PaperArtifacts(
            screenshot_path=prepared.screenshot_path,
            abstract_zh=prepared.abstract_zh,
            llm_summary=prepared.summary_text,
        )

        # 按图发送：整篇论文渲染为一张卡片图片
        if options.send_as_image:
            image_chains, card_path = await self._build_image_paper_chains(
                paper,
                index=index,
                abstract_text=prepared.abstract_text if send_abstract else "",
                summary_text=prepared.summary_text,
                screenshot_path=prepared.screenshot_path,
                pdf_path=prepared.pdf_path_str,
                extra_message=prepared.pdf_skip_reason,
                image_template=options.image_template,
            )
            if image_chains is not None:
                artifacts.card_path = card_path
                return ProcessedPaper(paper, image_chains, artifacts)
            logger.warning("[%s] 按图发送渲染失败，回退为文本模式。", paper.arxiv_id)

        # Render only for text targets that request a separate abstract image.
        abstract_image = ""
        if send_abstract and prepared.abstract_text and options.abstract_as_image:
            if prepared.abstract_image_path is None:
                name = f"abstract_{paper.arxiv_id.replace('/', '_')}.png"
                rendered = text_render.render_abstract_image(
                    prepared.abstract_text, self._temp_dir / name
                )
                prepared.abstract_image_path = str(rendered) if rendered else ""
            abstract_image = prepared.abstract_image_path

        chains = formatter.build_paper_chains(
            paper,
            index=index,
            show_abstract=send_abstract,
            abstract_text=prepared.abstract_text,
            summary_text=prepared.summary_text,
            screenshot_path=prepared.screenshot_path,
            pdf_path=prepared.pdf_path_str,
            abstract_image_path=abstract_image,
            extra_message=prepared.pdf_skip_reason,
            markdown=text_format == "markdown",
        )
        return ProcessedPaper(paper, chains, artifacts)

    async def _build_image_paper_chains(
        self,
        paper: arxiv_client.ArxivPaper,
        *,
        index: int = 0,
        abstract_text: str = "",
        summary_text: str = "",
        screenshot_path: str = "",
        pdf_path: str = "",
        extra_message: str = "",
        image_template: str | None = None,
    ) -> tuple[list[MessageChain] | None, str]:
        """将整篇论文渲染为一张卡片图片（按图发送模式）。

        元信息、摘要与 AI 总结合并渲染为一张 HTML 卡片图片；
        PDF 首页截图以 Base64 内嵌进卡片；PDF 附件仍单独发送。

        Args:
            image_template: 覆盖卡片模板名，None 时跟随平台配置。

        Returns:
            (消息链列表, 卡片图片本地路径)；渲染失败时返回 (None, "")，
            由调用方回退为文本模式。
        """
        screenshot_b64 = ""
        if screenshot_path:
            try:
                screenshot_b64 = base64.b64encode(
                    Path(screenshot_path).read_bytes()
                ).decode("ascii")
            except OSError:
                logger.warning(
                    "[%s] 读取 PDF 截图失败，卡片中不含截图。", paper.arxiv_id
                )

        data = image_render.build_paper_template_data(
            paper,
            index=index,
            abstract_text=abstract_text,
            summary_text=summary_text,
            screenshot_b64=screenshot_b64,
            extra_message=extra_message,
        )
        template_name = (
            image_template
            or self._platform_cfg.get("default", {}).get("image_template")
            or image_render.DEFAULT_TEMPLATE_NAME
        )
        try:
            template_str = image_render.load_template(
                self._data_dir / "templates",
                template_name,
            )
            rendered_path = await self.html_render(
                template_str,
                data,
                return_url=False,
                options={"full_page": True, "type": "jpeg", "quality": 90},
            )
        except Exception:
            logger.exception("[%s] 论文卡片渲染失败。", paper.arxiv_id)
            return None, ""

        img_chain = MessageChain()
        img_chain.chain.append(Image.fromFileSystem(str(rendered_path)))
        chains = [img_chain]

        # PDF 附件无法并入图片，单独发送
        if pdf_path:
            pdf_chain = MessageChain()
            pdf_name = f"{paper.arxiv_id.replace('/', '_')}.pdf"
            pdf_chain.chain.append(File(name=pdf_name, file=pdf_path))
            chains.append(pdf_chain)

        return chains, str(rendered_path)

    async def _reply_with_results(
        self, event: AstrMessageEvent, papers: list[arxiv_client.ArxivPaper]
    ):
        """Keep the result action paired with its paper, including image cards."""
        settings = self._settings_for_event(event)
        options = self._send_options(settings)
        buttons = self._use_qq_buttons(event, settings)
        forward = []
        for index, paper in enumerate(papers, 1):
            chains = await self._build_info_chains(paper, index, options)
            first = chains[0].chain[0]
            command = f"get {paper.arxiv_id}"
            if not buttons:
                if isinstance(first, Plain):
                    first.text += f"\n\n💡 使用 /arxiv {command} 获取完整内容（含 PDF）"
                if settings.get("use_forward"):
                    forward.extend(chains)
                else:
                    for chain in chains:
                        yield self._make_result(chain)
                continue

            is_card = isinstance(first, Image)
            if is_card:
                yield self._make_result(chains[0])
            text = f"论文 {index} · {paper.arxiv_id}" if is_card else first.text
            label = "获取 PDF" if self._send_cfg.get("attach_pdf", True) else "获取详情"
            actions = (((command, label), ("search", "继续搜索"), ("help", "主菜单")),)
            if not await qq_help.send_menu(event, text, actions, seq=index):
                yield event.plain_result(f"{text}\n\n💡 /arxiv {command}").use_t2i(
                    False
                )
            for chain in chains[1:]:
                yield self._make_result(chain)

        if forward:
            message, files = formatter.build_forward_nodes(
                forward, bot_name=settings.get("bot_name", "ArXiv Bot")
            )
            yield self._make_result(message)
            for chain in files:
                yield self._make_result(chain)

    def _use_qq_buttons(self, event: AstrMessageEvent, settings: dict) -> bool:
        return (
            event.get_platform_name() in _QQ_OFFICIAL_PLATFORMS
            and settings.get("text_format", "markdown") == "markdown"
        )

    async def _build_info_chains(
        self, paper: arxiv_client.ArxivPaper, index: int, options: SendOptions
    ) -> list[MessageChain]:
        """Build one result card or a text result with an optional abstract image."""
        chains: list[MessageChain] = []
        send_abstract = self._send_cfg.get("send_abstract", True)
        send_as_image = options.send_as_image
        abstract_as_image = options.abstract_as_image and not send_as_image
        abstract_mode = self._llm_cfg.get("abstract_mode", "original")
        translate_provider_id = self._llm_cfg.get("translate_provider_id", "")
        markdown = options.text_format == "markdown"

        abstract_text = paper.abstract
        if send_abstract and abstract_mode == "llm_chinese" and paper.abstract:
            logger.info("[%s] 使用 LLM 翻译摘要...", paper.arxiv_id)
            abstract_text = await llm_service.translate_abstract(
                self.context,
                paper.abstract,
                provider_id=translate_provider_id,
            )

        if send_as_image:
            image_chains, _card_path = await self._build_image_paper_chains(
                paper,
                index=index,
                abstract_text=abstract_text if send_abstract else "",
                image_template=options.image_template,
            )
            if image_chains is not None:
                return image_chains
            logger.warning("[%s] 按图发送渲染失败，回退为文本模式。", paper.arxiv_id)

        show_in_text = send_abstract and not abstract_as_image
        info_chain = MessageChain()
        text = formatter.format_paper_text(
            paper,
            index=index,
            show_abstract=show_in_text,
            abstract_text=abstract_text,
            markdown=markdown,
        )
        info_chain.chain.append(Plain(text))
        chains.append(info_chain)

        if send_abstract and abstract_as_image and abstract_text:
            img_name = f"abstract_{paper.arxiv_id.replace('/', '_')}.png"
            img_path = self._temp_dir / img_name
            rendered = text_render.render_abstract_image(abstract_text, img_path)
            if rendered:
                img_chain = MessageChain()
                img_chain.chain.append(Image.fromFileSystem(str(rendered)))
                chains.append(img_chain)
            else:
                fallback_chain = MessageChain()
                heading = "### 📝 摘要\n\n" if markdown else "📝 摘要:\n"
                fallback_chain.chain.append(Plain(f"{heading}{abstract_text}"))
                chains.append(fallback_chain)

        return chains

    # ── 指令处理 ──────────────────────────────────────────────

    @filter.command_group("arxiv")
    def arxiv_group(self):
        """ArXiv 论文相关指令组。"""

    @arxiv_group.command("help")
    async def cmd_help(self, event: AstrMessageEvent):
        """显示帮助信息。"""
        official = event.get_platform_name() in _QQ_OFFICIAL_PLATFORMS
        if official and self._use_qq_buttons(event, self._settings_for_event(event)):
            content = (
                "## arXiv 论文助手\n"
                "搜索时补充关键词，获取时补充论文 ID 或链接。\n"
                "加入或退出推送前，请确认当前会话。"
            )
            if await qq_help.send_menu(event, content, qq_help.HELP_ROWS):
                return

        lines = [
            "📖 ArXiv 插件帮助",
            "在「论文获取」开启自动获取后，直接发送 arXiv 论文链接即可，无需 @。",
            "",
            "可用指令：",
            "  /arxiv help — 显示本帮助信息",
            "  /arxiv search <关键词> [数量] — 搜索论文（仅显示摘要信息，数量默认取配置值）",
            "  /arxiv get <arxiv_id|url> — 获取指定论文完整内容（含 PDF/截图），支持 ID 或链接",
            "  /arxiv latest — 获取最新论文（按配置的分类）",
            "  /arxiv categories — 列出常用学科分类",
            "  /arxiv status — 查看插件当前配置和状态",
            "  /arxiv add_session — 将当前会话加入定时推送列表",
            "  /arxiv remove_session — 将当前会话移出推送列表",
        ]
        help_result = event.plain_result("\n".join(lines))
        if official:
            help_result.use_t2i(False)
            help_result.use_markdown_ = False
        yield help_result

    @arxiv_group.command("search")
    async def cmd_search(
        self, event: AstrMessageEvent, query: GreedyStr = GreedyStr("")
    ):
        """搜索 arXiv 论文（仅显示信息，不下载 PDF）。用法: /arxiv search <关键词> [数量]"""
        if not query.strip():
            yield event.plain_result(
                "❌ 请提供搜索关键词。用法: /arxiv search <关键词> [数量]\n"
                "例如: /arxiv search attention mechanism 3"
            )
            return

        query = query.strip()

        # 从末尾解析可选的结果数量参数，如 "attention mechanism 3"
        default_max = self._arxiv_cfg.get("max_results", 1)
        max_results = default_max
        parts = query.rsplit(maxsplit=1)
        if len(parts) == 2 and parts[-1].isdigit():
            num = int(parts[-1])
            if 1 <= num <= 20:
                max_results = num
                query = parts[0]

        logger.info("收到搜索请求: '%s'，数量: %d", query, max_results)

        timeout = self._network_cfg.get("timeout_seconds", 30)

        try:
            papers = await arxiv_client.search_papers(
                query,
                max_results=max_results,
                timeout=timeout,
            )
        except TimeoutError:
            logger.exception("ArXiv 搜索 '%s' 超时。", query)
            yield event.plain_result("❌ 请求超时，请检查网络连接后重试。")
            return
        except Exception:
            logger.exception("ArXiv 搜索 '%s' 失败。", query)
            yield event.plain_result("❌ 搜索失败，请稍后重试。")
            return

        logger.info("搜索 '%s' 返回 %d 篇论文。", query, len(papers))

        if not papers:
            yield event.plain_result("📭 未找到匹配的论文。")
            return

        # search 只推信息，不走 PDF 流程
        async for result in self._reply_with_results(event, papers):
            yield result
        logger.info("搜索 '%s' 结果已发送。", query)

    @filter.event_message_type(
        filter.EventMessageType.GROUP_MESSAGE | filter.EventMessageType.PRIVATE_MESSAGE
    )
    @filter.regex(arxiv_client.ARXIV_LINK.pattern)
    async def on_arxiv_link(self, event: AstrMessageEvent):
        """Automatically reply to paper links shared in a group or private chat.

        Args:
            event: The incoming chat message.

        Yields:
            The same paper results as an explicit lookup, in link order.
        """
        if not self._arxiv_cfg.get("auto_fetch_links", True):
            return
        sender = event.get_sender_id()
        if sender and sender == str(event.get_self_id()):
            return
        # AstrBot has already resolved commands, including aliases and custom
        # wake prefixes, before invoking any of the matching handlers.
        if event.get_extra("handlers_parsed_params"):
            return

        # Two bots in the same group must not keep expanding each other's replies.
        text = event.get_message_str().strip()
        if text.removeprefix("## ").startswith(formatter.PAPER_HEADER):
            return
        ids = arxiv_client.ARXIV_LINK.findall(text)
        for arxiv_id in dict.fromkeys(ids):
            async for result in self._reply_with_paper(event, arxiv_id):
                yield result

    @arxiv_group.command("get")
    async def cmd_get(
        self, event: AstrMessageEvent, arxiv_id: GreedyStr = GreedyStr("")
    ):
        """通过 arXiv ID 或链接获取单篇论文完整内容（含 PDF/截图/摘要）。

        用法: /arxiv get 2501.12345
              /arxiv get https://arxiv.org/abs/2501.12345
        """
        arxiv_id = arxiv_id.strip()
        if not arxiv_id:
            yield event.plain_result(
                "❌ 请提供论文 ID 或链接。用法: /arxiv get <arxiv_id|url>\n"
                "例如: /arxiv get 2501.12345\n"
                "      /arxiv get https://arxiv.org/abs/2501.12345"
            )
            return

        arxiv_id = extractArxivId(arxiv_id)
        yield event.plain_result(f"🔍 开始获取 {arxiv_id}，请稍候...")
        async for result in self._reply_with_paper(event, arxiv_id):
            yield result

    async def _reply_with_paper(self, event: AstrMessageEvent, arxiv_id: str):
        """Use the same fetch, formatting and delivery settings for both entry points."""
        timeout = self._network_cfg.get("timeout_seconds", 30)
        try:
            # The client waits after each request. Keep this interval effective
            # across simultaneous chats without locking PDF or model processing.
            async with self._chat_lookup_lock:
                paper = await arxiv_client.get_paper_by_id(arxiv_id, timeout=timeout)
        except TimeoutError:
            logger.exception("Timed out fetching paper %s", arxiv_id)
            yield event.plain_result(f"❌ 获取 {arxiv_id} 超时，请稍后重试。")
            return
        except Exception:
            logger.exception("Failed to fetch paper %s", arxiv_id)
            yield event.plain_result(f"❌ 获取 {arxiv_id} 失败，请稍后重试。")
            return

        if paper is None:
            yield event.plain_result(
                f"📭 未找到 ID 为 {arxiv_id} 的论文，请确认 ID 是否正确。"
            )
            return

        logger.info("获取论文成功: %s", paper.title)

        platform_cfg = self._settings_for_event(event)
        options = self._send_options(platform_cfg)
        results = await self._process_papers([paper], options)
        chains = [chain for r in results for chain in r.chains]
        if not chains:
            yield event.plain_result("📭 处理论文时出错。")
            return

        if platform_cfg.get("use_forward", False):
            bot_name = platform_cfg.get("bot_name", "ArXiv Bot")
            forwardMsg, fileChains = formatter.build_forward_nodes(
                chains, bot_name=bot_name
            )
            yield self._make_result(forwardMsg)
            for fileChain in fileChains:
                yield self._make_result(fileChain)
        else:
            for chain in chains:
                yield self._make_result(chain)
        logger.info("论文 '%s' 已发送。", arxiv_id)

    @arxiv_group.command("latest")
    async def cmd_latest(self, event: AstrMessageEvent):
        """手动获取最新论文。用法: /arxiv latest"""
        categories = self._arxiv_cfg.get("categories", ["cs.AI"])
        tags = self._arxiv_cfg.get("tags", [])
        max_results = self._arxiv_cfg.get("max_results", 1)
        timeout = self._network_cfg.get("timeout_seconds", 30)

        logger.info("收到 latest 请求，分类: %s", categories)

        try:
            papers = await arxiv_client.get_latest_papers(
                categories=categories,
                tags=tags,
                max_results=max_results,
                timeout=timeout,
            )
        except TimeoutError:
            logger.exception("ArXiv 获取最新论文超时。")
            yield event.plain_result("❌ 请求超时，请检查网络连接后重试。")
            return
        except Exception:
            logger.exception("ArXiv 获取最新论文失败。")
            yield event.plain_result("❌ 获取最新论文失败，请稍后重试。")
            return

        logger.info("latest 返回 %d 篇论文。", len(papers))

        if not papers:
            yield event.plain_result("📭 当前分类下没有找到论文。")
            return

        # latest 只展示论文信息，不下载 PDF（PDF 仅通过 /arxiv get 获取）
        async for result in self._reply_with_results(event, papers):
            yield result
        logger.info("latest 结果已发送。")

    @arxiv_group.command("categories")
    async def cmd_categories(self, event: AstrMessageEvent):
        """列出所有支持的 arXiv 学科分类。"""
        msg = formatter.build_categories_chain()
        if self._use_qq_buttons(event, self._settings_for_event(event)):
            if await qq_help.send_menu(event, msg.chain[0].text, qq_help.NAVIGATION):
                return
        yield self._make_result(msg)

    @arxiv_group.command("status")
    async def cmd_status(self, event: AstrMessageEvent):
        """显示插件当前配置和状态。"""
        categories = self._arxiv_cfg.get("categories", [])
        tags = self._arxiv_cfg.get("tags", [])
        push_time = self._push_cfg.get("push_time", "09:00")
        timezone = self._push_cfg.get("push_timezone", "Asia/Shanghai")
        targets = self._push_cfg.get("target_sessions", [])
        platform_cfg = self._settings_for_event(event)
        use_forward = platform_cfg.get("use_forward", False)
        abstract_mode = self._llm_cfg.get("abstract_mode", "original")
        max_results = self._arxiv_cfg.get("max_results", 1)

        mode_display = "合并转发" if use_forward else "逐条发送"
        abstract_display = "原文" if abstract_mode == "original" else "LLM 中文翻译"
        text_format_display = platform_cfg.get("text_format", "plain")

        lines = [
            "📊 ArXiv 插件状态",
            "",
            f"📚 学科分类: {', '.join(categories) or '未配置'}",
            f"🏷️ 关键词: {', '.join(tags) or '无'}",
            f"📄 每次推送: {max_results} 篇",
            f"🔗 自动获取 arXiv 链接: {'开启' if self._arxiv_cfg.get('auto_fetch_links', True) else '关闭'}",
            f"⏰ 推送时间: {push_time} ({timezone})",
            f"🎯 目标会话: {len(targets)} 个",
            f"🆔 机器人 ID: {event.get_platform_id()}",
            f"📨 发送模式: {mode_display}（当前机器人）",
            f"🔤 文本格式: {text_format_display}（当前机器人）",
            f"🌅 按图发送: {'开启' if platform_cfg.get('send_as_image') else '关闭'}",
            f"📝 摘要模式: {abstract_display}",
            f"🖼️ PDF 截图: {'开启' if self._send_cfg.get('screenshot_pdf') else '关闭'}",
            f"📎 附带 PDF: {'开启' if self._send_cfg.get('attach_pdf') else '关闭'}",
            f"🤖 LLM 总结: {'开启' if self._send_cfg.get('llm_summarize') else '关闭'}",
        ]

        text = "\n".join(lines)
        if self._use_qq_buttons(event, platform_cfg):
            if await qq_help.send_menu(event, text, qq_help.NAVIGATION):
                return
        yield event.plain_result(text)

    @arxiv_group.command("add_session")
    async def cmd_add_session(self, event: AstrMessageEvent):
        """将当前会话添加为推送目标。用法: /arxiv add_session"""
        umo = event.unified_msg_origin

        push_cfg = self.config.get("push_config", {})
        targets: list[str] = list(push_cfg.get("target_sessions", []))
        if umo in targets:
            yield event.plain_result("ℹ️ 当前会话已在推送列表中。")
            return

        targets.append(umo)
        push_cfg["target_sessions"] = targets
        self.config["push_config"] = push_cfg
        self.config.save_config()

        yield event.plain_result(f"✅ 已添加当前会话到推送列表。\n会话标识: {umo}")

    @arxiv_group.command("remove_session")
    async def cmd_remove_session(self, event: AstrMessageEvent):
        """将当前会话从推送目标中移除。用法: /arxiv remove_session"""
        umo = event.unified_msg_origin

        push_cfg = self.config.get("push_config", {})
        targets: list[str] = list(push_cfg.get("target_sessions", []))
        if umo not in targets:
            yield event.plain_result("ℹ️ 当前会话不在推送列表中。")
            return

        targets.remove(umo)
        push_cfg["target_sessions"] = targets
        self.config["push_config"] = push_cfg
        self.config.save_config()

        yield event.plain_result("✅ 已从推送列表中移除当前会话。")

    async def terminate(self) -> None:
        """插件卸载时清理定时任务和临时文件。"""
        if self._cron_job_id:
            try:
                await self.context.cron_manager.delete_job(self._cron_job_id)
                logger.info("ArXiv 定时任务已清理。")
            except Exception:
                logger.exception("清理 ArXiv 定时任务失败。")

        # 清理临时文件
        if self._temp_dir.exists():
            import shutil

            try:
                shutil.rmtree(self._temp_dir, ignore_errors=True)
            except Exception:
                pass
