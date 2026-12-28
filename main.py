"""AstrBot ArXiv 论文推送插件。

支持定时推送、搜索、LLM 摘要翻译、PDF 处理、合并转发等。
"""

from __future__ import annotations

import asyncio
import re
import shutil
from contextlib import suppress
from copy import deepcopy
from pathlib import Path

from astrbot_plugin import MessageEvent, Star, lifecycle, on
from astrbot_plugin.events import MessageType
from astrbot_plugin.message_components import Plain
from astrbot_plugin.messages import MessageChain
from astrbot_plugin.render import RenderOptions

from . import (
    arxiv_client,
    formatter,
    image_render,
    pdf_handler,
    push,
    qq_help,
)
from . import settings as bot_settings
from .arxiv_client import extractArxivId
from .history import SentHistory
from .paper_processor import PaperProcessor
from .paper_store import PaperStore
from .send_options import (
    PaperArtifacts,
    ProcessedPaper,
    SendOptions,
)
from .web_api import register_web_routes


class ArxivPlugin(Star[dict]):
    """ArXiv 论文推送插件主类。"""

    @property
    def _arxiv_cfg(self) -> dict:
        """获取 arXiv 论文配置。"""
        return self._settings.get("arxiv_config", {})

    @property
    def _send_cfg(self) -> dict:
        """获取发送内容配置。"""
        return self._settings.get("send_config", {})

    @property
    def _push_cfg(self) -> dict:
        """获取定时推送配置。"""
        return self._settings.get("push_config", {})

    @property
    def _storage_cfg(self) -> dict:
        """获取论文库存储配置。"""
        return self._settings.get("storage_config", {})

    @property
    def _llm_cfg(self) -> dict:
        """获取 LLM 赋能配置。"""
        return self._settings.get("llm_config", {})

    @property
    def _network_cfg(self) -> dict:
        return self._settings.get("network_config", {})

    @property
    def _paper_store_enabled(self) -> bool:
        """是否持久化存储已发送论文与 PDF（供 WebUI 浏览）。"""
        return self._storage_cfg.get("store_papers", True)

    def _platform_settings(
        self,
        platform_name: str,
        platform_id: str = "",
        *,
        overrides: dict | None = None,
    ) -> dict:
        return bot_settings.resolve_bot_settings(
            self._settings, platform_name, platform_id, overrides=overrides
        )

    async def _settings_for_event(self, event: MessageEvent) -> dict:
        """获取事件所属平台实例的生效发送设置。"""
        await self._remember_bot(event)
        return self._platform_settings(event.platform.type, event.platform.id)

    async def _remember_bot(self, event: MessageEvent) -> None:
        bot = event.platform
        if self._bots.get(bot.id) != bot.type:
            async with self._settings_lock:
                bots = {**self._bots, bot.id: bot.type}
                await self.context.storage.set("bots", bots)
                self._bots = bots
                await self._load_settings()

    def _settings_for_session(
        self, session: str, *, overrides: dict | None = None
    ) -> dict:
        bot_id = session.split(":", 1)[0]
        return self._platform_settings(
            self._bots.get(bot_id, bot_id), bot_id, overrides=overrides
        )

    def _options_for_session(
        self, session: str, overrides: dict | None = None
    ) -> SendOptions:
        return self._send_options(
            self._settings_for_session(session, overrides=overrides)
        )

    def text_format_for_session(self, session: str, override: str = "auto") -> str:
        """Resolve the text format for a destination.

        Args:
            session: Target UMO.
            override: Optional single-send format, or auto to inherit.

        Returns:
            The effective format, always plain for aiocqhttp.
        """
        return self._options_for_session(session, {"text_format": override}).text_format

    @lifecycle.startup
    async def initialize(self) -> None:
        """Initialize the local library, console and daily push task."""
        self._chat_lookup_lock = asyncio.Lock()
        self._settings_lock = asyncio.Lock()
        self._push_lock = asyncio.Lock()
        self._schedule_changed = asyncio.Event()
        self._data_dir = self.context.data_dir
        self._temp_dir = self._data_dir / "temp"
        self._temp_dir.mkdir(parents=True, exist_ok=True)
        image_render.install_builtin_templates(self._data_dir / "templates")
        self._bots = await self.context.storage.get("bots", {})
        self._overrides = await self.context.storage.get("settings", {})
        await self._load_settings()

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
                self.logger.info("已清理 %d 条过期的论文库记录。", removed_papers)
        else:
            # 关闭存储时清空已存储的论文与 PDF
            cleared = self._paper_store.clear_all()
            if cleared > 0:
                self.logger.info("论文存储已关闭，已清空 %d 条论文库记录。", cleared)

        # 清理过期记录
        removed = self._history.cleanup_old()
        if removed > 0:
            self.logger.info("已清理 %d 条过期的论文发送记录。", removed)

        register_web_routes(self)
        self._bestMirror = await pdf_handler.pickBestMirror(
            self._network_cfg.get("pdf_mirrors", [])
        )
        self._schedule = asyncio.create_task(
            push.run_schedule(
                lambda: self._push_cfg, self._schedule_changed, self._scheduled_push
            )
        )

    async def _load_settings(self) -> None:
        # Console edits only apply while the corresponding Host field still matches.
        base = deepcopy(self.config or {})
        bot_settings.migrate_config(base, self._bots, self._data_dir / "templates")
        settings = deepcopy(base)
        valid = {}
        for group, entries in self._overrides.items():
            for key, edit in entries.items():
                if base.get(group, {}).get(key) == edit["base"]:
                    settings.setdefault(group, {})[key] = edit["value"]
                    valid.setdefault(group, {})[key] = edit
        if valid != self._overrides:
            await self.context.storage.set("settings", valid)
        self._overrides = valid
        self._base_settings = base
        self._settings = settings

    @lifecycle.config_changed
    async def refresh(self, event: lifecycle.ConfigChangedEvent[dict]) -> None:
        """Apply configuration updates received from Core."""
        async with self._settings_lock:
            previous = self._settings
            await self._load_settings()
            await self._apply_changes(previous)

    async def _save_settings(self, group: str, values: dict) -> None:
        """Persist one edit under the caller's settings lock."""
        previous = self._settings
        updated = {**previous.get(group, {}), **values}
        if group == "push_config" and values.keys() & {"push_time", "push_timezone"}:
            push.daily_trigger(updated)
        edits = {
            key: {"base": self._base_settings.get(group, {}).get(key), "value": value}
            for key, value in updated.items()
            if self._base_settings.get(group, {}).get(key) != value
        }
        overrides = {**self._overrides, group: edits}
        await self.context.storage.set("settings", overrides)
        self._overrides = overrides
        self._settings = {**previous, group: updated}
        await self._apply_changes(previous)

    async def _apply_changes(self, previous: dict) -> None:
        if self._push_cfg != previous.get("push_config"):
            self._history.retention_days = self._push_cfg.get(
                "history_retention_days", 30
            )
            self._schedule_changed.set()
        if self._storage_cfg != previous.get("storage_config"):
            self._paper_store.retention_days = self._storage_cfg.get(
                "paper_retention_days", 7
            )
            if not self._paper_store_enabled:
                self._paper_store.clear_all()
        if previous.get("network_config", {}).get(
            "pdf_mirrors"
        ) != self._network_cfg.get("pdf_mirrors"):
            self._bestMirror = await pdf_handler.pickBestMirror(
                self._network_cfg.get("pdf_mirrors", [])
            )

    async def _render_card(self, template: str, data: dict) -> Path:
        asset = await self.context.t2i.html(
            template,
            data,
            options=RenderOptions(
                extra={"full_page": True, "type": "jpeg", "quality": 90}
            ),
        )
        try:
            downloaded = await self.context.assets.download(asset)
            return Path(shutil.move(downloaded, self._temp_dir / downloaded.name))
        finally:
            await self.context.assets.release(asset)

    async def _scheduled_push(self) -> None:
        async with self._push_lock:
            sessions = self._push_cfg.get("target_sessions", [])
            if not sessions or not self._history:
                return
            failures = []
            async for session, options, results in push.session_results(
                sessions,
                self._history,
                self._arxiv_cfg,
                self._processor(),
                base_options=self._options_for_session(""),
                options_for_session=self._options_for_session,
            ):
                if results:
                    try:
                        await self._deliver_results(session, results, options)
                    except Exception:
                        failures.append(session)
                        self.logger.exception(
                            "Failed to deliver papers to %s.", session
                        )
            if failures:
                raise RuntimeError(f"Delivery failed for {len(failures)} session(s)")

    async def _deliver_results(
        self,
        session: str,
        results: list[ProcessedPaper],
        options: SendOptions,
        *,
        mark_sent: bool = True,
    ) -> int:
        """Deliver and archive a batch. Manual resends leave deduplication unchanged."""
        chains = [chain for result in results for chain in result.chains]
        bot_id = session.split(":", 1)[0]
        chains = qq_help.prepare_chains(
            chains,
            self._bots.get(bot_id, bot_id),
            markdown=options.text_format == "markdown",
        )
        await push.send_chains(self.context, session, chains, options)
        if mark_sent and self._history:
            self._history.mark_sent_batch(session, [r.paper.arxiv_id for r in results])
        if self._paper_store and self._paper_store_enabled:
            for result in results:
                self._paper_store.record_delivery(
                    result.paper, session, result.artifacts
                )
        self.logger.info("Delivered %d papers to %s.", len(results), session)
        return len(chains)

    @staticmethod
    def _send_options(settings: dict) -> SendOptions:
        return SendOptions(**settings)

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

    def _processor(self) -> PaperProcessor:
        """Use the current settings, including changes saved by the Web console."""
        return PaperProcessor(
            context=self.context,
            render_card=self._render_card,
            template_dir=self._data_dir / "templates",
            temp_dir=self._temp_dir,
            download_dir=(
                self._paper_store.papers_dir
                if self._paper_store and self._paper_store_enabled
                else self._temp_dir
            ),
            best_mirror=self._bestMirror,
            summarize=self._send_cfg.get("llm_summarize", False),
            network=self._network_cfg,
            llm=self._llm_cfg,
        )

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
        self.logger.info("开始处理 %d 篇论文。", len(papers))
        results: list[ProcessedPaper] = []

        for i, paper in enumerate(papers, 1):
            try:
                self.logger.info("处理论文 [%d/%d]: %s", i, len(papers), paper.title)
                chains, artifacts = await self._process_single_paper(
                    paper, index=i, options=options
                )
                results.append(
                    ProcessedPaper(paper=paper, chains=chains, artifacts=artifacts)
                )
                self.logger.info(
                    "论文 %s 处理完成，生成 %d 条消息。",
                    paper.arxiv_id,
                    len(chains),
                )
            except Exception:
                self.logger.exception("处理论文 %s 失败，跳过。", paper.arxiv_id)

        self.logger.info("论文处理完毕，成功 %d/%d 篇。", len(results), len(papers))
        return results

    async def _process_single_paper(
        self,
        paper: arxiv_client.ArxivPaper,
        *,
        index: int = 0,
        options: SendOptions,
    ) -> tuple[list[MessageChain], PaperArtifacts]:
        """处理单篇论文：翻译摘要、下载 PDF、截图、总结、渲染输出。

        等价于 ``PaperProcessor.prepare``（平台无关产物）+ ``PaperProcessor.format_prepared``
        （按选项格式化），供单篇处理（/arxiv get、WebUI 手动发送）使用。

        Returns:
            (消息链列表, 处理产物)。产物含截图/卡片本地路径与 LLM 结果文本。
        """
        processor = self._processor()
        prepared = await processor.prepare(paper, options)
        processed = await processor.format_prepared(prepared, options, index=index)
        return processed.chains, processed.artifacts

    async def _reply_with_results(
        self, event: MessageEvent, papers: list[arxiv_client.ArxivPaper]
    ):
        """Keep the result action paired with its paper, including image cards."""
        settings = await self._settings_for_event(event)
        options = self._send_options(settings)
        processor = self._processor()
        forward = []
        for index, paper in enumerate(papers, 1):
            info = await processor.build_info_chains(paper, index, options)
            hint = f"💡 使用 /arxiv get {paper.arxiv_id} 获取完整内容"
            if isinstance(info[0][0], Plain):
                info[0] = MessageChain(Plain(f"{info[0].text}\n\n{hint}"))
            else:
                info.append(MessageChain(Plain(hint)))
            chains = qq_help.prepare_chains(
                info, event.platform.type, markdown=options.text_format == "markdown"
            )
            if options.use_forward:
                forward.extend(chains)
            else:
                for chain in chains:
                    yield event.chain_result(chain)

        if forward:
            message, files = formatter.build_forward_nodes(
                forward, bot_name=options.bot_name
            )
            yield event.chain_result(message)
            for chain in files:
                yield event.chain_result(chain)

    @on.command("arxiv help")
    async def cmd_help(self, event: MessageEvent):
        """显示帮助信息。"""
        await self._remember_bot(event)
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
        yield event.plain_result("\n".join(lines))

    @on.command("arxiv search")
    async def cmd_search(self, event: MessageEvent):
        """Search for a multi-word query with an optional result count."""
        # SDK scalar command parameters only capture a single token.
        parts = event.get_message_str().split(maxsplit=2)
        query = parts[2] if len(parts) == 3 else ""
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

        self.logger.info("收到搜索请求: '%s'，数量: %d", query, max_results)

        timeout = self._network_cfg.get("timeout_seconds", 30)

        try:
            papers = await arxiv_client.search_papers(
                query,
                max_results=max_results,
                timeout=timeout,
            )
        except TimeoutError:
            self.logger.exception("ArXiv 搜索 '%s' 超时。", query)
            yield event.plain_result("❌ 请求超时，请检查网络连接后重试。")
            return
        except Exception:
            self.logger.exception("ArXiv 搜索 '%s' 失败。", query)
            yield event.plain_result("❌ 搜索失败，请稍后重试。")
            return

        self.logger.info("搜索 '%s' 返回 %d 篇论文。", query, len(papers))

        if not papers:
            yield event.plain_result("📭 未找到匹配的论文。")
            return

        # search 只推信息，不走 PDF 流程
        async for result in self._reply_with_results(event, papers):
            yield result
        self.logger.info("搜索 '%s' 结果已发送。", query)

    @on.message(
        message_types=(MessageType.GROUP, MessageType.PRIVATE),
        regex=arxiv_client.ARXIV_LINK,
    )
    async def on_arxiv_link(self, event: MessageEvent):
        """Automatically reply to paper links shared in a group or private chat.

        Args:
            event: The incoming chat message.

        Yields:
            The same paper results as an explicit lookup, in link order.
        """
        if not self._arxiv_cfg.get("auto_fetch_links", True):
            return
        text = event.get_message_str().strip()
        if event.command or re.match(
            r"^/?arxiv\s+(?:get|search|latest|help|categories|status|add_session|remove_session)\b",
            text,
            re.IGNORECASE,
        ):
            return
        if text.removeprefix("## ").startswith(formatter.PAPER_HEADER):
            return
        ids = arxiv_client.ARXIV_LINK.findall(text)
        for arxiv_id in dict.fromkeys(ids):
            async for result in self._reply_with_paper(event, arxiv_id):
                yield result

    @on.command("arxiv get")
    async def cmd_get(self, event: MessageEvent, arxiv_id: str = ""):
        """Fetch a paper by ID or URL, including configured attachments."""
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

    async def _reply_with_paper(self, event: MessageEvent, arxiv_id: str):
        """Use the same fetch, formatting and delivery settings for both entry points."""
        timeout = self._network_cfg.get("timeout_seconds", 30)
        try:
            # The client waits after each request. Keep this interval effective
            # across simultaneous chats without locking PDF or model processing.
            async with self._chat_lookup_lock:
                paper = await arxiv_client.get_paper_by_id(arxiv_id, timeout=timeout)
        except TimeoutError:
            self.logger.exception("Timed out fetching paper %s", arxiv_id)
            yield event.plain_result(f"❌ 获取 {arxiv_id} 超时，请稍后重试。")
            return
        except Exception:
            self.logger.exception("Failed to fetch paper %s", arxiv_id)
            yield event.plain_result(f"❌ 获取 {arxiv_id} 失败，请稍后重试。")
            return

        if paper is None:
            yield event.plain_result(
                f"📭 未找到 ID 为 {arxiv_id} 的论文，请确认 ID 是否正确。"
            )
            return

        self.logger.info("获取论文成功: %s", paper.title)

        platform_cfg = await self._settings_for_event(event)
        options = self._send_options(platform_cfg)
        results = await self._process_papers([paper], options)
        chains = [chain for r in results for chain in r.chains]
        chains = qq_help.prepare_chains(
            chains,
            event.platform.type,
            markdown=options.text_format == "markdown",
        )
        if not chains:
            yield event.plain_result("📭 处理论文时出错。")
            return

        if options.use_forward:
            forwardMsg, fileChains = formatter.build_forward_nodes(
                chains, bot_name=options.bot_name
            )
            yield event.chain_result(forwardMsg)
            for fileChain in fileChains:
                yield event.chain_result(fileChain)
        else:
            for chain in chains:
                yield event.chain_result(chain)
        self.logger.info("论文 '%s' 已发送。", arxiv_id)

    @on.command("arxiv latest")
    async def cmd_latest(self, event: MessageEvent):
        """手动获取最新论文。用法: /arxiv latest"""
        categories = self._arxiv_cfg.get("categories", ["cs.AI"])
        tags = self._arxiv_cfg.get("tags", [])
        max_results = self._arxiv_cfg.get("max_results", 1)
        timeout = self._network_cfg.get("timeout_seconds", 30)

        self.logger.info("收到 latest 请求，分类: %s", categories)

        try:
            papers = await arxiv_client.get_latest_papers(
                categories=categories,
                tags=tags,
                max_results=max_results,
                timeout=timeout,
            )
        except TimeoutError:
            self.logger.exception("ArXiv 获取最新论文超时。")
            yield event.plain_result("❌ 请求超时，请检查网络连接后重试。")
            return
        except Exception:
            self.logger.exception("ArXiv 获取最新论文失败。")
            yield event.plain_result("❌ 获取最新论文失败，请稍后重试。")
            return

        self.logger.info("latest 返回 %d 篇论文。", len(papers))

        if not papers:
            yield event.plain_result("📭 当前分类下没有找到论文。")
            return

        # latest 只展示论文信息，不下载 PDF（PDF 仅通过 /arxiv get 获取）
        async for result in self._reply_with_results(event, papers):
            yield result
        self.logger.info("latest 结果已发送。")

    @on.command("arxiv categories")
    async def cmd_categories(self, event: MessageEvent):
        """列出所有支持的 arXiv 学科分类。"""
        await self._remember_bot(event)
        yield event.chain_result(formatter.build_categories_chain())

    @on.command("arxiv status")
    async def cmd_status(self, event: MessageEvent):
        """显示插件当前配置和状态。"""
        categories = self._arxiv_cfg.get("categories", [])
        tags = self._arxiv_cfg.get("tags", [])
        push_time = self._push_cfg.get("push_time", "09:00")
        timezone = self._push_cfg.get("push_timezone", "Asia/Shanghai")
        targets = self._push_cfg.get("target_sessions", [])
        platform_cfg = await self._settings_for_event(event)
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
            f"🆔 机器人 ID: {event.platform.id}",
            f"📨 发送模式: {mode_display}（当前机器人）",
            f"🔤 文本格式: {text_format_display}（当前机器人）",
            f"🌅 按图发送: {'开启' if platform_cfg.get('send_as_image') else '关闭'}",
            f"📝 摘要模式: {abstract_display}",
            f"🖼️ PDF 截图: {'开启' if platform_cfg['screenshot_pdf'] else '关闭'}",
            f"📎 附带 PDF: {'开启' if platform_cfg['attach_pdf'] else '关闭'}",
            f"🤖 LLM 总结: {'开启' if self._send_cfg.get('llm_summarize') else '关闭'}",
        ]

        yield event.plain_result("\n".join(lines))

    @on.command("arxiv add_session")
    async def cmd_add_session(self, event: MessageEvent):
        """将当前会话添加为推送目标。用法: /arxiv add_session"""
        await self._remember_bot(event)
        umo = str(event.umo)
        async with self._settings_lock:
            targets = self._push_cfg.get("target_sessions", [])
            if umo in targets:
                return event.plain_result("ℹ️ 当前会话已在推送列表中。")
            await self._save_settings(
                "push_config", {"target_sessions": [*targets, umo]}
            )
        return event.plain_result(f"✅ 已添加当前会话到推送列表。\n会话标识: {umo}")

    @on.command("arxiv remove_session")
    async def cmd_remove_session(self, event: MessageEvent):
        """Remove the current chat from scheduled deliveries."""
        umo = str(event.umo)
        async with self._settings_lock:
            targets = self._push_cfg.get("target_sessions", [])
            if umo not in targets:
                return event.plain_result("ℹ️ 当前会话不在推送列表中。")
            await self._save_settings(
                "push_config", {"target_sessions": [s for s in targets if s != umo]}
            )
        return event.plain_result("✅ 已从推送列表中移除当前会话。")

    @lifecycle.shutdown
    async def terminate(self, event: lifecycle.ShutdownEvent) -> None:
        """Stop the daily task before removing temporary media."""
        self._schedule.cancel()
        with suppress(asyncio.CancelledError):
            await self._schedule
        shutil.rmtree(self._temp_dir, ignore_errors=True)
