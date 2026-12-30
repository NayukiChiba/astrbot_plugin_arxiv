/* ArXiv 控制台前端逻辑。
 *
 * 通过 AstrBot 插件页面 Bridge SDK（window.AstrBotPluginPage）与插件
 * 后端 Web API 通信，端点映射为 /api/plug/astrbot_plugin_arxiv/<endpoint>。
 */

const bridge = window.AstrBotPluginView || window.AstrBotPluginPage;
const root = document.documentElement;
const systemTheme = window.matchMedia("(prefers-color-scheme: dark)");
root.dataset.theme ||= systemTheme.matches ? "dark" : "light";
$("btn-theme").onclick = () => {
  root.dataset.theme = root.dataset.theme === "dark" ? "light" : "dark";
};

const state = {
  overview: null,
  fetchedPapers: [],
  selectedIndex: -1,
  preview: null,
  previewRequest: null,
  previewTab: "plain",
  detailId: null,
  detail: null,
  detailPreview: null,
  detailPreviewTab: "plain",
  fullConfig: null,
};

// ── 工具 ──────────────────────────────────────────────

function $(id) {
  return document.getElementById(id);
}

function toast(message, ms = 2600) {
  const el = $("toast");
  el.textContent = message;
  el.classList.remove("hidden");
  clearTimeout(toast._timer);
  toast._timer = setTimeout(() => el.classList.add("hidden"), ms);
}

function fmtSize(bytes) {
  if (!bytes) return "0 MB";
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}

function fmtTime(ts) {
  if (!ts) return "";
  const d = new Date(ts * 1000);
  const pad = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

function escapeHtml(text) {
  const div = document.createElement("div");
  div.textContent = text ?? "";
  return div.innerHTML.replaceAll('"', "&quot;");
}

// ── 概览 ──────────────────────────────────────────────

async function loadOverview() {
  const res = await bridge.apiGet("overview");
  state.overview = res;
  const cfg = res.config;

  // 会话候选列表
  $("session-list").innerHTML = (cfg.target_sessions || [])
    .map((s) => `<option value="${escapeHtml(s)}"></option>`)
    .join("");

  for (const prefix of ["send", "detail"]) {
    const id = prefix + "-template";
    const picker = $(prefix + "-picker");
    const current = $(id)?.value || "";
    const select = renderTemplatePicker(picker, current, "跟随机器人", (value) => {
      $(prefix + "-as-image").value = value ? "true" : "auto";
      if (prefix === "send") {
        state.preview = null;
        if (state.previewTab === "image") loadPreview();
      } else {
        state.detailPreview = null;
        $("detail-preview-as-image").checked = true;
        renderDetailPreview();
      }
    });
    select.id = id;
    element(picker, "small", "muted", "选择模板后本次按整篇卡片发送，发送成功后恢复跟随机器人。");
  }

  const sessions = cfg.target_sessions?.length || 0;
  $("schedule-text").textContent = sessions
    ? `每天 ${cfg.push_time}（${cfg.push_timezone}）推送至 ${sessions} 个会话`
    : "尚未设置定时推送目标";
  $("selection-info").textContent = [
    (cfg.categories || []).join(" · ") || "全部分类",
    (cfg.tags || []).join(" · "),
    `默认获取 ${cfg.max_results} 篇`,
  ].filter(Boolean).join("  /  ");
  updateStorageInfo();
  updateSessionPlatform();
}

function updateStorageInfo() {
  const storage = state.overview?.storage;
  if (!storage) return;
  $("storage-info").classList.toggle("off", !storage.enabled);
  $("paper-count").textContent = storage.enabled ? storage.count : "";
  $("storage-info").textContent = storage.enabled
    ? `存储已开启　·　保留 ${storage.retention_days} 天　·　已用 ${fmtSize(storage.total_size_bytes)}`
    : "存储已关闭";
  $("empty-heading").textContent = storage.enabled ? "论文库中还没有论文" : "论文库存储已关闭";
  $("empty-copy").textContent = storage.enabled
    ? "手动发送或定时推送的论文会保存在这里。"
    : "在设置中开启存储，保存发送过的论文和 PDF。";
  $("btn-start").querySelector("span").textContent = storage.enabled ? "获取论文" : "前往设置";
  $("btn-cleanup").disabled = !storage.enabled || !storage.count;
}

// Match the exact bot ID, including when several bots share an adapter.
function updateSessionPlatform() {
  for (const prefix of ["send", "detail"]) {
    const session = $(prefix + "-session").value.trim();
    const platformId = session.split(":")[0];
    const hit = state.overview?.platforms.find((p) => p.id === platformId);
    const label = $(prefix === "send" ? "session-platform" : "detail-platform");
    if (!hit) {
      label.textContent = session ? "未找到已连接的机器人，发送时按实例或全局默认设置处理。" : "";
      continue;
    }
    const eff = hit.effective;
    const display = eff.send_as_image
      ? "整篇卡片 · " + eff.image_template
      : eff.text_format + (eff.abstract_as_image ? " · 摘要单独成图" : "");
    label.textContent = [hit.id, hit.name, display, eff.use_forward ? "合并转发" : "逐条发送"].join(" · ")
      + "（下方选择仅覆盖本次发送）";
  }
}

function optionalFlag(id) {
  const value = $(id).value;
  return value === "auto" ? undefined : value === "true";
}

// ── 论文库 ────────────────────────────────────────────

const libraryState = { selected: new Set(), items: [], currentIndex: -1 };

async function loadLibrary(append = false) {
  const offset = append ? libraryState.items.length : 0;
  const res = await bridge.apiGet("papers", { limit: 100, offset });
  const items = append ? libraryState.items.concat(res.items) : res.items || [];
  libraryState.items = items;
  $("btn-more").classList.toggle("hidden", items.length >= (res.total ?? items.length));
  if (!append) libraryState.selected.clear();
  updateDeleteButton();

  const empty = $("library-empty");
  const split = $("library-split");
  if (!items.length) {
    $("library-list").innerHTML = "";
    empty.classList.remove("hidden");
    split.classList.add("hidden");
    $("library-detail").classList.add("hidden");
    state.detailId = null;
    return;
  }
  empty.classList.add("hidden");
  split.classList.remove("hidden");
  await filterLibrary();
}

async function filterLibrary() {
  const query = $("filter-library").value.trim().toLowerCase();
  libraryState.matches = libraryState.items.map((p) =>
    [p.title, p.arxiv_id, ...(p.authors || []), ...(p.categories || [])]
      .join(" ").toLowerCase().includes(query)
  );
  const first = libraryState.matches.indexOf(true);
  $("no-match").classList.toggle("hidden", first >= 0);
  if (first < 0) {
    $("library-detail").classList.add("hidden");
    libraryState.currentIndex = -1;
    renderLibraryList();
    return;
  }
  const index = libraryState.items.findIndex((p) => p.arxiv_id === state.detailId);
  await selectLibraryPaper(libraryState.matches[index] ? index : first);
}

function renderLibraryList() {
  $("library-list").innerHTML = libraryState.items
    .map((p, i) => {
      if (!libraryState.matches[i]) return "";
      const cat = escapeHtml((p.categories || [])[0] || "");
      const checked = libraryState.selected.has(p.arxiv_id) ? "checked" : "";
      return `
      <div class="fetch-item ${i === libraryState.currentIndex ? "selected" : ""}" data-index="${i}">
        <div class="check-cell">
          <input type="checkbox" aria-label="选择论文" class="select-box" data-id="${escapeHtml(p.arxiv_id)}" ${checked} />
          <button class="title">${escapeHtml(p.title)}</button>
        </div>
        <div class="meta">
          <span class="cat">${cat}</span>
          <span>${escapeHtml(p.arxiv_id)}</span>
        </div>
        <div class="meta">发送于 ${fmtTime(p.sent_at)} · ${(p.sessions || []).length} 个会话</div>
      </div>`;
    })
    .join("");
}

async function selectLibraryPaper(index) {
  const paper = libraryState.items[index];
  if (!paper) return;
  libraryState.currentIndex = index;
  renderLibraryList();
  try {
    await openDetail(paper.arxiv_id);
  } catch (e) {
    toast(`加载详情失败: ${e.message || e}`);
  }
}

function updateDeleteButton() {
  const btn = $("btn-delete-selected");
  $("delete-confirm").classList.add("hidden");
  const n = libraryState.selected.size;
  btn.classList.toggle("hidden", n === 0);
  btn.textContent = n > 0 ? `删除选中（${n}）` : "删除选中";
}

// 详情面板：展示完整信息、摘要、首页截图、卡片图片与重发入口
async function openDetail(arxivId) {
  const detail = await bridge.apiGet("papers/detail", { arxiv_id: arxivId });
  if (libraryState.items[libraryState.currentIndex]?.arxiv_id !== arxivId) return;
  state.detailId = arxivId;
  state.detail = detail;
  $("library-detail").classList.remove("hidden");
  $("detail-title").textContent = detail.title || arxivId;
  $("detail-meta").innerHTML = [
    escapeHtml(detail.arxiv_id || ""),
    escapeHtml((detail.authors || []).join(", ")),
    escapeHtml((detail.categories || []).join(", ")),
    `发送于 ${fmtTime(detail.sent_at)}`,
    escapeHtml((detail.sessions || []).join(" ・ ")),
  ]
    .filter(Boolean)
    .map((s) => `<span>${s}</span>`)
    .join("");

  // 操作按钮与各 tab 可用性（AI 总结 / 截图 / 卡片按需显示）
  $("btn-detail-pdf").classList.toggle("hidden", !(detail.has_pdf ?? detail.pdf_file));
  $("detail-arxiv-link").href = "https://arxiv.org/abs/" + encodeURIComponent(arxivId).replace("%2F", "/");
  document.querySelector('[data-dtab="summary"]').style.display = detail.llm_summary ? "" : "none";
  document.querySelector('[data-dtab="screenshot"]').style.display = detail.has_screenshot ? "" : "none";
  document.querySelector('[data-dtab="card"]').style.display = detail.has_card ? "" : "none";
  // 重置发送预览状态，渲染卡片默认跟随当前按图发送配置
  state.detailPreview = null;
  state.detailPreviewTab = "plain";
  moveTemplatePicker("detail", false);
  document.querySelectorAll(".pvtab").forEach((t) =>
    t.classList.toggle("active", t.dataset.pvtab === "plain")
  );
  $("detail-preview-as-image").checked = !!(
    state.overview?.config?.send_as_image
  );
  switchDetailTab("abstract", arxivId);
}

function switchDetailTab(tab, arxivId) {
  const detail = state.detail || {};
  document.querySelectorAll(".dtab").forEach((t) =>
    t.classList.toggle("active", t.dataset.dtab === tab)
  );
  const textEl = $("detail-abstract");
  const imgWrap = $("detail-image-wrap");
  const img = $("detail-image");
  const panel = $("detail-preview-panel");
  // 发送预览 tab：按当前配置渲染，其余 tab 隐藏该面板
  if (tab === "preview") {
    textEl.classList.add("hidden");
    imgWrap.classList.add("hidden");
    panel.classList.remove("hidden");
    renderDetailPreview();
    return;
  }
  panel.classList.add("hidden");
  // 文本类 tab：摘要（含中文翻译）与 AI 总结
  if (tab === "abstract" || tab === "summary") {
    if (tab === "abstract") {
      const original = detail.abstract || "（无摘要）";
      textEl.textContent = detail.abstract_zh
        ? `【中文翻译】\n${detail.abstract_zh}\n\n【英文原文】\n${original}`
        : original;
    } else {
      textEl.textContent = detail.llm_summary || "（无 AI 总结）";
    }
    textEl.classList.remove("hidden");
    imgWrap.classList.add("hidden");
    return;
  }
  textEl.classList.add("hidden");
  imgWrap.classList.remove("hidden");
  // 首页截图缩小展示，卡片图片保持较大尺寸
  imgWrap.classList.toggle("shot", tab === "screenshot");
  const endpoint = tab === "screenshot" ? "papers/screenshot" : "papers/card";
  img.src = "";
  img.alt = "加载中…";
  bridgeImageUrl(endpoint, arxivId)
    .then((url) => {
      if (url) img.src = url;
      else img.alt = "图片不可用";
    })
    .catch(() => {
      img.alt = "图片加载失败";
    });
}

// 经桥接 GET 拉取图片（base64 JSON），转为 data URL 展示
async function bridgeImageUrl(endpoint, arxivId) {
  const res = await bridge.apiGet(endpoint, { arxiv_id: arxivId, format: "base64" });
  return res && res.data_url ? res.data_url : "";
}

// 渲染发送预览内容（纯文本 / Markdown / 卡片图片）
function renderDetailPreview() {
  const pv = state.detailPreview;
  const textEl = $("detail-preview-text");
  const imgWrap = $("detail-preview-image-wrap");
  if (!pv) {
    textEl.textContent = "点击「渲染预览」按当前发送配置生成预览";
    textEl.classList.remove("hidden");
    imgWrap.classList.add("hidden");
    return;
  }
  const tab = state.detailPreviewTab;
  if (tab === "image") {
    if (pv.image_base64) {
      $("detail-preview-image").src = `data:image/jpeg;base64,${pv.image_base64}`;
      imgWrap.classList.remove("hidden");
      textEl.classList.add("hidden");
    } else {
      textEl.textContent = pv.image_error
        ? `卡片渲染失败: ${pv.image_error}`
        : "勾选「渲染卡片图片」后点击「渲染预览」生成卡片图片";
      textEl.classList.remove("hidden");
      imgWrap.classList.add("hidden");
    }
  } else {
    textEl.textContent = pv[tab] || "";
    textEl.classList.remove("hidden");
    imgWrap.classList.add("hidden");
  }
}

// 调用 papers/preview 接口，按当前发送配置渲染已存论文的预览
async function loadDetailPreview() {
  if (!state.detailId) return;
  const btn = $("btn-detail-preview");
  btn.disabled = true;
  btn.textContent = "渲染中…";
  try {
    const detail = state.detail;
    const template = $("detail-template").value;
    const result = await bridge.apiPost("papers/preview", {
      arxiv_id: state.detailId,
      session: $("detail-session").value.trim(),
      send_abstract: optionalFlag("detail-send-abstract"),
      screenshot_pdf: optionalFlag("detail-screenshot"),
      image_template: template || undefined,
      send_as_image: $("detail-preview-as-image").checked,
    });
    if (detail !== state.detail || template !== $("detail-template").value) return;
    state.detailPreview = result;
    renderDetailPreview();
    // 渲染出的卡片已持久化到论文库，更新「卡片图片」tab 可用性
    if (state.detailPreview.image_base64) {
      state.detail = { ...(state.detail || {}), has_card: true };
      document.querySelector('[data-dtab="card"]').style.display = "";
    }
  } catch (e) {
    toast(`预览失败: ${e.message || e}`);
  } finally {
    btn.disabled = false;
    btn.textContent = "渲染预览";
  }
}

async function onLibraryClick(event) {
  const box = event.target.closest(".select-box");
  if (box) {
    if (box.checked) libraryState.selected.add(box.dataset.id);
    else libraryState.selected.delete(box.dataset.id);
    updateDeleteButton();
    return;
  }

  const item = event.target.closest(".fetch-item");
  if (item) await selectLibraryPaper(Number(item.dataset.index));
}

async function deleteSelected() {
  const ids = [...libraryState.selected];
  if (!ids.length) return;
  const btn = $("btn-confirm-delete");
  btn.disabled = true;
  try {
    const res = await bridge.apiPost("papers/delete", { arxiv_ids: ids });
    toast(`已删除 ${res.removed} 篇，剩余 ${res.count} 篇（${fmtSize(res.total_size_bytes)}）`);
    await loadOverview();
    await loadLibrary();
  } catch (e) {
    toast(`删除失败: ${e.message || e}`);
  } finally {
    btn.disabled = false;
  }
}

async function cleanupLibrary() {
  const btn = $("btn-cleanup");
  btn.disabled = true;
  try {
    const res = await bridge.apiPost("papers/cleanup", {});
    toast(`清理完成：移除 ${res.removed} 条过期记录，剩余 ${res.count} 篇（${fmtSize(res.total_size_bytes)}）`);
    await loadOverview();
    await loadLibrary();
  } catch (e) {
    toast(`清理失败: ${e.message || e}`);
  } finally {
    btn.disabled = false;
  }
}

// ── 获取论文 ──────────────────────────────────────────

async function fetchPapers() {
  const btn = $("btn-fetch");
  btn.disabled = true;
  btn.textContent = "获取中…";
  try {
    const mode = $("fetch-mode").value;
    const res = await bridge.apiPost("fetch", {
      mode,
      query: $("fetch-query").value.trim(),
      max_results: Number($("fetch-count").value) || undefined,
    });
    state.fetchedPapers = res.papers || [];
    state.selectedIndex = -1;
    state.preview = null;
    $("fetch-split").classList.toggle("unselected", !state.fetchedPapers.length);
    if (state.fetchedPapers.length) {
      selectPaper(0);
    } else {
      renderFetchList();
      $("preview-pane").classList.add("hidden");
    }
  } catch (e) {
    toast(`获取失败: ${e.message || e}`);
  } finally {
    btn.disabled = false;
    btn.textContent = "获取论文";
  }
}

function renderFetchList() {
  const list = $("fetch-list");
  if (!state.fetchedPapers.length) {
    list.innerHTML = '<div class="empty">未找到符合条件的论文</div>';
    return;
  }
  list.innerHTML = state.fetchedPapers
    .map(
      (p, i) => `
    <div class="fetch-item ${i === state.selectedIndex ? "selected" : ""}" data-index="${i}">
      <button class="title">${escapeHtml(p.title)}</button>
      <div class="meta">${escapeHtml(p.arxiv_id)} · ${escapeHtml((p.categories || []).join(", "))}</div>
    </div>`
    )
    .join("");
}

function selectPaper(index) {
  state.selectedIndex = index;
  state.preview = null;
  renderFetchList();
  const paper = state.fetchedPapers[index];
  $("preview-pane").classList.remove("hidden");
  $("preview-title").textContent = paper.title;
  $("preview-meta").textContent = [paper.arxiv_id, (paper.authors || []).join(", ")].filter(Boolean).join(" · ");
  state.previewTab = "plain";
  moveTemplatePicker("send", false);
  document.querySelectorAll(".ptab").forEach((tab) =>
    tab.classList.toggle("active", tab.dataset.ptab === "plain")
  );
  $("preview-text").textContent = paper.abstract || "点击「预览样式」查看发送效果";
  $("preview-image-wrap").classList.add("hidden");
  $("preview-text").classList.remove("hidden");
}

// ── 预览与发送 ────────────────────────────────────────

function currentPaper() {
  return state.selectedIndex >= 0 ? state.fetchedPapers[state.selectedIndex] : null;
}

function renderPreview() {
  const preview = state.preview;
  if (!preview) return;
  const tab = state.previewTab;
  if (tab === "image") {
    if (preview.image_base64) {
      $("preview-image").src = `data:image/jpeg;base64,${preview.image_base64}`;
      $("preview-image-wrap").classList.remove("hidden");
      $("preview-text").classList.add("hidden");
    } else {
      $("preview-text").textContent = preview.image_error
        ? `卡片渲染失败: ${preview.image_error}`
        : "将消息形式设为「整篇卡片」后点击「预览样式」生成卡片图片";
      $("preview-text").classList.remove("hidden");
      $("preview-image-wrap").classList.add("hidden");
    }
  } else {
    $("preview-text").textContent = preview[tab] || "";
    $("preview-text").classList.remove("hidden");
    $("preview-image-wrap").classList.add("hidden");
  }
}

async function loadPreview() {
  const paper = currentPaper();
  if (!paper) {
    toast("请先选择一篇论文");
    return;
  }
  const request = Symbol();
  state.previewRequest = request;
  const btn = $("btn-preview");
  if (state.previewTab === "image") {
    $("preview-image-wrap").classList.add("hidden");
    $("preview-text").classList.remove("hidden");
    $("preview-text").textContent = "正在渲染论文卡片…";
  }
  btn.disabled = true;
  btn.textContent = "渲染中…";
  try {
    const preview = await bridge.apiPost("preview", {
      paper,
      session: $("send-session").value.trim(),
      send_as_image: state.previewTab === "image" || optionalFlag("send-as-image"),
      send_abstract: optionalFlag("send-abstract"),
      image_template: $("send-template").value.trim() || undefined,
    });
    if (paper !== currentPaper() || state.previewRequest !== request) return;
    state.preview = preview;
    renderPreview();
  } catch (e) {
    if (paper === currentPaper() && state.previewRequest === request) {
      state.preview = { image_error: e.message || String(e) };
      renderPreview();
      toast(`预览失败: ${e.message || e}`);
    }
  } finally {
    if (state.previewRequest === request) {
      btn.disabled = false;
      btn.textContent = "预览样式";
    }
  }
}

async function sendPaper() {
  const paper = currentPaper();
  const session = $("send-session").value.trim();
  if (!paper) {
    toast("请先选择一篇论文");
    return;
  }
  if (!session) {
    toast("请填写目标会话 UMO");
    return;
  }
  const btn = $("btn-send");
  btn.disabled = true;
  btn.textContent = "发送中…";
  try {
    const res = await bridge.apiPost("send", {
      paper,
      session,
      text_format: $("send-format").value,
      send_as_image: optionalFlag("send-as-image"),
      send_abstract: optionalFlag("send-abstract"),
      attach_pdf: optionalFlag("send-attach-pdf"),
      screenshot_pdf: optionalFlag("send-screenshot"),
      image_template: $("send-template").value.trim() || undefined,
    });
    const form = $("send-session").closest(".send-form");
    form.querySelectorAll("select").forEach((select) => select.value = "auto");
    $("send-template").value = "";
    state.preview = null;
    if (state.previewTab === "image") {
      $("preview-image-wrap").classList.add("hidden");
      $("preview-text").classList.remove("hidden");
      $("preview-text").textContent = "本次发送已完成，点击「预览样式」查看机器人当前模板。";
    }
    toast(`发送成功，共 ${res.chains} 条消息`);
    await loadOverview();
    await loadLibrary();
  } catch (e) {
    toast(`发送失败: ${e.message || e}`);
  } finally {
    btn.disabled = false;
    btn.textContent = "发送到会话";
  }
}

async function triggerPush() {
  const btn = $("btn-trigger");
  btn.disabled = true;
  try {
    await bridge.apiPost("push/trigger", {});
    toast("定时推送已触发，请查看日志确认结果");
    await loadOverview();
    await loadLibrary();
  } catch (e) {
    toast(`触发失败: ${e.message || e}`);
  } finally {
    btn.disabled = false;
  }
}

// ── 设置（在线修改配置） ──────────────────────────────

// Both editors use the plugin schema for field order, defaults and labels.
function element(parent, tag, className, text = "") {
  const node = document.createElement(tag);
  node.className = className;
  node.textContent = text;
  parent.append(node);
  return node;
}

function renderTemplatePicker(picker, value, inherit, onChange) {
  picker.replaceChildren();
  const head = element(picker, "div", "template-head");
  element(head, "span", "", "卡片模板");
  const select = element(head, "select", "input");
  select.setAttribute("aria-label", "卡片模板");
  if (inherit) select.add(new Option(inherit, ""));
  const grid = element(picker, "div", "template-grid");
  const names = new Set(state.overview?.templates || []);
  if (value) names.add(value);
  for (const cover of $("card-covers").children) {
    const name = cover.dataset.name;
    const title = cover.alt;
    names.delete(name);
    select.add(new Option(title, name));
    const button = element(grid, "button", "template-tile");
    button.type = "button";
    button.dataset.template = name;
    const img = cover.cloneNode();
    img.alt = "";
    button.append(img);
    element(button, "span", "", title);
    button.onclick = () => {
      select.value = name;
      select.dispatchEvent(new Event("change", { bubbles: true }));
    };
  }
  for (const name of names) select.add(new Option(name, name));
  select.value = value || (inherit ? "" : "arxiv");
  const highlight = () => {
    for (const tile of grid.children) {
      tile.setAttribute("aria-pressed", String(tile.dataset.template === select.value));
    }
  };
  highlight();
  select.onchange = () => {
    highlight();
    onChange(select.value);
  };
  return select;
}

// The preview and the delivery form share one control and one selected value.
function moveTemplatePicker(prefix, preview) {
  $(prefix + (preview ? "-preview-slot" : "-options-slot")).append($(prefix + "-picker"));
}

function renderFields(parent, items, values) {
  const conditions = [];
  for (const [key, meta] of Object.entries(items)) {
    if (meta.invisible) continue;
    if (meta.type === "object") {
      const block = element(parent, "section", "settings-layer");
      element(block, "h4", "", meta.description);
      element(block, "p", "muted", meta.hint);
      values[key] ??= {};
      renderFields(block, meta.items, values[key]);
      continue;
    }
    if (meta.type === "template_list") {
      const block = element(parent, "section", "instances");
      const head = element(block, "div", "instances-head");
      element(head, "h4", "", meta.description);
      const add = element(head, "button", "btn small", "添加机器人");
      add.type = "button";
      element(block, "p", "muted", meta.hint);
      const entries = (values[key] ??= []);
      const bots = state.overview?.platforms || [];
      const choices = element(block, "datalist", "");
      choices.id = "bot-list";
      for (const bot of bots) choices.append(new Option(bot.name, bot.id));
      const refresh = () => {
        const used = new Set();
        for (const field of block.querySelectorAll('[name="bot_id"]')) {
          const id = field.value.trim();
          const bot = bots.find((item) => item.id === id);
          field.setCustomValidity(!id ? "请填写机器人 ID。" : used.has(id) ? "此机器人已有设置，请修改原有条目。" : "");
          if (id) used.add(id);
          const row = field.closest(".instance-row");
          row.querySelector(".bot-adapter").textContent = bot?.name || (id ? "未连接" : "请选择机器人");
          for (const key of ["forward_mode", "bot_name", "text_format"]) {
            const input = row.querySelector('[name="' + key + '"]');
            const onebot = bot?.name === "aiocqhttp";
            input.closest("label").classList.toggle("hidden", !!bot && (key === "text_format" ? onebot : !onebot));
          }
        }
      };
      const addRow = (entry) => {
        const row = element(block, "div", "instance-row");
        const bar = element(row, "div", "bot-bar");
        element(bar, "span", "bot-adapter");
        entry.__template_key = "instance";
        renderFields(row, meta.templates.instance.items, entry);
        row.querySelector('[name="bot_id"]').addEventListener("input", refresh);
        const remove = element(bar, "button", "btn small", "移除设置");
        remove.type = "button";
        remove.onclick = () => {
          entries.splice(entries.indexOf(entry), 1);
          row.remove();
          refresh();
        };
      };
      entries.forEach(addRow);
      refresh();
      add.onclick = () => {
        const entry = { bot_id: "" };
        entries.push(entry);
        addRow(entry);
        refresh();
        block.lastChild.querySelector('[name="bot_id"]').focus();
      };
      continue;
    }

    if (key === "image_template") {
      const picker = element(parent, "div", "template-picker");
      const inherit = meta.default === "" ? "跟随全局" : "";
      const select = renderTemplatePicker(picker, values[key] ?? meta.default, inherit,
        (value) => { values[key] = value; });
      select.name = key;
      element(picker, "small", "muted", "仅在整篇卡片模式下生效。自定义模板可从上方列表选择。");
      continue;
    }
    const flag = meta.type === "bool";
    const list = meta.type === "list";
    const label = element(parent, "label", flag ? "toggle" : "");
    const title = element(label, "span", flag ? "check" : "",
      meta.description + (list ? "（每行一个）" : ""));
    const tag = meta.options ? "select" : list || meta.type === "text" ? "textarea" : "input";
    const input = element(label, tag, flag ? "" : "input");
    input.name = key;
    const value = (values[key] ??= meta.default);
    if (flag) {
      input.type = "checkbox";
      input.checked = value;
      title.prepend(input);
    } else {
      if (meta.options) {
        meta.options.forEach((option, i) => input.add(new Option(meta.labels?.[i] || option, option)));
      } else if (meta.type === "int") {
        input.type = "number";
        input.min = meta.min ?? 1;
        if (meta.max) input.max = meta.max;
        input.required = true;
      } else if (key === "push_time") {
        input.type = "time";
        input.required = true;
      } else if (key === "bot_id") {
        input.setAttribute("list", "bot-list");
        input.placeholder = "选择或填写机器人 ID";
        input.pattern = "[^:!]+";
        input.required = true;
      } else if (meta._special === "select_provider") {
        input.placeholder = "提供商 ID";
      }
      input.value = list ? value.join("\n") : value;
    }
    if (meta.hint) element(label, "small", "muted", meta.hint);
    if (meta.condition) {
      conditions.push(() => label.classList.toggle("hidden",
        Object.entries(meta.condition).some(([k, v]) => values[k] !== v)));
    }
    input.oninput = () => {
      if (flag) values[key] = input.checked;
      else if (list) values[key] = input.value.split("\n").map((s) => s.trim()).filter(Boolean);
      else if (meta.type === "int") values[key] = input.valueAsNumber;
      else values[key] = meta.type === "text" ? input.value : input.value.trim();
      conditions.forEach((refresh) => refresh());
    };
  }
  conditions.forEach((refresh) => refresh());
}

async function loadConfigForm() {
  const form = $("settings-form");
  $("save-settings-bottom").disabled = $("btn-save-config").disabled = true;
  try {
    const { schema, ...config } = await bridge.apiGet("config");
    form.replaceChildren();
    const nav = $("settings-nav");
    nav.replaceChildren();
    for (const [key, meta] of Object.entries(schema)) {
      const block = element(form, "section", "settings-block");
      block.id = "settings-" + key;
      const jump = element(nav, "button", "", meta.description);
      const number = document.createElement("span");
      number.textContent = String(nav.children.length).padStart(2, "0");
      jump.prepend(number);
      jump.onclick = () => block.scrollIntoView({ block: "start" });
      element(block, "h3", "", meta.description);
      element(block, "p", "muted", meta.hint);
      const fields = key === "platform_config" ? element(block, "div", "layers") : block;
      renderFields(fields, meta.items, config[key]);
    }
    $("confirm-clear").checked = false;
    $("clear-warning").classList.add("hidden");
    const storage = form.elements.namedItem("store_papers");
    storage.addEventListener("change", () => {
      $("confirm-clear").checked = false;
      $("clear-warning").classList.toggle("hidden",
        storage.checked || !state.savedConfig.storage_config.store_papers);
    });
    state.fullConfig = config;
    state.savedConfig = structuredClone(config);
    $("config-status").textContent = "";
    $("save-settings-bottom").disabled = $("btn-save-config").disabled = false;
    updateSettingsNav();
  } catch (e) {
    toast(`读取配置失败: ${e.message || e}`);
  }
}

function updateSettingsNav() {
  const nav = $("settings-nav");
  if ($("tab-settings").classList.contains("hidden") || !nav.children.length) return;
  const groups = [...$("settings-form").children];
  const atBottom = window.scrollY + window.innerHeight >= root.scrollHeight - 2;
  let current = 0;
  groups.forEach((block, i) => {
    if (atBottom || block.getBoundingClientRect().top <= 155) current = i;
  });
  [...nav.children].forEach((btn, i) => btn.classList.toggle("active", i === current));
}

async function saveConfigForm() {
  if (!$("settings-form").reportValidity()) return;
  const config = state.fullConfig;
  if (state.savedConfig.storage_config.store_papers && !config.storage_config.store_papers &&
      !$("confirm-clear").checked) {
    $("clear-warning").classList.remove("hidden");
    $("confirm-clear").focus();
    toast("请确认是否清空论文库");
    return;
  }

  const btn = $("btn-save-config");
  $("save-settings-bottom").disabled = btn.disabled = true;
  const storageChanged = state.savedConfig.storage_config.store_papers !== config.storage_config.store_papers;
  try {
    for (const [group, fields] of Object.entries(config)) {
      const previous = state.savedConfig[group];
      const changes = Object.entries(fields).filter(([key, value]) =>
        JSON.stringify(previous[key]) !== JSON.stringify(value));
      if (!changes.length) continue;
      const values = structuredClone(Object.fromEntries(changes));
      await bridge.apiPost("config", { group, values });
      Object.assign(previous, values);
    }
    $("clear-warning").classList.add("hidden");
    $("config-status").textContent = "配置已保存";
    toast("配置已保存");
    await loadOverview();
    if (storageChanged) await loadLibrary();
  } catch (e) {
    toast(`保存失败: ${e.message || e}`);
    $("config-status").textContent = "保存失败";
  } finally {
    $("save-settings-bottom").disabled = btn.disabled = false;
  }
}

// ── 重发已推送论文 ─────────────────────────────────────

async function resendDetail() {
  const arxivId = state.detailId;
  const session = $("detail-session").value.trim();
  if (!arxivId) return;
  if (!session) {
    toast("请填写目标会话 UMO");
    return;
  }
  const btn = $("btn-resend");
  btn.disabled = true;
  btn.textContent = "发送中…";
  try {
    const res = await bridge.apiPost("resend", {
      arxiv_id: arxivId,
      session,
      text_format: $("detail-format").value,
      send_as_image: optionalFlag("detail-as-image"),
      send_abstract: optionalFlag("detail-send-abstract"),
      attach_pdf: optionalFlag("detail-attach-pdf"),
      screenshot_pdf: optionalFlag("detail-screenshot"),
      image_template: $("detail-template").value.trim() || undefined,
    });
    const form = $("detail-session").closest(".send-form");
    form.querySelectorAll("select").forEach((select) => select.value = "auto");
    $("detail-template").value = "";
    state.detailPreview = null;
    toast(`重发成功，共 ${res.chains} 条消息`);
    await loadOverview();
    await loadLibrary();
  } catch (e) {
    toast(`重发失败: ${e.message || e}`);
  } finally {
    btn.disabled = false;
    btn.textContent = "重发此论文";
  }
}

// ── 事件绑定与初始化 ──────────────────────────────────

function bindEvents() {
  document.querySelectorAll(".tab").forEach((tab) => {
    tab.addEventListener("click", () => {
      if (tab.classList.contains("active")) return;
      document.querySelectorAll(".tab").forEach((t) => {
        t.classList.remove("active");
        t.removeAttribute("aria-current");
      });
      tab.classList.add("active");
      tab.setAttribute("aria-current", "page");
      window.scrollTo(0, 0);
      const name = tab.dataset.tab;
      $("tab-library").classList.toggle("hidden", name !== "library");
      $("tab-fetcher").classList.toggle("hidden", name !== "fetcher");
      $("tab-settings").classList.toggle("hidden", name !== "settings");
      if (name === "settings" && !state.fullConfig) loadConfigForm();
      updateSettingsNav();
    });
  });

  document.querySelectorAll(".ptab").forEach((tab) => {
    tab.addEventListener("click", () => {
      document.querySelectorAll(".ptab").forEach((t) => t.classList.remove("active"));
      tab.classList.add("active");
      state.previewTab = tab.dataset.ptab;
      moveTemplatePicker("send", state.previewTab === "image");
      if (state.previewTab === "image" && !state.preview?.image_base64) loadPreview();
      else if (state.preview) renderPreview();
      else loadPreview();
    });
  });

  $("fetch-mode").addEventListener("change", () => {
    const mode = $("fetch-mode").value;
    $("fetch-query").disabled = mode === "latest";
    $("fetch-query").required = mode !== "latest";
    $("fetch-count").disabled = mode === "id";
    $("fetch-query").placeholder =
      mode === "search"
        ? "搜索关键词，如 diffusion model"
        : mode === "id"
          ? "arXiv ID 或链接，如 2501.12345"
          : "最新模式无需填写";
  });

  $("fetch-list").addEventListener("click", (event) => {
    const item = event.target.closest(".fetch-item");
    if (item) selectPaper(Number(item.dataset.index));
  });

  $("library-list").addEventListener("click", onLibraryClick);
  $("btn-start").onclick = () => {
    const destination = state.overview.storage.enabled ? "fetcher" : "settings";
    document.querySelector('[data-tab="' + destination + '"]').click();
  };
  $("filter-library").oninput = filterLibrary;
  $("btn-more").onclick = async () => {
    $("btn-more").disabled = true;
    try {
      await loadLibrary(true);
    } catch (e) {
      toast(`加载失败: ${e.message || e}`);
    } finally {
      $("btn-more").disabled = false;
    }
  };
  $("btn-delete-selected").onclick = () => {
    $("delete-message").textContent = `删除选中的 ${libraryState.selected.size} 篇论文及其 PDF、截图与卡片？此操作无法撤销。`;
    $("delete-confirm").classList.remove("hidden");
    $("btn-cancel-delete").focus();
  };
  $("btn-cancel-delete").onclick = () => $("delete-confirm").classList.add("hidden");
  $("btn-confirm-delete").onclick = deleteSelected;
  window.addEventListener("scroll", updateSettingsNav, { passive: true });
  $("save-settings-bottom").onclick = saveConfigForm;
  $("detail-arxiv-link").addEventListener("click", (event) => {
    const url = $("detail-arxiv-link").getAttribute("href") || "";
    if (!url || url === "#") {
      event.preventDefault();
      return;
    }
    // Dashboard iframe may block default target=_blank navigation; open explicitly.
    event.preventDefault();
    const opened = window.open(url, "_blank", "noopener,noreferrer");
    if (!opened) {
      // Popup blocked: fall back to same-tab navigation.
      window.top.location.href = url;
    }
  });

  $("btn-detail-pdf").addEventListener("click", async () => {
    if (!state.detailId) return;
    try {
      const filename = state.detail.pdf_file || state.detailId.replace("/", "_") + ".pdf";
      await bridge.download("papers/pdf", { arxiv_id: state.detailId }, filename);
    } catch (e) {
      toast(`下载失败: ${e.message || e}`);
    }
  });

  // 详情面板：tab 切换
  document.querySelectorAll(".dtab").forEach((tab) => {
    tab.addEventListener("click", () => {
      if (state.detailId) switchDetailTab(tab.dataset.dtab, state.detailId);
    });
  });

  // 发送预览：子 tab 切换与渲染按钮
  document.querySelectorAll(".pvtab").forEach((tab) => {
    tab.addEventListener("click", () => {
      document.querySelectorAll(".pvtab").forEach((t) => t.classList.remove("active"));
      tab.classList.add("active");
      state.detailPreviewTab = tab.dataset.pvtab;
      moveTemplatePicker("detail", state.detailPreviewTab === "image");
      if (state.detailPreviewTab === "image") $("detail-preview-as-image").checked = true;
      renderDetailPreview();
    });
  });
  $("btn-detail-preview").addEventListener("click", loadDetailPreview);

  $("send-session").addEventListener("input", updateSessionPlatform);
  $("fetch-form").onsubmit = (event) => {
    event.preventDefault();
    fetchPapers();
  };
  $("btn-preview").addEventListener("click", loadPreview);
  $("btn-send").addEventListener("click", sendPaper);
  $("btn-trigger").addEventListener("click", triggerPush);
  $("btn-cleanup").addEventListener("click", cleanupLibrary);
  $("btn-resend").addEventListener("click", resendDetail);
  $("btn-save-config").addEventListener("click", saveConfigForm);
  $("btn-reload-config").addEventListener("click", loadConfigForm);
  $("detail-session").addEventListener("input", updateSessionPlatform);
  $("btn-reload-library").addEventListener("click", async (event) => {
    const btn = event.currentTarget;
    btn.disabled = true;
    try {
      await loadOverview();
      await loadLibrary();
      toast("已刷新");
    } catch (e) {
      toast(`刷新失败: ${e.message || e}`);
    } finally {
      btn.disabled = false;
    }
  });
}

(async function init() {
  try {
    if (!bridge) throw new Error("请在 AstrBot 管理面板中打开此插件页面");
    const context = await bridge.ready();
    const applyTheme = (ctx) => {
      if (typeof ctx?.isDark === "boolean") root.dataset.theme = ctx.isDark ? "dark" : "light";
    };
    applyTheme(context);
    bridge.onContext?.(applyTheme);
    bindEvents();
    await loadOverview();
    await loadLibrary();
  } catch (e) {
    toast(`初始化失败: ${e.message || e}`, 6000);
  }
})();
