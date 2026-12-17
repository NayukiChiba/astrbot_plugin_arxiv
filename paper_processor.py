"""Prepare papers once and render them for individual destinations."""

from __future__ import annotations

import base64
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path

from astrbot.api import logger
from astrbot.api.event import MessageChain
from astrbot.api.message_components import File, Image, Plain
from astrbot.api.star import Context

from . import (
    arxiv_client,
    formatter,
    image_render,
    llm_service,
    pdf_handler,
    text_render,
)
from .send_options import PaperArtifacts, PreparedPaper, ProcessedPaper, SendOptions


@dataclass
class PaperProcessor:
    """Resources for a paper request, independent of command and cron handlers."""

    context: Context
    html_render: Callable[..., Awaitable[str]]
    template_dir: Path
    temp_dir: Path
    download_dir: Path
    best_mirror: str
    send: dict
    network: dict
    llm: dict
    default_template: str

    async def prepare(
        self,
        paper: arxiv_client.ArxivPaper,
        options: SendOptions,
    ) -> PreparedPaper:
        """准备论文的平台无关产物（LLM 翻译、PDF、截图、总结）。

        这些操作（尤其 LLM 调用与 PDF 下载）成本最高且与目标平台无关，
        多会话推送时只执行一次，各会话再用 ``format_prepared`` 按需格式化。

        Args:
            paper: 论文元数据。
            options: 发送覆盖选项，值为 None 的字段跟随配置。

        Returns:
            平台无关产物，供 ``format_prepared`` 使用。
        """
        logger.info("[%s] 开始处理: %s", paper.arxiv_id, paper.title)
        abstract_text = ""
        summary_text = ""
        screenshot_path = ""
        pdf_path_str = ""
        # 覆盖参数为 None 时跟随配置，否则使用调用方覆盖值（WebUI 测试用）
        attach_pdf = options.attach_pdf
        if attach_pdf is None:
            attach_pdf = self.send.get("attach_pdf", True)
        screenshot_pdf = options.screenshot_pdf
        if screenshot_pdf is None:
            screenshot_pdf = self.send.get("screenshot_pdf", True)
        send_abstract = options.send_abstract
        if send_abstract is None:
            send_abstract = self.send.get("send_abstract", True)

        timeout = self.network.get("timeout_seconds", 30)
        max_pdf_size = self.network.get("max_pdf_size_mb", 20)

        # 摘要处理
        abstract_zh = ""
        if send_abstract:
            abstract_mode = self.llm.get("abstract_mode", "original")
            if abstract_mode == "llm_chinese" and paper.abstract:
                provider_id = self.llm.get("translate_provider_id", "")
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
        summarize = self.send.get("llm_summarize", False)
        need_pdf = screenshot_pdf or attach_pdf or summarize

        downloaded_pdf: Path | None = None
        pdf_skip_reason: str = ""
        if need_pdf and paper.pdf_url:
            logger.info("[%s] 下载 PDF: %s", paper.arxiv_id, paper.pdf_url)
            try:
                downloaded_pdf = await pdf_handler.download_pdf(
                    paper.pdf_url,
                    self.download_dir,
                    timeout=timeout,
                    max_size_mb=max_pdf_size,
                    best_mirror=self.best_mirror,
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
            dpi = self.network.get("screenshot_dpi", 150)
            screenshot = pdf_handler.screenshot_first_page(
                downloaded_pdf,
                self.temp_dir,
                dpi=dpi,
            )
            if screenshot:
                screenshot_path = str(screenshot)
                logger.info("[%s] PDF 首页截图成功。", paper.arxiv_id)
            else:
                logger.warning("[%s] PDF 首页截图失败。", paper.arxiv_id)

        # LLM 总结（优先使用视觉模型 + PDF 截图）
        if downloaded_pdf and summarize:
            provider_id = self.llm.get("summarize_provider_id", "")
            custom_prompt = self.llm.get("llm_summary_prompt", "")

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

    async def format_prepared(
        self,
        prepared: PreparedPaper,
        options: SendOptions,
        *,
        index: int = 0,
    ) -> ProcessedPaper:
        """把平台无关产物格式化为消息链（按图或文本），返回处理结果。

        Args:
            prepared: ``prepare`` 的产物。
            options: 发送覆盖选项，值为 None 的字段跟随配置。
            index: 论文序号（0 表示无序号）。

        Returns:
            处理结果（消息链 + 产物）。
        """
        paper = prepared.paper
        send_abstract = options.send_abstract
        if send_abstract is None:
            send_abstract = self.send.get("send_abstract", True)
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
                    prepared.abstract_text, self.temp_dir / name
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
        template_name = image_template or self.default_template
        try:
            template_str = image_render.load_template(
                self.template_dir,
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

    async def build_info_chains(
        self, paper: arxiv_client.ArxivPaper, index: int, options: SendOptions
    ) -> list[MessageChain]:
        """Render a search result without fetching the PDF.

        Args:
            paper: Search result metadata.
            index: One-based position in the result list.
            options: Presentation settings for this destination.

        Returns:
            A card or text with an optional abstract image.
        """
        chains: list[MessageChain] = []
        send_abstract = self.send.get("send_abstract", True)
        send_as_image = options.send_as_image
        abstract_as_image = options.abstract_as_image and not send_as_image
        abstract_mode = self.llm.get("abstract_mode", "original")
        translate_provider_id = self.llm.get("translate_provider_id", "")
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
            img_path = self.temp_dir / img_name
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
