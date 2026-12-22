"""Following a download button to the file, in the browser.

File hosts put two to five pages between a post and its file: a mirror page,
a "free download" button, a countdown, a "get link" button. The follower
walks them the way a person would: hide the ads (filter lists), wait out any
countdown, score the clickable elements with the same ElementScorer the crawl
uses, click the best one, and stop when the browser is handed a file. Every
candidate passed over is recorded with the reason, so a wrong turn can be
explained rather than guessed at.
"""
from __future__ import annotations

import logging
import asyncio
import contextvars
import hashlib
import json
import re
import time
import urllib.parse
from dataclasses import asdict, dataclass, field
from typing import Any, Awaitable, Callable

from .dom_cleaner import CleanedElement, is_ad_domain
from .element_scorer import ElementScorer, _SOCIAL_FOLLOW_RE, is_mirror_cta_label
from .explore_intent import free_download_button
from .explore_mirror_rows import is_declared_file_step
from .explore_session import match_dedicated_plugin
from .shortlinks import _is_resource_candidate
from .shortlink_resolver import _SOCIAL_MEDIA_HOSTS, is_download_step, is_navigation_noise
from .page_state_detector import classify_monetized_gate, is_monetized_gate_host
from .telemetry import telemetry_bus
from .reliability import has_html_prefix
from .explore_trace import ExploreTraceSession

MIN_SCORE = 30
# Words of the in-between steps. The crawl scorer ranks which link on a post is
# the file and scores these low (no file-like URL, often no URL at all); on a
# step page they are exactly the way forward.
STEP_BONUS = 30
_STEP_WORDS = re.compile(
    r"(?:^\s*download(?:\s+(?:link|game|here|free|zip|rar|apk|exe|installer|setup))?\s*$|"
    r"\b(?:continue(?:\s+to\s+(?:external\s+site|download|link))?|proceed(?:\s+to\s+(?:external\s+site|download|link))?|"
    r"get (?:the )?link|generate(?: download)? link|create download link|"
    r"free download|slow download|regular download|direct download|fast download|start download|"
    r"go to (?:the )?download|download (?:now|file|game|link)|take me to the downloads?|"
    r"skip (?:ad|to download)|download from|mirror \d*|click here to download)\b)",
    re.I,
)
MAX_STEPS = 8
MAX_BACKTRACK_BRANCHES = 3
COUNTDOWN_WAIT = 45.0
POST_CLICK_SETTLE_WAIT = 1.2
POPUNDER_GRACE_SECONDS = 0.35
_CF_CHALLENGE_QUERY_KEYS = frozenset({
    "__cf_chl_rt_tk",
    "__cf_chl_tk",
    "__cf_chl_f_tk",
    "__cf_chl_managed_tk",
    "__cf_chl_captcha_tk",
    "__cf_chl_jschl_tk",
    "__cf_chl_opt",
})
_INVISIBLE_CHARS_RE = re.compile(r"[\u200b-\u200d\ufeff\xad]")
_GENERIC_CLASSES = frozenset({
    "btn", "button", "link", "primary", "secondary", "active", "selected",
    "relative", "absolute", "flex", "inline", "inline-flex", "block", "grid",
    "items-center", "justify-center", "gap-1", "gap-2", "px-4", "px-5", "py-2", "py-3",
    "text-sm", "text-base", "font-bold", "uppercase", "rounded", "transition",
})
_COUNTDOWN_TEXT = re.compile(
    r"(please wait|wait \d+|\d+\s*(?:s|sec|secs|second|seconds)\b(?:\(s\))?|"
    r"generating (?:your )?link|countdown)",
    re.I,
)
_AUTOSTART_TEXT = re.compile(
    r"((?:your )?download (?:will|should) (?:start|begin)|starting (?:your )?download|"
    r"redirecting(?: in)? \d+)",
    re.I,
)
_BROWSER_WAIT_TEXT = re.compile(r"(just a moment|checking your browser)", re.I)
_AUTOSTART_MAX_WAIT = 15.0
_CAPTCHA_FRAMES = (
    "challenges.cloudflare.com",
    "google.com/recaptcha",
    "recaptcha.net",
    "hcaptcha.com",
    "geo.captcha-delivery.com",
    "arkoselabs.com",
    "funcaptcha.com",
)
_FILE_TYPES = (
    "application/octet-stream", "binary/octet-stream", "application/force-download",
    "application/zip", "application/x-zip", "application/x-7z", "application/x-rar",
    "application/vnd.rar", "application/x-msdownload", "application/x-dosexec", "application/x-msdos-program",
    "application/x-executable", "application/vnd.microsoft.portable-executable",
    "application/x-msi", "application/x-bittorrent", "application/pdf",
    "application/x-iso", "application/x-tar", "application/gzip", "application/x-gzip",
    "application/x-xz", "application/x-bzip2", "application/zstd",
    "application/java-archive", "application/vnd.android.package-archive",
    "application/x-debian-package", "application/x-rpm", "application/x-apple-diskimage",
    "video/", "audio/",
)
_JSON_URL_KEYS = frozenset({
    "download_url", "direct_url", "file_url",
    "downloadurl", "directurl", "fileurl",
    "download_link", "direct_link",
})
_JSON_FILENAME_KEYS = ("filename", "file_name", "name")
_FILE_EXT_RE = re.compile(
    r"\.(?:zip|rar|7z|tar|gz|tgz|bz2|xz|iso|img|bin|exe|msi|dmg|pkg|appimage|jar|apk|ipa|deb|rpm|"
    r"pdf|epub|mp4|mkv|webm|avi|mov|mp3|flac|wav|ogg|m4a|torrent)(?:$|[?#])",
    re.I,
)
_STORAGE_HOSTS = (
    "s3.amazonaws.com",
    "r2.cloudflarestorage.com",
    "storage.googleapis.com",
    "blob.core.windows.net",
    "backblazeb2.com",
    "b-cdn.net",
    "wasabisys.com",
    "digitaloceanspaces.com",
    "cloudfront.net",
    "objects.githubusercontent.com",
    "release-assets.githubusercontent.com",
)
_SIGNED_QUERY_KEYS = frozenset({"x-amz-signature", "signature", "sig", "token", "expires", "x-goog-signature"})
logger = logging.getLogger(__name__)
_MAX_JSON_INSPECT_BYTES = 65_536

_CANDIDATES = """(contextFor, extraSelector, onCandidate) => {
  const SEL = 'a[href], a[target], a[id], button, input[type=submit], input[type=button], [role=button], [role=menuitem], [role=tab], [onclick], [data-host], [data-sealed-link], [aria-controls], summary, [data-toggle], [data-bs-toggle]' + (extraSelector ? ', ' + extraSelector : '');
  const NATIVE_SEL = 'a[href], a[target], button, [role=button], [role=menuitem], [role=tab]';
  const out = [];
  let index = 0;
  let nextFrameIdx = 0;
  const seen = new Set();
  const isBoxVisible = (el, win) => {
    if (!el || !el.getBoundingClientRect) return false;
    if (el.checkVisibility && !el.checkVisibility({opacityProperty: true, visibilityProperty: true})
        && win.getComputedStyle(el).display !== 'contents') return false;
    const st = win.getComputedStyle(el);
    if (st.visibility === 'hidden' || st.display === 'none' || parseFloat(st.opacity || '1') <= 0.1) return false;
    let r = el.getBoundingClientRect();
    if (st.display === 'contents' && el.firstElementChild) r = el.firstElementChild.getBoundingClientRect();
    return r.width > 2 && r.height > 2;
  };
  // A link inside a drawing (SVG) has an object here, not text.
  const hrefOf = (el) => {
    if (typeof el.href === 'string') return el.href;
    try { return el.href && el.href.baseVal ? new URL(el.href.baseVal, el.baseURI).href : ''; } catch (_) { return ''; }
  };
  const visit = (root, frameIndex, inShadow) => {
    if (!root) return;
    const doc = root.ownerDocument || root;
    const win = doc.defaultView || window;
    const els = root === document ? document.querySelectorAll(SEL) : root.querySelectorAll(SEL);
    for (const el of els) {
      if (seen.has(el)) continue;
      const tag = el.tagName.toLowerCase();
      if (!el.matches(NATIVE_SEL) && tag !== 'input' && !el.hasAttribute('onclick') && el.querySelector(NATIVE_SEL)) {
        continue;
      }
      seen.add(el);
      const st = win.getComputedStyle(el);
      let r = el.getBoundingClientRect();
      if (st.display === 'contents' && el.firstElementChild) r = el.firstElementChild.getBoundingClientRect();
      const rawText = (el.innerText || '').trim() || (el.textContent || '').trim() || (typeof el.value === 'string' && el.value) || el.getAttribute('aria-label') || (typeof el.title === 'string' && el.title) || '';
      const text = rawText.replace(/[\\u200b-\\u200d\\ufeff\\xad]/g, '').replace(/\\s+/g, ' ').trim().slice(0, 200);
      const ariaControls = el.getAttribute('aria-controls') || '';
      let controlsOpen = false;
      if (ariaControls) {
        const panel = (root.getElementById ? root.getElementById(ariaControls) : null) || (doc.getElementById ? doc.getElementById(ariaControls) : null);
        controlsOpen = !!panel && !panel.hidden && isBoxVisible(panel, win);
      }
      el.setAttribute('data-tm-candidate', String(index));
      if (onCandidate) onCandidate(index, el);
      out.push({
        index: index++, tag,
        ...(contextFor ? {context_v1: contextFor(el, SEL)} : {}),
        text,
        href: hrefOf(el), id: el.id || '', classes: [...el.classList],
        dom_region: el.closest('footer,nav,aside,header')?.tagName.toLowerCase() || '',
        link_key: el.getAttribute('data-link-key') || '',
        role: el.getAttribute('role') || '',
        aria_expanded: el.getAttribute('aria-expanded') || '',
        aria_selected: el.getAttribute('aria-selected') || '',
        aria_controls: ariaControls,
        controls_open: controlsOpen,
        open_attr: el.hasAttribute('open'),
        data_host: el.getAttribute('data-host') || '',
        data_sealed_link: Boolean(el.getAttribute('data-sealed-link')),
        disabled: !!el.disabled || el.getAttribute('aria-disabled') === 'true',
        visible: isBoxVisible(el, win),
        area: r.width * r.height,
        frame_index: frameIndex,
        in_shadow: inShadow,
        bbox_top: r.top,
        bbox_width: r.width,
        bbox_height: r.height,
      });
    }
    const all = root.querySelectorAll('*');
    for (const node of all) {
      if (node.shadowRoot) {
        visit(node.shadowRoot, frameIndex, true);
      }
      if (node.tagName === 'IFRAME') {
        const fIdx = nextFrameIdx++;
        try {
          const childDoc = node.contentDocument;
          if (childDoc) visit(childDoc, fIdx, false);
        } catch (_) {}
      }
    }
  };
  visit(document, -1, false);
  return out;
}"""

_CLICK_CANDIDATE_JS = """(idx, liveElement) => {
  const target = String(idx);
  const findEl = (root) => {
    if (!root) return null;
    const hit = root.querySelector('[data-tm-candidate="' + target + '"]');
    if (hit) return hit;
    for (const node of root.querySelectorAll('*')) {
      if (node.shadowRoot) {
        const s = findEl(node.shadowRoot);
        if (s) return s;
      }
      if (node.tagName === 'IFRAME') {
        try {
          const doc = node.contentDocument;
          if (doc) {
            const f = findEl(doc);
            if (f) return f;
          }
        } catch (_) {}
      }
    }
    return null;
  };
  const el = liveElement || findEl(document);
  if (!el) return false;
  if (el.tagName && el.tagName.toLowerCase() === 'a' && el.href && el.target === '_blank') {
    el.target = '_self';
  }
  // Drawings (SVG) have no click method.
  if (typeof el.click === 'function') el.click();
  else el.dispatchEvent(new MouseEvent('click', {bubbles: true, cancelable: true, composed: true, view: window}));
  return true;
}"""

_SHADOW_CAPTCHA_JS = """() => {
  const CAPTCHA_HOSTS = [
    'challenges.cloudflare.com', 'google.com/recaptcha', 'recaptcha.net',
    'hcaptcha.com', 'geo.captcha-delivery.com', 'arkoselabs.com', 'funcaptcha.com'
  ];
  const isVisible = (el, win) => {
    if (!el || !el.getBoundingClientRect) return false;
    const r = el.getBoundingClientRect();
    if (r.width <= 0 || r.height <= 0) return false;
    const st = win.getComputedStyle(el);
    return st.visibility !== 'hidden' && st.display !== 'none' && parseFloat(st.opacity || '1') > 0.05;
  };
  const hasVisibleWidget = (root, win, inShadow) => {
    for (const el of root.querySelectorAll('.cf-turnstile, .h-captcha, .g-recaptcha, [data-sitekey]')) {
      const tag = (el.tagName || '').toLowerCase();
      if (tag === 'script' || tag === 'meta' || tag === 'link' || tag === 'style') continue;
      if (tag === 'input' && (el.getAttribute('type') || '').toLowerCase() === 'hidden') continue;
      if ((el.getAttribute('data-size') || '').toLowerCase() === 'invisible') continue;
      const sitekey = (el.getAttribute('data-sitekey') || '').trim();
      const isKnownClass = !!(el.classList && (
        el.classList.contains('cf-turnstile') ||
        el.classList.contains('h-captcha') ||
        el.classList.contains('g-recaptcha')
      ));
      if (!isKnownClass && !sitekey) continue;
      if (isVisible(el, win) || (inShadow && root.host && isVisible(root.host, win))) {
        return true;
      }
    }
    if (inShadow) {
      const resp = root.querySelector('input[name="cf-turnstile-response"]');
      if (resp && ((root.host && isVisible(root.host, win)) || isVisible(resp, win))) {
        return true;
      }
    }
    for (const frame of root.querySelectorAll('iframe')) {
      const src = frame.getAttribute('src') || '';
      if (CAPTCHA_HOSTS.some(h => src.includes(h)) && isVisible(frame, win)) return true;
    }
    return false;
  };
  const scan = (root, inShadow) => {
    if (!root) return false;
    const win = (root.ownerDocument || root).defaultView || window;
    if (hasVisibleWidget(root, win, inShadow)) return true;
    for (const node of root.querySelectorAll('*')) {
      if (node.shadowRoot && scan(node.shadowRoot, true)) return true;
    }
    return false;
  };
  return scan(document, false);
}"""

_DOM_SIGNATURE_JS = """() => {
  const SEL = 'a[href], button, input[type=submit], input[type=button], [role=button], [role=menuitem], [role=tab], [onclick], [data-host], [data-sealed-link], [aria-controls]';
  const PANEL_SEL = '[role=menu], [role=dialog], details, dialog';
  let total = 0;
  let enabled = 0;
  let realHrefs = 0;
  let visibleCount = 0;
  let expandedCount = 0;
  let openPanelCount = 0;
  let hash = 2166136261;
  const mix = (str) => {
    for (let i = 0; i < str.length; i++) {
      hash ^= str.charCodeAt(i);
      hash = Math.imul(hash, 16777619);
    }
  };
  const isVis = (el, win) => {
    if (!el || !el.getBoundingClientRect || el.hidden) return false;
    const st = win.getComputedStyle(el);
    if (st.visibility === 'hidden' || st.display === 'none' || parseFloat(st.opacity || '1') <= 0.1) return false;
    const r = el.getBoundingClientRect();
    return r.width > 2 && r.height > 2;
  };
  const visit = (root) => {
    if (!root) return;
    const doc = root.ownerDocument || root;
    const win = doc.defaultView || window;
    for (const el of root.querySelectorAll(SEL)) {
      total++;
      const dis = !!el.disabled || el.getAttribute('aria-disabled') === 'true';
      if (!dis) enabled++;
      const vis = isVis(el, win);
      if (vis) visibleCount++;
      const exp = el.getAttribute('aria-expanded') || '';
      const sel = el.getAttribute('aria-selected') || '';
      const isOpen = el.hasAttribute('open');
      if (exp === 'true' || sel === 'true' || isOpen) expandedCount++;
      const ctrlId = el.getAttribute('aria-controls') || '';
      let ctrlOpen = false;
      if (ctrlId) {
        const panel = (root.getElementById ? root.getElementById(ctrlId) : null) || (doc.getElementById ? doc.getElementById(ctrlId) : null);
        ctrlOpen = !!panel && isVis(panel, win);
        if (ctrlOpen) openPanelCount++;
      }
      const h = el.getAttribute('href') || '';
      if (h && h !== '#' && !h.toLowerCase().startsWith('javascript:')) realHrefs++;
      if (total <= 300) {
        mix(
          (el.tagName || '') + ':' + (vis ? '1' : '0') + ':' + (dis ? '0' : '1') + ':' +
          exp + ':' + sel + ':' + (ctrlOpen ? '1' : '0') + ':' + (isOpen ? '1' : '0') + ':' +
          (el.getAttribute('data-host') || '') + ':' + (el.getAttribute('data-sealed-link') ? '1' : '0') + ':' +
          h.slice(0, 40) + ':' + (el.innerText || el.textContent || el.value || '').trim().slice(0, 24) + ';'
        );
      }
    }
    for (const p of root.querySelectorAll(PANEL_SEL)) {
      if (isVis(p, win)) openPanelCount++;
    }
    for (const node of root.querySelectorAll('*')) {
      if (node.shadowRoot) visit(node.shadowRoot);
    }
  };
  visit(document);
  return total + '|' + enabled + '|' + realHrefs + '|' + visibleCount + '|' + expandedCount + '|' + openPanelCount + '|' + (hash >>> 0).toString(16);
}"""


@dataclass
class Step:
    input_url: str
    output_url: str
    strategy: str
    captcha_encountered: bool = False
    error: str | None = None


@dataclass
class FollowResult:
    start_url: str
    final_url: str = ""
    direct_url: str | None = None
    filename: str | None = None
    hops: list[Step] = field(default_factory=list)
    rejected: list[dict[str, Any]] = field(default_factory=list)
    captcha: bool = False
    error: str | None = None
    plugin_provider: str | None = None
    resume_state: dict[str, Any] | None = None
    captcha_evidence: str = ""
    gated: bool = False
    outcome: str = ""

    def to_dict(self) -> dict[str, Any]:
        out = asdict(self)
        # Same hop shape as the shortlink resolver, so Explore draws both alike.
        for number, hop in enumerate(out["hops"], 1):
            hop["hop_number"] = number
            hop["status"] = "captcha" if hop["captcha_encountered"] else "error" if hop["error"] else "ok"
        return out


def is_verification_resource(url: str) -> bool:
    """Challenge APIs can return binary messages with a generic download MIME."""
    parsed = urllib.parse.urlsplit(url)
    host = (parsed.hostname or "").rstrip(".")
    for marker in _CAPTCHA_FRAMES:
        domain, _, path = marker.partition("/")
        if (host == domain or host.endswith("." + domain)) and parsed.path.startswith("/" + path if path else ""):
            return True
    return parsed.path.startswith("/cdn-cgi/challenge-platform/")


def is_file_response(headers: dict[str, str]) -> str | None:
    """The filename (or "" when unnamed) if this response is a file, else None."""
    content_type = headers.get("content-type", "").lower()
    if content_type.split(";", 1)[0].strip() in {"text/html", "application/xhtml+xml"}:
        return None
    disposition = headers.get("content-disposition", "")
    if "attachment" in disposition.lower():
        match = re.search(r"filename\*?=(?:UTF-8'')?\"?([^\";]+)", disposition, re.I)
        return urllib.parse.unquote(match.group(1)) if match else ""
    if content_type and not content_type.startswith("text/") and any(content_type.startswith(t) for t in _FILE_TYPES):
        return ""
    return None


def _is_social_candidate(cand: dict[str, Any]) -> bool:
    text = (cand.get("text") or "").strip()
    if text and _SOCIAL_FOLLOW_RE.search(text):
        return True
    href = (cand.get("href") or "").strip()
    if href:
        host = ElementScorer.extract_host(href)
        if any(host == sh or host.endswith("." + sh) for sh in _SOCIAL_MEDIA_HOSTS):
            return True
    return False


def _rejection_sort_key(entry: dict[str, Any]) -> tuple[int, int]:
    """Order rejections so visible, highest-scored near-misses appear first in telemetry."""
    reason = str(entry.get("reason") or "")
    if reason == "hidden":
        return (2, 0)
    match = re.search(r"(?:outscored \(|score )(\d+)", reason)
    if match:
        return (0, -int(match.group(1)))
    return (1, 0)


def _normalize_hint_text(value: Any) -> str:
    cleaned = _INVISIBLE_CHARS_RE.sub("", str(value or ""))
    return re.sub(r"\s+", " ", cleaned).strip().lower()


def _control_key(cand: dict[str, Any]) -> str:
    """Stable identity key distinguishing revealed mirror/sealed controls from same-label triggers."""
    href = cand.get("href") or ""
    text = cand.get("text") or ""
    if href and not _is_placeholder_href(href):
        return f"{href}|{text}"
    extra: list[str] = []
    if cand.get("id"):
        extra.append(f"id:{cand['id']}")
    if cand.get("data_host"):
        extra.append(f"host:{str(cand['data_host']).strip().lower()}")
    if cand.get("data_sealed_link"):
        extra.append("sealed:1")
    if extra:
        return f"{href}|{text}|{'|'.join(extra)}"
    return f"{href}|{text}"


def _trigger_signature(cand: dict[str, Any]) -> tuple[str, str, tuple[str, ...]]:
    classes = tuple(sorted({str(c).strip().lower() for c in (cand.get("classes") or []) if str(c).strip()}))
    return (str(cand.get("id") or "").strip(), _normalize_hint_text(cand.get("text")), classes)


def _is_clicked_trigger(
    cand: dict[str, Any],
    clicked_triggers: set[tuple[str, str, tuple[str, ...]]] | None,
) -> bool:
    if not clicked_triggers:
        return False
    sig = _trigger_signature(cand)
    if sig in clicked_triggers:
        return True
    elem_id, _norm_text, norm_classes = sig
    if elem_id and any(t_id == elem_id for t_id, _, _ in clicked_triggers):
        return True
    if norm_classes and (
        cand.get("aria_expanded") == "true"
        or cand.get("aria_selected") == "true"
        or cand.get("controls_open")
    ):
        if any(t_classes == norm_classes for _, _, t_classes in clicked_triggers):
            return True
    return False


def _hint_near_misses(candidates: list[dict[str, Any]], hint: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Collect a small sample of near-miss candidates explaining why a hint did not match."""
    if not hint:
        return []
    hint_id = str(hint.get("element_id") or "").strip()
    hint_text = _normalize_hint_text(hint.get("text"))
    hint_classes = {str(c).strip().lower() for c in (hint.get("classes") or []) if str(c).strip()}
    specific_classes = {c for c in hint_classes if c not in _GENERIC_CLASSES and len(c) >= 4}
    hits: list[dict[str, Any]] = []
    for c in candidates:
        cand_text = _normalize_hint_text(c.get("text"))
        cand_classes = {str(cl).strip().lower() for cl in (c.get("classes") or []) if str(cl).strip()}
        if (
            (hint_id and c.get("id") == hint_id)
            or (specific_classes and specific_classes.intersection(cand_classes))
            or (hint_text and cand_text and (hint_text in cand_text or cand_text in hint_text))
        ):
            hits.append({
                "tag": c.get("tag"),
                "id": c.get("id") or "",
                "text": (c.get("text") or "")[:60],
                "classes": list(c.get("classes") or [])[:6],
                "visible": bool(c.get("visible")),
                "disabled": bool(c.get("disabled")),
            })
            if len(hits) >= 5:
                break
    return hits


def _match_hint(
    candidates: list[dict[str, Any]],
    hint: dict[str, Any] | None,
    tried: set[str],
    blocked: set[str],
) -> dict[str, Any] | None:
    """Locate the specific button the user clicked in Explore before falling back to heuristic scoring."""
    if not hint:
        return None
    hint_id = str(hint.get("element_id") or "").strip()
    hint_text = _normalize_hint_text(hint.get("text"))
    hint_tag = str(hint.get("tag") or "").strip().lower()
    hint_classes = {str(c).strip().lower() for c in (hint.get("classes") or []) if str(c).strip()}
    specific_classes = {c for c in hint_classes if c not in _GENERIC_CLASSES and len(c) >= 4}
    hint_words = {w for w in re.findall(r"[a-z0-9]{4,}", hint_text)}
    hint_compact = hint_text.replace(" ", "")

    eligible = [
        c for c in candidates
        if c.get("visible") and not c.get("disabled")
        and _control_key(c) not in tried
        and not (
            not (c.get("data_host") or c.get("data_sealed_link"))
            and f"{c.get('href') or ''}|{c.get('text') or ''}" in tried
        )
        and not ((c.get("href") or "") and (c.get("href") or "") in blocked)
    ]
    if hint.get("link_key"):
        eligible = [c for c in eligible if c.get("link_key") == hint["link_key"]]
    if hint.get("href"):
        eligible = [c for c in eligible if (c.get("href") or "") == hint["href"]]
        if len(eligible) == 1:
            cand = eligible[0]
            cand["_key"] = _control_key(cand)
            return cand
    if hint_id:
        for cand in eligible:
            if cand.get("id") == hint_id:
                cand["_key"] = _control_key(cand)
                return cand
    if not hint_text and not specific_classes:
        return None

    best_match: dict[str, Any] | None = None
    best_rank = (-1, -1, -1, -1)
    ambiguous = False
    for cand in eligible:
        cand_text = _normalize_hint_text(cand.get("text"))
        cand_classes = {str(cl).strip().lower() for cl in (cand.get("classes") or []) if str(cl).strip()}
        tag_ok = 1 if (hint_tag and (cand.get("tag") or "").lower() == hint_tag) else 0
        class_overlap = len(hint_classes.intersection(cand_classes))
        all_classes = 1 if (hint_classes and hint_classes.issubset(cand_classes)) else 0
        tier = 0
        if hint_text and cand_text == hint_text:
            tier = 3
        elif hint_text and cand_text and (
            (hint_compact and cand_text.replace(" ", "") == hint_compact)
            or (min(len(hint_text), len(cand_text)) >= 60 and (cand_text.startswith(hint_text) or hint_text.startswith(cand_text)))
            or (
                tag_ok
                and (class_overlap > 0 or not hint_classes)
                and len(hint_text) >= 4
                and re.search(rf"(?<!\w){re.escape(hint_text)}(?!\w)", cand_text) is not None
            )
        ):
            tier = 2
        elif (
            specific_classes
            and (not hint_tag or tag_ok)
            and specific_classes.issubset(cand_classes)
            and (not hint_words or bool(hint_words.intersection(re.findall(r"[a-z0-9]{4,}", cand_text))))
        ):
            tier = 1
        if tier == 0:
            continue
        rank = (tier, tag_ok, class_overlap, all_classes)
        if rank > best_rank:
            best_rank = rank
            best_match = cand
            ambiguous = False
        elif rank == best_rank and best_match is not None:
            same_href = (cand.get("href") or "") == (best_match.get("href") or "")
            if tier == 1:
                same_ident = (
                    same_href
                    and _normalize_hint_text(cand.get("text")) == _normalize_hint_text(best_match.get("text"))
                    and (cand.get("id") or "") == (best_match.get("id") or "")
                    and (cand.get("data_host") or "") == (best_match.get("data_host") or "")
                )
                if not same_ident:
                    ambiguous = True
            elif not same_href:
                ambiguous = True
    if ambiguous or best_match is None:
        return None
    best_match["_key"] = _control_key(best_match)
    return best_match


def pick(
    candidates: list[dict[str, Any]],
    page_url: str,
    tried: set[str],
    blocked: set[str],
    *,
    clicked_triggers: set[tuple[str, str, tuple[str, ...]]] | None = None,
) -> tuple[dict | None, list[dict]]:
    """The best candidate to click, and every other one with why it was passed over."""
    eligible = []
    rejected = []
    for cand in candidates:
        href = cand.get("href") or ""
        text = cand.get("text") or ""
        label = text or href or cand.get("id") or cand.get("tag") or ""
        key = _control_key(cand)
        legacy_key = f"{href}|{text}"
        already_tried = key in tried or (
            not (cand.get("data_host") or cand.get("data_sealed_link")) and legacy_key in tried
        )
        if not cand["visible"]:
            reason = "hidden"
        elif cand.get("disabled"):
            reason = "disabled"
        elif re.search(r"/(?:tag|category|author)/", urllib.parse.urlsplit(href).path, re.I):
            reason = "taxonomy navigation"
        elif already_tried:
            reason = "already clicked"
        elif _is_clicked_trigger(cand, clicked_triggers):
            reason = "already clicked trigger"
        elif href and href in blocked:
            reason = "ad (filter lists)"
        elif _is_social_candidate(cand):
            reason = "social/community link"
        elif cand.get("dom_region") in {"aside", "header", "footer"} and not href and (
            free_download_button(cand["tag"], text, cand["classes"])
            or (
                cand["tag"] in {"button", "input"}
                and not {"locked", "disabled", "premium"}.intersection(cand.get("classes") or [])
                and any("download" in c.lower() for c in (cand.get("classes") or []))
                and _STEP_WORDS.search(text)
            )
        ):
            eligible.append(cand)
            continue
        elif cand.get("dom_region") in {"nav", "footer", "aside", "header"}:
            reason = "page navigation"
        else:
            eligible.append(cand)
            continue
        rejected.append({"text": label[:60], "url": href, "reason": reason})

    # Score the page in one native batch. DOM scoring sorts and deduplicates,
    # so keep click identities (frame, index and area) on the original objects.
    raw = [CleanedElement(
        tag=c["tag"] if c["tag"] in {"a", "button"} else "button",
        text=c["text"], target_url=c["href"], element_id=c["id"], element_classes=c["classes"],
    ) for c in eligible]
    ranked = ElementScorer.score_all(raw, source_url=page_url)
    by_key = {(el.target_url.strip(), el.text.strip()): el for el in ranked}
    choices = []
    source = ElementScorer.extract_host(page_url)
    for cand in eligible:
        href, text = cand["href"], cand["text"]
        item = by_key.get((href.strip(), text.strip()))
        host = ElementScorer.extract_host(href)
        local = host == source or not host
        declared = is_declared_file_step(page_url, href, text)
        is_mirror_control = bool(cand.get("data_host") or cand.get("data_sealed_link"))
        if not item or item.is_chrome:
            reason = "filtered by page ranker"
        elif item.file_kind in {"pictures", "checksums"} or item.payload_role == "page_media":
            reason = "preview or metadata"
        elif host and is_navigation_noise(href):
            reason = "external navigation"
        elif not local and not declared and not (re.search(r"\bmirror\b", text, re.I) or item.is_shortlink or ElementScorer.is_storage_host(host)
                                or _is_direct_file_url(href) or item.file_kind in {"archives", "applications", "disk_images"}):
            reason = "unverified external navigation"
        else:
            score = max(95, item.score) if declared else item.score
            if _STEP_WORDS.search(text):
                score += STEP_BONUS
            elif local and is_download_step(
                f"{text} {urllib.parse.urlsplit(href).path} {urllib.parse.urlsplit(href).query}"
            ):
                score += STEP_BONUS
            elif is_mirror_control or is_mirror_cta_label(text):
                score += STEP_BONUS
            if score >= MIN_SCORE:
                choices.append((score, cand))
                continue
            reason = f"score {score} below {MIN_SCORE}"
        rejected.append({"text": (text or href)[:60], "url": href, "reason": reason})

    best = None
    if choices:
        choices.sort(key=lambda pair: (pair[0], pair[1]["area"]), reverse=True)
        top, best = choices[0]
        best["_key"] = _control_key(best)
        for score, cand in choices[1:]:
            rejected.append({"text": cand["text"][:60], "url": cand["href"],
                             "reason": f"outscored ({score} <= {top})"})
    rejected.sort(key=_rejection_sort_key)
    return best, rejected


def _leaf(url: str) -> str | None:
    return urllib.parse.unquote(urllib.parse.urlsplit(url).path.rsplit("/", 1)[-1]) or None


def _is_direct_file_url(url: str) -> bool:
    """Return True if `url` looks like a direct file or signed storage download URL."""
    if not isinstance(url, str):
        return False
    cleaned = url.strip()
    if not cleaned.startswith(("http://", "https://")):
        return False
    parsed = urllib.parse.urlsplit(cleaned)
    if _FILE_EXT_RE.search(parsed.path or ""):
        return True
    host = (parsed.hostname or "").lower()
    if any(host == sh or host.endswith("." + sh) for sh in _STORAGE_HOSTS):
        return True
    if parsed.query and parsed.path and parsed.path not in {"/", ""}:
        query_keys = {k.lower() for k, _ in urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)}
        if query_keys.intersection(_SIGNED_QUERY_KEYS):
            return True
    return False


def _extract_signed_url_from_json(payload: Any, *, _depth: int = 0) -> tuple[str, str | None] | None:
    """Recursively scan a small JSON object for a direct/signed file download URL."""
    if _depth > 4:
        return None
    if isinstance(payload, dict):
        lower_map = {str(k).lower(): v for k, v in payload.items()}
        for key in _JSON_URL_KEYS:
            val = lower_map.get(key)
            if isinstance(val, str) and _is_direct_file_url(val):
                url = val.strip()
                fname: str | None = None
                for fkey in _JSON_FILENAME_KEYS:
                    fval = lower_map.get(fkey)
                    if isinstance(fval, str) and fval.strip():
                        fname = fval.strip()
                        break
                return url, fname or _leaf(url)
        for val in payload.values():
            if isinstance(val, (dict, list)):
                hit = _extract_signed_url_from_json(val, _depth=_depth + 1)
                if hit is not None:
                    return hit
    elif isinstance(payload, list):
        for item in payload[:20]:
            if isinstance(item, (dict, list)):
                hit = _extract_signed_url_from_json(item, _depth=_depth + 1)
                if hit is not None:
                    return hit
    return None


def _is_placeholder_href(href: str) -> bool:
    h = (href or "").strip().lower()
    if not h or h == "#" or h.startswith("javascript:"):
        return True
    parsed = urllib.parse.urlsplit(h)
    return bool(parsed.fragment == "" and h.endswith("#"))


def _strip_cf_challenge_params(url: str) -> str:
    """Remove transient Cloudflare challenge query tokens while preserving real query params."""
    if not url or "__cf_chl_" not in url:
        return url
    parts = urllib.parse.urlsplit(url)
    kept = [
        (k, v) for k, v in urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
        if k.lower() not in _CF_CHALLENGE_QUERY_KEYS and not k.lower().startswith("__cf_chl_")
    ]
    return urllib.parse.urlunsplit((parts.scheme, parts.netloc, parts.path, urllib.parse.urlencode(kept), parts.fragment))


def _is_challenge_interstitial_url(url: str) -> bool:
    if not url or "__cf_chl_" not in url:
        return False
    parts = urllib.parse.urlsplit(url)
    return any(
        k.lower() in _CF_CHALLENGE_QUERY_KEYS or k.lower().startswith("__cf_chl_")
        for k, _ in urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
    )


async def _read_body_text(page: Any, *, limit: int = 2000) -> str:
    try:
        text = await page.evaluate(f"() => (document.body && document.body.innerText || '').slice(0, {limit})")
        return text if isinstance(text, str) else ""
    except Exception:
        return ""


def _is_download_like_control(cand: dict[str, Any]) -> bool:
    if cand.get("data_host") or cand.get("data_sealed_link"):
        return True
    text = (cand.get("text") or "").strip()
    if text and (_STEP_WORDS.search(text) or "download" in text.lower() or is_mirror_cta_label(text)):
        return True
    ident = f"{cand.get('id') or ''} {' '.join(cand.get('classes') or [])}".lower()
    return "download" in ident


def _candidates_fingerprint(candidates: list[dict[str, Any]]) -> str:
    """Stable hash of visible candidates (including expansion and mirror attrs) for loop detection."""
    parts: list[str] = []
    for c in candidates:
        if not c.get("visible"):
            continue
        parts.append(
            f"{c.get('tag','')}|{c.get('id','')}|{c.get('text','')[:40]}|{c.get('href','')[:80]}|"
            f"{int(bool(c.get('disabled')))}|{c.get('aria_expanded','')}|{c.get('aria_selected','')}|"
            f"{int(bool(c.get('controls_open')))}|{int(bool(c.get('open_attr')))}|{c.get('role','')}|"
            f"{c.get('data_host','')}|{int(bool(c.get('data_sealed_link')))}|"
            f"{c.get('frame_index', -1)}|{int(bool(c.get('in_shadow')))}"
        )
    parts.sort()
    raw = "\n".join(parts).encode("utf-8", errors="ignore")
    return hashlib.sha1(raw).hexdigest()[:16]


def _detect_expansion_reason(prev_cands: list[dict[str, Any]], cur_cands: list[dict[str, Any]]) -> str:
    prev_vis = {_control_key(c) for c in prev_cands if c.get("visible")}
    cur_vis = [c for c in cur_cands if c.get("visible")]
    for c in cur_vis:
        if _control_key(c) not in prev_vis:
            if c.get("data_host") or c.get("data_sealed_link"):
                return "revealed_mirror_control"
            if c.get("role") in {"menuitem", "tab"}:
                return "revealed_menu_item"
            return "new_visible_control"
    prev_states = {
        _control_key(c): (c.get("aria_expanded", ""), c.get("aria_selected", ""), bool(c.get("controls_open")), bool(c.get("open_attr")))
        for c in prev_cands
    }
    for c in cur_vis:
        state = (c.get("aria_expanded", ""), c.get("aria_selected", ""), bool(c.get("controls_open")), bool(c.get("open_attr")))
        if prev_states.get(_control_key(c)) != state:
            if state[0] == "true" or state[2]:
                return "aria_expanded"
            if state[1] == "true":
                return "aria_selected"
            return "state_changed"
    return "dom_fp_changed"


async def _wait_post_click_mutation(
    page: Any,
    initial_url: str,
    prev_cands: list[dict[str, Any]],
    prev_dom_fp: str,
    *,
    poll_interval: float = 0.1,
    timeout: float = POST_CLICK_SETTLE_WAIT,
    found_event: asyncio.Event | None = None,
    popup_event: asyncio.Event | None = None,
    popup_blocked_event: asyncio.Event | None = None,
) -> tuple[list[dict[str, Any]] | None, str, str]:
    """Give JS accordions/menus/tabs/popups a bounded settle window before declaring a loop."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if found_event is not None and found_event.is_set():
            return None, prev_dom_fp, ""
        if popup_event is not None and popup_event.is_set():
            return None, prev_dom_fp, "popup_opened"
        if popup_blocked_event is not None and popup_blocked_event.is_set():
            return None, prev_dom_fp, "popup_blocked"
        await asyncio.sleep(poll_interval)
        if found_event is not None and found_event.is_set():
            return None, prev_dom_fp, ""
        if popup_event is not None and popup_event.is_set():
            return None, prev_dom_fp, "popup_opened"
        if popup_blocked_event is not None and popup_blocked_event.is_set():
            return None, prev_dom_fp, "popup_blocked"
        cur_url = getattr(page, "url", initial_url)
        cur_cands = await _safe_candidates(page)
        if urllib.parse.urldefrag(cur_url).url != urllib.parse.urldefrag(initial_url).url:
            return cur_cands, _candidates_fingerprint(cur_cands), "url_changed"
        if not cur_cands:
            continue
        cur_fp = _candidates_fingerprint(cur_cands)
        if cur_fp != prev_dom_fp:
            return cur_cands, cur_fp, _detect_expansion_reason(prev_cands, cur_cands)
    return None, prev_dom_fp, ""


async def _safe_candidates(page: Any, candidate_script: str = _CANDIDATES) -> list[dict[str, Any]]:
    try:
        res = await page.evaluate(candidate_script)
        return res if isinstance(res, list) else []
    except Exception as exc:
        # Usually the page navigating away; anything else would hide every button.
        logger.warning("[CANDIDATES_UNREADABLE] %s: %s", type(exc).__name__, str(exc)[:300])
        return []


async def _get_dom_signature(page: Any) -> str | None:
    try:
        raw = await page.evaluate(_DOM_SIGNATURE_JS)
        if isinstance(raw, str):
            return raw
        if isinstance(raw, list):
            return _candidates_fingerprint(raw)
    except Exception:
        return None
    return None


async def _wait_dom_settle(
    page: Any,
    initial_url: str,
    initial_sig: str | None,
    *,
    poll_interval: float = 0.25,
    stable_required: float = 0.5,
    timeout: float = 10.0,
) -> bool:
    """Resolve early when an SPA/AJAX click mutates URL or DOM candidates and then stabilizes."""
    deadline = time.monotonic() + timeout
    last_url = initial_url
    last_sig = initial_sig
    stable_for = 0.0
    while time.monotonic() < deadline:
        await asyncio.sleep(poll_interval)
        cur_url = getattr(page, "url", initial_url)
        cur_sig = await _get_dom_signature(page)
        if cur_sig is None:
            last_url = cur_url
            last_sig = None
            stable_for = 0.0
            continue
        mutated = (cur_url != initial_url) or (
            initial_sig is not None and cur_sig != initial_sig
        )
        if not mutated:
            last_url = cur_url
            last_sig = cur_sig
            stable_for = 0.0
            continue
        if cur_url != initial_url and cur_sig.startswith("0|0|0|"):
            last_url = cur_url
            last_sig = cur_sig
            stable_for = 0.0
            continue
        if cur_url == last_url and cur_sig == last_sig:
            stable_for += poll_interval
            if stable_for >= stable_required:
                return True
        else:
            last_url = cur_url
            last_sig = cur_sig
            stable_for = 0.0
    return False


async def _has_captcha(page: Any, *, result: FollowResult | None = None) -> bool:
    """Return True when a visible CAPTCHA iframe or light/shadow-DOM CAPTCHA widget is present."""
    for frame in getattr(page, "frames", []):
        if not any(host in (frame.url or "") for host in _CAPTCHA_FRAMES):
            continue
        try:
            el = await frame.frame_element()
            box = await el.bounding_box()
            if box is None or box.get("width", 0) <= 0 or box.get("height", 0) <= 0:
                continue
        except Exception:
            if result is not None:
                result.captcha_evidence = "frame_visibility_unknown"
        else:
            if result is not None:
                result.captcha_evidence = "frame_with_area"
        return True
    try:
        dom_hit = await page.evaluate(_SHADOW_CAPTCHA_JS)
        if dom_hit is True:
            if result is not None:
                result.captcha_evidence = "dom_widget"
            return True
    except Exception:
        pass
    return False


def _match_wait_kind(text: str) -> str | None:
    """Return 'countdown', 'autostart', or 'browser_wait' if the page is actively waiting."""
    if _COUNTDOWN_TEXT.search(text):
        return "countdown"
    if _AUTOSTART_TEXT.search(text):
        return "autostart"
    if len(text.strip()) < 1500 and _BROWSER_WAIT_TEXT.search(text):
        return "browser_wait"
    return None


async def _wait_countdown(
    page: Any,
    *,
    poll_interval: float = 0.5,
    max_wait: float = COUNTDOWN_WAIT,
    found_event: asyncio.Event | None = None,
    button_hint: dict[str, Any] | None = None,
    on_wait_start: Callable[[list[dict[str, Any]], str], None] | None = None,
    candidate_script: str = _CANDIDATES,
    allow_fast_forward: bool = False,
    skipper: Any | None = None,
) -> None:
    """Wait out countdowns, auto-downloads, or brief browser checks, exiting early on unlock or file capture."""
    if found_event is not None and found_event.is_set():
        return
    try:
        text = await page.evaluate("() => (document.body && document.body.innerText || '').slice(0, 20000)")
    except Exception:
        return
    if not isinstance(text, str):
        return
    wait_kind = _match_wait_kind(text)
    if wait_kind is None:
        return

    initial_cands = await _safe_candidates(page, candidate_script)
    locked_ids: set[tuple[str, str, str]] = set()
    initial_ready: set[tuple[str, str]] = set()
    for c in initial_cands:
        if not _is_download_like_control(c):
            continue
        ident = (str(c.get("id") or ""), str(c.get("tag") or ""), (c.get("text") or "").strip().lower())
        is_placeholder = c.get("tag") == "a" and _is_placeholder_href(c.get("href") or "")
        if c.get("disabled") or not c.get("visible") or is_placeholder:
            locked_ids.add(ident)
        else:
            initial_ready.add(((c.get("text") or "").strip().lower(), (c.get("href") or "").strip()))

    # Incidental "10 seconds" prose in a game description must not stall for 45s
    # when the user-clicked download control is already visible and enabled.
    if (wait_kind == "countdown" and not locked_ids and button_hint
            and _match_hint(initial_cands, button_hint, set(), set()) is not None):
        telemetry_bus.record(
            level="INFO",
            subsystem="engine:button_follower",
            message="[FOLLOW_COUNTDOWN_SKIPPED] hinted control already enabled",
            context={"page": getattr(page, "url", ""), "wait_kind": wait_kind},
            tier="engine",
        )
        return

    if on_wait_start is not None:
        try:
            on_wait_start(initial_cands, wait_kind)
        except Exception as exc:
            telemetry_bus.record(level="WARN", subsystem="engine:button_follower",
                                 message="[FOLLOW_WAIT_OBSERVER_ERROR]",
                                 context={"error": type(exc).__name__}, tier="engine")

    effective_wait = max_wait if wait_kind == "countdown" else min(max_wait, _AUTOSTART_MAX_WAIT)
    telemetry_bus.record(
        level="INFO",
        subsystem="engine:button_follower",
        message=f"[FOLLOW_COUNTDOWN_WAIT] {wait_kind} up to {effective_wait:.0f}s",
        context={"page": getattr(page, "url", ""), "wait_kind": wait_kind, "locked_count": len(locked_ids), "effective_wait": effective_wait},
        tier="engine",
    )
    if (allow_fast_forward or skipper is not None) and wait_kind == "countdown":
        from .timer_skipper import TimerSkipper

        active_skipper = skipper if skipper is not None else TimerSkipper()
        try:
            html = await page.content()
        except Exception:
            html = None
        decision = active_skipper.decide(
            url=str(getattr(page, "url", "") or ""),
            html=html if isinstance(html, str) else None,
            allow_fast_forward=allow_fast_forward,
        )
        outcome = await active_skipper.attempt_browser_skip(
            page,
            decision,
            url=str(getattr(page, "url", "") or ""),
        )
        if outcome.unlocked and not outcome.fallback_required:
            if outcome.strategy == "fast_forward":
                return
            if outcome.strategy == "static_redirect" and outcome.static_url:
                try:
                    await page.goto(outcome.static_url)
                    return
                except Exception as exc:
                    telemetry_bus.record(
                        level="WARN",
                        subsystem="engine:button_follower",
                        message="[FOLLOW_STATIC_REDIRECT_FAILED]",
                        context={"page": getattr(page, "url", ""), "error": type(exc).__name__},
                        tier="engine",
                    )
    deadline = time.monotonic() + effective_wait
    while time.monotonic() < deadline:
        if found_event is not None and found_event.is_set():
            return
        await asyncio.sleep(poll_interval)
        if found_event is not None and found_event.is_set():
            return
        try:
            text = await page.evaluate("() => (document.body && document.body.innerText || '').slice(0, 20000)")
        except Exception:
            return
        if not isinstance(text, str) or _match_wait_kind(text) is None:
            return
        cur_cands = await _safe_candidates(page)
        for c in cur_cands:
            if not _is_download_like_control(c):
                continue
            if not c.get("visible") or c.get("disabled"):
                continue
            href = (c.get("href") or "").strip()
            if c.get("tag") == "a" and _is_placeholder_href(href):
                continue
            ident = (str(c.get("id") or ""), str(c.get("tag") or ""), (c.get("text") or "").strip().lower())
            ready_key = ((c.get("text") or "").strip().lower(), href)
            if ident in locked_ids or ready_key not in initial_ready:
                telemetry_bus.record(
                    level="INFO",
                    subsystem="engine:button_follower",
                    message=f"[FOLLOW_COUNTDOWN_UNLOCKED] {getattr(page, 'url', '')} -> {(c.get('text') or '')[:40]}",
                    context={"page": getattr(page, "url", ""), "control": c.get("text"), "href": href},
                    tier="engine",
                )
                return


async def _click_candidate(page: Any, cand: dict[str, Any]) -> None:
    """Click a candidate in main document, shadow DOM, or accessible same-origin iframe."""
    idx = cand["index"]
    frame_idx = cand.get("frame_index", -1)
    in_shadow = bool(cand.get("in_shadow", False))
    selector = f'[data-tm-candidate="{idx}"]'

    if frame_idx >= 0:
        main_frame = getattr(page, "main_frame", None)
        child_frames = [f for f in getattr(page, "frames", []) if f != main_frame]
        if frame_idx < len(child_frames) and not in_shadow and hasattr(child_frames[frame_idx], "locator"):
            try:
                loc = child_frames[frame_idx].locator(selector)
                if cand["tag"] == "a" and cand["href"]:
                    await loc.evaluate("el => { if (el.target === '_blank') el.target = '_self' }")
                await loc.click(timeout=5000, no_wait_after=True)
                return
            except Exception:
                pass
        clicked = await page.evaluate(_CLICK_CANDIDATE_JS, idx)
        if clicked is not True:
            raise RuntimeError(f"iframe candidate {idx} not clickable")
        return

    if in_shadow:
        try:
            control = page.locator(selector)
            if cand["tag"] == "a" and cand["href"]:
                await control.evaluate("el => { if (el.target === '_blank') el.target = '_self' }")
            await control.click(timeout=5000, no_wait_after=True)
            return
        except Exception:
            clicked = await page.evaluate(_CLICK_CANDIDATE_JS, idx)
            if clicked is not True:
                raise RuntimeError(f"shadow candidate {idx} not clickable")
            return

    control = page.locator(selector)
    if cand["tag"] == "a" and cand["href"]:
        await control.evaluate("el => { if (el.target === '_blank') el.target = '_self' }")
    await control.click(timeout=5000, no_wait_after=True)


async def _probe(page: Any, request: Any, *, on_probe: Callable | None = None) -> str | None:
    """Ask for one byte of a GET navigation, with the browser's cookies: a file
    answers with file headers. The browser is never handed the file itself."""
    from . import http_client
    cookies = await page.context.cookies(request.url)
    headers = {k: v for k, v in request.headers.items() if k.lower() not in {"range", "cookie"}}
    if cookies:
        headers["Cookie"] = "; ".join(f"{c['name']}={c['value']}" for c in cookies)
    headers["Range"] = "bytes=0-511"

    probe_summary = {}

    def inspect_response() -> str | None:
        response = http_client.request("GET", request.url, headers=headers, timeout=20, stream=True)
        try:
            if 200 <= response.status < 300:
                name = is_file_response({k.lower(): v for k, v in response.headers.items()})
                if name is not None and not has_html_prefix(response.read(512)):
                    if on_probe is not None:
                        probe_summary.update(
                            status=response.status,
                            attachment=any(k.lower() == "content-disposition" and "attachment" in v.lower()
                                           for k, v in response.headers.items()),
                        )
                    return name
            return None
        finally:
            response.close()

    result = await asyncio.to_thread(inspect_response)
    if probe_summary:
        on_probe(request, **probe_summary)
    return result


async def _capture_trace_html(page: Any) -> str:
    content_fn = getattr(page, "content", None)
    if not callable(content_fn):
        return ""
    try:
        res = content_fn()
        if asyncio.iscoroutine(res):
            res = await asyncio.wait_for(res, timeout=2.5)
        return res if isinstance(res, str) else ""
    except Exception:
        return ""


async def follow(
    page: Any,
    start_url: str,
    blocker: Any = None,
    *,
    max_steps: int = MAX_STEPS,
    button_hint: dict[str, Any] | None = None,
    plugins: Any = None,
    on_hop: Callable[[dict[str, Any]], None] | None = None,
    candidate_script: str = _CANDIDATES,
    on_before_click: Callable[[], None] | None = None,
    on_probe: Callable | None = None,
    check_gate: Callable[[Any], Awaitable[str | None]] | None = None,
) -> FollowResult:
    """Click through from `start_url` until a navigation, download event, popup, or XHR leads to a file."""
    from .browser_solver import hide_ads, list_verdicts

    result = FollowResult(start_url=start_url)
    trace = ExploreTraceSession("follow", start_url, extra={"button_hint": button_hint})
    found: dict[str, Any] = {}
    found_event = asyncio.Event()
    popup_event = asyncio.Event()
    popup_blocked_event = asyncio.Event()
    popups_blocked_count = 0
    ads_blocked_count = 0
    pending_popups: list[Any] = []
    attached_page_ids: set[int] = set()
    cleanups: list[tuple[Any, str, Any]] = []
    bg_tasks: set[asyncio.Task[Any]] = set()
    active_page = page
    start_provider: str | None = None
    started = False
    follow_ctx = contextvars.copy_context()

    def _spawn(coro: Any) -> None:
        loop = asyncio.get_running_loop()
        try:
            task = loop.create_task(coro, context=follow_ctx.copy())
        except TypeError:
            task = asyncio.ensure_future(coro)
        bg_tasks.add(task)
        task.add_done_callback(bg_tasks.discard)

    emitted_hops = 0

    def _emit_hop(
        *,
        hop_index: int | None = None,
        page_url: str,
        candidates_list: list[dict[str, Any]],
        chosen_index: int | None,
        action: str,
        outcome: str,
        next_url: str = "",
        error_msg: str | None = None,
        hint_used_flag: bool = False,
    ) -> None:
        nonlocal emitted_hops
        if on_hop is None:
            return
        seq = emitted_hops
        emitted_hops += 1
        try:
            vp = getattr(active_page, "viewport_size", None)
            vp_h = int(vp["height"]) if isinstance(vp, dict) and isinstance(vp.get("height"), (int, float)) and vp["height"] > 0 else 800
            on_hop({
                "hop_index": seq,
                "page_url": page_url,
                "next_url": next_url or page_url,
                "viewport_height": vp_h,
                "candidates": candidates_list,
                "chosen_index": chosen_index,
                "action": action,
                "outcome": outcome,
                "error": error_msg,
                "hint_used": hint_used_flag,
            })
        except Exception as exc:
            telemetry_bus.record(level="WARN", subsystem="engine:button_follower",
                                 message="[FOLLOW_HOP_OBSERVER_ERROR]",
                                 context={"error": type(exc).__name__, "hop": seq}, tier="engine")

    def _record_found(url: str, filename: str | None = None, *, channel: str, method: str = "GET") -> None:
        if found_event.is_set() or not url:
            return
        if is_verification_resource(url) or _is_resource_candidate(url, start_url):
            telemetry_bus.record(level="DEBUG", subsystem="engine:button_follower",
                                 message="[FOLLOW_REJECT_RESOURCE]",
                                 context={"host": ElementScorer.extract_host(url), "channel": channel}, tier="engine")
            return
        found.update(url=url, filename=filename or _leaf(url), channel=channel, method=method)
        found_event.set()
        telemetry_bus.record(
            level="INFO",
            subsystem="engine:button_follower",
            message=f"[FOLLOW_CAPTURE] ({channel}) {url}",
            context={"url": url, "filename": found.get("filename"), "channel": channel, "method": method},
            tier="engine",
        )

    async def _attach_page_listeners(target_page: Any) -> None:
        pid = id(target_page)
        if pid in attached_page_ids:
            return
        attached_page_ids.add(pid)
        blocked_request = list_verdicts(target_page, blocker, start_url)

        async def route_handler(route: Any) -> None:
            nonlocal ads_blocked_count
            request = route.request
            if is_ad_domain(request.url) or await blocked_request(request):
                ads_blocked_count += 1
                await route.abort("blockedbyclient")
                return
            if (started and request.is_navigation_request() and request.frame == target_page.main_frame
                    and not is_verification_resource(request.url)):
                if request.method == "GET":
                    if on_probe is None:
                        name = await _probe(target_page, request)
                    else:
                        name = await _probe(target_page, request, on_probe=on_probe)
                    if name is not None:
                        _record_found(request.url, name or _leaf(request.url), channel="route_probe")
                        await route.abort("aborted")
                        return
                else:
                    # A form post: see its answer without following redirects, so a
                    # file behind it is never pulled whole into memory.
                    response = await route.fetch(max_redirects=0)
                    name = is_file_response({k.lower(): v for k, v in response.headers.items()}) if 200 <= response.status < 300 else None
                    if name is not None:
                        if on_probe is not None:
                            on_probe(request, response.status,
                                     "attachment" in response.headers.get("content-disposition", "").lower())
                        _record_found(request.url, name or _leaf(request.url), channel="route_post", method="POST")
                        await route.abort("aborted")
                        return
                    await route.fulfill(response=response)
                    return
            await route.continue_()

        if hasattr(target_page, "route"):
            await target_page.route("**/*", route_handler)

        if hasattr(target_page, "on"):
            async def _handle_download(download: Any) -> None:
                dl_url = getattr(download, "url", None) or ""
                suggested = getattr(download, "suggested_filename", None) or ""
                if dl_url:
                    _record_found(dl_url, suggested or _leaf(dl_url), channel="download_event")
                cancel_fn = getattr(download, "cancel", None)
                if callable(cancel_fn):
                    try:
                        maybe = cancel_fn()
                        if asyncio.iscoroutine(maybe):
                            await maybe
                    except Exception:
                        pass

            def on_download(download: Any) -> None:
                _spawn(_handle_download(download))

            async def _handle_response(response: Any) -> None:
                if not started or found_event.is_set():
                    return
                status = getattr(response, "status", 0)
                if not (200 <= status < 300):
                    return
                req = getattr(response, "request", None)
                res_type = getattr(req, "resource_type", None) if req is not None else None
                if res_type in {"image", "stylesheet", "font", "script", "media", "manifest"}:
                    return
                raw_headers = getattr(response, "headers", None) or {}
                headers = {str(k).lower(): str(v) for k, v in raw_headers.items()}
                name = is_file_response(headers)
                resp_url = getattr(response, "url", "") or ""
                if name is not None and resp_url:
                    req_frame = getattr(req, "frame", None) if req is not None else None
                    main_frame = getattr(target_page, "main_frame", None)
                    if req_frame is not None and main_frame is not None and req_frame != main_frame:
                        telemetry_bus.record(level="DEBUG", subsystem="engine:button_follower",
                                             message="[FOLLOW_REJECT_IFRAME_BINARY]",
                                             context={"host": ElementScorer.extract_host(resp_url),
                                                      "resource_type": res_type}, tier="engine")
                        return
                    # Background telemetry often uses an octet-stream response.
                    # Only the navigation probe and download event imply intent.
                    if "attachment" not in headers.get("content-disposition", "").lower() and not _is_direct_file_url(resp_url):
                        telemetry_bus.record(level="DEBUG", subsystem="engine:button_follower",
                                             message="[FOLLOW_REJECT_AMBIENT_BINARY]",
                                             context={"host": ElementScorer.extract_host(resp_url),
                                                      "resource_type": res_type}, tier="engine")
                        return
                    _record_found(resp_url, name or _leaf(resp_url), channel="xhr_binary")
                    return
                ctype = headers.get("content-type", "").lower()
                if "json" in ctype:
                    clen = headers.get("content-length", "")
                    if clen.isdigit() and int(clen) > _MAX_JSON_INSPECT_BYTES:
                        return
                    payload: Any = None
                    try:
                        if hasattr(response, "json"):
                            payload = await response.json()
                        elif hasattr(response, "text"):
                            body = await response.text()
                            if len(body) <= _MAX_JSON_INSPECT_BYTES:
                                payload = json.loads(body)
                    except Exception:
                        return
                    hit = _extract_signed_url_from_json(payload)
                    if hit is not None:
                        signed_url, fname = hit
                        _record_found(signed_url, fname, channel="xhr_json")

            def on_response(response: Any) -> None:
                _spawn(_handle_response(response))

            target_page.on("download", on_download)
            target_page.on("response", on_response)
            cleanups.append((target_page, "download", on_download))
            cleanups.append((target_page, "response", on_response))

    async def _handle_popup(new_page: Any) -> None:
        nonlocal popups_blocked_count
        if new_page is active_page:
            return
        if (not getattr(new_page, "url", "") or new_page.url == "about:blank") and hasattr(new_page, "wait_for_load_state"):
            try:
                await new_page.wait_for_load_state("domcontentloaded", timeout=2000)
            except Exception:
                pass
        popup_url = getattr(new_page, "url", "") or ""
        is_blocked_popup = False
        if popup_url:
            if is_ad_domain(popup_url):
                is_blocked_popup = True
            elif blocker is not None:
                try:
                    blocked_set = await asyncio.to_thread(blocker.blocked_urls, [popup_url])
                except Exception:
                    blocked_set = set()
                is_blocked_popup = popup_url in blocked_set
        if is_blocked_popup:
            popups_blocked_count += 1
            telemetry_bus.record(
                level="INFO",
                subsystem="engine:button_follower",
                message=f"[FOLLOW_POPUP_BLOCKED] {popup_url}",
                context={"popup_url": popup_url, "blocked_count": popups_blocked_count},
                tier="engine",
            )
            try:
                await new_page.close()
            except Exception:
                pass
            popup_blocked_event.set()
            return
        telemetry_bus.record(
            level="INFO",
            subsystem="engine:button_follower",
            message=f"[FOLLOW_POPUP_FOLLOWED] {popup_url}",
            context={"popup_url": popup_url},
            tier="engine",
        )
        await _attach_page_listeners(new_page)
        pending_popups.append(new_page)
        popup_event.set()

    def on_popup(new_page: Any) -> None:
        _spawn(_handle_popup(new_page))

    ctx = getattr(page, "context", None)
    if ctx is not None and hasattr(ctx, "on"):
        ctx.on("page", on_popup)
        cleanups.append((ctx, "page", on_popup))

    try:
        await _attach_page_listeners(active_page)
        nav_started = time.monotonic()
        telemetry_bus.record(
            level="INFO",
            subsystem="engine:button_follower",
            message=f"[FOLLOW_START] navigating to {start_url}",
            context={"url": start_url, "has_hint": bool(button_hint)},
            tier="engine",
        )
        await asyncio.wait_for(active_page.goto(start_url, wait_until="domcontentloaded"), timeout=30.0)
        telemetry_bus.record(
            level="INFO",
            subsystem="engine:button_follower",
            message=f"[FOLLOW_NAV_DONE] loaded in {(time.monotonic() - nav_started) * 1000:.0f}ms",
            context={"final_url": active_page.url, "duration_ms": round((time.monotonic() - nav_started) * 1000, 1)},
            tier="engine",
        )
        started = True
        attempts: dict[str, set[str]] = {}
        clicked_triggers: dict[str, set[tuple[str, str, tuple[str, ...]]]] = {}
        popunder_retried: set[tuple[str, tuple[str, str, tuple[str, ...]]]] = set()
        pending_popunder_retry: tuple[str, dict[str, Any]] | None = None
        last_click_page_key: str | None = None
        last_click_cands: list[dict[str, Any]] = []
        last_click_best: dict[str, Any] | None = None
        last_click_hint_used = False
        last_click_blocked_before = 0
        switched_from_popup = False
        visited: set[str] = set()
        visited_states: set[tuple[str, str]] = set()
        backtrack_stack: list[str] = []
        just_backtracked = False

        # Explore already asked the start page's plugin. Someone who then picks a button wants that button pressed,
        # so the plugin only gets the page back if the button leads nowhere.
        start_provider = match_dedicated_plugin(plugins, start_url) if button_hint else None

        def _provider_for(url: str) -> str | None:
            on_start = urllib.parse.urldefrag(url).url == urllib.parse.urldefrag(start_url).url
            return None if start_provider and on_start else match_dedicated_plugin(plugins, url)

        for step_idx in range(max_steps):
            if found:
                break
            if check_gate is not None:
                gate = await check_gate(active_page)
                if found:
                    break
                if gate:
                    result.gated = True
                    result.captcha = gate in {"captcha_gate", "verification_gate"}
                    result.outcome = gate
                    result.hops.append(Step(active_page.url, active_page.url, gate, captcha_encountered=result.captcha))
                    telemetry_bus.record(level="INFO", subsystem="engine:button_follower",
                                         message="[FOLLOW_GATE_STOP]", context={"step": step_idx, "gate": gate}, tier="engine")
                    break
            matched_provider = _provider_for(active_page.url)
            if matched_provider:
                result.plugin_provider = matched_provider
                result.hops.append(Step(active_page.url, active_page.url, f"plugin_handoff:{matched_provider}"))
                telemetry_bus.record(
                    level="INFO",
                    subsystem="engine:button_follower",
                    message=f"[FOLLOW_PLUGIN_HANDOFF] {active_page.url} -> {matched_provider}",
                    context={"page": active_page.url, "plugin_provider": matched_provider, "step": step_idx},
                    tier="engine",
                )
                break
            if is_monetized_gate_host(active_page.url):
                result.gated = True
                result.outcome = "monetized_ad_gate"
                result.error = "Open this link in your browser to complete the ad step."
                result.hops.append(Step(active_page.url, active_page.url, "monetized_ad_gate"))
                telemetry_bus.record(level="INFO", subsystem="engine:button_follower",
                                     message="[FOLLOW_MANUAL_GATE]", context={"step": step_idx}, tier="engine")
                break
            if check_gate is None and await _has_captcha(active_page, result=result):
                result.captcha = True
                cookies: list[dict[str, Any]] = []
                page_ctx = getattr(active_page, "context", None)
                if page_ctx is not None and hasattr(page_ctx, "cookies"):
                    try:
                        cookies = await page_ctx.cookies(active_page.url)
                    except Exception:
                        cookies = []
                result.resume_state = {
                    "url": active_page.url,
                    "hop_index": step_idx,
                    "cookies": cookies,
                }
                result.hops.append(Step(active_page.url, active_page.url, "stopped at a captcha", captcha_encountered=True))
                telemetry_bus.record(
                    level="INFO",
                    subsystem="engine:button_follower",
                    message=f"[FOLLOW_CAPTCHA_PAUSED] {active_page.url} (hop {step_idx})",
                    context={"page": active_page.url, "hop_index": step_idx, "cookie_count": len(cookies)},
                    tier="engine",
                )
                break
            if blocker is not None:
                await hide_ads(active_page, blocker)
            on_wait_start = None
            if on_hop is not None:
                def _on_countdown_wait(pre_wait_cands: list[dict[str, Any]], _wait_kind: str) -> None:
                    _emit_hop(
                        hop_index=step_idx,
                        page_url=active_page.url,
                        candidates_list=pre_wait_cands,
                        chosen_index=None,
                        action="wait_countdown",
                        outcome="countdown_wait",
                    )
                on_wait_start = _on_countdown_wait
            await _wait_countdown(
                active_page,
                found_event=found_event,
                button_hint=button_hint if step_idx == 0 else None,
                on_wait_start=on_wait_start,
                candidate_script=candidate_script,
            )
            if found:
                break
            candidates = await active_page.evaluate(candidate_script)
            if switched_from_popup and not candidates and not _is_challenge_interstitial_url(active_page.url):
                pop_deadline = time.monotonic() + POST_CLICK_SETTLE_WAIT
                while time.monotonic() < pop_deadline and not candidates and not found_event.is_set():
                    await asyncio.sleep(0.1)
                    if _is_challenge_interstitial_url(active_page.url):
                        break
                    candidates = await _safe_candidates(active_page)
            switched_from_popup = False
            if (step_idx == 0 and button_hint and button_hint.get("tag") == "button"
                    and button_hint.get("text") and hasattr(active_page, "get_by_role")
                    and not _match_hint(candidates, button_hint, set(), set())):
                # Hydration can replace a placeholder after DOMContentLoaded.
                # Re-read the live candidates and apply all click filters below.
                try:
                    locator = active_page.get_by_role("button", name=button_hint["text"], exact=True)
                    await locator.first.wait_for(state="visible", timeout=5000)
                    candidates = await active_page.evaluate(candidate_script)
                except Exception as exc:
                    telemetry_bus.record(level="DEBUG", subsystem="engine:button_follower",
                                         message="[FOLLOW_HINT_WAIT_FAILED]",
                                         context={"error": type(exc).__name__}, tier="engine")
            page_key = urllib.parse.urldefrag(active_page.url).url
            dom_fp = _candidates_fingerprint(candidates)
            state_key = (page_key, dom_fp)
            retrying_popunder_here = pending_popunder_retry is not None and pending_popunder_retry[0] == page_key
            if not just_backtracked and not retrying_popunder_here and state_key in visited_states:
                if page_key == last_click_page_key and last_click_cands and not found:
                    wait_started = time.monotonic()
                    expanded_cands, expanded_fp, expand_reason = await _wait_post_click_mutation(
                        active_page,
                        active_page.url,
                        last_click_cands,
                        dom_fp,
                        found_event=found_event,
                        popup_event=popup_event,
                        popup_blocked_event=popup_blocked_event,
                    )
                    if found:
                        break
                    if expand_reason == "popup_opened" and pending_popups:
                        active_page = pending_popups.pop()
                        if not pending_popups:
                            popup_event.clear()
                        switched_from_popup = True
                        telemetry_bus.record(
                            level="INFO",
                            subsystem="engine:button_follower",
                            message=f"[FOLLOW_POPUP_FOLLOWED_LATE] {active_page.url}",
                            context={"popup_url": active_page.url, "waited_ms": round((time.monotonic() - wait_started) * 1000, 1)},
                            tier="engine",
                        )
                        continue
                    if (
                        expand_reason == "popup_blocked"
                        and last_click_best is not None
                        and popups_blocked_count > last_click_blocked_before
                        and (_is_download_like_control(last_click_best) or last_click_hint_used)
                    ):
                        late_sig = _trigger_signature(last_click_best)
                        late_retry_key = (page_key, late_sig)
                        if late_retry_key not in popunder_retried:
                            popunder_retried.add(late_retry_key)
                            pending_popunder_retry = (page_key, dict(last_click_best))
                            retrying_popunder_here = True
                            telemetry_bus.record(
                                level="INFO",
                                subsystem="engine:button_follower",
                                message=f"[FOLLOW_POPUNDER_RETRY] {active_page.url} -> {last_click_best['text'][:40] or last_click_best['id'] or 'button'}",
                                context={
                                    "page": active_page.url,
                                    "control": last_click_best["text"][:60],
                                    "blocked_popups": popups_blocked_count - last_click_blocked_before,
                                    "retry_attempt": 1,
                                    "late": True,
                                },
                                tier="engine",
                            )
                    elif expanded_cands is not None and (
                        urllib.parse.urldefrag(active_page.url).url != page_key or expanded_fp != dom_fp
                    ):
                        telemetry_bus.record(
                            level="INFO",
                            subsystem="engine:button_follower",
                            message=f"[FOLLOW_DOM_EXPANDED] {active_page.url} ({expand_reason})",
                            context={
                                "page": active_page.url,
                                "reason": expand_reason,
                                "prev_dom_fp": dom_fp,
                                "dom_fp": expanded_fp,
                                "waited_ms": round((time.monotonic() - wait_started) * 1000, 1),
                            },
                            tier="engine",
                        )
                        candidates = expanded_cands
                        page_key = urllib.parse.urldefrag(active_page.url).url
                        dom_fp = expanded_fp
                        state_key = (page_key, dom_fp)
                if not retrying_popunder_here and state_key in visited_states:
                    telemetry_bus.record(
                        level="INFO",
                        subsystem="engine:button_follower",
                        message=f"[FOLLOW_LOOP_DETECTED] {active_page.url}",
                        context={"page": active_page.url, "dom_fp": dom_fp, "backtrack_depth": len(backtrack_stack)},
                        tier="engine",
                    )
                    if backtrack_stack:
                        previous = backtrack_stack.pop()
                        if urllib.parse.urldefrag(previous).url != page_key:
                            _emit_hop(
                                hop_index=step_idx,
                                page_url=active_page.url,
                                candidates_list=candidates,
                                chosen_index=None,
                                action="backtrack",
                                outcome="loop_backtrack",
                                next_url=previous,
                            )
                            result.hops.append(Step(active_page.url, previous, "backtrack (loop detected)"))
                            await active_page.goto(previous, wait_until="domcontentloaded")
                            just_backtracked = True
                            continue
                    else:
                        _emit_hop(
                            hop_index=step_idx,
                            page_url=active_page.url,
                            candidates_list=candidates,
                            chosen_index=None,
                            action="stop",
                            outcome="loop_detected",
                        )
                        result.error = "loop detected with no remaining alternatives"
                        break
            just_backtracked = False
            visited.add(page_key)
            visited_states.add(state_key)
            tried = attempts.setdefault(page_key, set())
            page_triggers = clicked_triggers.setdefault(page_key, set())
            hrefs = [c["href"] for c in candidates if c.get("href")]
            blocked = await asyncio.to_thread(blocker.blocked_urls, hrefs) if blocker is not None and hrefs else set()
            hint_used = False
            is_popunder_retry = False
            best: dict[str, Any] | None = None
            rejected: list[dict[str, Any]] = []
            if retrying_popunder_here and pending_popunder_retry is not None:
                _, retry_cand = pending_popunder_retry
                pending_popunder_retry = None
                retry_hint = {
                    "element_id": retry_cand.get("id") or "",
                    "tag": retry_cand.get("tag") or "",
                    "text": retry_cand.get("text") or "",
                    "classes": list(retry_cand.get("classes") or []),
                    "href": retry_cand.get("href") or "",
                    "link_key": retry_cand.get("link_key") or "",
                }
                best = _match_hint(candidates, retry_hint, set(), blocked)
                if best is not None:
                    is_popunder_retry = True
            elif pending_popunder_retry is not None:
                pending_popunder_retry = None
            if best is None and step_idx == 0 and button_hint:
                best = _match_hint(candidates, button_hint, tried, blocked)
                if best is not None:
                    hint_used = True
                    telemetry_bus.record(
                        level="INFO",
                        subsystem="engine:button_follower",
                        message=f"[FOLLOW_HINT_MATCHED] {active_page.url} -> {best['text'][:40] or best['id'] or best['tag']}",
                        context={"page": active_page.url, "hint": button_hint, "matched_index": best["index"]},
                        tier="engine",
                    )
                else:
                    telemetry_bus.record(
                        level="INFO",
                        subsystem="engine:button_follower",
                        message=f"[FOLLOW_HINT_MISSED] {active_page.url}",
                        context={
                            "page": active_page.url,
                            "hint": button_hint,
                            "candidates": len(candidates),
                            "near_misses": _hint_near_misses(candidates, button_hint),
                        },
                        tier="engine",
                    )
                    _emit_hop(
                        hop_index=step_idx,
                        page_url=active_page.url,
                        candidates_list=candidates,
                        chosen_index=None,
                        action="stop",
                        outcome="hint_missed",
                    )
                    result.error = "The selected control changed. Refresh Explore and select it again."
                    break
            if best is None:
                for cand in candidates:
                    href = cand.get("href") or ""
                    if href and urllib.parse.urldefrag(href).url in visited and urllib.parse.urldefrag(href).url != page_key:
                        tried.add(_control_key(cand))
                best, rejected = pick(candidates, active_page.url, tried, blocked, clicked_triggers=page_triggers)
            result.rejected.extend(r | {"page": active_page.url} for r in rejected[:40])
            step_html = ""
            if trace.enabled:
                step_html = await _capture_trace_html(active_page)
                trace.record_step(
                    f"hop_{step_idx + 1}",
                    url=active_page.url,
                    html=step_html,
                    candidates=candidates,
                    selected=best,
                    rejected=rejected,
                    meta={
                        "step_idx": step_idx,
                        "hint_used": hint_used,
                        "popunder_retry": is_popunder_retry,
                        "ads_blocked": ads_blocked_count,
                        "popups_blocked": popups_blocked_count,
                    },
                )
            telemetry_bus.record(
                level="INFO",
                subsystem="engine:button_follower",
                message=f"[FOLLOW_STEP] {active_page.url} -> {best['text'][:40] if best else 'nothing to click'}",
                context={
                    "page": active_page.url,
                    "chosen": best and best["text"],
                    "hint_used": hint_used,
                    "popunder_retry": is_popunder_retry,
                    "candidates": len(candidates),
                    "rejected": rejected[:20],
                },
                tier="engine",
            )
            if best is None:
                if step_idx > 0 and not found_event.is_set():
                    is_cf_url = _is_challenge_interstitial_url(active_page.url)
                    body_text = "" if candidates else await _read_body_text(active_page)
                    is_gate_interstitial = is_cf_url or (not candidates and _match_wait_kind(body_text) == "browser_wait")
                    if is_gate_interstitial:
                        clean_url = _strip_cf_challenge_params(active_page.url)
                        gate_provider = match_dedicated_plugin(plugins, clean_url)
                        if gate_provider:
                            _emit_hop(
                                hop_index=step_idx,
                                page_url=active_page.url,
                                candidates_list=candidates,
                                chosen_index=None,
                                action="handoff",
                                outcome=f"plugin_handoff:{gate_provider}",
                                next_url=clean_url,
                            )
                            result.plugin_provider = gate_provider
                            result.final_url = clean_url
                            result.hops.append(Step(active_page.url, clean_url, f"plugin_handoff:{gate_provider}"))
                            telemetry_bus.record(
                                level="INFO",
                                subsystem="engine:button_follower",
                                message=f"[FOLLOW_PLUGIN_HANDOFF] {clean_url} -> {gate_provider}",
                                context={"page": clean_url, "plugin_provider": gate_provider, "step": step_idx},
                                tier="engine",
                            )
                            break
                        _emit_hop(
                            hop_index=step_idx,
                            page_url=active_page.url,
                            candidates_list=candidates,
                            chosen_index=None,
                            action="stop",
                            outcome="redirect_to_gate",
                            next_url=clean_url,
                        )
                        result.final_url = clean_url
                        result.gated = True
                        result.outcome = "redirect_to_gate"
                        result.error = None
                        result.hops.append(Step(active_page.url, clean_url, "redirect_to_gate"))
                        telemetry_bus.record(
                            level="INFO",
                            subsystem="engine:button_follower",
                            message=f"[FOLLOW_REDIRECT_TO_GATE] {clean_url}",
                            context={
                                "final_url": clean_url,
                                "cf_challenge_param": is_cf_url,
                                "candidates": len(candidates),
                                "step": step_idx,
                            },
                            tier="engine",
                        )
                        break
                    # Many sites trigger the file via a short post-click setTimeout
                    # (e.g. "If your download does not start automatically, click here")
                    # after hiding the clicked button.
                    try:
                        await asyncio.wait_for(found_event.wait(), timeout=4.0)
                    except asyncio.TimeoutError:
                        pass
                    if found:
                        _emit_hop(
                            hop_index=step_idx,
                            page_url=active_page.url,
                            candidates_list=candidates,
                            chosen_index=None,
                            action="wait",
                            outcome=f"captured:{found.get('channel', 'file')}",
                            next_url=found.get("url") or active_page.url,
                        )
                        break
                if backtrack_stack:
                    previous = backtrack_stack.pop()
                    _emit_hop(
                        hop_index=step_idx,
                        page_url=active_page.url,
                        candidates_list=candidates,
                        chosen_index=None,
                        action="backtrack",
                        outcome="backtrack",
                        next_url=previous,
                    )
                    result.hops.append(Step(active_page.url, previous, "return to remaining candidates"))
                    await active_page.goto(previous, wait_until="domcontentloaded")
                    just_backtracked = True
                    continue
                hop_html = step_html or await _capture_trace_html(active_page)
                mg = classify_monetized_gate(
                    active_page.url,
                    hop_html,
                    candidates=candidates,
                    blocked_ads=ads_blocked_count,
                    popups_blocked=popups_blocked_count,
                )
                if mg["is_monetized_gate"]:
                    _emit_hop(
                        hop_index=step_idx,
                        page_url=active_page.url,
                        candidates_list=candidates,
                        chosen_index=None,
                        action="stop",
                        outcome="monetized_ad_gate",
                    )
                    result.gated = True
                    result.outcome = "monetized_ad_gate"
                    result.error = "Open this link in your browser to complete the ad step."
                    result.hops.append(Step(active_page.url, active_page.url, "monetized_ad_gate"))
                    telemetry_bus.record(
                        level="INFO",
                        subsystem="engine:button_follower",
                        message=f"[FOLLOW_MONETIZED_GATE] {active_page.url} (score={mg['score']} families={mg['families']})",
                        context={
                            "step": step_idx,
                            "score": mg["score"],
                            "families": mg["families"],
                            "features": mg["features"],
                        },
                        tier="engine",
                    )
                    break
                _emit_hop(
                    hop_index=step_idx,
                    page_url=active_page.url,
                    candidates_list=candidates,
                    chosen_index=None,
                    action="stop",
                    outcome="no_candidates",
                )
                result.error = "no download button left on the page"
                break
            # After the selected control opens a mirror chooser, a dedicated
            # provider can take the resolved link without racing a popup.
            href = best["href"]
            if step_idx and best["tag"] == "a" and href.startswith(("https://", "http://")):
                provider = match_dedicated_plugin(plugins, href)
                if provider:
                    _emit_hop(
                        hop_index=step_idx,
                        page_url=active_page.url,
                        candidates_list=candidates,
                        chosen_index=best.get("index"),
                        action="handoff",
                        outcome=f"plugin_handoff:{provider}",
                        next_url=href,
                        hint_used_flag=hint_used,
                    )
                    result.plugin_provider = provider
                    result.final_url = href
                    result.hops.append(Step(active_page.url, href, f"plugin_handoff:{provider}"))
                    telemetry_bus.record(level="INFO", subsystem="engine:button_follower",
                                         message="[FOLLOW_LINK_HANDOFF]",
                                         context={"plugin_provider": provider, "step": step_idx}, tier="engine")
                    break
            trigger_sig = _trigger_signature(best)
            tried.add(best["_key"])
            page_triggers.add(trigger_sig)
            before = active_page.url
            last_click_page_key = page_key
            last_click_cands = candidates
            last_click_best = best
            last_click_hint_used = hint_used
            blocked_before = popups_blocked_count
            last_click_blocked_before = blocked_before
            popup_blocked_event.clear()
            if not hint_used and not is_popunder_retry and any(r["reason"].startswith("outscored") for r in rejected):
                if before not in backtrack_stack:
                    if len(backtrack_stack) >= MAX_BACKTRACK_BRANCHES:
                        backtrack_stack.pop(0)
                    backtrack_stack.append(before)
            initial_sig = await _get_dom_signature(active_page)
            # Race 5 signals: page load, file capture, legitimate popup, DOM settle, or blocked popunder.
            loaded = asyncio.ensure_future(active_page.wait_for_event("load", timeout=10_000))
            got_file = asyncio.ensure_future(found_event.wait())
            got_popup = asyncio.ensure_future(popup_event.wait())
            dom_settled = asyncio.ensure_future(_wait_dom_settle(active_page, before, initial_sig, timeout=10.0))
            got_popup_blocked = asyncio.ensure_future(popup_blocked_event.wait())
            try:
                if on_before_click is not None:
                    on_before_click()
                await _click_candidate(active_page, best)
                done, pending = await asyncio.wait(
                    {loaded, got_file, got_popup, dom_settled, got_popup_blocked},
                    timeout=11,
                    return_when=asyncio.FIRST_COMPLETED,
                )
                # Initial goto(domcontentloaded) often finishes before the page's own `load` event.
                # A same-URL `load` must not cancel delayed popups, accordions, or downloads.
                if (
                    done == {loaded}
                    and pending
                    and urllib.parse.urldefrag(active_page.url).url == page_key
                ):
                    done2, pending2 = await asyncio.wait(
                        {got_file, got_popup, dom_settled, got_popup_blocked},
                        timeout=POST_CLICK_SETTLE_WAIT,
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                    done = done2
                    pending = pending2
                if done == {got_popup_blocked} and pending:
                    await asyncio.wait(
                        {got_file, got_popup, dom_settled},
                        timeout=POPUNDER_GRACE_SECONDS,
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                error = None
            except Exception as exc:
                error = str(exc).splitlines()[0][:160]
            finally:
                for waiter in (loaded, got_file, got_popup, dom_settled, got_popup_blocked):
                    waiter.cancel()
                await asyncio.gather(loaded, got_file, got_popup, dom_settled, got_popup_blocked, return_exceptions=True)
            if pending_popups:
                active_page = pending_popups.pop()
                if not pending_popups:
                    popup_event.clear()
                switched_from_popup = True
                if hasattr(active_page, "wait_for_load_state"):
                    try:
                        await active_page.wait_for_load_state("domcontentloaded", timeout=3000)
                    except Exception:
                        pass
            hop_label = f"clicked “{best['text'][:40] or 'button'}”"
            if is_popunder_retry:
                hop_label += " (popunder retry)"
            result.hops.append(Step(before, found.get("url") or active_page.url, hop_label, error=error))
            post_provider = None if found else _provider_for(active_page.url)
            if on_hop is not None:
                if found:
                    hop_outcome = f"captured:{found.get('channel', 'file')}"
                elif post_provider:
                    hop_outcome = f"plugin_handoff:{post_provider}"
                elif error:
                    hop_outcome = "click_error"
                elif switched_from_popup:
                    hop_outcome = "popup_followed"
                elif urllib.parse.urldefrag(active_page.url).url != page_key:
                    hop_outcome = "navigated"
                else:
                    hop_outcome = "dom_mutated"
                _emit_hop(
                    hop_index=step_idx,
                    page_url=before,
                    candidates_list=candidates,
                    chosen_index=best.get("index"),
                    action="click_popunder_retry" if is_popunder_retry else "click",
                    outcome=hop_outcome,
                    next_url=found.get("url") or active_page.url,
                    error_msg=error,
                    hint_used_flag=hint_used,
                )
            retry_key = (page_key, trigger_sig)
            if (
                not found
                and not pending_popups
                and popups_blocked_count > blocked_before
                and urllib.parse.urldefrag(active_page.url).url == page_key
                and (_is_download_like_control(best) or hint_used)
                and not is_popunder_retry
                and retry_key not in popunder_retried
                and step_idx + 1 < max_steps
            ):
                popunder_retried.add(retry_key)
                pending_popunder_retry = (page_key, dict(best))
                telemetry_bus.record(
                    level="INFO",
                    subsystem="engine:button_follower",
                    message=f"[FOLLOW_POPUNDER_RETRY] {active_page.url} -> {best['text'][:40] or best['id'] or 'button'}",
                    context={
                        "page": active_page.url,
                        "control": best["text"][:60],
                        "blocked_popups": popups_blocked_count - blocked_before,
                        "retry_attempt": 1,
                    },
                    tier="engine",
                )
            if not found:
                if post_provider:
                    result.plugin_provider = post_provider
                    result.hops.append(Step(active_page.url, active_page.url, f"plugin_handoff:{post_provider}"))
                    telemetry_bus.record(
                        level="INFO",
                        subsystem="engine:button_follower",
                        message=f"[FOLLOW_PLUGIN_HANDOFF] {active_page.url} -> {post_provider}",
                        context={"page": active_page.url, "plugin_provider": post_provider, "step": step_idx + 1},
                        tier="engine",
                    )
                    break
    finally:
        for target, event_name, fn in cleanups:
            rem = getattr(target, "remove_listener", None)
            if callable(rem):
                try:
                    rem(event_name, fn)
                except Exception:
                    pass
        if bg_tasks:
            for t in list(bg_tasks):
                if not t.done():
                    t.cancel()
            await asyncio.gather(*list(bg_tasks), return_exceptions=True)

    result.final_url = found.get("url") or result.final_url or active_page.url
    result.direct_url = found.get("url")
    result.filename = found.get("filename")
    if start_provider and not (result.direct_url or result.plugin_provider or result.captcha or result.gated):
        telemetry_bus.record(level="INFO", subsystem="engine:button_follower", message="[FOLLOW_BUTTON_LED_NOWHERE]",
                             context={"page": start_url, "plugin_provider": start_provider, "error": result.error}, tier="engine")
        result.plugin_provider, result.error, result.final_url = start_provider, None, start_url
    if not result.direct_url and not result.plugin_provider and not result.error and not result.captcha and not result.gated:
        result.error = f"no file after {max_steps} steps"
    if trace.enabled:
        final_html = await _capture_trace_html(active_page)
        trace_outcome = (
            result.outcome
            or ("direct_file" if result.direct_url else "")
            or ("plugin_handoff" if result.plugin_provider else "")
            or ("captcha" if result.captcha else "")
            or ("gated" if result.gated else "")
            or "stopped"
        )
        trace.record_step(
            "final",
            url=result.final_url or active_page.url,
            html=final_html,
            meta={
                "direct_url": bool(result.direct_url),
                "filename": result.filename,
                "plugin_provider": result.plugin_provider,
                "captcha": result.captcha,
                "gated": result.gated,
                "error": result.error,
                "hops": len(result.hops),
            },
        )
        trace.finish(
            outcome=trace_outcome,
            final_url=result.final_url or active_page.url,
            summary={
                "filename": result.filename,
                "plugin_provider": result.plugin_provider,
                "captcha": result.captcha,
                "gated": result.gated,
                "error": result.error,
                "hops": len(result.hops),
                "rejected_total": len(result.rejected),
            },
        )
    return result
