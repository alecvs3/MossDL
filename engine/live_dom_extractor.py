"""Universal live-DOM, Shadow DOM, structured-data, and network media extractor.

Site-agnostic extraction helpers used by Explore across both static HTTP
(OpenGraph / JSON-LD) and headless browser renders (open Shadow DOM traversal,
real rendered image dimensions, srcset/picture resolution, and passive network
media sniffing).
"""

from __future__ import annotations

import html as html_lib
import json
import re
import urllib.parse
from typing import Any

from .dom_cleaner import CleanedElement, DomCleaner, is_ad_domain

# Injected into Playwright/Patchright pages after render + gentle scroll.
# Traverses light DOM and every open shadowRoot to capture media and links that
# page.content() omits (e.g. Web Components, Shadow DOM galleries, srcset, lazy imgs).
LIVE_DOM_EXTRACTOR_JS = r"""() => {
  const MAX_ITEMS = 250;
  const seen = new Set();
  const out = [];
  const SKIP_RE = /(?:avatar|snoovatar|icon|emoji|favicon|badge|sprite|logo|pixel|spacer|1x1|blank\.gif)/i;

  function absUrl(raw) {
    if (!raw || typeof raw !== 'string') return '';
    const trimmed = raw.trim();
    if (!trimmed || trimmed.startsWith('data:') || trimmed.startsWith('blob:') || trimmed.startsWith('javascript:') || trimmed.startsWith('#')) {
      return '';
    }
    try {
      return new URL(trimmed, document.baseURI).href;
    } catch {
      return '';
    }
  }

  function bestFromSrcset(srcset) {
    if (!srcset || typeof srcset !== 'string') return '';
    let bestUrl = '';
    let bestScore = -1;
    for (const part of srcset.split(',')) {
      const tokens = part.trim().split(/\s+/);
      if (!tokens[0]) continue;
      let score = 0;
      if (tokens[1]) {
        const m = tokens[1].match(/^(\d+(?:\.\d+)?)(w|x)$/i);
        if (m) score = parseFloat(m[1]) * (m[2].toLowerCase() === 'x' ? 1000 : 1);
      }
      if (score >= bestScore) {
        bestScore = score;
        bestUrl = tokens[0];
      }
    }
    return bestUrl;
  }

  function push(item) {
    if (out.length >= MAX_ITEMS) return;
    const key = item.url ? (item.kind + ':' + item.url) : (item.kind + ':' + (item.id || '') + ':' + (item.text || ''));
    if (!key || seen.has(key)) return;
    seen.add(key);
    out.push(item);
  }

  function walk(root, inShadow) {
    if (!root || out.length >= MAX_ITEMS) return;
    const nodes = root.querySelectorAll ? root.querySelectorAll('*') : [];
    for (const el of nodes) {
      if (out.length >= MAX_ITEMS) break;
      const tag = (el.tagName || '').toLowerCase();

      if (tag === 'img') {
        const cls = String(el.className || '');
        const alt = (el.getAttribute('alt') || el.getAttribute('title') || '').trim();
        const id = el.id || '';
        const nw = el.naturalWidth || 0;
        const nh = el.naturalHeight || 0;
        const attrW = parseInt(el.getAttribute('width') || '0', 10) || 0;
        const attrH = parseInt(el.getAttribute('height') || '0', 10) || 0;
        const w = Math.max(nw, attrW);
        const h = Math.max(nh, attrH);
        const srcsetBest = bestFromSrcset(el.getAttribute('srcset') || el.getAttribute('data-srcset') || '');
        const rawSrc = srcsetBest || el.currentSrc || el.getAttribute('src') || el.getAttribute('data-src') || el.getAttribute('data-lazy-src') || el.getAttribute('data-original') || '';
        const url = absUrl(rawSrc);
        if (url && !SKIP_RE.test(cls + ' ' + id + ' ' + url)) {
          // Accept images with real content dimensions, or Shadow DOM/srcset images without tiny explicit dims
          const isTiny = (w > 0 && w < 160) || (h > 0 && h < 120);
          const hasLargeDims = (w >= 200 && h >= 150);
          if (!isTiny && (hasLargeDims || Boolean(srcsetBest) || inShadow)) {
            push({
              kind: 'image',
              url,
              text: alt,
              width: w,
              height: h,
              in_shadow: inShadow,
            });
          }
        }
      } else if (tag === 'picture') {
        const sources = el.querySelectorAll('source[srcset]');
        for (const s of sources) {
          const url = absUrl(bestFromSrcset(s.getAttribute('srcset') || ''));
          if (url && !SKIP_RE.test(url)) {
            push({ kind: 'image', url, text: '', width: 0, height: 0, in_shadow: inShadow });
          }
        }
      } else if (tag === 'video' || tag === 'audio') {
        const src = absUrl(el.currentSrc || el.getAttribute('src') || el.getAttribute('data-src') || '');
        if (src) {
          push({ kind: tag, url: src, text: el.getAttribute('title') || '', in_shadow: inShadow });
        }
        for (const s of el.querySelectorAll('source[src], source[data-src]')) {
          const sUrl = absUrl(s.getAttribute('src') || s.getAttribute('data-src') || '');
          if (sUrl) {
            push({ kind: tag, url: sUrl, text: '', in_shadow: inShadow });
          }
        }
      } else if (tag === 'a' && inShadow) {
        const href = absUrl(el.getAttribute('href') || '');
        if (href) {
          const text = (el.textContent || el.getAttribute('aria-label') || '').trim().slice(0, 140);
          push({ kind: 'link', url: href, text, id: el.id || '', classes: [...(el.classList || [])], in_shadow: true });
        }
      } else if (inShadow && (tag === 'button' || (tag === 'input' && (el.type === 'submit' || el.type === 'button')) || el.getAttribute('role') === 'button')) {
        if (!el.disabled && el.getAttribute('aria-disabled') !== 'true') {
          const text = (el.innerText || el.textContent || el.value || el.getAttribute('aria-label') || '').replace(/\s+/g, ' ').trim().slice(0, 140);
          if (text) {
            const form = el.closest ? el.closest('form') : null;
            const formAction = form ? absUrl(form.getAttribute('action') || '') : '';
            const formMethod = form ? (form.getAttribute('method') || 'GET').toUpperCase() : 'GET';
            push({
              kind: 'button',
              url: formAction,
              method: formMethod,
              text,
              id: el.id || '',
              classes: [...(el.classList || [])],
              in_shadow: true,
            });
          }
        }
      }

      if (el.shadowRoot) {
        walk(el.shadowRoot, true);
      }
    }
  }

  walk(document, false);
  return out;
}"""

_META_TAG_RE = re.compile(
    r"""<meta\s+[^>]*?(?:property|name)=["'](?P<prop>og:image(?::secure_url)?|og:video(?::secure_url)?|twitter:image(?::src)?)["'][^>]*?content=["'](?P<val>[^"']+)["']""",
    re.I,
)
_META_TAG_REV_RE = re.compile(
    r"""<meta\s+[^>]*?content=["'](?P<val>[^"']+)["'][^>]*?(?:property|name)=["'](?P<prop>og:image(?::secure_url)?|og:video(?::secure_url)?|twitter:image(?::src)?)["']""",
    re.I,
)
_JSONLD_RE = re.compile(
    r"""<script[^>]+type=["']application/ld\+json["'][^>]*>(?P<body>.*?)</script>""",
    re.I | re.S,
)
_SKIP_MEDIA_URL_RE = re.compile(
    r"(?:avatar|snoovatar|favicon|icon|emoji|badge|sprite|logo|1x1|pixel|blank\.gif|default_avatar)",
    re.I,
)
_STREAM_EXT_RE = re.compile(r"\.(?:m3u8|mpd|mp4|webm|mkv|mov|mp3|m4a|flac|ogg)(?:$|\?)", re.I)
_CONTENT_DISP_FILE_RE = re.compile(r'filename\*?=(?:UTF-8\'\')?"?([^";\r\n]+)"?', re.I)


def _leaf_label(url: str, fallback: str) -> str:
    path = urllib.parse.urlsplit(url).path
    name = urllib.parse.unquote(path.rsplit("/", 1)[-1]).strip()
    return name[:120] if name and "." in name else fallback


def _walk_jsonld_media(node: Any, out: list[tuple[str, str]], *, allow_bare_str: bool = False) -> None:
    if isinstance(node, str):
        if allow_bare_str and node.startswith(("http://", "https://")):
            out.append((node, ""))
        return
    if isinstance(node, list):
        for item in node:
            _walk_jsonld_media(item, out, allow_bare_str=allow_bare_str)
        return
    if not isinstance(node, dict):
        return
    typ = str(node.get("@type") or "").lower()
    if typ in ("imageobject", "videoobject", "audioobject", "mediaobject"):
        for key in ("contentUrl", "url"):
            val = node.get(key)
            if isinstance(val, str) and val.startswith(("http://", "https://")):
                out.append((val, str(node.get("name") or node.get("caption") or "").strip()))
                break
    for key in ("image", "video", "audio", "associatedMedia"):
        val = node.get(key)
        if isinstance(val, str) and val.startswith(("http://", "https://")):
            out.append((val, ""))
        elif isinstance(val, (dict, list)):
            _walk_jsonld_media(val, out, allow_bare_str=True)


_TITLE_META_RE = re.compile(
    r"""<meta\s+[^>]*?(?:property|name)=["'](?:og:title|twitter:title)["'][^>]*?content=["'](?P<val>[^"']+)["']""",
    re.I,
)
_TITLE_META_REV_RE = re.compile(
    r"""<meta\s+[^>]*?content=["'](?P<val>[^"']+)["'][^>]*?(?:property|name)=["'](?:og:title|twitter:title)["']""",
    re.I,
)
_H1_RE = re.compile(r"<h1\b[^>]*>(?P<body>.*?)</h1>", re.I | re.S)
_HTML_TAG_STRIP_RE = re.compile(r"<[^>]+>")
_GENERIC_HEADINGS = frozenset({
    "home", "index", "download", "downloads", "sign in", "log in", "login",
    "register", "menu", "search", "error", "loading", "404", "not found",
})
_JSONLD_ENTITY_TYPES = frozenset({
    "videogame", "game", "softwareapplication", "mobileapplication", "webapplication",
    "movie", "tvseries", "tvepisode", "musicrecording", "musicalbum",
    "product", "book", "article", "creativework", "mediaobject", "videoobject",
})


def _norm_brand(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", (value or "").lower())


def _site_brand_tokens(base_url: str) -> set[str]:
    host = (urllib.parse.urlsplit(base_url or "").hostname or "").lower().removeprefix("www.")
    tokens = set()
    if host:
        tokens.add(_norm_brand(host))
        first = host.split(".", 1)[0]
        if len(first) >= 2:
            tokens.add(_norm_brand(first))
    return {t for t in tokens if t}


def _is_informative_title(candidate: str, brand_tokens: set[str]) -> bool:
    cleaned = " ".join(html_lib.unescape(candidate or "").split()).strip()
    if len(cleaned) < 2 or len(cleaned) > 180:
        return False
    low = cleaned.lower()
    if low in _GENERIC_HEADINGS:
        return False
    norm = _norm_brand(cleaned)
    return bool(norm) and norm not in brand_tokens


def extract_best_page_title(html: str, base_url: str, current_title: str) -> str:
    """Upgrade a missing or bare-brand `<title>` on detail pages (common on SPAs).

    - On a bare-brand `<title>` of a non-root detail page (e.g. `<title>Axekin</title>`
      at `/games/PPSA09862`), only typed schema.org JSON-LD entity names override it,
      so marketing slogans in `<h1>`/`og:title` never break brand matching on homepages.
    - When `<title>` is completely empty, fall back to JSON-LD -> `og:title` -> `<h1>`.
    """
    cur = " ".join(html_lib.unescape(current_title or "").split()).strip()
    brand_tokens = _site_brand_tokens(base_url)
    is_empty = not cur
    if not is_empty and _norm_brand(cur) not in brand_tokens:
        return cur
    if not html:
        return cur
    path = (urllib.parse.urlsplit(base_url or "").path or "").strip("/")
    if not is_empty and not path:
        return cur

    # 1. JSON-LD primary entity name/headline (always safe on detail pages and empty titles)
    for m in _JSONLD_RE.finditer(html[:300_000]):
        raw_json = m.group("body").strip()
        if not raw_json or len(raw_json) > 250_000:
            continue
        try:
            data = json.loads(raw_json)
        except ValueError:
            continue
        items = data if isinstance(data, list) else (data.get("@graph", []) if isinstance(data, dict) and "@graph" in data else [data])
        for node in items:
            if not isinstance(node, dict):
                continue
            raw_type = node.get("@type")
            types = {str(t).lower() for t in (raw_type if isinstance(raw_type, list) else [raw_type]) if t}
            if not (types & _JSONLD_ENTITY_TYPES):
                continue
            for key in ("name", "headline"):
                val = node.get(key)
                if isinstance(val, str) and _is_informative_title(val, brand_tokens):
                    return " ".join(html_lib.unescape(val).split()).strip()[:160]

    if not is_empty:
        return cur

    # 2. OpenGraph / Twitter title (only when <title> is completely absent)
    head_sample = html[:120_000]
    for pattern in (_TITLE_META_RE, _TITLE_META_REV_RE):
        for m in pattern.finditer(head_sample):
            val = m.group("val")
            if _is_informative_title(val, brand_tokens):
                return " ".join(html_lib.unescape(val).split()).strip()[:160]

    # 3. First informative <h1> (only when <title> is completely absent)
    for m in _H1_RE.finditer(html[:250_000]):
        raw_h1 = _HTML_TAG_STRIP_RE.sub(" ", m.group("body"))
        if _is_informative_title(raw_h1, brand_tokens):
            return " ".join(html_lib.unescape(raw_h1).split()).strip()[:160]

    return cur


def extract_structured_media(html: str, base_url: str) -> list[CleanedElement]:
    """Extract site-agnostic OpenGraph and JSON-LD media URLs from HTML."""
    if not html:
        return []
    seen: set[str] = set()
    elements: list[CleanedElement] = []

    def _add(raw_url: str, label: str, fallback: str) -> None:
        cleaned = html_lib.unescape(raw_url.strip())
        resolved = urllib.parse.urljoin(base_url, cleaned) if base_url else cleaned
        parsed = urllib.parse.urlsplit(resolved)
        if (parsed.scheme or "").lower() not in ("http", "https") or not parsed.hostname:
            return
        if resolved in seen or is_ad_domain(resolved) or _SKIP_MEDIA_URL_RE.search(resolved):
            return
        seen.add(resolved)
        elements.append(
            CleanedElement(
                tag="a",
                text=label or _leaf_label(resolved, fallback),
                target_url=resolved,
                element_id="",
                element_classes=["structured-media"],
                attributes={"data-source": "structured_meta"},
            )
        )

    head_sample = html[:120_000]
    for pattern in (_META_TAG_RE, _META_TAG_REV_RE):
        for m in pattern.finditer(head_sample):
            prop = m.group("prop").lower()
            fallback = "Embedded video" if "video" in prop else "Embedded image"
            _add(m.group("val"), "", fallback)

    for m in _JSONLD_RE.finditer(html[:300_000]):
        raw_json = m.group("body").strip()
        if not raw_json or len(raw_json) > 250_000:
            continue
        try:
            data = json.loads(raw_json)
        except ValueError:
            continue
        found: list[tuple[str, str]] = []
        _walk_jsonld_media(data, found)
        for media_url, caption in found:
            _add(media_url, caption, "Media asset")

    return elements


def network_response_to_element(
    url: str,
    headers: dict[str, str],
    *,
    status: int = 200,
) -> CleanedElement | None:
    """Classify a passively observed browser network response into a downloadable media element."""
    if status < 200 or status >= 300:
        return None
    parsed = urllib.parse.urlsplit(url)
    if (parsed.scheme or "").lower() not in ("http", "https") or not parsed.hostname:
        return None
    if is_ad_domain(url) or _SKIP_MEDIA_URL_RE.search(url):
        return None

    lower_hdrs = {k.lower(): str(v) for k, v in (headers or {}).items()}
    ctype = lower_hdrs.get("content-type", "").lower()
    disp = lower_hdrs.get("content-disposition", "")
    size_str = lower_hdrs.get("content-length", "")
    size_bytes = int(size_str) if size_str.isdigit() else 0

    is_attachment = "attachment" in disp.lower()
    is_stream = (
        "mpegurl" in ctype
        or "dash+xml" in ctype
        or ctype.startswith(("video/", "audio/"))
        or bool(_STREAM_EXT_RE.search(url))
    )
    is_large_image = ctype.startswith("image/") and "svg" not in ctype and size_bytes >= 40_000

    if not (is_attachment or is_stream or is_large_image):
        return None

    label = ""
    if disp:
        m = _CONTENT_DISP_FILE_RE.search(disp)
        if m:
            label = urllib.parse.unquote(m.group(1).strip())
    if not label:
        fallback = "Media stream" if is_stream else ("Photo" if is_large_image else "Attachment")
        label = _leaf_label(url, fallback)

    return CleanedElement(
        tag="a",
        text=label,
        target_url=url,
        element_id="",
        element_classes=["network-media"],
        attributes={"data-source": "network_sniff", "content-type": ctype},
    )


def merge_live_elements(
    cleaner: DomCleaner,
    live_items: list[dict[str, Any]] | None,
    network_items: list[dict[str, Any]] | None,
    base_url: str,
) -> int:
    """Merge Shadow DOM live items and sniffed network media into cleaner.elements without duplicates."""
    existing = {el.target_url for el in cleaner.elements if el.target_url}
    existing_buttons = {
        (el.element_id or "", (el.text or "").strip().lower())
        for el in cleaner.elements
        if el.tag == "button"
    }
    added = 0

    for item in live_items or []:
        kind = str(item.get("kind") or "link")
        raw_url = str(item.get("url") or "").strip()
        text = str(item.get("text") or "").strip()
        elem_id = str(item.get("id") or "").strip()
        in_shadow = bool(item.get("in_shadow"))
        in_frame = bool(item.get("in_frame"))
        if kind == "button":
            if not text:
                continue
            bkey = (elem_id, text.lower())
            if bkey in existing_buttons:
                continue
            url = urllib.parse.urljoin(base_url, html_lib.unescape(raw_url)) if (raw_url and base_url) else html_lib.unescape(raw_url)
            if url and is_ad_domain(url):
                continue
            method = str(item.get("method") or "GET").upper()
            raw_fd = item.get("form_data")
            form_data = {str(k): str(v) for k, v in raw_fd.items()} if isinstance(raw_fd, dict) and raw_fd else None
            raw_classes = [str(c) for c in (item.get("classes") or []) if isinstance(c, str)]
            cleaner.elements.append(
                CleanedElement(
                    tag="button",
                    text=text,
                    target_url=url if method == "POST" else "",
                    method=method if method == "POST" else "GET",
                    form_inputs=form_data or {},
                    element_id=elem_id,
                    element_classes=raw_classes + ["live-dom", "live-button"],
                    dom_region="main",
                    attributes={
                        "data-source": "live_dom",
                        "data-in-shadow": str(in_shadow).lower(),
                        "data-in-frame": str(in_frame).lower(),
                    },
                )
            )
            existing_buttons.add(bkey)
            added += 1
            continue
        if not raw_url:
            continue
        url = urllib.parse.urljoin(base_url, html_lib.unescape(raw_url)) if base_url else html_lib.unescape(raw_url)
        if url in existing or is_ad_domain(url):
            continue
        fallback = {"image": "Photo", "video": "Video", "audio": "Audio"}.get(kind, "Link")
        cleaner.elements.append(
            CleanedElement(
                tag="a",
                text=text or _leaf_label(url, fallback),
                target_url=url,
                element_id=elem_id,
                element_classes=["live-dom", f"live-{kind}"],
                dom_region="main",
                attributes={
                    "data-source": "live_dom",
                    "data-in-shadow": str(in_shadow).lower(),
                    "data-in-frame": str(in_frame).lower(),
                },
            )
        )
        existing.add(url)
        added += 1

    for net in network_items or []:
        elem = network_response_to_element(
            str(net.get("url") or ""),
            dict(net.get("headers") or {}),
            status=int(net.get("status") or 200),
        )
        if elem is None or elem.target_url in existing:
            continue
        cleaner.elements.append(elem)
        existing.add(elem.target_url)
        added += 1

    return added
