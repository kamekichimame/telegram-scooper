/**
 * Telegram-compatible rich text renderer (XSS-safe DOM builder).
 *
 * Supports:
 *  - Native Telegram message entities (UTF-16 offsets/lengths matching JS String.slice):
 *    blockquote (including collapsible), bold, italic, underline, strike, code, pre,
 *    spoiler, url, text_url, hashtag, mention, email, cashtag.
 *  - Fallback auto-formatting when entities are absent (legacy DB rows / plain text):
 *    `> quote` blocks, http(s) URLs, Unicode #hashtags (incl. Japanese), @mentions.
 */

const SAFE_URL_RE = /^https?:\/\//i;
const INLINE_TOKEN_RE =
  /(https?:\/\/[^\s<>"'\]\)」』】]+)|(#[\p{L}\p{N}_]+)|(@[A-Za-z0-9_]{3,32})/gu;

function isSafeUrl(url) {
  return typeof url === "string" && SAFE_URL_RE.test(url.trim());
}

function makeLink(label, href, className = "tg-link") {
  const a = document.createElement("a");
  a.className = className;
  a.textContent = label;
  a.href = href;
  a.target = "_blank";
  a.rel = "noopener noreferrer";
  return a;
}

function makeHashtag(tag, handlers) {
  const a = document.createElement("a");
  a.className = "tg-hashtag";
  a.href = "#";
  a.textContent = tag;
  a.title = `${tag} で検索`;
  a.onclick = (e) => {
    e.preventDefault();
    if (handlers?.onHashtagClick) handlers.onHashtagClick(tag);
  };
  return a;
}

function makeMention(mention, handlers) {
  const handle = mention.replace(/^@/, "");
  const a = document.createElement("a");
  a.className = "tg-mention";
  a.href = `https://t.me/${encodeURIComponent(handle)}`;
  a.target = "_blank";
  a.rel = "noopener noreferrer";
  a.textContent = mention;
  if (handlers?.onMentionClick) {
    a.onclick = (e) => {
      if (!e.ctrlKey && !e.metaKey && !e.shiftKey) {
        e.preventDefault();
        handlers.onMentionClick(mention);
      }
    };
  }
  return a;
}

function appendInlineFallback(parent, text, handlers) {
  if (!text) return;
  let lastIndex = 0;
  INLINE_TOKEN_RE.lastIndex = 0;
  let match;
  while ((match = INLINE_TOKEN_RE.exec(text)) !== null) {
    if (match.index > lastIndex) {
      parent.appendChild(document.createTextNode(text.slice(lastIndex, match.index)));
    }
    const [full, url, hashtag, mention] = match;
    if (url) {
      parent.appendChild(makeLink(url, url));
    } else if (hashtag) {
      parent.appendChild(makeHashtag(hashtag, handlers));
    } else if (mention) {
      parent.appendChild(makeMention(mention, handlers));
    } else {
      parent.appendChild(document.createTextNode(full));
    }
    lastIndex = match.index + full.length;
  }
  if (lastIndex < text.length) {
    parent.appendChild(document.createTextNode(text.slice(lastIndex)));
  }
}

function renderFallbackText(text, handlers) {
  const frag = document.createDocumentFragment();
  const lines = text.split("\n");
  let quoteBuf = [];
  let plainBuf = [];

  const flushPlain = () => {
    if (plainBuf.length === 0) return;
    appendInlineFallback(frag, plainBuf.join("\n"), handlers);
    plainBuf = [];
  };

  const flushQuote = () => {
    if (quoteBuf.length === 0) return;
    const bq = document.createElement("blockquote");
    bq.className = "tg-quote";
    appendInlineFallback(bq, quoteBuf.join("\n"), handlers);
    frag.appendChild(bq);
    quoteBuf = [];
  };

  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    const qMatch = line.match(/^>\s?(.*)$/);
    if (qMatch) {
      flushPlain();
      quoteBuf.push(qMatch[1]);
    } else {
      if (quoteBuf.length > 0) {
        flushQuote();
      }
      plainBuf.push(line);
    }
  }
  flushQuote();
  flushPlain();
  return frag;
}

function createEntityElement(ent, sliceText, handlers) {
  switch (ent.t) {
    case "bold":
      return document.createElement("strong");
    case "italic":
      return document.createElement("em");
    case "underline":
      return document.createElement("u");
    case "strike":
      return document.createElement("s");
    case "code": {
      const code = document.createElement("code");
      code.className = "tg-code";
      return code;
    }
    case "pre": {
      const pre = document.createElement("pre");
      pre.className = "tg-pre";
      if (ent.lang) pre.dataset.lang = ent.lang;
      const code = document.createElement("code");
      pre.appendChild(code);
      return { outer: pre, inner: code };
    }
    case "spoiler": {
      const span = document.createElement("span");
      span.className = "tg-spoiler";
      span.title = "クリックで表示";
      span.onclick = () => span.classList.toggle("revealed");
      return span;
    }
    case "blockquote": {
      const bq = document.createElement("blockquote");
      bq.className = ent.collapsed ? "tg-quote collapsed" : "tg-quote";
      if (ent.collapsed) {
        bq.title = "クリックで展開";
        bq.onclick = () => bq.classList.toggle("collapsed");
      }
      return bq;
    }
    case "text_url": {
      if (isSafeUrl(ent.url)) {
        const a = document.createElement("a");
        a.className = "tg-link";
        a.href = ent.url;
        a.target = "_blank";
        a.rel = "noopener noreferrer";
        return a;
      }
      return document.createElement("span");
    }
    case "url": {
      const raw = sliceText.trim();
      const href = isSafeUrl(raw) ? raw : `https://${raw}`;
      const a = document.createElement("a");
      a.className = "tg-link";
      a.href = href;
      a.target = "_blank";
      a.rel = "noopener noreferrer";
      return a;
    }
    case "hashtag": {
      const a = document.createElement("a");
      a.className = "tg-hashtag";
      a.href = "#";
      a.title = `${sliceText} で検索`;
      a.onclick = (e) => {
        e.preventDefault();
        if (handlers?.onHashtagClick) handlers.onHashtagClick(sliceText);
      };
      return a;
    }
    case "mention": {
      const handle = sliceText.replace(/^@/, "");
      const a = document.createElement("a");
      a.className = "tg-mention";
      a.href = `https://t.me/${encodeURIComponent(handle)}`;
      a.target = "_blank";
      a.rel = "noopener noreferrer";
      if (handlers?.onMentionClick) {
        a.onclick = (e) => {
          if (!e.ctrlKey && !e.metaKey && !e.shiftKey) {
            e.preventDefault();
            handlers.onMentionClick(sliceText);
          }
        };
      }
      return a;
    }
    case "email": {
      const a = document.createElement("a");
      a.className = "tg-link";
      a.href = `mailto:${sliceText.trim()}`;
      return a;
    }
    case "cashtag": {
      const span = document.createElement("span");
      span.className = "tg-hashtag";
      return span;
    }
    default:
      return document.createElement("span");
  }
}

function renderEntitiesSlice(text, start, end, entities, handlers, insideLiteral = false) {
  const frag = document.createDocumentFragment();
  let pos = start;

  for (let i = 0; i < entities.length; i++) {
    const ent = entities[i];
    const entStart = ent.o;
    const entEnd = ent.o + ent.l;
    if (entStart < pos || entEnd > end || ent.l <= 0) {
      continue;
    }

    if (entStart > pos) {
      const plain = text.slice(pos, entStart);
      if (insideLiteral) {
        frag.appendChild(document.createTextNode(plain));
      } else {
        appendInlineFallback(frag, plain, handlers);
      }
    }

    const sliceText = text.slice(entStart, entEnd);
    const created = createEntityElement(ent, sliceText, handlers);
    const outer = created.outer || created;
    const inner = created.inner || created;

    const isLiteral = insideLiteral || ent.t === "code" || ent.t === "pre" || ent.t === "url" || ent.t === "hashtag" || ent.t === "mention";
    const children = entities.filter(
      (c, idx) => idx > i && c.o >= entStart && c.o + c.l <= entEnd
    );

    if (children.length > 0 && ent.t !== "code" && ent.t !== "pre") {
      inner.appendChild(renderEntitiesSlice(text, entStart, entEnd, children, handlers, isLiteral));
    } else if (ent.t === "blockquote") {
      // Allow inline auto-link inside blockquote even if no nested entities were emitted
      appendInlineFallback(inner, sliceText, handlers);
    } else {
      inner.appendChild(document.createTextNode(sliceText));
    }

    frag.appendChild(outer);
    pos = entEnd;
  }

  if (pos < end) {
    const tail = text.slice(pos, end);
    if (insideLiteral) {
      frag.appendChild(document.createTextNode(tail));
    } else {
      appendInlineFallback(frag, tail, handlers);
    }
  }

  return frag;
}

export function renderTelegramText(text, entitiesJson, handlers = {}) {
  if (!text) return document.createDocumentFragment();

  let entities = null;
  if (entitiesJson) {
    try {
      const parsed = typeof entitiesJson === "string" ? JSON.parse(entitiesJson) : entitiesJson;
      if (Array.isArray(parsed) && parsed.length > 0) {
        entities = parsed
          .filter((e) => e && typeof e.o === "number" && typeof e.l === "number" && e.l > 0)
          .sort((a, b) => (a.o !== b.o ? a.o - b.o : b.l - a.l));
      }
    } catch {
      entities = null;
    }
  }

  if (!entities || entities.length === 0) {
    return renderFallbackText(text, handlers);
  }

  return renderEntitiesSlice(text, 0, text.length, entities, handlers, false);
}
