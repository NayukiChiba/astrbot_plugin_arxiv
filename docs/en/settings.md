# ArXiv plugin settings

Use an AstrBot build with the SDK Bridge. The plugin manager sets the base configuration. The console shows effective settings and saves edits and chat subscriptions in plugin KV storage. Changing a field in the plugin manager supersedes the saved override for that field. The Runner schedules daily deliveries while the plugin is loaded.

![Console settings and section index](../images/settings.png)

## Sharing paper links in chat

**论文获取 → 自动获取 arXiv 链接** is on by default. Share a link such as `https://arxiv.org/abs/1706.03762` in a group or private chat where the plugin is enabled. The bot replies in the same chat. No command or mention is required, although some platforms only deliver group messages that mention the bot.

- Abstract, PDF, HTML and source links support versions and legacy IDs. The bot processes links in order, fetching each distinct ID once per message. Sharing it again in a later message works.
- Delivery, presentation and AI settings follow `/arxiv get`, including any PDF downloads and model calls. Category filters, keywords, result counts and scheduled targets do not apply.
- Check the switch with `/arxiv status`. Turning it off and saving leaves `/arxiv get 1706.03762` available. A bare ID never triggers an automatic lookup.

## QQ Official

Send `/arxiv status` to register the bot ID and adapter type for the console and scheduled deliveries. The SDK preview uses text commands. Try `/arxiv search attention 2` and copy the `/arxiv get` command from a result to fetch that version.

## Reading and sending papers

In **论文库**, filter loaded papers by title, author, category or ID. **清理过期** removes expired records. Bulk deletion requires confirmation in the page.

Under **获取与发送**, choose the latest papers, a keyword search or an arXiv ID. Select **获取论文**, choose a paper, enter the target chat and expand **本次发送选项** to override individual settings. **发送到会话** sends the paper and resets those overrides after a successful send.

Use the moon or sun icon to switch themes. On narrow screens the paper details appear below the list.

## Preview the paper card

The four built-in templates are Minimal (`minimal`), arXiv abstract page (`arxiv`, the default), Sunrise (`sunrise`) and AstrBot (`astrbot`).

![Four template thumbnails and the current selection](../images/template-picker.png)

- In **获取与发送**, fetch paper `2312.00752` by ID. Select **卡片图片** and click a thumbnail to preview the paper’s metadata and optional abstract.
- Under **论文库 → 发送预览 → 卡片图片**, choose a template and click **渲染预览**. The library reuses saved content, including any enabled summary and PDF screenshot. The result becomes the latest stored card for this paper.
- Both pickers switch the current delivery to a full card. A successful send restores the bot settings. You can preview without sending. The dropdown also lists custom templates.
- To save a preference, enable full cards globally or for a specific bot in **设置 → 消息展示与机器人适配**, choose a style and save.

![Example of the default paper card](../images/paper-card.jpg)

On reload, the previous built-in name `default` migrates to `arxiv`. The plugin preserves customized copies of `default.html` and their settings. To keep using Sunrise, select `sunrise`. Your delivery mode stays unchanged.

## Settings

| Section | Scope |
| --- | --- |
| 论文获取 · Paper selection | Latest papers and scheduled pushes match any listed category and any listed keyword. Empty lists add no restriction. Keyword searches use the supplied query only. |
| 定时推送 · Schedule | All destinations share the schedule, time zone and paper selection. Each chat has its own delivery history. Deduplication happens after fetching the requested number of papers. |
| 发送内容 · Content | Select the abstract, AI summary, first page and PDF attachment. Search and latest commands only show metadata and an optional abstract. |
| 消息展示与机器人适配 · Presentation | Configure cards, templates, text formatting, abstract images and merged forwarding. |
| AI 处理 · AI processing | Select translation and summary models and customize the summary prompt. The model can use a temporary first-page image even when sending that image is disabled. |
| 网络与 PDF 处理 · Network and PDF | Set timeouts, mirrors, size limit and DPI. A PDF over the limit is skipped along with the attachment, screenshot and summary. |
| 论文库存储 · Library | Choose how long to keep papers. Disabling storage and saving clears the library. Delivery history is kept separately. |

## Configure two bots on the same platform

1. Send `/arxiv status` to each aiocqhttp bot and note its AstrBot ID. You can also find these IDs under **机器人** in AstrBot.
2. In **设置 → 消息展示与机器人适配 → 按机器人设置**, select **添加机器人**. Select or enter the first ID, such as `napcat_lab`. Choose **整篇卡片**, enable **合并转发** and set a forwarding nickname. Cards require the AstrBot text-to-image service.
3. Add `napcat_news`, choose **文本** and **逐条发送**, then save. Send `/arxiv status` to each bot to check the results.
4. Each entry applies to **all chats on that bot**. Scheduled subscriptions remain specific to each chat.

![Separate settings for two aiocqhttp bots](../images/bots.png)

Each field uses the first applicable value from the current send, bot settings and global defaults. Manual sends and resends can override individual fields without changing saved settings. Cards include the abstract when enabled and suppress a separate abstract image. Only aiocqhttp supports merged forwarding, and its text messages always use plain text.

## Upgrading

On load, the plugin copies earlier platform settings to previously identified bots on each adapter. It combines previous chat entries by bot ID and preserves explicit overrides. New bots use global defaults.

On load, the plugin moves mirrors, timeout, PDF size and DPI into network settings. Abstract images, cards and templates move to presentation defaults. The summary switch moves to content, while model settings and prompts stay under AI processing.
