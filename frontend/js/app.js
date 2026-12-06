import { initNotebook } from "./notebook.js";
import { initLibrary } from "./library.js";
import { Api } from "./api.js";
import { createMicSession, formatDuration } from "./audio.js";
import { ICONS } from "./icons.js";
import { renderMarkdownAndMath, renderInferenceStats } from "./render.js";
import { initWorkWorkspace } from "./work.js";

const $ = (id) => document.getElementById(id);
const ASSET_V = document.querySelector('meta[name="rigel-asset-version"]')?.content || "20261203";

const state = {
  appMode: localStorage.getItem("rigel_app_mode") === "work" ? "work" : "chat",
  auth: null,
  curatedModels: [],
  allModels: [],
  selectedModelId: null,
  modelStatus: null,
  healthStatus: null,
  settings: null,
  conversations: [],
  activeConvId: null,
  activeConvDetails: null,
  activeArtifacts: [],
  selectedArtifactId: null,
  inspectorZoom: 1,
  lightboxZoom: 1,
  attachments: [],
  uploadsInFlight: 0,
  uploadQueue: Promise.resolve(),
  streaming: false,
  sendLock: false,
  streamConvId: null,
  abortCtrl: null,
  userScrolledUp: false,
  loadPollTimer: null,
  reasoningMode: "auto",
  reasoningVisibility: localStorage.getItem("rigel_reasoning_vis") || "collapsed",
  themePref: localStorage.getItem("rigel_theme") || "dark",
  expandedReasoning: {},
  micSession: null,
  lastCtxMetrics: null,
  lastGenMetrics: null,
  lastRouting: null,
  lastOrchMeta: null,
};

function resolveTheme(pref) {
  if (pref === "system") {
    return window.matchMedia?.("(prefers-color-scheme: light)").matches ? "light" : "dark";
  }
  return pref === "light" ? "light" : "dark";
}

function applyTheme(pref) {
  state.themePref = ["dark", "light", "system"].includes(pref) ? pref : "dark";
  localStorage.setItem("rigel_theme", state.themePref);
  const actual = resolveTheme(state.themePref);
  document.documentElement.setAttribute("data-theme", actual);
  const hljsLink = $("hljs-theme");
  if (hljsLink) {
    hljsLink.href = actual === "light"
      ? `/static/vendor/hljs/github.min.css?v=${encodeURIComponent(ASSET_V)}`
      : `/static/vendor/hljs/github-dark.min.css?v=${encodeURIComponent(ASSET_V)}`;
  }
  const sel = $("set-theme-pref");
  if (sel) sel.value = state.themePref;
}

function setLiveStatus(text, show = true) {
  const el = $("live-indicator");
  if (!el) return;
  $("live-status-text").textContent = text;
  el.classList.toggle("hidden", !show);
}

function formatBytes(bytes) {
  const n = Number(bytes || 0);
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  return `${(n / (1024 * 1024)).toFixed(2)} MB`;
}

function isVisualArtifact(art) {
  const m = String(art?.mime_type || "").toLowerCase();
  const f = String(art?.filename || "").toLowerCase();
  return m.startsWith("image/") || /\.(png|jpe?g|svg)$/i.test(f);
}

function scrollChatToBottom(force = false, smooth = false) {
  const scroller = $("chat-scroll");
  if (!scroller) return;
  if (!force && state.userScrolledUp) return;
  if (force) state.userScrolledUp = false;
  if (smooth && typeof scroller.scrollTo === "function") {
    scroller.scrollTo({ top: scroller.scrollHeight, behavior: "smooth" });
  } else {
    scroller.scrollTop = scroller.scrollHeight;
  }
  $("scroll-bottom-btn")?.classList.add("hidden");
}

function updateScrollIndicator() {
  if (state.suppressScrollUpdate) return;
  const scroller = $("chat-scroll");
  const btn = $("scroll-bottom-btn");
  if (!scroller || !btn) return;
  const dist = scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight;
  if (dist > 32) {
    state.userScrolledUp = true;
    btn.classList.remove("hidden");
  } else {
    state.userScrolledUp = false;
    btn.classList.add("hidden");
  }
}

function injectIcons() {
  $("sidebar-toggle-btn").innerHTML = ICONS.sidebar;
  $("sidebar-close-btn").innerHTML = ICONS.sidebar;
  $("brand-icon").innerHTML = ICONS.spark;
  $("empty-emblem").innerHTML = ICONS.spark;
  $("new-chat-icon").innerHTML = ICONS.plus;
  $("search-icon").innerHTML = ICONS.search;
  $("menu-dots-btn").innerHTML = ICONS.dots;
  $("attach-icon").innerHTML = ICONS.attach;
  $("mic-btn").innerHTML = ICONS.mic;
  $("send-btn").innerHTML = ICONS.send;
  $("stop-btn").innerHTML = ICONS.stop;
  $("personal-search-icon").innerHTML = ICONS.globe;
  $("theme-btn").innerHTML = ICONS.sun;
  $("settings-btn").innerHTML = ICONS.settings;
  $("logout-btn").innerHTML = ICONS.logout;
  $("model-chevron").innerHTML = ICONS.chevron;
  $("drawer-icon").innerHTML = ICONS.drawer;
  $("drawer-close-btn").innerHTML = ICONS.close;
  $("scroll-down-icon").innerHTML = ICONS.arrowDown;
}

function selectedCuratedModel() {
  return (
    state.curatedModels.find((m) => m.id === state.selectedModelId) ||
    state.allModels.find((m) => m.id === state.selectedModelId) ||
    state.curatedModels[0] ||
    state.allModels[0] ||
    null
  );
}

function renderModelSelector() {
  const menu = $("model-menu");
  menu.replaceChildren();

  const items = state.curatedModels.length ? state.curatedModels : state.allModels.slice(0, 7);
  if (!state.selectedModelId && items.length) {
    const everyday = items.find((m) => m.profile_key === "gemma4_e4b") || items[0];
    state.selectedModelId = everyday.id;
  }

  const cur = selectedCuratedModel();
  $("model-trigger-label").textContent = cur ? cur.label : "No model found";
  const pill = $("model-trigger-pill");
  if (cur && !cur.available) {
    pill.textContent = "Limited";
    pill.classList.remove("hidden");
  } else {
    pill.classList.add("hidden");
  }
  updateComposerCapabilities(cur);

  for (const m of items) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = `model-option ${m.id === state.selectedModelId ? "selected" : ""} ${m.available ? "" : "unavailable"}`.trim();

    const head = document.createElement("div");
    head.className = "model-option-head";
    const nameSpan = document.createElement("span");
    nameSpan.textContent = m.label;

    const tags = document.createElement("span");
    tags.className = "cap-tags";
    for (const cap of m.capabilities || []) {
      const t = document.createElement("span");
      t.className = "cap-tag";
      t.textContent = cap;
      tags.append(t);
    }
    head.append(nameSpan, tags);

    const desc = document.createElement("div");
    desc.className = "model-option-desc";
    desc.textContent = m.purpose || "";

    btn.append(head, desc);
    if (!m.available && m.availability_note) {
      const note = document.createElement("div");
      note.className = "model-option-note";
      note.textContent = m.availability_note;
      btn.append(note);
    }

    btn.onclick = () => {
      state.selectedModelId = m.id;
      menu.classList.add("hidden");
      renderModelSelector();
    };
    menu.append(btn);
  }

  const sep = document.createElement("div");
  sep.className = "menu-sep";
  const advItem = document.createElement("button");
  advItem.type = "button";
  advItem.className = "menu-item";
  advItem.textContent = "Configure models & runtime…";
  advItem.onclick = () => {
    menu.classList.add("hidden");
    openSettingsModal("models");
  };
  menu.append(sep, advItem);
}

function updateComposerCapabilities(modelObj) {
  const micBtn = $("mic-btn");
  if (micBtn) {
    micBtn.classList.toggle("hidden", !modelObj?.audio_supported);
  }
  const sel = $("reasoning-mode");
  if (!sel) return;
  const rcaps = modelObj?.reasoning_capabilities || null;
  const supported = new Set(rcaps?.supported_modes || ["instant", "auto"]);
  const reasons = rcaps?.unsupported_reasons || {};
  for (const opt of sel.options) {
    const allowed = supported.has(opt.value);
    opt.disabled = !allowed;
    opt.title = allowed ? "" : (reasons[opt.value] || "Not supported on selected model");
  }
  if (!supported.has(sel.value)) {
    const fallback = supported.has("auto") ? "auto" : ([...supported][0] || "auto");
    sel.value = fallback;
    state.reasoningMode = fallback;
  }
}

function refreshModelLoadBanner(statusObj) {
  state.modelStatus = statusObj || state.modelStatus;
  const st = state.modelStatus;
  const bar = $("model-load-bar");
  const advCancel = $("adv-cancel-load-btn");
  if (!bar) return;
  if (st && st.state === "LOADING") {
    const elapsed = st.load_elapsed_ms ? ` (${(st.load_elapsed_ms / 1000).toFixed(0)}s)` : "";
    $("model-load-text").textContent = `${st.load_phase || "Loading model…"}${elapsed}`;
    bar.classList.remove("hidden");
    advCancel?.classList.remove("hidden");
  } else {
    bar.classList.add("hidden");
    advCancel?.classList.add("hidden");
  }
}

function startLoadStatusPoll() {
  if (state.loadPollTimer) return;
  state.loadPollTimer = setInterval(async () => {
    try {
      const st = await Api.get("/api/models/status");
      refreshModelLoadBanner(st);
      if (st.state !== "LOADING") {
        stopLoadStatusPoll();
      }
    } catch {
      stopLoadStatusPoll();
    }
  }, 700);
}

function stopLoadStatusPoll() {
  if (state.loadPollTimer) {
    clearInterval(state.loadPollTimer);
    state.loadPollTimer = null;
  }
}

async function refreshHealthIndicator() {
  try {
    const h = await Api.get("/api/health");
    state.healthStatus = h;
    const dot = $("search-status-dot");
    const chip = $("search-status-chip");
    const searchInfo = h?.services?.search || {};
    const offline = Boolean(h?.offline_mode);
    let cls = "online";
    let label = "Search ready";
    if (offline) {
      cls = "degraded";
      label = "Offline LAN";
    } else if (!searchInfo.agent_ok && !searchInfo.personal_ok) {
      cls = "offline";
      label = "Search offline";
    } else if (!searchInfo.agent_ok || !searchInfo.personal_ok) {
      cls = "degraded";
      label = "Search partial";
    }
    if (dot) {
      dot.className = `status-dot ${cls}`;
      dot.title = label;
    }
    if (chip) {
      chip.className = `search-chip ${cls}`;
      chip.textContent = label;
    }
  } catch {
    // Non-fatal
  }
}

async function loadModels() {
  const data = await Api.get("/api/models");
  state.curatedModels = data.curated_models || [];
  state.allModels = data.models || [];
  refreshModelLoadBanner(data.status || null);
  renderModelSelector();
}

async function loadConversations(q = "") {
  const url = q.trim() ? `/api/conversations?q=${encodeURIComponent(q.trim())}` : "/api/conversations";
  const data = await Api.get(url);
  state.conversations = data.conversations || [];

  const list = $("chat-list");
  list.replaceChildren();
  for (const c of state.conversations) {
    const row = document.createElement("div");
    row.className = `chat-item ${c.id === state.activeConvId ? "active" : ""}`.trim();
    row.onclick = () => openConversation(c.id);

    const title = document.createElement("span");
    title.className = "chat-item-title";
    title.textContent = c.title || "New chat";
    row.append(title);

    const acts = document.createElement("div");
    acts.className = "chat-item-actions";

    const ren = document.createElement("button");
    ren.type = "button";
    ren.className = "icon-btn";
    ren.title = "Rename";
    ren.innerHTML = ICONS.edit;
    ren.onclick = async (e) => {
      e.stopPropagation();
      const name = prompt("Rename chat:", c.title);
      if (name && name.trim()) {
        await Api.patch(`/api/conversations/${c.id}`, { title: name.trim() });
        await loadConversations($("conv-search").value);
      }
    };

    const del = document.createElement("button");
    del.type = "button";
    del.className = "icon-btn";
    del.title = "Delete";
    del.innerHTML = ICONS.trash;
    del.onclick = async (e) => {
      e.stopPropagation();
      if (!confirm(`Delete "${c.title}"?`)) return;
      await Api.del(`/api/conversations/${c.id}`);
      if (state.activeConvId === c.id) {
        state.activeConvId = null;
        state.activeArtifacts = [];
        closeInspector();
        $("messages-col").replaceChildren();
        updateEmptyStage(true);
      }
      await loadConversations($("conv-search").value);
      if (!state.activeConvId && state.conversations.length) {
        await openConversation(state.conversations[0].id);
      }
    };

    acts.append(ren, del);
    row.append(acts);
    list.append(row);
  }
}

async function createConversation() {
  const data = await Api.post("/api/conversations", {
    title: "New chat",
    model_id: state.selectedModelId || "gemma4-e4b-Q4_K_M.gguf",
    reasoning_mode: state.reasoningMode || "auto",
  });
  await loadConversations($("conv-search").value);
  await openConversation(data.conversation.id);
}

function updateEmptyStage(isEmpty) {
  $("stage").classList.toggle("is-empty", Boolean(isEmpty));
  if (isEmpty) $("scroll-bottom-btn")?.classList.add("hidden");
}

function formatReasoningLabel({ thinkingNow, durationMs, reasoningTokens }) {
  if (thinkingNow) {
    if (durationMs && durationMs >= 1000) {
      return `Thinking (${(durationMs / 1000).toFixed(1)} s)…`;
    }
    return "Thinking…";
  }
  if (durationMs && durationMs > 0) {
    const sec = (durationMs / 1000).toFixed(1);
    return `Thought for ${sec} seconds`;
  }
  if (reasoningTokens && reasoningTokens > 0) {
    return `Thought (${reasoningTokens} tokens)`;
  }
  return "Thought process";
}

function createReasoningBox(key, text, opts = {}) {
  const det = document.createElement("details");
  det.className = "reasoning-box";
  det.dataset.reasonKey = key;

  const hasSaved = Object.prototype.hasOwnProperty.call(state.expandedReasoning, key);
  const defaultOpen = hasSaved
    ? Boolean(state.expandedReasoning[key])
    : state.reasoningVisibility === "expanded";
  if (defaultOpen) det.open = true;

  det.addEventListener("toggle", () => {
    state.expandedReasoning[key] = det.open;
  });

  const sum = document.createElement("summary");
  sum.className = "reasoning-summary";
  if (opts.thinkingNow) {
    const dot = document.createElement("span");
    dot.className = "reasoning-dot";
    sum.append(dot);
  }
  const lbl = document.createElement("span");
  lbl.className = "reasoning-label";
  lbl.textContent = formatReasoningLabel(opts);
  sum.append(lbl);

  const body = document.createElement("div");
  body.className = "reasoning-body";
  body.append(renderMarkdownAndMath(text || ""));

  det.append(sum, body);
  return det;
}

function renderAudioCard(att, onRemove = null) {
  const card = document.createElement("div");
  card.className = "audio-card";
  const head = document.createElement("div");
  head.className = "audio-card-head";
  const lbl = document.createElement("span");
  const dur = att?.meta?.duration_s ? ` (${formatDuration(att.meta.duration_s)})` : "";
  lbl.textContent = `${att.filename || "audio"}${dur}`;
  head.append(lbl);
  if (onRemove) {
    const rm = document.createElement("button");
    rm.type = "button";
    rm.className = "btn xs";
    rm.textContent = "Remove";
    rm.onclick = onRemove;
    head.append(rm);
  }
  const player = document.createElement("audio");
  player.controls = true;
  player.preload = "metadata";
  player.src = att.url || `/api/attachments/${att.id}`;
  card.append(head, player);
  return card;
}

function updateDrawerButton() {
  const btn = $("drawer-toggle-btn");
  if (!btn) return;
  const count = state.activeArtifacts.length;
  btn.classList.toggle("hidden", count === 0);
  const badge = $("drawer-count-badge");
  if (badge) badge.textContent = count > 0 ? `Artifacts (${count})` : "Artifacts";
}

function registerConversationArtifacts(list) {
  for (const art of list || []) {
    if (!art?.id) continue;
    if (!state.activeArtifacts.some((x) => x.id === art.id)) {
      state.activeArtifacts.push(art);
    }
  }
  updateDrawerButton();
}

function openInspector(artifactId = null) {
  if (!state.activeArtifacts.length) return;
  const target = state.activeArtifacts.find((a) => a.id === artifactId) || state.activeArtifacts[state.activeArtifacts.length - 1];
  state.selectedArtifactId = target.id;
  state.inspectorZoom = 1;
  $("inspector-drawer").classList.remove("hidden");
  renderInspectorTabs();
  renderInspectorArtifact(target);
}

function closeInspector() {
  $("inspector-drawer").classList.add("hidden");
}

function renderInspectorTabs() {
  const wrap = $("inspector-tabs");
  wrap.replaceChildren();
  for (const art of state.activeArtifacts) {
    const b = document.createElement("button");
    b.type = "button";
    b.className = `inspector-tab ${art.id === state.selectedArtifactId ? "active" : ""}`.trim();
    b.textContent = art.filename || `Artifact #${art.id}`;
    b.onclick = () => openInspector(art.id);
    wrap.append(b);
  }
}

async function renderInspectorArtifact(art) {
  $("inspector-title").textContent = art.filename || `Artifact #${art.id}`;
  $("inspector-subtitle").textContent = `${art.mime_type || "file"} · ${formatBytes(art.byte_size)}`;
  $("ins-download-link").href = `${art.url || `/api/artifacts/${art.id}`}?download=1`;
  $("ins-zoom-reset").textContent = `${Math.round(state.inspectorZoom * 100)}%`;

  const body = $("inspector-body");
  body.replaceChildren();
  const toolbar = $("inspector-toolbar");
  toolbar.classList.remove("hidden");

  const visual = isVisualArtifact(art);
  $("ins-zoom-out").classList.toggle("hidden", !visual);
  $("ins-zoom-reset").classList.toggle("hidden", !visual);
  $("ins-zoom-in").classList.toggle("hidden", !visual);

  if (visual) {
    const stage = document.createElement("div");
    stage.className = "inspector-img-stage";
    const img = document.createElement("img");
    img.id = "inspector-preview-img";
    img.src = art.url || `/api/artifacts/${art.id}`;
    img.alt = art.filename || "Artifact";
    img.onclick = () => openLightbox(img.src, art.filename, `${img.src}?download=1`);
    stage.append(img);
    body.append(stage);
  } else {
    const loading = document.createElement("p");
    loading.className = "help-line";
    loading.textContent = "Loading preview…";
    body.append(loading);
    try {
      const prev = await Api.get(`/api/artifacts/${art.id}/preview`);
      body.replaceChildren();
      if (prev.mime_type === "text/csv" && Array.isArray(prev.headers) && prev.headers.length) {
        const tw = document.createElement("div");
        tw.className = "inspector-table-wrap";
        const tbl = document.createElement("table");
        const thead = document.createElement("thead");
        const hr = document.createElement("tr");
        for (const h of prev.headers) {
          const th = document.createElement("th");
          th.textContent = h;
          hr.append(th);
        }
        thead.append(hr);
        const tbody = document.createElement("tbody");
        for (const row of prev.rows || []) {
          const tr = document.createElement("tr");
          for (const cell of row) {
            const td = document.createElement("td");
            td.textContent = cell;
            tr.append(td);
          }
          tbody.append(tr);
        }
        tbl.append(thead, tbody);
        tw.append(tbl);
        body.append(tw);
        if (prev.truncated) {
          const note = document.createElement("p");
          note.className = "help-line";
          note.style.marginTop = "8px";
          note.textContent = `Showing first 100 rows of ${prev.total_rows}. Download CSV for complete data.`;
          body.append(note);
        }
      } else {
        const pre = document.createElement("pre");
        pre.className = "inspector-pre";
        pre.textContent = prev.text || "(Empty artifact)";
        body.append(pre);
      }
    } catch (err) {
      body.replaceChildren();
      const errEl = document.createElement("p");
      errEl.className = "form-error";
      errEl.textContent = `Preview unavailable: ${err.message}`;
      body.append(errEl);
    }
  }

  const dims = art.width && art.height ? ` · ${art.width}×${art.height}px` : "";
  $("inspector-meta").textContent = `${art.mime_type || "file"} · ${formatBytes(art.byte_size)}${dims}`;
}

function buildToolPill({ id = null, name, label, argsJson = "", outputText = "", isError = false, durationMs = null, running = false }) {
  const det = document.createElement("details");
  det.className = "activity-pill";
  if (id !== null && id !== undefined) det.dataset.toolCallId = String(id);
  const sum = document.createElement("summary");

  const dot = document.createElement("span");
  dot.className = `tool-dot ${running ? "" : (isError ? "err" : "ok")}`.trim();
  const title = document.createElement("span");
  title.className = "tool-label";
  title.textContent = label || name || "Tool";
  sum.append(dot, title);

  const dur = document.createElement("span");
  dur.className = "tool-duration";
  if (durationMs !== null && durationMs !== undefined) {
    dur.textContent = `${durationMs} ms`;
  }
  sum.append(dur);

  const pre = document.createElement("pre");
  const lines = [];
  if (argsJson) lines.push(`Arguments:\n${argsJson}`);
  if (outputText) lines.push(`Output:\n${outputText}`);
  pre.textContent = lines.join("\n\n");

  det.append(sum, pre);
  return det;
}

function appendMessageElement(msg, extras = {}) {
  const row = document.createElement("div");
  row.className = `msg-row ${msg.role}`;
  row.dataset.msgId = msg.id || "";

  if (msg.role === "user") {
    if (extras.attachments?.length) {
      const attWrap = document.createElement("div");
      attWrap.className = "user-attachments";
      for (const att of extras.attachments) {
        let meta=att.meta||{};try{if(att.meta_json)meta=JSON.parse(att.meta_json);}catch{}
        if(meta.library_item){const open=document.createElement('button');open.type='button';open.className='btn xs';open.textContent='Open in Library';open.onclick=()=>libraryController.openItem(meta.library_item);attWrap.append(open);}
        if (att.kind === "image") {
          const img = document.createElement("img");
          img.src = att.url || `/api/attachments/${att.id}`;
          img.alt = att.filename;
          img.onclick = () => openLightbox(img.src, att.filename, `${img.src}`);
          attWrap.append(img);
        } else if (att.kind === "audio") {
          attWrap.append(renderAudioCard(att));
        } else {
          const chip = document.createElement("span");
          chip.className = "att-pill";
          chip.textContent = att.filename;
          attWrap.append(chip);
        }
      }
      row.append(attWrap);
    }

    if (msg.content) {
      const bubble = document.createElement("div");
      bubble.className = "user-bubble";
      bubble.textContent = msg.content;
      row.append(bubble);
    }

    if (msg.id) {
      const meta = document.createElement("div");
      meta.className = "msg-meta-row";
      const editBtn = document.createElement("button");
      editBtn.type = "button";
      editBtn.className = "icon-btn";
      editBtn.title = "Edit & resend";
      editBtn.innerHTML = ICONS.edit;
      editBtn.onclick = async () => {
        if (state.streaming || state.sendLock) return;
        const updated = prompt("Edit message:", msg.content);
        if (!updated || !updated.trim()) return;
        await Api.post(`/api/conversations/${state.activeConvId}/edit-message`, {
          message_id: msg.id,
          content: updated.trim(),
        });
        await openConversation(state.activeConvId);
        await sendMessage({ overrideText: updated.trim(), skipUserInsert: true });
      };
      meta.append(editBtn);
      row.append(meta);
    }

    $("messages-col").append(row);
    return { row };
  }

  let reasonBox = null;
  if (msg.reasoning_content && state.reasoningVisibility !== "hidden") {
    const rKey = msg.id ? `m_${msg.id}` : (extras.streamKey || `tmp_${Date.now()}`);
    reasonBox = createReasoningBox(rKey, msg.reasoning_content, {
      thinkingNow: msg.status === "streaming" && !msg.content,
      durationMs: msg.reasoning_duration_ms,
      reasoningTokens: msg.reasoning_tokens,
    });
    row.append(reasonBox);
  }

  if (msg.is_malformed) {
    const malBanner = document.createElement("div");
    malBanner.className = "legacy-banner";
    const span = document.createElement("span");
    span.textContent = "Malformed legacy response (excluded from context)";
    malBanner.title = msg.malformed_reason || "";
    const fixBtn = document.createElement("button");
    fixBtn.type = "button";
    fixBtn.className = "btn sm";
    fixBtn.textContent = "Regenerate";
    fixBtn.onclick = async () => {
      if (state.streaming || state.sendLock) return;
      const msgs = state.activeConvDetails?.messages || [];
      const idx = msgs.findIndex((m) => m.id === msg.id);
      const prevUser = [...msgs.slice(0, idx)].reverse().find((m) => m.role === "user");
      if (!prevUser) return;
      await Api.post(`/api/conversations/${state.activeConvId}/truncate-from`, {
        message_id: msg.id,
        content: prevUser.content || "Regenerate",
      });
      await openConversation(state.activeConvId);
      await sendMessage({ overrideText: prevUser.content, skipUserInsert: true });
    };
    malBanner.append(span, fixBtn);
    row.append(malBanner);
  }

  const toolsWrap = document.createElement("div");
  toolsWrap.className = "tools-wrap";
  if (extras.tools?.length) {
    for (const tc of extras.tools) {
      toolsWrap.append(
        buildToolPill({
          id: tc.id,
          name: tc.tool_name,
          label: `${tc.tool_name} (${tc.status})`,
          argsJson: tc.arguments_json || "",
          outputText: tc.output_text || "",
          isError: Boolean(tc.is_error || tc.status === "error"),
          durationMs: tc.duration_ms,
          running: false,
        })
      );
    }
  }
  row.append(toolsWrap);

  const msgOrch = (() => {
    try {
      return typeof msg.orchestration_meta_json === "string"
        ? JSON.parse(msg.orchestration_meta_json || "{}")
        : (msg.orchestration_meta_json || {});
    } catch { return {}; }
  })();
  if (msgOrch?.resource_notice) {
    const rNote = document.createElement("div");
    rNote.className = "resource-notice-banner";
    rNote.textContent = msgOrch.resource_notice;
    row.insertBefore(rNote, toolsWrap);
  }

  const body = document.createElement("div");
  body.className = "assistant-body";
  body.append(renderMarkdownAndMath(msg.content || ""));
  row.append(body);

  const artifactsWrap = document.createElement("div");
  artifactsWrap.className = "artifacts-container";
  if (extras.artifacts?.length) {
    registerConversationArtifacts(extras.artifacts);
    const grid = renderArtifactsRow(extras.artifacts);
    if (grid) artifactsWrap.append(grid);
  }
  row.append(artifactsWrap);
  if(msgOrch.retrieval||msgOrch.memory_used?.length){
    const detail=document.createElement('details'),summary=document.createElement('summary');summary.textContent='Sources and memory used';detail.append(summary);
    for(const citation of msgOrch.retrieval?.citations?.verified||[]){const a=document.createElement('a');a.textContent='['+citation.marker+'] '+citation.filename;a.href='/api/library/references/'+citation.reference+'/download';a.className='btn xs';detail.append(a);}
    for(const memory of msgOrch.memory_used||[]){const p=document.createElement('p');p.textContent=memory.content;detail.append(p);}
    row.append(detail);
  }


  const srcRow = renderSourcesRow(extras.sources);
  if (srcRow) row.append(srcRow);

  const meta = document.createElement("div");
  meta.className = "msg-meta-row";
  if (msg.status === "cancelled" || msg.status === "error") {
    const st = document.createElement("span");
    st.className = "status-note";
    st.textContent = msg.status === "cancelled" ? "Stopped" : "Generation failed";
    meta.append(st);
  }
  if (msg.gen_tps || msg.ttft_ms || msg.token_count) {
    const tpsText = msg.gen_tps ? `${msg.gen_tps} tok/s` : `${msg.token_count || 0} tokens`;
    const mDet = document.createElement("details");
    mDet.className = "turn-metrics-details";
    const mSum = document.createElement("summary");
    mSum.textContent = tpsText;
    const mBody = document.createElement("div");
    mBody.className = "turn-metrics-body";
    const parts = [];
    if (msg.gen_tps) parts.push(`Decode: ${msg.gen_tps} tok/s`);
    if (msg.prompt_tps) parts.push(`Prompt: ${msg.prompt_tps} tok/s`);
    if (msg.ttft_ms) parts.push(`TTFT: ${msg.ttft_ms} ms`);
    if (msg.token_count) parts.push(`Output: ${msg.token_count} tok`);
    if (msg.reasoning_tokens) parts.push(`Reasoning: ${msg.reasoning_tokens} tok`);
    if (msg.model_id) parts.push(`Model: ${msg.model_id}`);
    mBody.textContent = parts.join(" · ");
    mDet.append(mSum, mBody);
    meta.append(mDet);
  }
  if (msg.id) {
    const copyBtn = document.createElement("button");
    copyBtn.type = "button";
    copyBtn.className = "icon-btn";
    copyBtn.title = "Copy response";
    copyBtn.innerHTML = ICONS.copy;
    copyBtn.onclick = () => navigator.clipboard.writeText(msg.content || "").catch(() => {});

    const regenBtn = document.createElement("button");
    regenBtn.type = "button";
    regenBtn.className = "icon-btn";
    regenBtn.title = "Regenerate";
    regenBtn.innerHTML = ICONS.refresh;
    regenBtn.onclick = async () => {
      if (state.streaming || state.sendLock) return;
      const msgs = state.activeConvDetails?.messages || [];
      const idx = msgs.findIndex((m) => m.id === msg.id);
      const prevUser = [...msgs.slice(0, idx)].reverse().find((m) => m.role === "user");
      if (!prevUser) return;
      await Api.post(`/api/conversations/${state.activeConvId}/truncate-from`, {
        message_id: msg.id,
        content: prevUser.content || "",
      });
      await openConversation(state.activeConvId);
      await sendMessage({ overrideText: prevUser.content || "", skipUserInsert: true });
    };
    meta.append(copyBtn, regenBtn);
  }
  row.append(meta);

  let savedInference = null;
  try { savedInference = JSON.parse(msg.orchestration_meta_json || "{}").inference_metrics; } catch {}
  const inferencePanel = renderInferenceStats(savedInference);
  if (inferencePanel) row.append(inferencePanel);

  $("messages-col").append(row);
  return { row, body, toolsWrap, artifactsWrap, reasonBox, meta };
}

async function openConversation(cid, opts = false) {
  const force = typeof opts === "object" ? Boolean(opts.force) : Boolean(opts);
  const preserveScroll = typeof opts === "object" ? Boolean(opts.preserveScroll) : false;
  if (state.streaming && state.streamConvId !== cid && !force) return;
  const scroller = $("chat-scroll");
  const keepScrolledUp = preserveScroll && state.activeConvId === cid && state.userScrolledUp;
  const prevScrollTop = keepScrolledUp && scroller ? scroller.scrollTop : 0;

  const data = await Api.get(`/api/conversations/${cid}`);
  state.activeConvId = cid;
  state.activeConvDetails = data;
  state.activeArtifacts = [];
  state.userScrolledUp = keepScrolledUp;

  if (data.conversation?.model_id) {
    const exists = state.allModels.find((m) => m.id === data.conversation.model_id);
    if (exists) {
      state.selectedModelId = exists.id;
      renderModelSelector();
    }
  }
  if (data.conversation?.reasoning_mode && $("reasoning-mode")) {
    const rSel = $("reasoning-mode");
    rSel.value = data.conversation.reasoning_mode;
    state.reasoningMode = data.conversation.reasoning_mode;
    updateComposerCapabilities(selectedCuratedModel());
  }

  for (const el of document.querySelectorAll(".chat-item")) {
    el.classList.toggle("active", state.conversations.find((c) => c.id === cid)?.title === el.querySelector(".chat-item-title")?.textContent);
  }

  const col = $("messages-col");
  state.suppressScrollUpdate = true;
  try {
    col.replaceChildren();

    const msgs = data.messages || [];
    updateEmptyStage(msgs.length === 0);

    const attByMsg = {};
    const artByMsg = {};
    const srcByMsg = {};
    const toolByMsg = {};
    for (const a of data.attachments || []) {
      (attByMsg[a.message_id] ||= []).push({
        ...a,
        meta: a.meta_json ? JSON.parse(a.meta_json) : {},
      });
    }
    for (const a of data.artifacts || []) {
      (artByMsg[a.message_id] ||= []).push({
        ...a,
        url: a.url || `/api/artifacts/${a.id}`,
        download_url: a.download_url || `/api/artifacts/${a.id}?download=1`,
      });
    }
    for (const s of data.sources || []) (srcByMsg[s.message_id] ||= []).push(s);
    for (const t of data.tool_calls || []) (toolByMsg[t.message_id] ||= []).push(t);

    for (const m of msgs) {
      appendMessageElement(m, {
        attachments: attByMsg[m.id] || [],
        artifacts: artByMsg[m.id] || [],
        sources: srcByMsg[m.id] || [],
        tools: toolByMsg[m.id] || [],
      });
    }

    updateDrawerButton();
    if (!$("inspector-drawer").classList.contains("hidden")) {
      if (state.activeArtifacts.length) {
        openInspector(state.selectedArtifactId);
      } else {
        closeInspector();
      }
    }

    if (window.innerWidth <= 768) {
      $("app-shell").classList.add("sidebar-collapsed");
    }
    if (keepScrolledUp && scroller) {
      scroller.scrollTop = prevScrollTop;
    } else {
      scrollChatToBottom(true);
    }
  } finally {
    state.suppressScrollUpdate = false;
  }
  updateScrollIndicator();
}

function renderPendingAttachments() {
  const strip = $("att-strip");
  strip.replaceChildren();
  strip.classList.toggle("hidden", state.attachments.length === 0);

  for (const att of state.attachments) {
    if (att.kind === "audio") {
      strip.append(
        renderAudioCard(att, () => {
          state.attachments = state.attachments.filter((x) => x.id !== att.id);
          renderPendingAttachments();
        })
      );
      continue;
    }

    const pill = document.createElement("span");
    pill.className = "att-pill";
    if (att.kind === "image") {
      const img = document.createElement("img");
      img.src = att.url;
      img.alt = att.filename;
      pill.append(img);
    }
    const name = document.createElement("span");
    name.textContent = att.filename;
    const rm = document.createElement("button");
    rm.type = "button";
    rm.className = "btn xs";
    rm.textContent = "×";
    rm.setAttribute("aria-label", `Remove ${att.filename}`);
    rm.onclick = () => {
      state.attachments = state.attachments.filter((x) => x.id !== att.id);
      renderPendingAttachments();
    };
    pill.append(name, rm);
    strip.append(pill);
  }
}

function showUploadStatus(text, error = false) {
  const el = $("upload-status");
  el.textContent = text;
  el.classList.toggle("hidden", !text);
  el.classList.toggle("upload-error", error);
}

function uploadWithProgress(cid, file, onProgress) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", `/api/conversations/${cid}/attachments`);
    xhr.withCredentials = true;
    xhr.timeout = 120000;
    if (Api.csrfToken) xhr.setRequestHeader("X-CSRF-Token", Api.csrfToken);
    xhr.upload.onprogress = (ev) => onProgress(ev.lengthComputable ? Math.round(ev.loaded / ev.total * 100) : null);
    xhr.onload = () => {
      let data;
      try { data = JSON.parse(xhr.responseText); }
      catch { reject(new Error("Invalid upload response")); return; }
      if (xhr.status >= 200 && xhr.status < 300 && data.attachment) resolve(data.attachment);
      else reject(new Error(typeof data.detail === "string" ? data.detail : "Upload rejected"));
    };
    xhr.onerror = () => reject(new Error("Upload connection failed"));
    xhr.ontimeout = () => reject(new Error("Upload timed out"));
    const fd = new FormData();
    fd.append("file", file, file.name || "recording.wav");
    xhr.send(fd);
  });
}

function uploadFiles(files) {
  state.uploadsInFlight += files.length;
  $("send-btn").disabled = true;
  state.uploadQueue = state.uploadQueue.then(() => uploadBatch(files)).catch((error) => {
    showUploadStatus(error.message || "Upload failed", true);
  }).finally(() => {
    state.uploadsInFlight = Math.max(0, state.uploadsInFlight - files.length);
    $("send-btn").disabled = state.uploadsInFlight > 0;
  });
  return state.uploadQueue;
}

async function uploadBatch(files) {
  if (!state.activeConvId) await createConversation();
  const cid = state.activeConvId;
  const errors = [];
  for (const [index, file] of files.entries()) {
    try {
      const max = state.settings?.server?.max_upload_bytes || 12000000;
      if (file.size > max) throw new Error(`File exceeds ${formatBytes(max)} limit`);
      const att = await uploadWithProgress(cid, file, (percent) => {
        showUploadStatus(`Uploading ${index + 1}/${files.length}: ${file.name}${percent === null ? "" : ` (${percent}%)`}`);
      });
      if (state.activeConvId === cid) {
        state.attachments.push(att);
        renderPendingAttachments();
      }
    } catch (error) {
      errors.push(`${file.name}: ${error.message}`);
    }
  }
  showUploadStatus(errors.length ? errors.join("; ") : `${files.length} file(s) uploaded`, errors.length > 0);
}

function autoResizeTextarea() {
  const ta = $("prompt-input");
  ta.style.height = "auto";
  ta.style.height = `${Math.min(190, ta.scrollHeight)}px`;
}

async function sendMessage(opts = {}) {
  if (state.streaming || state.sendLock || state.uploadsInFlight > 0) return;
  const text = (opts.overrideText ?? $("prompt-input").value).trim();
  if (!text && state.attachments.length === 0) return;

  if (!state.activeConvId) await createConversation();
  const modelId = state.settings?.models?.auto_routing ? "auto" : (state.selectedModelId || "gemma4-e4b-Q4_K_M.gguf");

  state.sendLock = true;
  state.streaming = true;
  state.userScrolledUp = false;
  const streamConvId = state.activeConvId;
  state.streamConvId = streamConvId;
  $("send-btn").classList.add("hidden");
  $("stop-btn").classList.remove("hidden");
  state.abortCtrl = new AbortController();
  updateEmptyStage(false);
  startLoadStatusPoll();

  const streamKey = `tmp_${Date.now()}_${Math.random().toString(16).slice(2, 6)}`;
  if (!opts.skipUserInsert) {
    appendMessageElement(
      { role: "user", content: text, status: "completed" },
      { attachments: state.attachments }
    );
  }
  const asstUI = appendMessageElement({ role: "assistant", content: "", status: "streaming" }, { streamKey });
  scrollChatToBottom(true);

  let liveText = "";
  let liveReasoning = "";
  let reasonBox = asstUI.reasonBox;
  let approvalCard = null;
  let doneAsstId = null;
  const activeToolNodes = {};
  const liveArtifacts = [];

  const attIds = state.attachments.map((a) => a.id);
  if (!opts.skipUserInsert) {
    $("prompt-input").value = "";
    autoResizeTextarea();
    state.attachments = [];
    renderPendingAttachments();
  }

  try {
    const headers = new Headers({ "Content-Type": "application/json" });
    if (Api.csrfToken) headers.set("X-CSRF-Token", Api.csrfToken);

    const resp = await fetch("/api/chat/stream", {
      method: "POST",
      headers,
      credentials: "same-origin",
      signal: state.abortCtrl.signal,
      body: JSON.stringify({
        conversation_id: streamConvId,
        model_id: modelId,
        text,
        attachment_ids: opts.skipUserInsert ? [] : attIds,
        approved_calls: opts.approvedCalls || null,
        skip_user_insert: Boolean(opts.skipUserInsert),
        reasoning_mode: state.reasoningMode || "auto",
      }),
    });

    if (!resp.ok) {
      let msg = `HTTP ${resp.status}`;
      try { msg = (await resp.json()).detail || msg; } catch {}
      throw new Error(msg);
    }

    const reader = resp.body.getReader();
    const dec = new TextDecoder();
    let buf = "";

    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buf += dec.decode(value, { stream: true });
      const lines = buf.split("\n");
      buf = lines.pop() || "";

      for (const line of lines) {
        if (!line.trim()) continue;
        const ev = JSON.parse(line);
        const sameConv = state.activeConvId === streamConvId;
        if (sameConv && ev.type === "exec_state") {
          if (ev.execution_state === "COMPLETED" || ev.execution_state === "FAILED" || ev.execution_state === "CANCELLED") {
            setLiveStatus("", false);
          } else if (ev.status_label) {
            setLiveStatus(`${ev.status_label}…`, true);
          }
        }
        if (sameConv && ev.type === "status") {
          setLiveStatus(ev.status, true);
          if (/Loading|Preparing/i.test(ev.status)) {
            refreshModelLoadBanner({ state: "LOADING", load_phase: ev.status });
          } else if (state.modelStatus?.state === "LOADING") {
            refreshModelLoadBanner({ state: "READY", load_phase: "Ready" });
          }
        }
        if (sameConv && ev.type === "resource_notice" && ev.notice) {
          const rNote = document.createElement("div");
          rNote.className = "resource-notice-banner";
          rNote.textContent = ev.notice;
          asstUI.row.insertBefore(rNote, asstUI.toolsWrap);
          scrollChatToBottom(false);
        }
        if (sameConv && (ev.type === 'retrieval' || ev.type === 'memory')) {
          const detail=document.createElement('details'),summary=document.createElement('summary');summary.textContent=ev.type==='memory'?'Memory used':'Retrieved passages';detail.append(summary);
          if(ev.type==='retrieval')for(const h of ev.hits||[]){const b=document.createElement('button');b.type='button';b.className='btn xs';b.textContent=h.filename+': '+h.excerpt.slice(0,100);b.onclick=()=>window.open('/api/library/references/'+h.reference+'/download','_blank','noopener');detail.append(b);}
          else for(const m of ev.records||[]){const p=document.createElement('p');p.textContent=m.content;detail.append(p);}
          asstUI.artifactsWrap.append(detail);
        }
        if (ev.type === "intent_routing") state.lastRouting = ev;
        if (ev.type === "context") state.lastCtxMetrics = ev;
        if (ev.type === "metrics") state.lastGenMetrics = ev;
        if (ev.type === "done") {
          if (ev.orchestration) state.lastOrchMeta = ev.orchestration;
          if (ev.assistant_message_id) doneAsstId = ev.assistant_message_id;
          if (sameConv && Array.isArray(ev.artifacts) && ev.artifacts.length) {
            for (const a of ev.artifacts) {
              if (!liveArtifacts.some((x) => x.id === a.id)) liveArtifacts.push(a);
            }
            libraryController.autoSaveArtifacts(ev.artifacts);
            registerConversationArtifacts(ev.artifacts);
            asstUI.artifactsWrap.replaceChildren(renderArtifactsRow(liveArtifacts));
          }
          refreshModelLoadBanner({ state: "READY", load_phase: "Ready" });
        }

        if (sameConv && ev.type === "reasoning") {
          liveReasoning += ev.delta || "";
          if (state.reasoningVisibility !== "hidden") {
            if (!reasonBox) {
              reasonBox = createReasoningBox(streamKey, liveReasoning, {
                thinkingNow: true,
                durationMs: ev.duration_ms,
              });
              asstUI.row.insertBefore(reasonBox, asstUI.toolsWrap);
            } else {
              const lbl = reasonBox.querySelector(".reasoning-label");
              if (lbl) lbl.textContent = formatReasoningLabel({ thinkingNow: true, durationMs: ev.duration_ms });
              const bodyEl = reasonBox.querySelector(".reasoning-body");
              if (bodyEl) bodyEl.replaceChildren(renderMarkdownAndMath(liveReasoning));
            }
          }
          if (ev.duration_ms) {
            setLiveStatus(`Thinking for ${(ev.duration_ms / 1000).toFixed(1)} seconds…`, true);
          } else {
            setLiveStatus("Thinking…", true);
          }
          scrollChatToBottom(false);
        }
        if (sameConv && ev.type === "reasoning_done") {
          if (reasonBox) {
            const lbl = reasonBox.querySelector(".reasoning-label");
            if (lbl) {
              lbl.textContent = formatReasoningLabel({
                thinkingNow: false,
                durationMs: ev.duration_ms,
                reasoningTokens: ev.reasoning_tokens,
              });
            }
            const dot = reasonBox.querySelector(".reasoning-dot");
            if (dot) dot.remove();
          }
        }
        if (sameConv && ev.type === "tool_call") {
          setLiveStatus(ev.label || `Running ${ev.name}…`, true);
          const pill = buildToolPill({
            id: ev.tool_call_id || ev.call_uid,
            name: ev.name,
            label: ev.label || ev.name,
            argsJson: JSON.stringify(ev.arguments || {}, null, 2),
            running: true,
          });
          activeToolNodes[ev.tool_call_id || ev.call_uid || ev.name] = pill;
          asstUI.toolsWrap.append(pill);
          scrollChatToBottom(false);
        }
        if (sameConv && ev.type === "tool_result") {
          const pill = activeToolNodes[ev.tool_call_id || ev.call_uid || ev.name];
          if (pill) {
            const dot = pill.querySelector(".tool-dot");
            if (dot) dot.className = `tool-dot ${ev.is_error ? "err" : "ok"}`;
            const dur = pill.querySelector(".tool-duration");
            if (dur && ev.duration_ms) dur.textContent = `${ev.duration_ms} ms`;
            const pre = pill.querySelector("pre");
            if (pre) pre.textContent += `\n\nResult:\n${ev.output_preview || ev.output || ""}`;
          }
          if (Array.isArray(ev.artifacts) && ev.artifacts.length) {
            for (const a of ev.artifacts) {
              if (!liveArtifacts.some((x) => x.id === a.id)) liveArtifacts.push(a);
            }
            libraryController.autoSaveArtifacts(ev.artifacts);
            registerConversationArtifacts(ev.artifacts);
            asstUI.artifactsWrap.replaceChildren(renderArtifactsRow(liveArtifacts));
            scrollChatToBottom(false);
          }
        }
        if (sameConv && ((ev.type === "artifacts" && Array.isArray(ev.artifacts)) || (ev.type === "artifact" && ev.artifact))) {
          const incoming = ev.type === "artifacts" ? ev.artifacts : [ev.artifact];
          for (const a of incoming) {
            if (!liveArtifacts.some((x) => x.id === a.id)) liveArtifacts.push(a);
          }
          libraryController.autoSaveArtifacts(incoming);
          registerConversationArtifacts(incoming);
          asstUI.artifactsWrap.replaceChildren(renderArtifactsRow(liveArtifacts));
          scrollChatToBottom(false);
        }
        if (sameConv && ev.type === "replace_text") {
          liveText = ev.content || "";
          asstUI.body.replaceChildren(renderMarkdownAndMath(liveText));
          scrollChatToBottom(false);
        }
        if (sameConv && ev.type === "delta") {
          liveText += ev.delta || "";
          asstUI.body.replaceChildren(renderMarkdownAndMath(liveText));
          scrollChatToBottom(false);
        }
        if (sameConv && ev.type === "tool_approval_required") {
          approvalCard = document.createElement("div");
          approvalCard.className = "approval-card";
          approvalCard.innerHTML = `<strong>Permission required before running tool:</strong><pre>${JSON.stringify(ev.calls, null, 2)}</pre>`;
          const appBtn = document.createElement("button");
          appBtn.className = "btn primary sm";
          appBtn.textContent = "Approve";
          appBtn.onclick = async () => {
            approvalCard.remove();
            await sendMessage({
              overrideText: text,
              skipUserInsert: true,
              approvedCalls: ev.calls.map((c) => ({ ...c, approved: true })),
            });
          };
          const rejBtn = document.createElement("button");
          rejBtn.className = "btn danger sm";
          rejBtn.textContent = "Decline";
          rejBtn.onclick = async () => {
            approvalCard.remove();
            await sendMessage({
              overrideText: text,
              skipUserInsert: true,
              approvedCalls: ev.calls.map((c) => ({ ...c, approved: false })),
            });
          };
          approvalCard.append(appBtn, " ", rejBtn);
          asstUI.row.append(approvalCard);
          scrollChatToBottom(false);
        }
        if (sameConv && ev.type === "error") {
          const eb = document.createElement("div");
          eb.className = "error-banner";
          eb.textContent = ev.error || "An unexpected error occurred.";
          asstUI.row.append(eb);
          setLiveStatus(`Error: ${ev.error}`, true);
        }
      }
    }
    if (doneAsstId && Object.prototype.hasOwnProperty.call(state.expandedReasoning, streamKey)) {
      state.expandedReasoning[`m_${doneAsstId}`] = state.expandedReasoning[streamKey];
    }
    stopLoadStatusPoll();
    state.streaming = false;
    state.sendLock = false;
    state.abortCtrl = null;
    if (!approvalCard && state.activeConvId === streamConvId) {
      setLiveStatus("", false);
      await openConversation(streamConvId, { force: true, preserveScroll: true });
    }
    refreshModelLoadBanner(await Api.get("/api/models/status").catch(() => state.modelStatus));
  } catch (err) {
    stopLoadStatusPoll();
    state.streaming = false;
    state.sendLock = false;
    state.abortCtrl = null;
    if (err.name === "AbortError") {
      if (state.activeConvId === streamConvId) {
        setLiveStatus("", false);
        await openConversation(streamConvId, { force: true, preserveScroll: true });
      }
    } else if (state.activeConvId === streamConvId) {
      const eb = document.createElement("div");
      eb.className = "error-banner";
      eb.textContent = err.message;
      asstUI.row.append(eb);
      setLiveStatus(`Error: ${err.message}`, true);
    }
  } finally {
    stopLoadStatusPoll();
    state.sendLock = false;
    state.streaming = false;
    state.streamConvId = null;
    state.abortCtrl = null;
    $("send-btn").classList.remove("hidden");
    $("stop-btn").classList.add("hidden");
  }
}

function renderArtifactsRow(artifacts) {
  if (!artifacts?.length) return null;
  const grid = document.createElement("div");
  grid.className = "artifacts-row";
  for (const art of artifacts) {
    const url = art.url || `/api/artifacts/${art.id}`;
    const dlUrl = `${url}?download=1`;

    if (isVisualArtifact(art)) {
      const card = document.createElement("div");
      card.className = "plot-card";
      const img = document.createElement("img");
      img.src = url;
      img.alt = art.filename || "plot.png";
      img.onclick = () => openLightbox(url, art.filename, dlUrl);

      const foot = document.createElement("div");
      foot.className = "plot-foot";
      const fname = document.createElement("span");
      fname.className = "plot-foot-title";
      fname.textContent = art.filename || "plot.png";

      const actions = document.createElement("span");
      actions.className = "plot-foot-actions";
      const inspBtn = document.createElement("button");
      inspBtn.type = "button";
      inspBtn.className = "btn xs";
      inspBtn.textContent = "Inspect";
      inspBtn.onclick = () => openInspector(art.id);

      const dl = document.createElement("a");
      dl.href = dlUrl;
      dl.textContent = "Download";
      dl.title = `Download ${art.filename || "artifact"}`;
      const saveLibrary=document.createElement('button');saveLibrary.type='button';saveLibrary.className='btn xs';saveLibrary.textContent='Save to Library';saveLibrary.onclick=()=>libraryController.saveArtifact(art).then(()=>{saveLibrary.textContent='Saved to Library';saveLibrary.disabled=true;}).catch(e=>{saveLibrary.textContent=e.message;});
      actions.append(inspBtn, dl, saveLibrary);

      foot.append(fname, actions);
      card.append(img, foot);
      grid.append(card);
    } else {
      const card = document.createElement("div");
      card.className = "file-artifact-card";
      const info = document.createElement("div");
      info.className = "file-art-info";
      const iconSpan = document.createElement("span");
      iconSpan.className = "file-art-icon";
      iconSpan.innerHTML = ICONS.file;
      const meta = document.createElement("div");
      meta.className = "file-art-meta";
      const nameEl = document.createElement("div");
      nameEl.className = "file-art-name";
      nameEl.textContent = art.filename || "artifact";
      const subEl = document.createElement("div");
      subEl.className = "file-art-sub";
      subEl.textContent = `${art.mime_type || "file"} · ${formatBytes(art.byte_size)}`;
      meta.append(nameEl, subEl);
      info.append(iconSpan, meta);

      const actions = document.createElement("div");
      actions.className = "plot-foot-actions";
      const openBtn = document.createElement("button");
      openBtn.type = "button";
      openBtn.className = "btn xs";
      openBtn.textContent = "Preview";
      openBtn.onclick = () => openInspector(art.id);
      const dl = document.createElement("a");
      dl.className = "btn xs primary";
      dl.href = dlUrl;
      dl.download = art.filename || "artifact";
      dl.textContent = "Save";
      const librarySave=document.createElement('button');librarySave.type='button';librarySave.className='btn xs';librarySave.textContent='Save to Library';librarySave.onclick=()=>libraryController.saveArtifact(art).then(()=>{librarySave.textContent='Saved to Library';librarySave.disabled=true;}).catch(e=>{librarySave.textContent=e.message;});
      actions.append(openBtn, dl, librarySave);

      card.append(info, actions);
      grid.append(card);
    }
  }
  return grid;
}

function renderSourcesRow(sources) {
  if (!sources?.length) return null;
  const srow = document.createElement("div");
  srow.className = "sources-row";
  const seen = new Set();
  for (const src of sources) {
    if (!src?.url || seen.has(src.url)) continue;
    seen.add(src.url);
    try {
      const u = new URL(src.url);
      if (!["http:", "https:"].includes(u.protocol)) continue;
      const a = document.createElement("a");
      a.className = "source-chip";
      a.href = u.href;
      a.target = "_blank";
      a.rel = "noopener noreferrer";
      a.textContent = src.title || u.hostname;
      srow.append(a);
    } catch {}
  }
  return srow.children.length ? srow : null;
}

function setLightboxZoom(val) {
  state.lightboxZoom = Math.max(0.5, Math.min(4.0, val));
  $("lightbox-img").style.transform = `scale(${state.lightboxZoom})`;
  $("lb-zoom-reset").textContent = `${Math.round(state.lightboxZoom * 100)}%`;
}

function openLightbox(src, title = "Generated artifact", downloadHref = null) {
  $("lightbox-img").src = src;
  $("lightbox-title").textContent = title || "Generated artifact";
  $("lb-download").href = downloadHref || `${src}?download=1`;
  setLightboxZoom(1);
  $("lightbox").classList.remove("hidden");
}

function renderAdvancedModelsList() {
  const sel = $("adv-model-select");
  sel.replaceChildren();
  for (const m of state.allModels) {
    const o = document.createElement("option");
    o.value = m.id;
    o.textContent = `${m.label} · ${m.filename} (${m.quantization}, ${m.size_gb} GB)`;
    sel.append(o);
  }
  const target = state.allModels.find((m) => m.id === state.selectedModelId) || state.allModels[0];
  if (target) {
    sel.value = target.id;
    populateAdvancedModelFields(target);
  }
}

function populateAdvancedModelFields(m) {
  const p = m.profile || {};
  $("adv-ctx").value = p.context ?? 4096;
  $("adv-max-tok").value = p.max_tokens ?? 2048;
  $("adv-ngl").value = p.gpu_layers ?? 16;
  $("adv-threads").value = p.threads ?? 6;
  $("adv-temp").value = p.temperature ?? 0.7;
  $("adv-ctk").value = p.kv_cache_type_k ?? "q8_0";
  $("adv-fa").value = p.flash_attention ?? "on";
  $("adv-cpu-moe").checked = Boolean(p.cpu_moe);
  $("adv-allow-over").checked = Boolean(p.allow_over_budget);
  const spec = p.speculation || {};
  $("adv-spec-mode").value = spec.mode || "off";
  $("adv-draft-max").value = spec.max_draft_length ?? 2;
  $("adv-draft-min").value = spec.min_draft_length ?? 0;
  $("adv-draft-confidence").value = spec.confidence_threshold ?? 0;
  $("adv-draft-sampling").value = spec.draft_sampling || "greedy";
  $("adv-mtp-cache").value = spec.mtp_cache_mib ?? 0;
  const backend = state.modelStatus?.backend_capabilities || {};
  const model = m.mtp_support || {};
  $("adv-inference-capability").textContent = `Backend MTP: ${backend.supports_draft_mtp ? "advertised" : "unavailable"}. Model NextN layers: ${model.nextn_predict_layers ?? 0}. ${model.reference_candidate ? "P5 inventory matches; checksum required at load." : "Outside validated P5 model scope."} Runtime: ${state.modelStatus?.mtp_runtime_status || "unverified"}.`;
  for (const option of $("adv-spec-mode").options) {
    option.disabled = option.value !== "off" && (!model.reference_candidate || !backend.supports_draft_mtp || (option.value === "adaptive" && !backend.supports_adaptive_mtp));
  }
  for (const option of $("adv-draft-sampling").options) {
    option.disabled = !(backend.draft_sampling_modes || []).includes(option.value);
  }
  $("adv-inference-status").textContent = "";
  updateInferenceRestrictions();

  const mem = m.memory_estimate || {};
  const modeLabel = mem.admission_mode === "rigel_out_of_core" ? "Rigel Out-of-Core MoE" : (mem.admission_mode || "In-Memory");
  $("adv-mem-note").textContent = mem.admission_reason || (
    `Estimated footprint: ${mem.estimated_vram_mib ?? "?"} MiB VRAM, ${mem.estimated_ram_mib ?? "?"} MiB RAM (${mem.fit_status || "?"})`
  );
  const pills = $("adv-mem-pills");
  if (pills) {
    pills.replaceChildren();
    const specs = [
      `Admission: ${modeLabel}`,
      `Status: ${mem.fit_status || "?"}`,
      `VRAM: ${mem.estimated_vram_mib ?? "?"} / ${mem.vram_budget_mib ?? "?"} MiB`,
      `Resident RAM: ${mem.resident_ram_mib ?? mem.estimated_ram_mib ?? "?"} / ${mem.ram_budget_mib ?? "?"} MiB`,
    ];
    if (mem.host_cache_mib) specs.push(`Host Cache: ${mem.host_cache_mib} MiB`);
    if (mem.gpu_cache_mib) specs.push(`GPU Cache: ${mem.gpu_cache_mib} MiB`);
    for (const s of specs) {
      const sp = document.createElement("span");
      sp.className = `cap-tag ${m.available ? "ok" : ""}`.trim();
      sp.textContent = s;
      pills.append(sp);
    }
  }
}

function updateInferenceRestrictions() {
  const mode = $("adv-spec-mode").value;
  $("adv-inference-restrictions").textContent = mode === "adaptive"
    ? "Experimental: greedy equality and sampling equivalence are unproven. Requires temperature exactly 0, one slot/completion, greedy drafts, minimum length 0, confidence 0, text only and tools explicitly disabled in Settings. Advanced defaults to temperature 0.6; change it explicitly. No automatic fallback."
    : mode === "fixed" ? "Native same-model MTP, P5 Qwen launch profile only. Tools, constrained output and multimodal requests are unverified and unsupported; disable tools explicitly. No equivalence or speedup claim."
    : "Speculation is off. Existing sampling and tool orchestration remain available.";
}

async function openSettingsModal(initialTab = "general") {
  const sData = await Api.get("/api/settings");
  state.settings = sData.config;
  const c = state.settings;
  $("set-theme-pref").value = state.themePref || "dark";
  $("set-tools-mode").value = c.tools.mode;
  $("set-reasoning-visibility").value = sData.preferences?.reasoning_visibility || state.reasoningVisibility || "collapsed";
  $("set-vram-mib").value = c.inference.vram_budget_mib;
  $("set-ram-mib").value = c.inference.ram_budget_mib;
  $("set-idle-unload").value = c.inference.idle_unload_s;
  $("set-personal-url").value = c.search.personal_url;
  $("set-agent-url").value = c.search.agent_url;
  $("set-auto-route").checked = Boolean(c.models.auto_routing);
  $("set-auto-summary").checked = Boolean(c.context.enable_auto_summary);
  $("set-search-enabled").checked = Boolean(c.search.enabled);
  $("set-model-dirs").value = (c.models.directories || []).join("\n");
  $("set-research-depth").value = c.search.default_research_depth || "auto";
  $("set-self-corr").value = sData.preferences?.self_correction_retries ?? 2;
  $("set-persistent-memory").checked = Boolean(sData.preferences?.persistent_memory_enabled);

  renderAdvancedModelsList();
  await loadMemories();
  switchSettingsTab(initialTab);
  $("settings-modal").classList.remove("hidden");

  $("searx-health").textContent = "Checking local SearXNG services…";
  Api.get("/api/search/health")
    .then((sh) => {
      $("searx-health").textContent =
        `Personal SearXNG (${sh.personal_url}): ${sh.personal_ok ? "online" : sh.personal_error || "offline"} · ` +
        `Agent SearXNG (${sh.agent_url}): ${sh.agent_ok ? "online" : sh.agent_error || "offline"}`;
    })
    .catch(() => {
      $("searx-health").textContent = "Search health probe timed out (offline mode remains active).";
    });
}

function switchSettingsTab(tab) {
  for (const btn of document.querySelectorAll(".tab-btn")) {
    btn.classList.toggle("active", btn.dataset.tab === tab);
  }
  $("tab-general").classList.toggle("hidden", tab !== "general");
  $("tab-models").classList.toggle("hidden", tab !== "models");
  $("tab-memory").classList.toggle("hidden", tab !== "memory");
}

async function loadMemories() {
  const list = $("memory-list");
  if (!list) return;
  const data = await Api.get("/api/memories").catch(() => ({ memories: [] }));
  list.replaceChildren();
  const mems = data.memories || [];
  if (!mems.length) {
    const empty = document.createElement("div");
    empty.className = "help-line";
    empty.textContent = "No saved facts yet. Add persistent preferences below.";
    list.append(empty);
    return;
  }
  for (const mem of mems) {
    const row = document.createElement("div");
    row.style.cssText = "display:flex;align-items:center;justify-content:space-between;gap:8px;padding:6px 10px;border:1px solid var(--border);border-radius:8px;background:var(--bg);font-size:12.5px;";
    const txt = document.createElement("span");
    txt.textContent = mem.content;
    const delBtn = document.createElement("button");
    delBtn.type = "button";
    delBtn.className = "btn danger xs";
    delBtn.textContent = "Delete";
    delBtn.onclick = async () => {
      await Api.del(`/api/memories/${mem.id}`);
      await loadMemories();
    };
    row.append(txt, delBtn);
    list.append(row);
  }
}

async function openDiagnosticsModal() {
  const st = await Api.get("/api/models/status").catch(() => state.modelStatus || {});
  refreshModelLoadBanner(st);
  const cm = state.lastCtxMetrics || {};
  const gm = state.lastGenMetrics || {};
  const rt = state.lastRouting || {};
  const om = state.lastOrchMeta || {};
  const m = st.active_model;
  const mem = m?.memory_estimate || {};
  const sysMem = st.system_memory || {};
  const verVal = om.verification?.performed ? (om.verification.passed ? "Verified" : "Check warnings") : "n/a";
  const br = cm.breakdown || {};
  const brText = Object.keys(br).length
    ? `Sys ${br.system_prompt ?? 0} · Mem ${br.persistent_memory ?? 0} · Hist ${br.history ?? 0} · Docs ${br.documents ?? 0}`
    : "n/a";

  $("diag-grid").innerHTML = `
    <div>Server State</div><div>${st.state || "UNLOADED"} ${st.load_phase ? `(${st.load_phase})` : ""}</div>
    <div>Active Model</div><div>${m ? `${m.label} (${m.filename})` : "None"}</div>
    <div>Admission Mode</div><div>${mem.admission_mode || "n/a"} ${mem.fit_status ? `(${mem.fit_status})` : ""}</div>
    <div>Request Correlation</div><div>${om.request_id || "n/a"}</div>
    <div>Execution Tier</div><div>${rt.tier ? `Tier ${rt.tier} (${rt.reasoning_level})` : "n/a"}</div>
    <div>Detected Intents</div><div>${(rt.intents || []).join(", ") || "chat"}</div>
    <div>Verification</div><div>${verVal}</div>
    <div>Context Usage</div><div>${cm.prompt_tokens_used ?? "?"} / ${st.active_context ?? cm.context_limit ?? "?"} tokens (${cm.utilisation_pct ?? "?"}%)</div>
    <div>Token Breakdown</div><div>${brText}</div>
    <div>Last Speed</div><div>${gm.gen_tps ?? "?"} tok/s (Prompt: ${gm.prompt_tps ?? "?"} tok/s, TTFT: ${gm.ttft_ms ?? "?"} ms)</div>
    <div>Inference vs Tools</div><div>${om.inference_ms ?? "?"} ms inference / ${om.tools_ms ?? 0} ms tools</div>
    <div>Process RSS / Swap</div><div>${st.process_rss_mib ? `${st.process_rss_mib} MiB RSS` : "n/a"} · Swap used: ${sysMem.swap_used_mib ?? "?"} MiB</div>
    <div>Load Time</div><div>${st.load_time_ms ? (st.load_time_ms / 1000).toFixed(2) + " s" : "n/a"}</div>
  `;
  $("diag-modal").classList.remove("hidden");
}

async function checkAuthAndBoot() {
  applyTheme(localStorage.getItem("rigel_theme") || "dark");
  injectIcons();
  if (window.innerWidth <= 768) {
    $("app-shell").classList.add("sidebar-collapsed");
  }

  const st = await Api.get("/api/auth/status");
  state.auth = st;
  if (st.csrf_token) Api.csrfToken = st.csrf_token;

  if (st.auth_enabled && !st.authenticated) {
    $("auth-modal").classList.remove("hidden");
    $("auth-title").textContent = st.setup_required
      ? "Create your local password"
      : "Sign in to Rigel";
    $("auth-submit").textContent = st.setup_required ? "Create account" : "Sign in";
    return;
  }
  $("auth-modal").classList.add("hidden");
  await bootWorkspace();
}

let workController = null;

function switchAppMode(mode, { persist = true } = {}) {
  const next = mode === "work" ? "work" : "chat";
  state.appMode = next;
  if (persist) localStorage.setItem("rigel_app_mode", next);
  const isWork = next === "work";

  $("mode-chat-btn")?.classList.toggle("active", !isWork);
  $("mode-chat-btn")?.setAttribute("aria-selected", String(!isWork));
  $("mode-work-btn")?.classList.toggle("active", isWork);
  $("mode-work-btn")?.setAttribute("aria-selected", String(isWork));

  $("chat-sidebar-pane")?.classList.toggle("hidden", isWork);
  $("work-sidebar-pane")?.classList.toggle("hidden", !isWork);
  $("stage")?.classList.toggle("hidden", isWork);
  $("work-stage")?.classList.toggle("hidden", !isWork);
  $("model-picker-wrap")?.classList.toggle("hidden", isWork);
  $("menu-dots-btn")?.classList.toggle("hidden", isWork);

  if (isWork) {
    $("inspector-drawer")?.classList.add("hidden");
    $("drawer-toggle-btn")?.classList.add("hidden");
    workController?.onModeActivated();
  } else {
    $("work-inspector-toggle-btn")?.classList.add("hidden");
    updateDrawerButton();
  }
}

async function bootWorkspace() {
  await loadModels();
  const sData = await Api.get("/api/settings");
  state.settings = sData.config;
  if (sData.preferences?.reasoning_visibility) {
    state.reasoningVisibility = sData.preferences.reasoning_visibility;
    localStorage.setItem("rigel_reasoning_vis", state.reasoningVisibility);
  }
  updateComposerCapabilities(selectedCuratedModel());
  $("personal-search-link").href = state.settings.search.personal_url || "http://10.77.0.1:8081";
  refreshHealthIndicator();

  await loadConversations();
  if (state.conversations.length) {
    await openConversation(state.conversations[0].id);
  } else {
    await createConversation();
  }

  libraryController.restore();
  workController?.syncModels();
  switchAppMode(state.appMode, { persist: false });

  const params = new URLSearchParams(window.location.search);
  const ask = params.get("ask") || params.get("q");
  const askUrl = params.get("url");
  if (ask) {
    await createConversation();
    $("prompt-input").value = askUrl ? `${ask}\n\nReference: ${askUrl}` : ask;
    autoResizeTextarea();
    window.history.replaceState({}, "", "/");
  }
  setLiveStatus("", false);
}

function wireEvents() {
  $("auth-form").onsubmit = async (e) => {
    e.preventDefault();
    $("auth-err").textContent = "";
    try {
      const endpoint = state.auth?.setup_required ? "/api/auth/setup" : "/api/auth/login";
      const res = await Api.post(endpoint, {
        username: $("auth-user").value.trim() || "rigel",
        password: $("auth-pass").value,
      });
      Api.csrfToken = res.csrf_token || "";
      $("auth-pass").value = "";
      await bootWorkspace();
      $("auth-modal").classList.add("hidden");
    } catch (err) {
      $("auth-err").textContent = err.message;
    }
  };

  $("sidebar-toggle-btn").onclick = () => $("app-shell").classList.toggle("sidebar-collapsed");
  $("sidebar-close-btn").onclick = () => $("app-shell").classList.add("sidebar-collapsed");
  $("sidebar-scrim").onclick = () => $("app-shell").classList.add("sidebar-collapsed");
  window.matchMedia("(max-width: 768px)").addEventListener("change", (ev) => {
    if (ev.matches) $("app-shell").classList.add("sidebar-collapsed");
  });
  window.matchMedia("(prefers-color-scheme: light)").addEventListener("change", () => {
    if (state.themePref === "system") applyTheme("system");
  });

  $("chat-scroll").addEventListener("scroll", updateScrollIndicator, { passive: true });
  $("scroll-bottom-btn").onclick = () => scrollChatToBottom(true, true);

  $("drawer-toggle-btn").onclick = () => {
    const drawer = $("inspector-drawer");
    if (drawer.classList.contains("hidden")) openInspector(state.selectedArtifactId);
    else closeInspector();
  };
  $("drawer-close-btn").onclick = closeInspector;
  $("ins-zoom-in").onclick = () => {
    state.inspectorZoom = Math.min(3.5, state.inspectorZoom + 0.25);
    const img = $("inspector-preview-img");
    if (img) img.style.transform = `scale(${state.inspectorZoom})`;
    $("ins-zoom-reset").textContent = `${Math.round(state.inspectorZoom * 100)}%`;
  };
  $("ins-zoom-out").onclick = () => {
    state.inspectorZoom = Math.max(0.5, state.inspectorZoom - 0.25);
    const img = $("inspector-preview-img");
    if (img) img.style.transform = `scale(${state.inspectorZoom})`;
    $("ins-zoom-reset").textContent = `${Math.round(state.inspectorZoom * 100)}%`;
  };
  $("ins-zoom-reset").onclick = () => {
    state.inspectorZoom = 1;
    const img = $("inspector-preview-img");
    if (img) img.style.transform = "scale(1)";
    $("ins-zoom-reset").textContent = "100%";
  };

  $("model-trigger").onclick = (e) => {
    e.stopPropagation();
    $("header-menu").classList.add("hidden");
    $("model-menu").classList.toggle("hidden");
  };
  $("menu-dots-btn").onclick = (e) => {
    e.stopPropagation();
    $("model-menu").classList.add("hidden");
    $("header-menu").classList.toggle("hidden");
  };
  document.addEventListener("click", () => {
    $("model-menu").classList.add("hidden");
    $("header-menu").classList.add("hidden");
  });

  $("new-chat-btn").onclick = createConversation;
  $("conv-search").oninput = () => loadConversations($("conv-search").value);

  $("theme-btn").onclick = () => {
    const currentActual = document.documentElement.getAttribute("data-theme");
    applyTheme(currentActual === "light" ? "dark" : "light");
  };
  $("logout-btn").onclick = async () => {
    await Api.post("/api/auth/logout", {}).catch(() => {});
    location.reload();
  };

  $("send-btn").onclick = () => sendMessage();
  $("stop-btn").onclick = async () => {
    await Api.post("/api/models/cancel", {}).catch(() => {});
    if (state.abortCtrl) state.abortCtrl.abort();
  };

  async function triggerCancelLoad() {
    await Api.post("/api/models/cancel-load", {}).catch(() => {});
    stopLoadStatusPoll();
    refreshModelLoadBanner({ state: "UNLOADED", load_phase: "" });
  }
  $("cancel-load-btn").onclick = triggerCancelLoad;
  $("adv-cancel-load-btn").onclick = triggerCancelLoad;

  $("reasoning-mode").onchange = async () => {
    state.reasoningMode = $("reasoning-mode").value;
    if (state.activeConvId) {
      await Api.patch(`/api/conversations/${state.activeConvId}`, {
        reasoning_mode: state.reasoningMode,
      }).catch(() => {});
    }
  };

  $("prompt-input").oninput = autoResizeTextarea;
  $("prompt-input").onkeydown = (e) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      if (!state.streaming && !state.sendLock) sendMessage();
    }
  };

  $("attach-input").onchange = async (e) => {
    if (e.target.files?.length) await uploadFiles([...e.target.files]);
    e.target.value = "";
  };

  const composer = document.querySelector(".composer-box");
  composer.addEventListener("dragover", (event) => {
    if ([...event.dataTransfer.types].includes("Files")) {
      event.preventDefault();
      composer.classList.add("drag-active");
    }
  });
  composer.addEventListener("dragleave", (event) => {
    if (!composer.contains(event.relatedTarget)) composer.classList.remove("drag-active");
  });
  composer.addEventListener("drop", (event) => {
    event.preventDefault();
    composer.classList.remove("drag-active");
    if (event.dataTransfer.files.length) uploadFiles([...event.dataTransfer.files]);
  });

  const resetRecUI = () => {
    $("rec-bar").classList.add("hidden");
    $("mic-btn").classList.remove("recording");
    $("rec-timer").textContent = "Recording 0:00";
  };

  $("mic-btn").onclick = async () => {
    if (state.micSession) {
      state.micSession.stop();
      return;
    }
    state.micSession = createMicSession({
      onTick: (sec) => {
        $("rec-timer").textContent = `Recording ${formatDuration(sec) || "0:00"}`;
      },
      onFinish: async ({ blob, filename }) => {
        state.micSession = null;
        resetRecUI();
        const file = new File([blob], filename, { type: blob.type || "audio/wav" });
        await uploadFiles([file]);
      },
      onCancel: () => {
        state.micSession = null;
        resetRecUI();
      },
      onError: (err) => {
        state.micSession = null;
        resetRecUI();
        setLiveStatus(err?.message || "Microphone error", true);
      },
    });
    try {
      $("rec-bar").classList.remove("hidden");
      $("mic-btn").classList.add("recording");
      await state.micSession.start();
    } catch (err) {
      state.micSession = null;
      resetRecUI();
      setLiveStatus(err?.message || "Could not access microphone", true);
    }
  };
  $("rec-stop-btn").onclick = () => state.micSession?.stop();
  $("rec-cancel-btn").onclick = () => state.micSession?.cancel();

  for (const chip of document.querySelectorAll(".quick-chip")) {
    chip.onclick = () => {
      $("prompt-input").value = chip.dataset.prompt || "";
      autoResizeTextarea();
      sendMessage();
    };
  }

  $("ctx-sys-prompt").onclick = async () => {
    if (!state.activeConvId || !state.activeConvDetails) return;
    const cur = state.activeConvDetails.conversation.system_prompt || "";
    const next = prompt("System prompt for this conversation:", cur);
    if (next !== null) {
      await Api.patch(`/api/conversations/${state.activeConvId}`, { system_prompt: next });
      await openConversation(state.activeConvId);
    }
  };
  $("ctx-reset-ctx").onclick = async () => {
    if (!state.activeConvId) return;
    await Api.post(`/api/conversations/${state.activeConvId}/reset-context`, {});
    setLiveStatus("Context memory reset", true);
    setTimeout(() => setLiveStatus("", false), 1500);
  };
  $("ctx-export-md").onclick = () => {
    if (state.activeConvId) window.open(`/api/conversations/${state.activeConvId}/export?format=markdown`, "_blank");
  };
  $("ctx-export-json").onclick = () => {
    if (state.activeConvId) window.open(`/api/conversations/${state.activeConvId}/export?format=json`, "_blank");
  };
  $("ctx-diag").onclick = openDiagnosticsModal;
  $("ctx-adv-models").onclick = () => openSettingsModal("models");

  $("settings-btn").onclick = () => openSettingsModal("general");
  $("close-settings").onclick = () => $("settings-modal").classList.add("hidden");
  $("close-diag").onclick = () => $("diag-modal").classList.add("hidden");

  for (const btn of document.querySelectorAll(".tab-btn")) {
    btn.onclick = () => switchSettingsTab(btn.dataset.tab);
  }

  $("set-theme-pref").onchange = () => applyTheme($("set-theme-pref").value);

  $("adv-model-select").onchange = () => {
    const m = state.allModels.find((x) => x.id === $("adv-model-select").value);
    if (m) populateAdvancedModelFields(m);
  };
  $("adv-spec-mode").onchange = updateInferenceRestrictions;
  $("adv-use-btn").onclick = () => {
    state.selectedModelId = $("adv-model-select").value;
    renderModelSelector();
    $("settings-modal").classList.add("hidden");
  };
  $("adv-load-btn").onclick = async () => {
    const mid = $("adv-model-select").value;
    if (!mid) return;
    $("adv-mem-note").textContent = "Loading model…";
    refreshModelLoadBanner({ state: "LOADING", load_phase: "Preparing model" });
    startLoadStatusPoll();
    try {
      const res = await Api.post("/api/models/load", { model_id: mid });
      stopLoadStatusPoll();
      refreshModelLoadBanner(res);
      if (res.cancelled) {
        $("adv-mem-note").textContent = "Model loading cancelled.";
      } else {
        $("adv-mem-note").textContent = `Loaded: ${res.active_model?.label || mid}`;
      }
    } catch (err) {
      stopLoadStatusPoll();
      refreshModelLoadBanner({ state: "FAILED", load_phase: "" });
      $("adv-mem-note").textContent = `Error: ${err.message}`;
    }
  };
  $("adv-unload-btn").onclick = async () => {
    stopLoadStatusPoll();
    const res = await Api.post("/api/models/unload", {});
    refreshModelLoadBanner(res);
    $("adv-mem-note").textContent = "Model unloaded.";
  };

  async function saveGeneralAndOrchSettings() {
    const nextVis = $("set-reasoning-visibility").value || "collapsed";
    applyTheme($("set-theme-pref").value || "dark");
    await Api.put("/api/settings", {
      tools_mode: $("set-tools-mode").value,
      reasoning_visibility: nextVis,
      auto_routing: $("set-auto-route").checked,
      enable_auto_summary: $("set-auto-summary").checked,
      persistent_memory_enabled: $("set-persistent-memory").checked,
      default_research_depth: $("set-research-depth").value,
      self_correction_retries: Number($("set-self-corr").value),
      search_enabled: $("set-search-enabled").checked,
      personal_url: $("set-personal-url").value.trim(),
      agent_url: $("set-agent-url").value.trim(),
      vram_budget_mib: Number($("set-vram-mib").value),
      ram_budget_mib: Number($("set-ram-mib").value),
      idle_unload_s: Number($("set-idle-unload").value),
      model_directories: $("set-model-dirs").value.split("\n").map((x) => x.trim()).filter(Boolean),
    });
    state.reasoningVisibility = nextVis;
    localStorage.setItem("rigel_reasoning_vis", nextVis);
    await loadModels();
    refreshHealthIndicator();
    if (state.activeConvId && !state.streaming) {
      await openConversation(state.activeConvId, true);
    }
    $("settings-modal").classList.add("hidden");
  }

  $("save-settings").onclick = saveGeneralAndOrchSettings;
  $("save-orch-btn").onclick = saveGeneralAndOrchSettings;

  $("memory-add-btn").onclick = async () => {
    const val = $("memory-input").value.trim();
    if (!val) return;
    await Api.post("/api/memories", { content: val });
    $("memory-input").value = "";
    await loadMemories();
  };

  $("adv-save-profile").onclick = async () => {
    const mid = $("adv-model-select").value;
    if (!mid) return;
    try {
    const saved = await Api.put(`/api/models/${encodeURIComponent(mid)}/profile`, {
      context: Number($("adv-ctx").value),
      max_tokens: Number($("adv-max-tok").value),
      gpu_layers: Number($("adv-ngl").value),
      threads: Number($("adv-threads").value),
      temperature: Number($("adv-temp").value),
      kv_cache_type_k: $("adv-ctk").value,
      kv_cache_type_v: $("adv-ctk").value,
      flash_attention: $("adv-fa").value,
      cpu_moe: $("adv-cpu-moe").checked,
      allow_over_budget: $("adv-allow-over").checked,
      speculation: {
        mode: $("adv-spec-mode").value,
        max_draft_length: Number($("adv-draft-max").value),
        min_draft_length: Number($("adv-draft-min").value),
        confidence_threshold: Number($("adv-draft-confidence").value),
        draft_sampling: $("adv-draft-sampling").value,
        mtp_cache_mib: Number($("adv-mtp-cache").value),
      },
    });
    await loadModels();
    renderAdvancedModelsList();
    $("adv-inference-status").textContent = saved.reload_required ? saved.reload_note : "Profile saved. Startup changes apply at the next load.";
    } catch (error) {
      $("adv-inference-status").textContent = `Profile rejected: ${typeof error.message === "string" ? error.message : JSON.stringify(error.message)}`;
    }
  };

  $("lb-zoom-in").onclick = (e) => { e.stopPropagation(); setLightboxZoom(state.lightboxZoom + 0.35); };
  $("lb-zoom-out").onclick = (e) => { e.stopPropagation(); setLightboxZoom(state.lightboxZoom - 0.35); };
  $("lb-zoom-reset").onclick = (e) => { e.stopPropagation(); setLightboxZoom(1); };
  $("lb-close").onclick = () => $("lightbox").classList.add("hidden");
  $("lightbox-stage").onclick = (e) => {
    if (e.target === $("lightbox-stage")) $("lightbox").classList.add("hidden");
  };
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && !$("lightbox").classList.contains("hidden")) {
      $("lightbox").classList.add("hidden");
    }
  });
}

const libraryController = initLibrary({Api});
const notebookController = initNotebook({Api,library:libraryController,conversation:()=>state.activeConvId});
const workRetrievalButton=document.createElement('button');workRetrievalButton.type='button';workRetrievalButton.className='work-dock-btn';workRetrievalButton.textContent='Retrieval';workRetrievalButton.onclick=()=>notebookController.configure('work',localStorage.getItem('rigel_work_project'));document.getElementById('work-library-btn').after(workRetrievalButton);
const chatLibraryButton = document.createElement('button');chatLibraryButton.type='button';chatLibraryButton.className='btn xs';chatLibraryButton.textContent='Library';
chatLibraryButton.onclick=()=>libraryController.open(async items=>{for(const item of items){const result=await Api.post('/api/library/chat/attach',{item:item.id,version:item.current_version,conversation_id:state.activeConvId});state.attachments.push(result.attachment);}renderPendingAttachments();});
document.getElementById('attach-input').parentElement.after(chatLibraryButton);
wireEvents();
$("mode-chat-btn") && ($("mode-chat-btn").onclick = () => switchAppMode("chat"));
$("mode-work-btn") && ($("mode-work-btn").onclick = () => switchAppMode("work"));
workController = initWorkWorkspace({
  Api,
  ICONS,
  state,
  getModels: () => state.allModels,
});
checkAuthAndBoot().catch((e) => setLiveStatus(`Startup error: ${e.message}`, true));
