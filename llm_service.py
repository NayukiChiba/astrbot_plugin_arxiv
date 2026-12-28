"""LLM 驱动的摘要翻译和论文总结模块。

通过 AstrBot 的 PluginContext.models.chat() 调用已配置的 LLM 提供商，
实现论文摘要的中文翻译和视觉模型论文总结功能。
"""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import TYPE_CHECKING

from astrbot_plugin.conversations import ImagePart, Message, TextPart

logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from astrbot_plugin import PluginContext


# 论文总结 prompt（文本模式）
DEFAULT_SUMMARY_PROMPT = (
    "你是一个学术论文总结助手。"
    "请用中文总结以下论文内容。"
    "重点关注: 1) 主要贡献 2) 核心方法 "
    "3) 关键结果和结论。"
    "总结应简洁专业，不超过 300 字。\n\n"
    "论文内容:\n{content}"
)

# 视觉模型论文总结 prompt
VISION_SUMMARY_PROMPT = (
    "你是一个学术论文总结助手。请仔细阅读这张论文首页截图，"
    "用中文总结论文内容。重点关注：\n"
    "1) 论文的主要贡献和创新点\n"
    "2) 核心方法和技术路线\n"
    "3) 关键结果和结论\n"
    "总结应简洁专业，不超过 300 字。"
)

VISION_FAILURE_TEXT = "识图失败"
VISION_FAILURE_PROMPT = (
    "如果图片无法加载、格式不支持、无法查看或无法识别论文内容，"
    f"仅输出“{VISION_FAILURE_TEXT}”。"
    "不要解释原因，不要请求重新上传图片或粘贴文字，不要编造总结。"
)
# Catch common failure replies when the model ignores the required short response.
VISION_FAILURE_PATTERN = re.compile(
    r"^\W*识图失败"
    r"|不支持的(?:图片|图像)"
    r"|(?:图片|图像|截图)[^。！？\n]{0,20}(?:未能|无法|未成功|没有成功)[^。！？\n]{0,6}加载"
    r"|(?:我|当前模型|本模型)[^。！？\n]{0,12}(?:无法|不能|不支持)"
    r"[^。！？\n]{0,12}(?:查看|读取|识别|访问|解析|处理|看清)"
    r"[^。！？\n]{0,12}(?:图片|图像|截图|论文首页)"
    r"|(?:^|[。！？\n])\s*(?:无法|不能)(?:查看|读取|识别|加载)"
    r"(?:图片|图像|截图|论文首页)"
    r"|(?:unsupported|invalid) image"
    r"|(?:cannot|can't|unable to) (?:view|see|read|access|load) "
    r"(?:the |this |your |uploaded )*(?:image|screenshot)",
    re.IGNORECASE,
)

# 摘要翻译 prompt
ABSTRACT_TRANSLATE_PROMPT = (
    "请将以下学术论文摘要翻译为中文。"
    "使用准确、专业的学术语言。"
    "不要添加任何额外评论 —— 仅输出翻译后的摘要。\n\n"
    "摘要:\n{abstract}"
)


async def translate_abstract(
    context: PluginContext,
    abstract: str,
    *,
    provider_id: str = "",
) -> str:
    """使用 LLM 将论文摘要翻译为中文。

    Args:
        context: AstrBot 上下文。
        abstract: 原始英文摘要。
        provider_id: LLM 提供商 ID，留空使用默认提供商。

    Returns:
        翻译后的摘要，失败时返回原文。
    """
    if not abstract:
        return abstract

    prompt = ABSTRACT_TRANSLATE_PROMPT.format(abstract=abstract)

    try:
        resp = await context.models.chat(prompt, provider_id=provider_id or None)
        if resp and resp.content:
            logger.info("摘要翻译成功，%d 字符。", len(resp.content))
            return resp.content.strip()
        logger.warning("LLM 返回空内容，摘要翻译回退为原文。")
    except Exception:
        logger.exception("LLM 摘要翻译失败，回退为原文。")

    return abstract


async def summarize_paper(
    context: PluginContext,
    content: str,
    *,
    provider_id: str = "",
    custom_prompt: str = "",
) -> str:
    """使用 LLM 总结论文内容（文本模式）。

    Args:
        context: AstrBot 上下文。
        content: 论文文本内容（从 PDF 提取）。
        provider_id: LLM 提供商 ID，留空使用默认提供商。
        custom_prompt: 自定义 prompt 模板，需包含 ``{content}`` 占位符。

    Returns:
        总结文本，失败时返回空字符串。
    """
    if not content:
        return ""

    template = (
        custom_prompt
        if custom_prompt and "{content}" in custom_prompt
        else DEFAULT_SUMMARY_PROMPT
    )
    # 截断内容以避免超出上下文窗口
    max_chars = 15000
    truncated = content[:max_chars]
    if len(content) > max_chars:
        truncated += "\n\n[... 内容已截断 ...]"

    prompt = template.format(content=truncated)

    try:
        resp = await context.models.chat(prompt, provider_id=provider_id or None)
        if resp and resp.content:
            return resp.content.strip()
    except Exception:
        logger.exception("LLM 论文总结失败。")

    return ""


async def summarize_paper_vision(
    context: PluginContext,
    screenshot_path: str,
    *,
    provider_id: str = "",
    custom_prompt: str = "",
) -> str:
    """使用视觉模型总结论文（传入 PDF 首页截图）。

    Args:
        context: AstrBot 上下文。
        screenshot_path: PDF 首页截图的文件路径。
        provider_id: LLM 提供商 ID，留空使用默认提供商。
        custom_prompt: 自定义 prompt，留空使用默认视觉提示词。

    Returns:
        总结文本，图片识别或模型调用失败时返回“识图失败”。
    """
    if not screenshot_path:
        return VISION_FAILURE_TEXT

    prompt = custom_prompt or VISION_SUMMARY_PROMPT

    try:
        async with context.assets.temporary(Path(screenshot_path)) as image:
            message = Message(role="user", content=(TextPart(prompt), ImagePart(image)))
            resp = await context.models.chat(
                message,
                provider_id=provider_id or None,
                system_prompt=VISION_FAILURE_PROMPT,
            )
        if resp and resp.content:
            summaryText = resp.content.strip()
            if VISION_FAILURE_PATTERN.search(summaryText):
                logger.warning("Vision model reported image recognition failure.")
                return VISION_FAILURE_TEXT
            if summaryText:
                logger.info("视觉模型总结成功，%d 字符。", len(summaryText))
                return summaryText
        logger.warning("视觉模型返回空内容。")
    except Exception:
        logger.exception("视觉模型论文总结失败。")

    return VISION_FAILURE_TEXT
