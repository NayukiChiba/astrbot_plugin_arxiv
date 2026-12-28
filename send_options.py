"""发送选项与论文处理产物的数据结构。

抽出独立模块，供 main（处理与投递）与 web_api（手动发送接口）共同使用，
避免两者相互导入形成循环依赖。
"""

from __future__ import annotations

from dataclasses import dataclass, field

from astrbot_plugin.messages import MessageChain

from .arxiv_client import ArxivPaper
from .image_render import DEFAULT_TEMPLATE_NAME


@dataclass(frozen=True)
class SendOptions:
    """Resolved content, presentation and delivery options for one destination."""

    text_format: str = "plain"
    send_as_image: bool = False
    abstract_as_image: bool = False
    attach_pdf: bool = True
    screenshot_pdf: bool = True
    send_abstract: bool = True
    image_template: str = DEFAULT_TEMPLATE_NAME
    use_forward: bool = False
    bot_name: str = "ArXiv Bot"


@dataclass
class PaperArtifacts:
    """单篇论文处理产物（与平台无关，可持久化到论文库）。

    ``screenshot_path`` / ``card_path`` 为处理期生成的本地文件路径，
    由发送方复制进论文库并记录文件名；``abstract_zh`` / ``llm_summary``
    为 LLM 结果文本。
    """

    screenshot_path: str = ""
    card_path: str = ""
    abstract_zh: str = ""
    llm_summary: str = ""


@dataclass
class ProcessedPaper:
    """一篇成功处理的论文：消息链 + 处理产物。"""

    paper: ArxivPaper
    chains: list[MessageChain] = field(default_factory=list)
    artifacts: PaperArtifacts = field(default_factory=PaperArtifacts)


@dataclass
class PreparedPaper:
    """论文的平台无关处理产物，可跨会话复用。

    由 ``PaperProcessor.prepare`` 生成：LLM 摘要翻译、PDF 下载、首页截图、
    LLM 总结、摘要图片渲染、PDF 附件路径。这些操作（尤其 LLM 调用与
    PDF 下载）成本最高且与目标平台无关，多会话推送时只处理一次，
    各会话再按需格式化（``PaperProcessor.format_prepared``）。
    """

    paper: ArxivPaper
    abstract_text: str = ""
    abstract_zh: str = ""
    summary_text: str = ""
    screenshot_path: str = ""
    pdf_path_str: str = ""
    abstract_image_path: str | None = None
    pdf_skip_reason: str = ""
