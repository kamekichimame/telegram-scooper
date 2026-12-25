import { icon } from "/static/icons.js";
import { renderTelegramText } from "/static/richtext.js";

function hydrateStaticIcons() {
  document.querySelectorAll("[data-icon]").forEach((el) => {
    const name = el.dataset.icon;
    const size = Number(el.dataset.iconSize) || 15;
    el.innerHTML = icon(name, size);
  });
}

const state = {
  status: "all",
  storage: "all",
  forwardFrom: null,
  query: "",
  order: "desc",
  messages: [],
  hasMore: false,
  stats: null,
  lightboxItem: null,
  lastRevision: null,
  pendingAutoRefresh: false,
};

const els = {
  sidebar: document.getElementById("sidebar"),
  btnOpenSidebar: document.getElementById("btn-open-sidebar"),
  btnCloseSidebar: document.getElementById("btn-close-sidebar"),
  badgeStorage: document.getElementById("badge-storage"),
  badgeStorageIcon: document.getElementById("badge-storage-icon"),
  badgeStorageLabel: document.getElementById("badge-storage-label"),
  badgeTg: document.getElementById("badge-tg"),
  badgeTgLabel: document.getElementById("badge-tg-label"),
  searchInput: document.getElementById("search-input"),
  statusFilters: document.getElementById("status-filters"),
  storageFilters: document.getElementById("storage-filters"),
  senderList: document.getElementById("sender-list"),
  btnScan: document.getElementById("btn-scan"),
  btnSync: document.getElementById("btn-sync"),
  currentViewTitle: document.getElementById("current-view-title"),
  currentViewSub: document.getElementById("current-view-sub"),
  btnOrder: document.getElementById("btn-order"),
  btnRefresh: document.getElementById("btn-refresh"),
  progressPanel: document.getElementById("progress-bar-panel"),
  timeline: document.getElementById("timeline"),
  timelineContent: document.getElementById("timeline-content"),
  timelineEmpty: document.getElementById("timeline-empty"),
  loadMoreWrap: document.getElementById("load-more-wrap"),
  btnLoadMore: document.getElementById("btn-load-more"),
  lightbox: document.getElementById("lightbox"),
  lbFilename: document.getElementById("lb-filename"),
  lbSub: document.getElementById("lb-sub"),
  lbSourceLink: document.getElementById("lb-source-link"),
  lbDownload: document.getElementById("lb-download"),
  lbDelete: document.getElementById("lb-delete"),
  lbClose: document.getElementById("lb-close"),
  lbStage: document.getElementById("lb-stage"),
  lbCaption: document.getElementById("lb-caption"),
  toastContainer: document.getElementById("toast-container"),
};

const AVATAR_COLORS = [
  "#e17076", "#eda86c", "#a695e7", "#7bc862",
  "#6ec9cb", "#65aadd", "#ee7aae", "#f5a623",
];

function hashColor(str) {
  let h = 0;
  for (let i = 0; i < str.length; i++) h = (h * 31 + str.charCodeAt(i)) | 0;
  return AVATAR_COLORS[Math.abs(h) % AVATAR_COLORS.length];
}

function formatBytes(bytes) {
  if (bytes == null || Number.isNaN(bytes)) return "-";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let val = bytes;
  let idx = 0;
  while (val >= 1024 && idx < units.length - 1) {
    val /= 1024;
    idx++;
  }
  return `${val.toFixed(idx === 0 ? 0 : 1)} ${units[idx]}`;
}

function formatDateHeading(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  return d.toLocaleDateString("ja-JP", { year: "numeric", month: "long", day: "numeric" });
}

function formatTime(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  return d.toLocaleTimeString("ja-JP", { hour: "2-digit", minute: "2-digit" });
}

function mediaKind(item) {
  const mime = (item.mime_type || "").toLowerCase();
  const name = (item.file_name || "").toLowerCase();
  if (mime.startsWith("image/") || /\.(jpe?g|png|gif|webp|bmp|avif)$/.test(name)) return "image";
  if (mime.startsWith("video/") || /\.(mp4|webm|mov|mkv|m4v)$/.test(name)) return "video";
  if (mime.startsWith("audio/") || /\.(mp3|wav|ogg|opus|m4a|flac)$/.test(name)) return "audio";
  return "document";
}

function mediaUrl(messageId, sourceMessageId, download = false) {
  const base = `/api/media/${messageId}/${sourceMessageId}`;
  return download ? `${base}?download=1` : base;
}

function videoPreviewUrl(url) {
  return url.includes("#") ? url : `${url}#t=0.001`;
}

function loadVideoPreview(video) {
  const pendingSrc = video.dataset.src;
  if (!pendingSrc) return;
  delete video.dataset.src;
  delete video.dataset.observing;
  video.preload = "metadata";
  video.src = pendingSrc;
}

const videoPreviewObserver =
  typeof IntersectionObserver !== "undefined"
    ? new IntersectionObserver(
        (entries, observer) => {
          for (const entry of entries) {
            if (!entry.isIntersecting) continue;
            loadVideoPreview(entry.target);
            observer.unobserve(entry.target);
          }
        },
        { root: els.timeline, rootMargin: "300px 0px" }
      )
    : null;

function observeVideoPreview(video) {
  if (!video.dataset.src) return;
  if (videoPreviewObserver) {
    if (video.dataset.observing) return;
    video.dataset.observing = "1";
    videoPreviewObserver.observe(video);
  } else {
    loadVideoPreview(video);
  }
}

function showToast(message, type = "info", action = null) {
  const el = document.createElement("div");
  el.className = `toast ${type}`;
  const span = document.createElement("span");
  span.textContent = message;
  el.appendChild(span);

  if (action) {
    const btn = document.createElement("button");
    btn.className = "mini-btn";
    btn.textContent = action.label;
    btn.onclick = () => {
      el.remove();
      action.onClick();
    };
    el.appendChild(btn);
  }

  els.toastContainer.appendChild(el);
  setTimeout(() => el.remove(), action ? 9000 : 4000);
}

async function apiFetch(url, options = {}) {
  const res = await fetch(url, options);
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    throw new Error(data.detail || `HTTP ${res.status}`);
  }
  return data;
}

async function loadStats() {
  const stats = await apiFetch("/api/stats");
  state.stats = stats;

  document.getElementById("cnt-all").textContent = stats.total_messages;
  document.getElementById("cnt-done").textContent = stats.status_counts.done || 0;
  document.getElementById("cnt-pending").textContent = stats.status_counts.pending || 0;
  document.getElementById("cnt-failed").textContent = stats.status_counts.failed || 0;

  if (stats.rclone_enabled) {
    els.badgeStorageIcon.innerHTML = icon("cloud", 12);
    els.badgeStorageLabel.textContent = `保存先: ${stats.rclone_remote}`;
    els.badgeStorage.title = `rclone: ${stats.rclone_remote}`;
  } else {
    els.badgeStorageIcon.innerHTML = icon("hardDrive", 12);
    els.badgeStorageLabel.textContent = "保存先: local";
    els.badgeStorage.title = "保存先: local";
  }

  if (stats.telegram_connected) {
    els.badgeTgLabel.textContent = "Telegram 接続中";
    els.badgeTg.className = "status-inline status-success";
    els.btnScan.disabled = false;
  } else {
    els.badgeTgLabel.textContent = "WebUI プレビュー";
    els.badgeTg.className = "status-inline status-warning";
    els.btnScan.disabled = true;
  }

  renderSenderList(stats);
  updateHeaderMeta();
}

function renderSenderList(stats) {
  els.senderList.innerHTML = "";

  const allItem = document.createElement("div");
  allItem.className = `chat-item ${state.forwardFrom === null ? "active" : ""}`;
  allItem.innerHTML = `
    <div class="avatar" style="background:#2b5278">${icon("bookmark", 16)}</div>
    <div class="chat-item-info">
      <div class="chat-item-name">すべての保存済みメディア</div>
    </div>
    <span class="chat-item-count">${stats.total_messages}</span>
  `;
  allItem.onclick = () => {
    state.forwardFrom = null;
    closeMobileSidebar();
    renderSenderList(stats);
    loadMessages(true);
  };
  els.senderList.appendChild(allItem);

  for (const s of stats.senders || []) {
    const item = document.createElement("div");
    item.className = `chat-item ${state.forwardFrom === s.name ? "active" : ""}`;
    const initial = s.name.replace(/^@/, "").slice(0, 1).toUpperCase() || "?";
    item.innerHTML = `
      <div class="avatar" style="background:${hashColor(s.name)}"></div>
      <div class="chat-item-info">
        <div class="chat-item-name"></div>
      </div>
      <span class="chat-item-count">${s.count}</span>
    `;
    item.querySelector(".avatar").textContent = initial;
    item.querySelector(".chat-item-name").textContent = s.name;
    item.onclick = () => {
      state.forwardFrom = s.name;
      closeMobileSidebar();
      renderSenderList(stats);
      loadMessages(true);
    };
    els.senderList.appendChild(item);
  }
}

function updateHeaderMeta() {
  els.currentViewTitle.textContent = state.forwardFrom || "すべての保存済みメディア";
  if (!state.stats) return;
  const parts = [
    `${state.stats.total_media} メディア`,
    formatBytes(state.stats.total_bytes),
  ];
  if (state.query) parts.push(`検索: "${state.query}"`);
  els.currentViewSub.textContent = parts.join(" ・ ");
}

/**
 * Combines adjacent messages that belong to the same Telegram album (grouped_id)
 * into a single visual bubble, just like Telegram Desktop / Web.
 */
function groupForDisplay(messages) {
  const groups = [];
  const albumMap = new Map();

  for (const msg of messages) {
    if (msg.grouped_id) {
      const key = String(msg.grouped_id);
      if (albumMap.has(key)) {
        const g = albumMap.get(key);
        g.messages.push(msg);
        g.items.push(...(msg.media_items || []).map((it) => ({ ...it, parentMsg: msg })));
        continue;
      }
      const g = {
        key,
        primary: msg,
        messages: [msg],
        items: (msg.media_items || []).map((it) => ({ ...it, parentMsg: msg })),
      };
      albumMap.set(key, g);
      groups.push(g);
    } else {
      groups.push({
        key: `m-${msg.message_id}`,
        primary: msg,
        messages: [msg],
        items: (msg.media_items || []).map((it) => ({ ...it, parentMsg: msg })),
      });
    }
  }
  return groups;
}

async function loadMessages(reset = false) {
  const params = new URLSearchParams({
    limit: "50",
    order: state.order,
  });
  if (state.status !== "all") params.set("status", state.status);
  if (state.storage !== "all") params.set("storage_type", state.storage);
  if (state.forwardFrom) params.set("forward_from", state.forwardFrom);
  if (state.query.trim()) params.set("q", state.query.trim());
  if (!reset && state.messages.length > 0) {
    const last = state.messages[state.messages.length - 1];
    params.set("before_id", String(last.message_id));
  }

  const data = await apiFetch(`/api/messages?${params.toString()}`);
  if (reset) {
    state.messages = data.messages;
  } else {
    const existingIds = new Set(state.messages.map((m) => m.message_id));
    for (const msg of data.messages) {
      if (!existingIds.has(msg.message_id)) {
        state.messages.push(msg);
      }
    }
  }
  state.hasMore = data.count >= 50;

  renderTimeline();
  updateHeaderMeta();
}

function statusBadgeHtml(status) {
  if (status === "done" || status === "success") {
    return `<span class="icon-badge icon-badge-success" title="完了" aria-label="完了">${icon("checkCircle2", 12)}</span>`;
  }
  if (status === "downloaded") {
    return `<span class="icon-badge icon-badge-warning" title="転送待ち" aria-label="転送待ち">${icon("clock", 12)}</span>`;
  }
  if (status === "pending") {
    return `<span class="icon-badge icon-badge-warning" title="処理中" aria-label="処理中">${icon("clock", 12)}</span>`;
  }
  if (status === "failed") {
    return `<span class="icon-badge icon-badge-danger" title="失敗" aria-label="失敗">${icon("alertCircle", 12)}</span>`;
  }
  return `<span class="icon-badge icon-badge-muted" title="${status}" aria-label="${status}">${icon("fileText", 12)}</span>`;
}

function groupSignature(group) {
  return JSON.stringify({
    messages: group.messages.map((m) => [
      m.message_id,
      m.status,
      m.last_error || "",
      m.forward_from || "",
      m.source_link || "",
      m.text || "",
      m.text_entities || "",
      m.message_date || "",
      m.kind || "",
    ]),
    items: group.items.map((it) => [
      it.message_id,
      it.source_message_id,
      it.status,
      it.file_name || "",
      it.file_size || 0,
      it.storage_type || "",
      it.mime_type || "",
      it.source_text || "",
      it.source_entities || "",
    ]),
  });
}

function renderTimeline() {
  const groups = groupForDisplay(state.messages);

  if (groups.length === 0) {
    els.timelineContent.innerHTML = "";
    els.timelineEmpty.classList.remove("hidden");
    els.loadMoreWrap.classList.add("hidden");
    return;
  }

  els.timelineEmpty.classList.add("hidden");
  els.loadMoreWrap.classList.toggle("hidden", !state.hasMore);

  // Index existing DOM nodes by key so unchanged bubbles (and their loaded media) stay mounted
  const existingNodes = new Map();
  for (const child of Array.from(els.timelineContent.children)) {
    const key = child.dataset.nodeKey;
    if (key) existingNodes.set(key, child);
  }

  const desiredNodes = [];
  const desiredNodeSet = new Set();
  let lastDateLabel = null;

  for (const g of groups) {
    const dateLabel = formatDateHeading(g.primary.message_date);
    if (dateLabel && dateLabel !== lastDateLabel) {
      const dateKey = `date:${dateLabel}`;
      let divider = existingNodes.get(dateKey);
      if (!divider || desiredNodeSet.has(divider)) {
        divider = document.createElement("div");
        divider.className = "date-divider";
        divider.dataset.nodeKey = dateKey;
        divider.textContent = dateLabel;
      }
      desiredNodes.push(divider);
      desiredNodeSet.add(divider);
      lastDateLabel = dateLabel;
    }

    const sig = groupSignature(g);
    let bubble = existingNodes.get(g.key);
    if (!bubble || bubble.dataset.sig !== sig) {
      bubble = renderBubble(g);
      bubble.dataset.nodeKey = g.key;
      bubble.dataset.sig = sig;
    }
    desiredNodes.push(bubble);
    desiredNodeSet.add(bubble);
  }

  // Remove stale or replaced nodes first
  for (const child of Array.from(els.timelineContent.children)) {
    if (!desiredNodeSet.has(child)) {
      if (videoPreviewObserver) {
        child.querySelectorAll("video[data-observing]").forEach((v) => videoPreviewObserver.unobserve(v));
      }
      child.remove();
    }
  }

  // Reconcile order in-place without moving nodes that are already in position
  for (let i = 0; i < desiredNodes.length; i++) {
    const target = desiredNodes[i];
    const current = els.timelineContent.children[i];
    if (current !== target) {
      els.timelineContent.insertBefore(target, current || null);
    }
  }

  // Observe newly mounted video elements after they are attached to the timeline DOM
  for (const video of els.timelineContent.querySelectorAll("video[data-src]")) {
    observeVideoPreview(video);
  }
}

function renderBubble(group) {
  const primary = group.primary;
  const bubble = document.createElement("article");
  bubble.className = "msg-bubble";

  // Header: forwarder, message_id(s), source_link, time
  const header = document.createElement("div");
  header.className = "msg-header";

  const left = document.createElement("div");
  left.className = "msg-header-left";

  if (primary.forward_from) {
    const fwd = document.createElement("span");
    fwd.className = "msg-forward";
    fwd.textContent = `Forwarded from ${primary.forward_from}`;
    fwd.onclick = () => {
      state.forwardFrom = primary.forward_from;
      loadStats();
      loadMessages(true);
    };
    left.appendChild(fwd);
  } else {
    const selfLabel = document.createElement("span");
    selfLabel.className = "msg-forward";
    selfLabel.textContent = "Saved Messages";
    left.appendChild(selfLabel);
  }

  const idTag = document.createElement("span");
  idTag.className = "msg-id-tag";
  const ids = group.messages.map((m) => m.message_id);
  idTag.textContent = ids.length > 1 ? `#${ids[0]}..#${ids[ids.length - 1]}` : `#${ids[0]}`;
  left.appendChild(idTag);

  const kindTag = document.createElement("span");
  kindTag.className = "pill pill-muted";
  kindTag.textContent = primary.kind;
  left.appendChild(kindTag);

  if (primary.source_link) {
    const link = document.createElement("a");
    link.className = "msg-source-link";
    link.href = primary.source_link;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    link.innerHTML = `元メッセージ ${icon("externalLink", 12)}`;
    left.appendChild(link);
  }

  const timeEl = document.createElement("span");
  timeEl.className = "msg-time";
  timeEl.textContent = formatTime(primary.message_date);

  header.append(left, timeEl);
  bubble.appendChild(header);

  // Media previews grid
  const playableItems = group.items.filter((it) => it.file_name && it.status === "success");
  if (playableItems.length > 0) {
    const grid = document.createElement("div");
    grid.className = `media-grid ${
      playableItems.length === 1 ? "count-1" : playableItems.length === 2 ? "count-2" : "count-multi"
    }`;

    for (const item of playableItems) {
      const card = document.createElement("div");
      card.className = "media-card";
      const kind = mediaKind(item);
      const url = mediaUrl(item.message_id, item.source_message_id);

      if (kind === "image") {
        const img = document.createElement("img");
        img.src = url;
        img.alt = item.file_name;
        img.loading = "lazy";
        img.onclick = () => openLightbox(item, group);
        card.appendChild(img);
      } else if (kind === "video") {
        const video = document.createElement("video");
        video.controls = true;
        video.playsInline = true;
        video.setAttribute("playsinline", "");
        video.preload = "none";
        video.dataset.src = videoPreviewUrl(url);
        card.appendChild(video);
      } else if (kind === "audio") {
        const audio = document.createElement("audio");
        audio.src = url;
        audio.controls = true;
        audio.preload = "metadata";
        card.appendChild(audio);
      } else {
        const doc = document.createElement("div");
        doc.className = "doc-card";
        doc.innerHTML = `
          <div class="doc-icon">${icon("fileText", 20)}</div>
          <div class="doc-info">
            <div class="doc-name"></div>
            <div class="doc-size"></div>
          </div>
        `;
        doc.querySelector(".doc-name").textContent = item.file_name;
        doc.querySelector(".doc-size").textContent = `${formatBytes(item.file_size)} ・ ${item.mime_type || "file"}`;
        card.appendChild(doc);
      }
      grid.appendChild(card);
    }
    bubble.appendChild(grid);
  }

  const richHandlers = {
    onHashtagClick: (tag) => {
      state.query = tag;
      els.searchInput.value = tag;
      loadMessages(true);
    },
    onMentionClick: (mention) => {
      state.query = mention;
      els.searchInput.value = mention;
      loadMessages(true);
    },
  };

  // Destination message text / caption
  const captionEntries = [];
  const seenCaps = new Set();
  for (const m of group.messages) {
    if (m.text && !seenCaps.has(m.text)) {
      seenCaps.add(m.text);
      captionEntries.push({ text: m.text, entities: m.text_entities });
    }
  }
  if (captionEntries.length > 0) {
    const cap = document.createElement("div");
    cap.className = "msg-caption";
    captionEntries.forEach((entry, idx) => {
      if (idx > 0) cap.appendChild(document.createTextNode("\n"));
      cap.appendChild(renderTelegramText(entry.text, entry.entities, richHandlers));
    });
    bubble.appendChild(cap);
  }

  // Original post caption (for URL-fetched messages)
  const sourceEntries = [];
  const seenSrc = new Set();
  for (const it of group.items) {
    if (it.source_text && !seenCaps.has(it.source_text) && !seenSrc.has(it.source_text)) {
      seenSrc.add(it.source_text);
      sourceEntries.push({ text: it.source_text, entities: it.source_entities });
    }
  }
  if (sourceEntries.length > 0) {
    const box = document.createElement("div");
    box.className = "msg-source-caption";
    const lbl = document.createElement("div");
    lbl.className = "msg-source-caption-label";
    lbl.textContent = "元メッセージのキャプション";
    const body = document.createElement("div");
    sourceEntries.forEach((entry, idx) => {
      if (idx > 0) body.appendChild(document.createTextNode("\n"));
      body.appendChild(renderTelegramText(entry.text, entry.entities, richHandlers));
    });
    box.append(lbl, body);
    bubble.appendChild(box);
  }

  // Per-file correspondence strip
  if (group.items.length > 0) {
    const rows = document.createElement("div");
    rows.className = "file-rows";

    for (const item of group.items) {
      const row = document.createElement("div");
      row.className = "file-row";

      const rowLeft = document.createElement("div");
      rowLeft.className = "file-row-left";
      rowLeft.innerHTML = statusBadgeHtml(item.status);

      const storageType = item.storage_type || "local";
      const storageBadge = document.createElement("span");
      storageBadge.className = "icon-badge icon-badge-muted";
      storageBadge.title = storageType;
      storageBadge.setAttribute("aria-label", storageType);
      storageBadge.innerHTML = storageType === "rclone" ? icon("cloud", 12) : icon("hardDrive", 12);
      rowLeft.appendChild(storageBadge);

      const fname = document.createElement("span");
      fname.className = "file-name-code";
      fname.textContent = item.file_name || `(source #${item.source_message_id})`;
      fname.title = "クリックでファイル名をコピー";
      fname.onclick = () => {
        if (!item.file_name) return;
        navigator.clipboard?.writeText(item.file_name);
        showToast("ファイル名をコピーしました", "success");
      };
      rowLeft.appendChild(fname);

      if (item.file_size) {
        const sz = document.createElement("span");
        sz.className = "msg-time";
        sz.textContent = formatBytes(item.file_size);
        rowLeft.appendChild(sz);
      }

      const rowActions = document.createElement("div");
      rowActions.className = "file-row-actions";

      if (item.status === "success" && item.file_name) {
        const openBtn = document.createElement("button");
        openBtn.className = "mini-btn";
        openBtn.innerHTML = `${icon("maximize2", 12)}詳細`;
        openBtn.onclick = () => openLightbox(item, group);
        rowActions.appendChild(openBtn);

        const dlLink = document.createElement("a");
        dlLink.className = "mini-btn";
        dlLink.href = mediaUrl(item.message_id, item.source_message_id, true);
        dlLink.download = item.file_name;
        dlLink.innerHTML = `${icon("download", 12)}DL`;
        rowActions.appendChild(dlLink);
      }

      const delBtn = document.createElement("button");
      delBtn.className = "mini-btn mini-btn-danger";
      delBtn.innerHTML = `${icon("trash2", 12)}削除`;
      delBtn.onclick = () => handleDeleteMedia(item);
      rowActions.appendChild(delBtn);

      row.append(rowLeft, rowActions);
      rows.appendChild(row);
    }
    bubble.appendChild(rows);
  }

  // Error banner + Retry button if any message in the group failed or is pending with error
  const failedMsgs = group.messages.filter((m) => m.status === "failed" || (m.status === "pending" && m.last_error));
  if (failedMsgs.length > 0) {
    const errBanner = document.createElement("div");
    errBanner.className = "error-banner";
    const errText = document.createElement("div");
    errText.textContent = failedMsgs.map((m) => m.last_error || `status: ${m.status}`).join(" / ");
    const retryBtn = document.createElement("button");
    retryBtn.className = "retry-btn";
    retryBtn.innerHTML = `${icon("rotateCcw", 13)}再試行`;
    retryBtn.onclick = async () => {
      try {
        for (const m of failedMsgs) {
          await apiFetch(`/api/messages/${m.message_id}/retry`, { method: "POST" });
        }
        showToast("再試行をリクエストしました", "success");
        await refreshAll();
      } catch (e) {
        showToast(`再試行エラー: ${e.message}`, "danger");
      }
    };
    errBanner.append(errText, retryBtn);
    bubble.appendChild(errBanner);
  }

  return bubble;
}

function openLightbox(item, group) {
  state.lightboxItem = item;
  const url = mediaUrl(item.message_id, item.source_message_id);
  const dlUrl = mediaUrl(item.message_id, item.source_message_id, true);
  const kind = mediaKind(item);

  els.lbFilename.textContent = item.file_name || "";
  els.lbSub.textContent = [
    `Message #${item.message_id}`,
    formatBytes(item.file_size),
    item.storage_type || "local",
    group.primary.forward_from || "Saved Messages",
  ].join(" ・ ");

  if (group.primary.source_link) {
    els.lbSourceLink.href = group.primary.source_link;
    els.lbSourceLink.classList.remove("hidden");
  } else {
    els.lbSourceLink.classList.add("hidden");
  }

  els.lbDownload.href = dlUrl;
  els.lbDownload.download = item.file_name || "file";

  els.lbStage.innerHTML = "";
  if (kind === "image") {
    const img = document.createElement("img");
    img.src = url;
    img.alt = item.file_name;
    els.lbStage.appendChild(img);
  } else if (kind === "video") {
    const video = document.createElement("video");
    video.src = url;
    video.controls = true;
    video.autoplay = true;
    video.playsInline = true;
    video.setAttribute("playsinline", "");
    els.lbStage.appendChild(video);
  } else if (kind === "audio") {
    const audio = document.createElement("audio");
    audio.src = url;
    audio.controls = true;
    audio.autoplay = true;
    els.lbStage.appendChild(audio);
  } else {
    const p = document.createElement("p");
    p.style.color = "var(--text-secondary)";
    p.textContent = "このファイル形式はブラウザ内でプレビューできません。右上の「ダウンロード」から保存してください。";
    els.lbStage.appendChild(p);
  }

  const caption = item.source_text || group.primary.text || "";
  const captionEntities = item.source_text ? item.source_entities : group.primary.text_entities;
  if (caption) {
    els.lbCaption.innerHTML = "";
    els.lbCaption.appendChild(
      renderTelegramText(caption, captionEntities, {
        onHashtagClick: (tag) => {
          closeLightbox();
          state.query = tag;
          els.searchInput.value = tag;
          loadMessages(true);
        },
        onMentionClick: (mention) => {
          closeLightbox();
          state.query = mention;
          els.searchInput.value = mention;
          loadMessages(true);
        },
      })
    );
    els.lbCaption.classList.remove("hidden");
  } else {
    els.lbCaption.classList.add("hidden");
  }

  els.lightbox.classList.remove("hidden");
}

function closeLightbox() {
  els.lightbox.classList.add("hidden");
  els.lbStage.innerHTML = "";
  state.lightboxItem = null;
  flushPendingAutoRefresh();
}

async function handleDeleteMedia(item) {
  const label = item.file_name || `#${item.message_id}/${item.source_message_id}`;
  if (!confirm(`以下のファイルとDBエントリを削除しますか？\n\n${label}`)) {
    return;
  }
  try {
    await apiFetch(`/api/media/${item.message_id}/${item.source_message_id}`, {
      method: "DELETE",
    });
    if (state.lightboxItem && state.lightboxItem.message_id === item.message_id &&
        state.lightboxItem.source_message_id === item.source_message_id) {
      closeLightbox();
    }
    showToast("ファイルとDBエントリを削除しました", "success");
    await refreshAll();
  } catch (e) {
    showToast(`削除に失敗しました: ${e.message}`, "danger");
  }
}

async function runSync(force = false) {
  els.btnSync.disabled = true;
  try {
    const data = await apiFetch(`/api/actions/sync?force=${force}`, { method: "POST" });
    const s = data.summary;
    if (s.safety_aborted) {
      showToast(
        "大量のファイル消失を検知したため安全装置で中断しました",
        "warning",
        {
          label: "強制同期",
          onClick: () => runSync(true),
        }
      );
    } else {
      showToast(
        `同期完了: ${s.deleted_items} 件のメディア / ${s.deleted_messages} 件のメッセージを整理`,
        "success"
      );
      await refreshAll();
    }
  } catch (e) {
    showToast(`同期エラー: ${e.message}`, "danger");
  } finally {
    els.btnSync.disabled = false;
  }
}

async function runScan() {
  els.btnScan.disabled = true;
  try {
    const data = await apiFetch("/api/actions/scan", { method: "POST" });
    showToast(
      `スキャン完了: ${data.result.processed} 件を処理`,
      "success"
    );
    await refreshAll();
  } catch (e) {
    showToast(`スキャンエラー: ${e.message}`, "danger");
  } finally {
    els.btnScan.disabled = !(state.stats && state.stats.telegram_connected);
  }
}

function renderProgress(transfers) {
  if (!transfers || transfers.length === 0) {
    els.progressPanel.classList.add("hidden");
    els.progressPanel.innerHTML = "";
    return;
  }
  els.progressPanel.classList.remove("hidden");
  els.progressPanel.innerHTML = "";
  for (const t of transfers) {
    const row = document.createElement("div");
    row.className = "progress-row";
    const stageLabel = t.stage === "uploading" ? "rclone アップロード中" : "Telegram ダウンロード中";
    row.innerHTML = `
      <div class="progress-meta">
        <span>${stageLabel}: ${t.file_name}</span>
        <span>${t.percent}% (${formatBytes(t.current)} / ${formatBytes(t.total)} ・ ${formatBytes(t.speed_bps)}/s)</span>
      </div>
      <div class="progress-track">
        <div class="progress-fill ${t.stage}" style="width:${t.percent}%"></div>
      </div>
    `;
    els.progressPanel.appendChild(row);
  }
}

let autoRefreshTimer = null;
let isRefreshing = false;

function isMediaPlaying() {
  const mediaEls = document.querySelectorAll("video, audio");
  for (const el of mediaEls) {
    if (!el.paused && !el.ended) return true;
  }
  return false;
}

function isLightboxOpen() {
  return !els.lightbox.classList.contains("hidden");
}

function isUserScrolledDown() {
  return els.timeline ? els.timeline.scrollTop > 160 : false;
}

function setPendingUpdateIndicator(pending) {
  state.pendingAutoRefresh = pending;
  els.btnRefresh.classList.toggle("has-update", pending);
  els.btnRefresh.title = pending ? "新しい更新があります（クリックで反映）" : "再読み込み";
}

function canAutoRefreshTimelineNow() {
  return !document.hidden && !isMediaPlaying() && !isLightboxOpen() && !isUserScrolledDown();
}

function scheduleAutoRefresh() {
  clearTimeout(autoRefreshTimer);
  autoRefreshTimer = setTimeout(async () => {
    if (document.hidden) {
      setPendingUpdateIndicator(true);
      return;
    }
    if (canAutoRefreshTimelineNow()) {
      await refreshAll();
    } else {
      setPendingUpdateIndicator(true);
      loadStats().catch(() => {});
    }
  }, 400);
}

function flushPendingAutoRefresh() {
  if (!state.pendingAutoRefresh) return;
  if (canAutoRefreshTimelineNow()) {
    refreshAll().catch(() => {});
  }
}

function connectSSE() {
  const es = new EventSource("/api/events");
  es.addEventListener("progress", (ev) => {
    try {
      const data = JSON.parse(ev.data);
      renderProgress(data.transfers);
    } catch {
      // ignore malformed events
    }
  });
  es.addEventListener("state", (ev) => {
    try {
      const data = JSON.parse(ev.data);
      const rev = data.revision ?? null;
      if (state.lastRevision !== null && rev !== state.lastRevision) {
        scheduleAutoRefresh();
      }
      state.lastRevision = rev;
    } catch {
      // ignore malformed events
    }
  });
  es.addEventListener("update", (ev) => {
    try {
      const data = JSON.parse(ev.data);
      if (data.revision !== undefined) {
        state.lastRevision = data.revision;
      }
    } catch {
      // ignore malformed events
    }
    scheduleAutoRefresh();
  });
}

function closeMobileSidebar() {
  els.sidebar.classList.remove("open");
}

async function refreshAll() {
  if (isRefreshing) return;
  isRefreshing = true;
  setPendingUpdateIndicator(false);
  try {
    await Promise.all([loadStats(), loadMessages(true)]);
  } finally {
    isRefreshing = false;
  }
}

// Event Listeners
els.btnOpenSidebar.onclick = () => els.sidebar.classList.add("open");
els.btnCloseSidebar.onclick = closeMobileSidebar;
els.btnRefresh.onclick = refreshAll;
els.btnScan.onclick = runScan;
els.btnSync.onclick = () => runSync(false);
els.btnLoadMore.onclick = () => loadMessages(false);

els.btnOrder.onclick = () => {
  state.order = state.order === "desc" ? "asc" : "desc";
  els.btnOrder.innerHTML =
    state.order === "desc"
      ? `${icon("arrowDownWideNarrow", 14)}<span>新しい順</span>`
      : `${icon("arrowUpNarrowWide", 14)}<span>古い順</span>`;
  loadMessages(true);
};

let searchTimer = null;
els.searchInput.addEventListener("input", (e) => {
  clearTimeout(searchTimer);
  searchTimer = setTimeout(() => {
    state.query = e.target.value;
    loadMessages(true);
  }, 250);
});

els.statusFilters.addEventListener("click", (e) => {
  const btn = e.target.closest("[data-status]");
  if (!btn) return;
  state.status = btn.dataset.status;
  els.statusFilters.querySelectorAll(".filter-chip").forEach((b) => b.classList.remove("active"));
  btn.classList.add("active");
  loadMessages(true);
});

els.storageFilters.addEventListener("click", (e) => {
  const btn = e.target.closest("[data-storage]");
  if (!btn) return;
  state.storage = btn.dataset.storage;
  els.storageFilters.querySelectorAll(".filter-chip").forEach((b) => b.classList.remove("active"));
  btn.classList.add("active");
  loadMessages(true);
});

els.lbClose.onclick = closeLightbox;
els.lightbox.querySelector(".lightbox-backdrop").onclick = closeLightbox;
els.lbDelete.onclick = () => {
  if (state.lightboxItem) handleDeleteMedia(state.lightboxItem);
};
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && !els.lightbox.classList.contains("hidden")) {
    closeLightbox();
  }
});
document.addEventListener("visibilitychange", () => {
  if (!document.hidden) flushPendingAutoRefresh();
});
document.addEventListener("pause", flushPendingAutoRefresh, true);
document.addEventListener("ended", flushPendingAutoRefresh, true);
els.timeline.addEventListener("scroll", () => {
  if (state.pendingAutoRefresh && els.timeline.scrollTop <= 80) {
    flushPendingAutoRefresh();
  }
}, { passive: true });

// Boot
hydrateStaticIcons();
refreshAll().catch((e) => showToast(`初期読み込みエラー: ${e.message}`, "danger"));
connectSSE();
