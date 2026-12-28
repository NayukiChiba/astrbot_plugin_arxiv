# astrbot_plugin_arxiv

ArXiv 论文搜索与定时推送插件，适用于 [AstrBot](https://github.com/AstrBotDevs/AstrBot)。

## SDK 预览版

使用 Python 3.12+ 和带 SDK Bridge 的 AstrBot。在独立测试目录中检出 `AstrBotDevs/AstrBot` 的 `codex/sdk-plugin-bridge` 分支，运行 `uv sync`。将此目录放到测试实例的 `data/plugins/astrbot_plugin_arxiv/`，运行 `uv run main.py`，在 WebChat 发送 `/arxiv help` 和 `/arxiv search attention mechanism 2`。

本地 Runner 按 Core 版本安装 SDK 和本插件的 `requirements.txt`。若单独开发插件，可在插件虚拟环境执行 `python -m pip install "astrbot-plugin-sdk==0.0.1a1" -r requirements.txt`。入口和授权声明见 [metadata.yaml](metadata.yaml)。

## 功能特性

- **论文搜索** — `/arxiv search <关键词> [数量]` 快速搜索论文，仅返回基本信息，不下载 PDF
- **精确获取** — `/arxiv get <arxiv_id|url>` 通过 ID 或链接获取单篇论文完整内容（摘要、PDF 截图、LLM 总结）
- **自动获取链接** — 在群聊或私聊直接分享 arXiv 论文链接即可获取论文，默认开启，无需 @ 机器人
- **最新论文** — `/arxiv latest` 获取配置分类下的最新论文（基本信息与可选摘要，不下载 PDF）
- **定时推送** — 每日定时推送，自动去重已发送论文
- **学科分类筛选** — 支持选择 arXiv 学科分类（cs.AI、cs.LG、math.CO 等）
- **关键词标签** — 支持自定义关键词标签进行模糊匹配
- **目标会话** — 支持 UMO 会话列表，可通过指令快捷添加/移除
- **按机器人设置** — 同一平台的多个机器人可独立选择卡片、模板和文本格式，aiocqhttp 还可分别设置合并转发和昵称
- **QQ 官方机器人** — 搜索和最新论文结果附带可复制的获取指令
- **按图发送** — 论文元信息、摘要与 AI 总结可合并渲染为一张 HTML 卡片图片发送
- **WebUI 控制台** — 插件页面查看已发送论文、下载 PDF、手动获取 / 预览 / 发送论文
- **论文库存储** — 已发送论文与 PDF 可保存到插件数据目录，支持按保留天数自动清理
- **PDF 截图** — PDF 首页截图，DPI 可自由调整
- **PDF 附件** — 可选附带 PDF 文件
- **摘要处理** — 支持原文摘要或 LLM 翻译为中文
- **摘要渲染** — 摘要可渲染为图片发送
- **LLM 总结** — 使用 LLM 扫描 PDF 并总结论文，支持自定义 prompt；识图失败时仅显示“识图失败”

## 指令列表

| 指令 | 说明 |
|------|------|
| `/arxiv help` | 显示文字指令和用法 |
| `/arxiv search <关键词> [数量]` | 搜索 arXiv 论文（仅显示信息，数量可选，默认取配置值，最多 20） |
| `/arxiv get <arxiv_id or url>` | 通过 arXiv ID 或链接获取单篇论文完整内容（含 PDF 截图/LLM 总结） |
| `/arxiv latest` | 获取已配置分类的最新论文 |
| `/arxiv categories` | 列出常用学科分类 |
| `/arxiv status` | 查看插件配置和状态 |
| `/arxiv add_session` | 将当前会话添加为定时推送目标 |
| `/arxiv remove_session` | 将当前会话从推送目标中移除 |

## 使用示例

直接发送 `看看这篇 https://arxiv.org/abs/1706.03762`，机器人会在当前会话回复。一次分享多个链接时按出现顺序获取，相同 ID 和版本只处理一次。自动回复沿用 `/arxiv get` 的设置，可能下载 PDF 或调用模型。可在「论文获取 → 自动获取 arXiv 链接」关闭。

```
# 搜索论文（快速，不下载 PDF）
/arxiv search diffusion model
/arxiv search attention transformer 5

# 通过 ID 获取论文完整内容（含 PDF 截图）
/arxiv get 2501.12345

# 获取最新论文
/arxiv latest
```

## PDF 镜像站

插件在启动时并发测速所有配置的镜像站，自动选择最快的节点下载 PDF。默认使用官方站和中科院镜像：

- `https://arxiv.org` — arXiv 官方
- `https://cn.arxiv.org` — 中科院镜像（国内推荐）

可在「网络与 PDF 处理」的 `pdf_mirrors` 配置项中自定义镜像列表。下载失败时会在消息中显示跳过原因（超限/网络错误）。

## 配置说明

AstrBot 插件管理面板提供基础配置。「arXiv 控制台 → 设置」和聊天订阅写入插件 KV，控制台显示生效值。在管理面板改动同一字段时，新的基础值优先。查看[配置步骤与迁移说明](docs/zh/settings.md)或 [English guide](docs/en/settings.md)。

| 分组 | 配置项和默认值 |
| --- | --- |
| 论文获取 `arxiv_config` | 学科 `categories=["cs.AI"]`，关键词 `tags=[]`，获取篇数 `max_results=1`，自动获取链接 `auto_fetch_links=true` |
| 定时推送 `push_config` | `push_time=09:00`，`push_timezone=Asia/Shanghai`，目标 `target_sessions=[]`，去重记录 `history_retention_days=30` |
| 发送内容 `send_config` | 摘要 `send_abstract=true`，AI 总结 `llm_summarize=false`，首页截图 `screenshot_pdf=true`，附件 `attach_pdf=true` |
| 消息展示与机器人适配 `platform_config` | 全局默认 `default`、按机器人 ID 配置的列表 `instances` |
| AI 处理 `llm_config` | 摘要 `abstract_mode=original`，可选 `llm_chinese`。翻译模型 `translate_provider_id`、总结模型 `summarize_provider_id` 和提示词 `llm_summary_prompt` 默认留空 |
| 网络与 PDF 处理 `network_config` | `timeout_seconds=30`，`pdf_mirrors` 见上文，`max_pdf_size_mb=20`，`screenshot_dpi=150` |
| 论文库存储 `storage_config` | `store_papers=true`，`paper_retention_days=7`。关闭并保存将清空论文库，不影响推送去重记录 |

### 消息展示与机器人适配

各字段的优先级为 **单次发送 > 机器人设置 > 全局默认**。在目标聊天发送 `/arxiv status` 查看 AstrBot 机器人 ID，在「按机器人设置」中选择或填写该 ID。每个机器人只需添加一次，设置覆盖它的全部群聊和私聊。定时推送的目标仍按会话管理。

- 全局文本格式默认为自动（`text_format=auto`）。AstrBot 内置 QQ 官方适配器和 [QQ 官方 V2 适配器](https://github.com/Astrhub/astrbot_plugin_qq_official_v2adapter) 均支持 WebSocket 和 Webhook，插件默认生成 Markdown 文本，实际展示由适配器决定。SDK 预览版通过文字指令操作。其他平台默认使用纯文本。
- 机器人可以单独选择文本或整篇卡片、摘要展示方式及模板。模板名留空时使用全局模板。卡片会包含已开启的摘要。
- 仅 aiocqhttp 支持合并转发，文本固定为纯文本。每个机器人独立设置 `forward_mode`（默认逐条、开启或关闭）和昵称 `bot_name`（默认 `ArXiv Bot`）。[查看双机器人配置示例](docs/zh/settings.md#让两个机器人以不同形式推送)。
- 总结优先使用 PDF 首页截图，截图生成失败时尝试提取文本。关闭「发送 PDF 首页截图」后，模型用图不会随消息发送或嵌入卡片。

## WebUI 控制台

在目标机器人上发送 `/arxiv status` 后，控制台即可识别该机器人 ID 和适配器类型。每日推送由插件 Runner 调度。

控制台右上角可手动切换明暗主题。下图使用演示数据。另见[手机深色模式](docs/images/mobile-dark.png)和[配置页](docs/images/settings.png)。

![arXiv 控制台中的论文列表与详情](docs/images/library.png)

**设置** 标签页提供七个配置分组，点击分组索引跳转，修改后点击「保存配置」。

**论文库**

- 按发送时间倒序展示论文，可按标题、作者、分类或 ID 筛选已加载的记录，超过 100 篇时点击「加载更多」
- 支持展开摘要、下载已保存的 PDF、跳转 arXiv 详情页
- 顶栏显示存储状态（保留天数、篇数、占用空间），「清理过期」按钮手动清理过期内容

**获取与发送**

- 三种获取模式：最新论文（按配置分类）、关键词搜索、按 ID / 链接
- 选中论文后可预览纯文本 / Markdown / 卡片图片三种发送样式
- 填写目标会话 UMO，展开「本次发送选项」可覆盖文本格式、消息形式、模板、摘要、附件和截图，点击「发送到会话」执行发送流程
- 「触发推送」按钮立即执行一次定时推送，便于测试

论文库内容保存在插件数据目录 `data/plugin_data/astrbot_plugin_arxiv/papers/`，由 `store_papers` 与 `paper_retention_days` 配置控制。

## 自定义卡片模板

在「获取与发送 → 卡片图片」点击缩略图，即可用当前论文预览模板。选中的模板只用于本次发送，发送成功后恢复机器人设置。

![卡片模板选择器](docs/images/template-picker.png)

| 模板 | 配置名 | 排版 |
| --- | --- | --- |
| 简约 | `minimal` | 白底紧凑排版，标题优先 |
| arXiv 原站 | `arxiv` | 默认模板，仿论文详情页的红色页头、蓝色作者行和引用信息 |
| 日出山脊 | `sunrise` | 深蓝插画刊头和独立 AI 总结区 |
| AstrBot | `astrbot` | 沿用 AstrBot 文转图的双星标志、蓝色强调和分隔线 |

长期使用时，在「设置 → 消息展示与机器人适配」中开启「整篇渲染为卡片」，选择缩略图并保存。也可以为单个机器人选择「整篇卡片」和独立模板。旧版宿主可直接填写上表中的配置名。

插件重载时会将内置 HTML + Jinja2 模板安装到插件数据目录（如 `data/plugin_data/astrbot_plugin_arxiv/templates/`）。旧版内置模板名 `default` 自动迁移为 `arxiv`。修改过的 `default.html` 和对应设置会保留。

- 修改 `arxiv.html` 可调整默认卡片样式
- 添加自己的 `.html` 模板文件后，将 `image_template` 配置为文件名（不含后缀）即可启用

模板中可用的 Jinja2 变量：

| 变量 | 说明 |
|------|------|
| `index` | 论文序号（0 表示无序号） |
| `category` | 主分类，如 `cs.AI / 人工智能` |
| `title_html` / `authors_html` | 标题 / 作者（已转义，需配合 `\| safe`） |
| `published` | 提交日期 |
| `tags` | 全部分类标签（单分类时为空） |
| `arxiv_id` / `abs_url` | arXiv ID / 详情页链接 |
| `abstract_html` | 摘要（已转义，可为空） |
| `summary_html` | AI 总结（已转义，可为空） |
| `summary_failure` | 是否识图失败（布尔值） |
| `screenshot_b64` | PDF 首页截图 Base64（可为空） |
| `extra_html` | 额外提示，如 PDF 跳过原因（已转义） |

## 依赖

- `apscheduler`、`tzdata` — 按配置的本地时间和时区调度每日推送
- `aiohttp` — 异步 HTTP 请求
- `feedparser` — arXiv Atom XML 解析
- `pymupdf` — PDF 文本提取和截图（软依赖，未安装时相关功能自动禁用）
- `Pillow` — 摘要文本渲染为图片（软依赖）

## 许可证

[GPL-3.0](LICENSE)
