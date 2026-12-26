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

from . import route_http
from .content_disposition import filename_from_disposition
from .dom_cleaner import CleanedElement, is_ad_domain
from .element_scorer import ElementScorer, _SOCIAL_FOLLOW_RE, is_mirror_cta_label
from .continue_form import download_form
from .explore_intent import free_download_button
from .explore_mirror_rows import is_declared_file_step
from .explore_session import match_dedicated_plugin
from .shortlinks import _is_resource_candidate
from .shortlink_resolver import _SOCIAL_MEDIA_HOSTS, is_download_step, is_navigation_noise
from .dialog_challenge import answer as answer_picture_challenge, find_picture_challenge
from .page_dialog import TOP_MODAL_JS, advert_over, check_passes_itself, check_state, reload_listening, dismiss_interruption, refusal_message, wait_for_dialog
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
    r"go to (?:the |your )?(?:download|link)|download (?:now|file|game|link)|take me to the downloads?|"
    r"skip (?:ad|to download)|download from|mirror \d*|click here to download)\b)",
    re.I,
)
MAX_STEPS = 8
MAX_BACKTRACK_BRANCHES = 3
COUNTDOWN_WAIT = 45.0
POST_CLICK_SETTLE_WAIT = 1.2
POPUNDER_GRACE_SECONDS = 0.35
ADVERT_TAB_WAIT = 10.0
# Some buttons open an advert for their first few presses and only then do their work. How often, and how long after the
# first press, one is pressed again while every press opened another advert:
MAX_ADVERT_REPRESSES = 4
ADVERT_PRESS_SECONDS = 25.0
_ADVERTS_FIRST = re.compile(r"\bfirst\s+(?:(\d|one|two|three|couple(?:\s+of)?|few)\s+)?(?:click|press|tap)(?:e?s)?\s+(?:\w+\s+){0,3}?"
                            r"(?:ads?|adverts?|advertisements?|pop-?(?:up|under)s?)\b", re.I)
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
_PAID_OPTION = re.compile(r"\b(?:go|get|buy|upgrade(?:\s+to)?)\s+premium\b|\bpremium\s+(?:download|speed)\b", re.I)
_COUNTDOWN_TEXT = re.compile(
    r"(please wait|wait \d+|(?<![\d.,])\d+\s*(?:s|sec|secs|second|seconds)\b(?:\(s\))?|"
    r"generating (?:your )?link|countdown)",
    re.I,
)
_COUNTING = re.compile(r"(?<![\d.,])\d+(?=\s*(?:s|secs?|seconds?)\b)", re.I)
COUNTING_GRACE = 3.0  # a countdown that nothing waits for must have moved by then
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
  const modal = (""" + TOP_MODAL_JS + """)();
  const modalRoot = modal && modal.getRootNode ? modal.getRootNode() : null;
  const modalHost = modalRoot && modalRoot.host ? modalRoot.host : null;
  // Lists and menus of an open dialog are often drawn outside it.
  const isBehind = (el) => !!modal && !modal.contains(el) && !el.closest('[role=menu], [role=listbox], [popover]');
  // Advert cards bring their own page or shadow root and lie above everything. "Continue" there continues the advert.
  const inAdvertLayer = (el) => {
    let embedded = false;
    for (let e = el; e;) {
      const st = (e.ownerDocument.defaultView || window).getComputedStyle(e);
      if (st.position === 'fixed' && parseInt(st.zIndex) >= 1000000 && (embedded || e.getRootNode() instanceof ShadowRoot
          || e.ownerDocument !== document || e.shadowRoot)) return true;
      if (e.parentElement) { e = e.parentElement; continue; }
      embedded = true;
      try { e = e.getRootNode().host || e.ownerDocument.defaultView.frameElement; } catch (_) { return false; }
    }
    return false;
  };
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
  const visit = (root, frameIndex, inShadow, behind) => {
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
        title: el.getAttribute('title') || '',
        aria_label: el.getAttribute('aria-label') || '',
        raw_href: el.getAttribute('href') || '',
        href: hrefOf(el), id: el.id || '', classes: [...el.classList],
        dom_region: el.closest('footer,nav,aside,header')?.tagName.toLowerCase() || '',
        link_key: el.getAttribute('data-link-key') || '',
        role: el.getAttribute('role') || '',
        aria_expanded: el.getAttribute('aria-expanded') || '',
        aria_selected: el.getAttribute('aria-selected') || '',
        aria_checked: el.getAttribute('aria-checked') || '',
        aria_haspopup: el.getAttribute('aria-haspopup') || '',
        behind: (root === document || root === modalRoot) ? isBehind(el) : behind,
        advert_layer: root !== document && inAdvertLayer(el),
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
        const shadowBehind = (modalHost && (node === modalHost || node.contains(modalHost)))
          ? false
          : (root === document ? isBehind(node) : behind);
        visit(node.shadowRoot, frameIndex, true, shadowBehind);
      }
      if (node.tagName === 'IFRAME') {
        const fIdx = nextFrameIdx++;
        try {
          const childDoc = node.contentDocument;
          if (childDoc) visit(childDoc, fIdx, false, root === document ? isBehind(node) : behind);
        } catch (_) {}
      }
    }
  };
  visit(document, -1, false, false);
  return out;
}"""

from .click_diff import CLICK_PROBE_INSTALL_JS, COMPOSED_CLICK_JS, classify_click_effect, is_real_http_href

_CLICK_CANDIDATE_JS = COMPOSED_CLICK_JS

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
      const sel = el.getAttribute('aria-selected') || el.getAttribute('aria-checked') || '';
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
    links: list[str] = field(default_factory=list)  # every part the last page or dialog offered for `plugin_provider`
    verification_tried: bool = False  # the person was asked or no solver knows this check: do not send it to the solvers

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
        return filename_from_disposition(disposition) or ""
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
        if c.get("visible") and not c.get("disabled") and not c.get("behind")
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


def _as_hint(cand: dict[str, Any]) -> dict[str, Any]:
    """Describe a pressed control so that it can be found again after the page changed."""
    return {
        "element_id": cand.get("id") or "",
        "tag": cand.get("tag") or "",
        "text": cand.get("text") or "",
        "classes": list(cand.get("classes") or []),
        "href": cand.get("href") or "",
        "link_key": cand.get("link_key") or "",
    }


def _uncovered(candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{**c, "behind": False} for c in candidates]


def _other_pages(candidates: list[dict[str, Any]], page_url: str) -> set[str]:
    """Visible links to other pages of this site. A press that opens something here never asked for one of them."""
    here, host = urllib.parse.urldefrag(page_url).url, ElementScorer.extract_host(page_url)
    return {c["href"] for c in candidates if c.get("visible") and (c.get("href") or "").startswith("http")
            and ElementScorer.extract_host(c["href"]) == host and urllib.parse.urldefrag(c["href"]).url != here
            and not _is_direct_file_url(c["href"])}


def _only_chooses(cand: dict[str, Any]) -> bool:
    """Picks or lists a source without fetching anything: a radio button, or the arrow that opens a list."""
    return cand.get("role") in {"radio", "option"} or (
        cand.get("aria_haspopup") in {"listbox", "menu"} and cand.get("aria_expanded") != "true")


from .explore_features_route import _HELP_TEXT_HINTS as _R1_HELP_TEXT, _HELP_URL_HINTS as _R1_HELP_URL, _split_url as _r1_split_url
from .follow_guards import detect_disabled_blocker, detect_revealed_collection


def _is_self_loop_anchor(cand: dict[str, Any], page_url: str) -> bool:
    if cand.get("tag") != "a":
        return False
    href = (cand.get("href") or "").strip()
    if not href or href.lower().startswith("javascript:"):
        return False
    # Keep JS-bound same-URL download triggers (onclick/data attributes/button role/download button)
    if (
        cand.get("onclick")
        or cand.get("data_host")
        or cand.get("data_sealed_link")
        or cand.get("link_key")
        or cand.get("role") == "button"
        or free_download_button("a", cand.get("text") or "", cand.get("classes") or [])
    ):
        return False
    ch, cp, cq = _r1_split_url(href)
    ph, pp, pq = _r1_split_url(page_url)
    return bool(ch and ph and ch == ph and cp == pp and cq == pq)


def _is_help_guide_trap(cand: dict[str, Any]) -> bool:
    href = (cand.get("href") or "").strip()
    text_l = (cand.get("text") or "").strip().lower()
    if not href and not text_l:
        return False
    ch, cp, _ = _r1_split_url(href)
    return (
        any(h in text_l for h in _R1_HELP_TEXT)
        or any(h in cp for h in _R1_HELP_URL)
        or ch == "creativecommons.org"
    )


def pick(
    candidates: list[dict[str, Any]],
    page_url: str,
    tried: set[str],
    blocked: set[str],
    *,
    clicked_triggers: set[tuple[str, str, tuple[str, ...]]] | None = None,
    there_before: set[str] | frozenset[str] = frozenset(),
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
        elif cand.get("behind"):
            reason = "behind an open dialog"
        elif cand.get("advert_layer"):
            reason = "part of an advert laid over the page"
        elif cand.get("role") in {"radio", "option"} and "true" in (cand.get("aria_checked"), cand.get("aria_selected")):
            reason = "source already chosen"
        elif re.search(r"/(?:tag|category|author)/", urllib.parse.urlsplit(href).path, re.I):
            reason = "taxonomy navigation"
        elif already_tried:
            reason = "already clicked"
        elif _is_clicked_trigger(cand, clicked_triggers):
            reason = "already clicked trigger"
        elif href and href in blocked:
            reason = "ad (filter lists)"
        elif href and href in there_before:
            reason = "another page of the site, there before the press"
        elif _is_social_candidate(cand):
            reason = "social/community link"
        elif _is_self_loop_anchor(cand, page_url):
            reason = "self-loop link to current page"
        elif _is_help_guide_trap(cand):
            reason = "help/guide/legal link"
        elif _PAID_OPTION.search(text):
            reason = "paid option"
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
            elif ElementScorer.is_storage_host(host) and _REVEALED_PART_NUM_RE.search(text):
                score += STEP_BONUS  # "Part 1" on a file host: too few words for the ranker to go by
            if score >= MIN_SCORE:
                choices.append((score, cand))
                continue
            reason = f"score {score} below {MIN_SCORE}"
        rejected.append({"text": (text or href)[:60], "url": href, "reason": reason})

    best = None
    if choices:
        # Beside a real download control, the source list next to it is optional.
        ready = any(_is_download_like_control(c) and not _only_chooses(c) for _, c in choices)
        choices.sort(key=lambda pair: (not (ready and _only_chooses(pair[1])), pair[0], pair[1]["area"]), reverse=True)
        top, best = choices[0]
        best["_key"] = _control_key(best)
        for score, cand in choices[1:]:
            rejected.append({"text": cand["text"][:60], "url": cand["href"],
                             "reason": f"score {score}, but only chooses a source" if ready and _only_chooses(cand)
                             else f"outscored ({score} <= {top})"})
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
    if not url:
        return False
    low = url.lower()
    if "/.within.website/x/cmd/anubis/" in low:
        return True
    if "__cf_chl_" not in url:
        return False
    parts = urllib.parse.urlsplit(url)
    return any(
        k.lower() in _CF_CHALLENGE_QUERY_KEYS or k.lower().startswith("__cf_chl_")
        for k, _ in urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
    )


def _unwrap_challenge_download_url(dl_url: str, suggested: str) -> tuple[str, str]:
    """Unwrap one-time PoW interstitial URLs (e.g. Anubis pass-challenge?redir=...) to the real target."""
    if not dl_url or "/.within.website/x/cmd/anubis/" not in dl_url.lower():
        return dl_url, suggested
    qs = urllib.parse.parse_qs(urllib.parse.urlsplit(dl_url).query)
    redir = (qs.get("redir") or [""])[0].strip()
    if redir.startswith(("http://", "https://")):
        clean_suggested = "" if suggested.strip().lower() in {"pass-challenge", "make-challenge"} else suggested
        return redir, clean_suggested
    return dl_url, suggested


async def _read_body_text(page: Any, *, limit: int = 2000) -> str:
    try:
        text = await page.evaluate(f"() => (document.body && document.body.innerText || '').slice(0, {limit})")
        return text if isinstance(text, str) else ""
    except Exception:
        return ""


def _adverts_announced(text: str) -> int:
    """How many presses the page itself says go to adverts: "your first two clicks open ads"."""
    said = _ADVERTS_FIRST.search(text)
    if not said:
        return 0
    word = (said[1] or "one").lower().split()[0]
    return min(int(word) if word.isdigit() else {"one": 1, "three": 3, "few": 3}.get(word, 2), MAX_ADVERT_REPRESSES)


async def _server_refusal(page: Any, answer: tuple[str, int, str] | None) -> tuple[str, bool] | None:
    """What to tell the person when the page a press led to is only a server's error, and whether a later try may work."""
    if answer is None or urllib.parse.urldefrag(answer[0]).url != urllib.parse.urldefrag(page.url).url:
        return None
    _, status, retry_after = answer
    if status not in {404, 410, 429} and status < 500:  # 401 and 403 are sign-ins and checks, told apart elsewhere
        return None
    lines = [" ".join(line.split()) for line in (await _read_body_text(page)).splitlines()]
    said = next((line[:200] for line in lines if len(line.split()) >= 3), "")
    temporary = status not in {404, 410}
    seconds = int(retry_after) if temporary and retry_after.isdigit() else None
    telemetry_bus.record(level="INFO", subsystem="engine:button_follower", message="[FOLLOW_SERVER_REFUSED]",
                         context={"host": ElementScorer.extract_host(page.url), "status": status, "sentence": said,
                                  "retry_seconds": seconds}, tier="engine")
    return refusal_message(f"{said} (error {status})" if said else f"error {status}", seconds), temporary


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
            f"{int(bool(c.get('disabled')))}|{c.get('aria_expanded','')}|{c.get('aria_selected','') or c.get('aria_checked','')}|"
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
    items: list[dict[str, Any]] = []
    try:
        res = await page.evaluate(candidate_script)
        if isinstance(res, list):
            items.extend(res)
    except Exception as exc:
        # Usually the page navigating away; anything else would hide every button.
        logger.warning("[CANDIDATES_UNREADABLE] %s: %s", type(exc).__name__, str(exc)[:300])
        return []
    # Also inspect cross-origin child iframes (which main-document contentDocument cannot access).
    main_frame = getattr(page, "main_frame", None)
    main_origin = urllib.parse.urlsplit(str(getattr(page, "url", "") or ""))[:2]
    raw_frames = getattr(page, "frames", ())
    child_frames = [f for f in (raw_frames if isinstance(raw_frames, (list, tuple)) else ()) if f != main_frame]
    if child_frames:
        next_idx = max((int(c.get("index", -1)) for c in items), default=-1) + 1
        already_frame_indices = {int(c.get("frame_index", -1)) for c in items if int(c.get("frame_index", -1)) >= 0}
        for f_idx, frame in enumerate(child_frames[:6]):
            if f_idx in already_frame_indices:
                continue
            f_url = str(getattr(frame, "url", "") or "")
            if not f_url.startswith(("http://", "https://")):
                continue
            if is_ad_domain(f_url) or any(cf in f_url.lower() for cf in _CAPTCHA_FRAMES):
                continue
            # Only probe frames that are cross-origin (same-origin frames were already walked via contentDocument)
            # or nested inside a cross-origin frame.
            if urllib.parse.urlsplit(f_url)[:2] == main_origin and getattr(frame, "parent_frame", None) == main_frame:
                continue
            try:
                f_res = await frame.evaluate(candidate_script)
                if isinstance(f_res, list):
                    for cand in f_res:
                        if not isinstance(cand, dict):
                            continue
                        cand["frame_candidate_index"] = cand.get("index", 0)
                        cand["index"] = next_idx
                        next_idx += 1
                        cand["frame_index"] = f_idx
                        items.append(cand)
            except Exception:
                continue
    return items


_AGREEMENT_CHECKBOX_JS = r"""() => {
  const AGREE_RE = /\b(?:accept|agree|i\s+have\s+read|license|eula|terms|export|compliance|confirm|acknowledge)\b/i;
  const AVOID_RE = /\b(?:captcha|robot|human|newsletter|subscribe|marketing|promotional|offers|remember\s+me)\b/i;
  const CONFIRM_BTN_RE = /\b(?:accept|agree|download|continue|proceed|confirm|submit)\b/i;
  let ticked = null;

  const isVis = (el, win) => {
    if (!el || !el.getBoundingClientRect) return false;
    const st = win.getComputedStyle(el);
    if (st.display === 'none' || st.visibility === 'hidden' || parseFloat(st.opacity || '1') <= 0.1) return false;
    const r = el.getBoundingClientRect();
    return r.width > 1 && r.height > 1;
  };

  const scanRoot = (root) => {
    if (!root || ticked) return;
    const doc = root.ownerDocument || root;
    const win = doc.defaultView || window;
    // Only tick an agreement checkbox when the same root/dialog also has a disabled confirm/download button.
    const disabledConfirm = [...root.querySelectorAll('button, input[type=submit], input[type=button]')].some((b) => {
      if (!(b.disabled || b.getAttribute('aria-disabled') === 'true')) return false;
      if (!isVis(b, win)) return false;
      const t = (b.innerText || b.textContent || b.value || '').trim();
      return CONFIRM_BTN_RE.test(t);
    });
    if (disabledConfirm) {
      const boxes = root.querySelectorAll('input[type=checkbox]');
      for (const box of boxes) {
        if (box.checked || box.disabled || !isVis(box, win)) continue;
        const label = box.closest('label') || (box.id ? root.querySelector(`label[for="${box.id}"]`) : null);
        const container = label || box.parentElement || root;
        const ctx = ((container && (container.innerText || container.textContent)) || '').replace(/\s+/g, ' ').trim();
        if (AGREE_RE.test(ctx) && !AVOID_RE.test(ctx)) {
          box.click();
          if (!box.checked) {
            box.checked = true;
            box.dispatchEvent(new Event('input', { bubbles: true }));
            box.dispatchEvent(new Event('change', { bubbles: true }));
          }
          ticked = ctx.slice(0, 120);
          return;
        }
      }
    }
    for (const node of root.querySelectorAll('*')) {
      if (node.shadowRoot) scanRoot(node.shadowRoot);
      if (ticked) return;
    }
  };

  scanRoot(document);
  return ticked;
}"""


_REVEALED_PART_NUM_RE = re.compile(
    r"(?:\bpart[\s._-]*(\d{1,3})\b|\.part(\d{1,3})\b|\.(\d{3})(?:$|[?#\"'\s])|/part/(\d{1,3})(?:$|[?#]))",
    re.I,
)


def _extract_revealed_multipart_links(
    candidates: list[dict[str, Any]],
    chosen: dict[str, Any],
) -> list[str]:
    """When visible links include 2+ sequential split-archive parts (Part 1..N / .001..N), return all URLs in order."""
    if chosen.get("tag") != "a":
        return []
    chosen_href = str(chosen.get("href") or "").strip()
    if not chosen_href.startswith(("http://", "https://")):
        return []
    chosen_host = ElementScorer.extract_host(chosen_href)
    parts: list[tuple[int, str]] = []
    seen_urls: set[str] = set()
    for c in candidates:
        if c.get("tag") != "a" or not c.get("visible") or c.get("behind") or c.get("disabled"):
            continue
        href = str(c.get("href") or "").strip()
        if not href.startswith(("http://", "https://")) or href in seen_urls:
            continue
        if ElementScorer.extract_host(href) != chosen_host:
            continue
        sig = f"{c.get('text') or ''} {href}"
        m = _REVEALED_PART_NUM_RE.search(sig)
        if not m:
            continue
        num_s = next((g for g in m.groups() if g), "")
        if not num_s:
            continue
        seen_urls.add(href)
        parts.append((int(num_s), href))
    if len(parts) < 2:
        return []
    parts.sort(key=lambda pair: pair[0])
    nums = [n for n, _ in parts]
    # Require contiguous sequential numbering starting at 1 (1, 2, 3...)
    if nums[0] != 1 or nums != list(range(1, len(nums) + 1)):
        return []
    if chosen_href not in {u for _, u in parts}:
        return []
    return [u for _, u in parts]


async def _wait_for_hint(page: Any, candidates: list[dict[str, Any]], hint: dict[str, Any], script: str,
                         *, poll: float = 0.25, max_wait: float = 5.0) -> list[dict[str, Any]]:
    """Scripts often draw the chosen control after the page has loaded, whatever kind of control it is."""
    started = time.monotonic()
    while _match_hint(_uncovered(candidates), hint, set(), set()) is None:
        elapsed = time.monotonic() - started
        effective_wait = max(max_wait, 12.0) if _is_challenge_interstitial_url(str(getattr(page, "url", "") or "")) or not candidates else max_wait
        if elapsed >= effective_wait:
            telemetry_bus.record(level="INFO", subsystem="engine:button_follower", message="[FOLLOW_HINT_WAIT_FAILED]",
                                 context={"page": page.url, "waited_seconds": round(elapsed, 2), "candidates": len(candidates)}, tier="engine")
            break
        await asyncio.sleep(poll)
        candidates = await _safe_candidates(page, script) or candidates
    return candidates


_BUSY = re.compile(r"^\W*(?:loading|please wait|processing|generating|preparing|creating|working)\b[\w ]{0,24}\W*$", re.I)


async def _wait_while_busy(page: Any, script: str, found_event: asyncio.Event, *, poll: float = 0.25, max_wait: float = 10.0) -> None:
    """After a press, a switched-off button that says "Loading..." means that the next step is still on its way."""
    started, label = time.monotonic(), ""
    while not found_event.is_set():
        busy = next((c["text"] for c in await _safe_candidates(page, script)
                     if c.get("visible") and c.get("disabled") and _BUSY.match(c.get("text") or "")), "")
        waited = time.monotonic() - started
        if not busy or waited >= max_wait:
            break
        label = busy
        await asyncio.sleep(poll)
    if label:
        telemetry_bus.record(level="INFO", subsystem="engine:button_follower",
                             message="[FOLLOW_BUSY_WAIT]", tier="engine",
                             context={"page": page.url, "control": label[:60], "still_busy": bool(busy),
                                      "waited_seconds": round(time.monotonic() - started, 1)})


ANSWER_GRACE = 2.0  # seconds a button may stay switched off after the page's check was answered


def _held_back(cand: dict[str, Any]) -> bool:
    return bool(cand.get("visible") and cand.get("disabled") and not cand.get("behind") and not cand.get("advert_layer")
                and (_is_download_like_control(cand) or _STEP_WORDS.search(cand.get("text") or "")))


async def _wait_for_release(page: Any, candidates: list[dict[str, Any]], script: str, found_event: asyncio.Event,
                            *, poll: float = 0.5, max_wait: float = 12.0) -> list[dict[str, Any]] | None:
    """The one step left is shown but switched off, often until a check on the page has passed. None when it stays off."""
    waiting = next((c for c in candidates if _held_back(c)), None)
    if waiting is None:
        return None
    started, released, check, answered_at = time.monotonic(), None, "", 0.0
    reloaded = False
    same = _as_hint(waiting) | {"href": "", "link_key": ""}  # a link often gets its address only when it is switched on
    while released is None and time.monotonic() - started < max_wait and not found_event.is_set():
        await asyncio.sleep(poll)
        now = await _safe_candidates(page, script)
        if now and any(_match_hint([c], same, set(), set()) and not c.get("disabled") for c in now):
            released = now
            continue
        check = await check_state(page)
        if check != "filled":
            answered_at = 0.0
        elif not answered_at:
            answered_at = time.monotonic()
        elif not reloaded and time.monotonic() - answered_at >= ANSWER_GRACE:
            reloaded, answered_at, started = True, 0.0, time.monotonic()
            if not await reload_listening(page):
                break
    telemetry_bus.record(level="INFO", subsystem="engine:button_follower",
                         message="[FOLLOW_CONTROL_RELEASED]" if released else "[FOLLOW_CONTROL_HELD_BACK]",
                         context={"page": page.url, "control": (waiting.get("text") or "")[:60],
                                  "check": check or "none", "reloaded": reloaded, "waited_seconds": round(time.monotonic() - started, 1)}, tier="engine")
    return released


async def _past_interruptions(page: Any, candidates: list[dict[str, Any]], script: str, *, wanted: dict[str, Any] | None,
                              asked: bool, tried: set[str], triggers: set) -> list[dict[str, Any]]:
    """Close announcements that lie over the wanted control, or over the page when they offer no way forward."""
    for _ in range(3):
        if not any(c.get("behind") for c in candidates):
            break
        if wanted is not None:
            if _match_hint(candidates, wanted, set(), set()) or not _match_hint(_uncovered(candidates), wanted, set(), set()):
                break
        elif pick(candidates, page.url, tried, set(), clicked_triggers=triggers)[0] is not None:
            break
        if not await dismiss_interruption(page, unasked=not asked):
            return _uncovered(candidates) if wanted is not None else candidates
        candidates = await _safe_candidates(page, script)
    return candidates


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
        main_frame = getattr(page, "main_frame", None)
        for cf in [f for f in getattr(page, "frames", []) if f != main_frame][:6]:
            try:
                ftext = await cf.evaluate("() => (document.body && document.body.innerText || '').slice(0, 8000)")
                if isinstance(ftext, str):
                    fk = _match_wait_kind(ftext)
                    if fk is not None:
                        text = ftext
                        wait_kind = fk
                        break
            except Exception:
                continue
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
    waiting_since, first_numbers = time.monotonic(), _COUNTING.findall(text)
    only_a_number = wait_kind == "countdown" and not locked_ids and not re.search(r"please wait|generating", text, re.I)
    numbers, moved_at = first_numbers, waiting_since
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
        if (now := _COUNTING.findall(text)) != numbers:
            numbers, moved_at = now, time.monotonic()
        elif wait_kind == "countdown" and time.monotonic() - moved_at >= COUNTING_GRACE and await check_state(page):
            telemetry_bus.record(level="INFO", subsystem="engine:button_follower", tier="engine",
                                 message="[FOLLOW_COUNTDOWN_STILL] the page's check holds the button, not the counter",
                                 context={"page": getattr(page, "url", ""), "numbers": numbers[:3]})
            return
        if only_a_number and time.monotonic() - waiting_since >= COUNTING_GRACE and _COUNTING.findall(text) == first_numbers:
            telemetry_bus.record(level="INFO", subsystem="engine:button_follower", message="[FOLLOW_COUNTDOWN_SKIPPED] nothing is counting",
                                 context={"page": getattr(page, "url", ""), "numbers": first_numbers[:5]}, tier="engine")
            return
        cur_cands = await _safe_candidates(page)
        for c in cur_cands:
            if not _is_download_like_control(c):
                continue
            if not c.get("visible") or c.get("disabled"):
                continue
            # H10: An anchor whose raw href is still `#` or `javascript:` hasn't unlocked yet.
            if c.get("tag") == "a" and (c.get("raw_href") or c.get("href")) and not is_real_http_href(c.get("raw_href", ""), c.get("href", "")):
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


async def _click_candidate(page: Any, cand: dict[str, Any], *, timeout: int = 5000) -> None:
    """Click a candidate in main document, shadow DOM, or accessible same-origin iframe."""
    idx = cand["index"]
    frame_idx = cand.get("frame_index", -1)
    in_shadow = bool(cand.get("in_shadow", False))
    selector = f'[data-tm-candidate="{idx}"]'

    if frame_idx >= 0:
        main_frame = getattr(page, "main_frame", None)
        raw_frames = getattr(page, "frames", ())
        child_frames = [f for f in (raw_frames if isinstance(raw_frames, (list, tuple)) else ()) if f != main_frame]
        frame_local_idx = cand.get("frame_candidate_index", idx)
        frame_selector = f'[data-tm-candidate="{frame_local_idx}"]'
        if frame_idx < len(child_frames) and not in_shadow and hasattr(child_frames[frame_idx], "locator"):
            try:
                loc = child_frames[frame_idx].locator(frame_selector)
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
    await control.click(timeout=timeout, no_wait_after=True)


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

    try:
        result = await asyncio.to_thread(inspect_response)
    except Exception as exc:  # unanswered, the request would hang its tab; let the browser try the address itself
        telemetry_bus.record(level="WARN", subsystem="engine:button_follower", message="[FOLLOW_PROBE_FAILED]",
                             context={"host": ElementScorer.extract_host(request.url), "error": f"{type(exc).__name__}: {exc}"[:200]},
                             tier="engine")
        return None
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
    referer: str = "",
    already_loaded: bool = False,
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

    # Addresses a press went through on its way: file hosts often forward to another domain of theirs.
    passed: dict[int, list[str]] = {}
    answers: dict[int, tuple[str, int, str]] = {}  # per tab, the last page: its address, status and Retry-After
    pressed = False
    # From a press on a file host's download form until the next press: the site that answers it.
    form_host = ""
    # A press on an advert box opens one advert tab, often only after the next press. Until when each may still come:
    adverts_due: list[float] = []
    boxes_block: set[str] = set()  # hosts whose advert boxes keep presses out altogether
    announced: dict[str, int] = {}  # per page, how many more presses it says go to adverts
    dead_tabs: dict[tuple[str, tuple[str, str, tuple[str, ...]]], str] = {}  # where a control's last tab without a way on was
    only_adverts: set[tuple[str, tuple[str, str, tuple[str, ...]]]] = set()  # controls that never did anything else
    advert_presses: dict[tuple[str, tuple[str, str, tuple[str, ...]]], tuple[int, float]] = {}  # presses again, and since when

    def _press_past_advert(page_key: str, cand: dict[str, Any], blocked: int, *, late: bool = False, changed: bool = False,
                           dead_tab: str = "") -> bool:
        """Whether to press a control again whose press opened an advert. After the first time only while nothing else happened.
        `dead_tab`: the tab was not known as an advert but offers no way on. Adverts change, a real page stays the same."""
        key = (page_key, _trigger_signature(cand))
        again, since = advert_presses.get(key, (0, time.monotonic()))
        waited = time.monotonic() - since
        context = {"page": page_key, "control": (cand.get("text") or "")[:60], "blocked_popups": blocked,
                   "retry_attempt": again + 1, "late": late, "since_first_seconds": round(waited, 1)}
        same_tab = bool(dead_tab) and dead_tabs.get(key) == dead_tab
        dead_tabs[key] = dead_tab
        refused = ("the press changed the page" if again and changed
                   else "it opened the same page again" if same_tab
                   else "pressed often enough" if again >= MAX_ADVERT_REPRESSES
                   else "took too long" if waited >= ADVERT_PRESS_SECONDS else "")
        if refused:
            telemetry_bus.record(level="INFO", subsystem="engine:button_follower", message="[FOLLOW_NOT_PRESSED_AGAIN]",
                                 context=context | {"reason": refused}, tier="engine")
            if not changed and not dead_tab:
                only_adverts.add(key)
            return False
        advert_presses[key] = (again + 1, since)
        popunder_retried.add(key)
        telemetry_bus.record(level="INFO", subsystem="engine:button_follower",
                             message=f"[FOLLOW_POPUNDER_RETRY] {page_key} -> {(cand.get('text') or '')[:40] or cand.get('id') or 'button'}",
                             context=context, tier="engine")
        return True

    async def _expect_announced_advert(at: Any, page_key: str) -> bool:
        """Whether the page said that this press goes to an advert, whose tab is then closed unseen."""
        if page_key not in announced:
            announced[page_key] = _adverts_announced(await _read_body_text(at, limit=20_000))
            if announced[page_key]:
                telemetry_bus.record(level="INFO", subsystem="engine:button_follower", message="[FOLLOW_ADVERTS_ANNOUNCED]",
                                     context={"page": page_key, "presses": announced[page_key]}, tier="engine")
        if announced[page_key] <= 0:
            return False
        announced[page_key] -= 1
        adverts_due[:] = [*(due for due in adverts_due if due > time.monotonic()), time.monotonic() + ADVERT_TAB_WAIT]
        return True

    async def _attach_page_listeners(target_page: Any) -> None:
        pid = id(target_page)
        if pid in attached_page_ids:
            return
        attached_page_ids.add(pid)
        blocked_request = list_verdicts(target_page, blocker, start_url)

        async def route_handler(route: Any) -> None:
            nonlocal ads_blocked_count, form_host
            request = route.request
            if is_ad_domain(request.url) or await blocked_request(request):
                ads_blocked_count += 1
                await route.abort("blockedbyclient")
                return
            if (started and request.is_navigation_request() and request.frame == target_page.main_frame
                    and not is_verification_resource(request.url)):
                if request.method == "GET":
                    # The form is answered by its own site, so a script taking this tab elsewhere is an advert.
                    if (form_host and ElementScorer.extract_host(request.url) != form_host
                            and not _is_direct_file_url(request.url)):
                        telemetry_bus.record(level="INFO", subsystem="engine:button_follower", message="[FOLLOW_ADVERT_HELD]",
                                             context={"advert_host": ElementScorer.extract_host(request.url),
                                                      "reason": "left the download form's site"}, tier="engine")
                        await route.abort("aborted")
                        return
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
            may_send = route_http.request_check()

            async def on_route(route: Any) -> None:
                await (route_handler(route) if await may_send() else route.abort())

            await target_page.route("**/*", on_route)

        if hasattr(target_page, "on"):
            async def _handle_download(download: Any) -> None:
                dl_url = getattr(download, "url", None) or ""
                suggested = getattr(download, "suggested_filename", None) or ""
                dl_url, suggested = _unwrap_challenge_download_url(dl_url, suggested)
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
                # Sign-in services mark a script's JSON answer as an attachment; it is data for the page, not the file.
                if name is not None and res_type in {"xhr", "fetch"} and "json" in headers.get("content-type", "").lower():
                    telemetry_bus.record(level="DEBUG", subsystem="engine:button_follower", message="[FOLLOW_REJECT_SCRIPT_JSON]",
                                         context={"host": ElementScorer.extract_host(resp_url)}, tier="engine")
                    name = None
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
                request = getattr(response, "request", None)
                if getattr(request, "resource_type", "") == "document" and request.frame == target_page.main_frame:
                    answers[pid] = (response.url, response.status, response.headers.get("retry-after", ""))
                _spawn(_handle_response(response))

            def on_request(request: Any) -> None:
                if pressed and request.is_navigation_request() and request.frame == target_page.main_frame:
                    passed.setdefault(pid, []).append(request.url)

            def on_dialog(dialog: Any) -> None:
                dismiss = getattr(dialog, "dismiss", None)
                if callable(dismiss):
                    try:
                        maybe = dismiss()
                        if asyncio.iscoroutine(maybe):
                            _spawn(maybe)
                    except Exception:
                        pass

            target_page.on("download", on_download)
            target_page.on("response", on_response)
            target_page.on("request", on_request)
            target_page.on("dialog", on_dialog)
            cleanups.append((target_page, "download", on_download))
            cleanups.append((target_page, "response", on_response))
            cleanups.append((target_page, "request", on_request))
            cleanups.append((target_page, "dialog", on_dialog))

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
        if adverts_due and time.monotonic() < adverts_due[0] and not match_dedicated_plugin(plugins, popup_url):
            adverts_due.pop(0)
            is_blocked_popup = True
        elif popup_url:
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
        same_loaded_url = (
            already_loaded
            and bool(getattr(active_page, "url", ""))
            and urllib.parse.urldefrag(str(active_page.url)).url == urllib.parse.urldefrag(start_url).url
        )
        if same_loaded_url:
            telemetry_bus.record(
                level="INFO",
                subsystem="engine:button_follower",
                message=f"[FOLLOW_WARM_TAB_REUSED] reusing live tab at {active_page.url}",
                context={"url": start_url, "has_hint": bool(button_hint)},
                tier="engine",
            )
        else:
            telemetry_bus.record(
                level="INFO",
                subsystem="engine:button_follower",
                message=f"[FOLLOW_START] navigating to {start_url}",
                context={"url": start_url, "has_hint": bool(button_hint)},
                tier="engine",
            )
            await asyncio.wait_for(active_page.goto(start_url, wait_until="domcontentloaded",
                                                    **({"referer": referer} if referer else {})), timeout=30.0)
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
        last_click_probe: dict[str, Any] | None = None
        last_click_hint_used = False
        last_click_blocked_before = 0
        switched_from_popup = False
        opener: Any = None  # the page whose control opened the tab being read
        visited: set[str] = set()
        visited_states: set[tuple[str, str]] = set()
        backtrack_stack: list[str] = []
        just_backtracked = False
        hinted_page, other_pages = "", set()  # where the chosen control was pressed, and the other pages linked there

        # Explore already asked the start page's plugin. Someone who then picks a button wants that button pressed,
        # so the plugin only gets the page back if the button leads nowhere.
        start_provider = match_dedicated_plugin(plugins, start_url) if button_hint else None

        def _provider_for(url: str) -> str | None:
            on_start = urllib.parse.urldefrag(url).url == urllib.parse.urldefrag(start_url).url
            return None if start_provider and on_start else match_dedicated_plugin(plugins, url)

        def _handoff(at: Any) -> tuple[str | None, str]:
            """The plugin for where a press led, and the address it knows."""
            for url in (at.url, *reversed(passed.get(id(at), ()))):
                if provider := _provider_for(url):
                    return provider, url
            return None, at.url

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
            matched_provider, handoff_url = _handoff(active_page)
            if matched_provider:
                result.plugin_provider = matched_provider
                result.final_url = handoff_url
                result.hops.append(Step(active_page.url, handoff_url, f"plugin_handoff:{matched_provider}"))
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
            if step_idx > 0:
                # A dialog may run its own check and then start the download, so it is read before looking for CAPTCHAs.
                checking = check_gate is None and await _has_captcha(active_page)
                read_at = time.monotonic()
                turned_down = await wait_for_dialog(active_page, found_event=found_event, **({"max_wait": 12.0} if checking else {}))
                if checking and not turned_down and time.monotonic() - read_at > 0.5:
                    # The check in the dialog finished by itself; its download starts a moment later.
                    try:
                        await asyncio.wait_for(found_event.wait(), timeout=5.0)
                    except asyncio.TimeoutError:
                        telemetry_bus.record(level="INFO", subsystem="engine:button_follower", message="[FOLLOW_CHECK_WITHOUT_FILE]",
                                             context={"page": active_page.url}, tier="engine")
                if found:
                    break
                if turned_down:
                    result.gated = True
                    result.outcome = "site_wait"
                    result.error = refusal_message(*turned_down)
                    result.hops.append(Step(active_page.url, active_page.url, "site_wait"))
                    break
            check = ""
            if check_gate is None and await _has_captcha(active_page, result=result) and not (
                    pressed and (check := await check_passes_itself(active_page))):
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
            if check == "gone":  # the page took the answer and put the check away; its download starts a moment later
                try:
                    await asyncio.wait_for(found_event.wait(), timeout=5.0)
                except asyncio.TimeoutError:
                    telemetry_bus.record(level="INFO", subsystem="engine:button_follower", message="[FOLLOW_CHECK_WITHOUT_FILE]",
                                         context={"page": active_page.url}, tier="engine")
                if found:
                    break
            challenge = await find_picture_challenge(active_page, asked=pressed) if step_idx > 0 and check_gate is None else None
            if challenge is not None:
                answered = await answer_picture_challenge(active_page, challenge)
                if found:
                    break
                if answered != "answered":
                    result.captcha = True
                    result.captcha_evidence = "picture_challenge"
                    result.outcome = "picture_captcha"
                    result.verification_tried = True
                    says = f": “{challenge.instruction}”" if challenge.instruction else ""
                    result.error = {
                        "cancelled": "You skipped the site's picture CAPTCHA.",
                        "timed_out": "Nobody answered the site's picture CAPTCHA in time.",
                    }.get(answered, f"The site shows its own picture CAPTCHA, a kind that is not solved automatically{says}")
                    result.hops.append(Step(active_page.url, active_page.url, "stopped at a picture captcha", captcha_encountered=True))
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
            if pressed:
                await _wait_while_busy(active_page, candidate_script, found_event)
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
            if step_idx == 0 and button_hint and button_hint.get("text"):
                candidates = await _wait_for_hint(active_page, candidates, button_hint, candidate_script)
            page_key = urllib.parse.urldefrag(active_page.url).url
            wanted = button_hint if step_idx == 0 else (
                _as_hint(pending_popunder_retry[1]) if pending_popunder_retry and pending_popunder_retry[0] == page_key else None)
            candidates = await _past_interruptions(
                active_page, candidates, candidate_script, wanted=wanted or None, asked=pressed,
                tried=attempts.get(page_key, set()), triggers=clicked_triggers.get(page_key, set()))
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
                        if _press_past_advert(page_key, last_click_best, popups_blocked_count - last_click_blocked_before, late=True):
                            pending_popunder_retry = (page_key, dict(last_click_best))
                            retrying_popunder_here = True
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
                again = (page_key, _trigger_signature(last_click_best)) if last_click_best and page_key == last_click_page_key else None
                if (not retrying_popunder_here and state_key in visited_states and again and again not in popunder_retried
                        and (last_click_hint_used or _is_download_like_control(last_click_best))):
                    # Nothing at all changed: a script that was not ready yet, or an advert, took the press.
                    popunder_retried.add(again)
                    pending_popunder_retry = (page_key, dict(last_click_best))
                    retrying_popunder_here = True
                    telemetry_bus.record(level="INFO", subsystem="engine:button_follower", message="[FOLLOW_PRESS_AGAIN] nothing changed",
                                         context={"page": active_page.url, "control": last_click_best["text"][:60]}, tier="engine")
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
                        result.error = ("the button only opened adverts, however often it was pressed" if again in only_adverts
                                        else "loop detected with no remaining alternatives")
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
                best = _match_hint(candidates, _as_hint(retry_cand), set(), blocked)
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
                # Stop immediately if downloads are explicitly locked behind an ad-blocker check
                # (checked BEFORE collection stop so locked episode pages report the real cause),
                # or if the previous click revealed a multi-item collection (episodes/qualities/mirrors).
                if not found_event.is_set():
                    blocker_reason = detect_disabled_blocker(candidates)
                    if blocker_reason == "adblock_locked":
                        telemetry_bus.record(
                            level="INFO",
                            subsystem="engine:button_follower",
                            message="[FOLLOW_ADBLOCK_LOCKED] downloads disabled by site ad-blocker check",
                            context={"page": active_page.url, "step": step_idx, "candidates": len(candidates)},
                            tier="engine",
                        )
                        result.final_url = active_page.url
                        result.outcome = "adblock_locked"
                        result.error = "Downloads on this page are locked behind an ad-blocker check — retry with ad blocking off."
                        break
                if step_idx > 0 and not found_event.is_set():
                    prev_step_keys = (
                        {_control_key(c) for c in last_click_cands}
                        if last_click_page_key == page_key
                        else set()
                    )
                    revealed_col = detect_revealed_collection(candidates, prev_step_keys, key_fn=_control_key)
                    if revealed_col:
                        telemetry_bus.record(
                            level="INFO",
                            subsystem="engine:button_follower",
                            message=f"[FOLLOW_REVEALED_COLLECTION] stopping at {len(revealed_col)} revealed items",
                            context={
                                "page": active_page.url,
                                "step": step_idx,
                                "count": len(revealed_col),
                                "sample": [str(c.get("text") or "")[:40] for c in revealed_col[:4]],
                            },
                            tier="engine",
                        )
                        result.final_url = active_page.url
                        result.outcome = "collection_revealed"
                        result.error = f"Revealed {len(revealed_col)} items (episodes/versions) — choose a specific item instead."
                        break
                if step_idx > 0 and not found_event.is_set() and any(
                    c.get("visible") and not c.get("behind") and c.get("disabled")
                    for c in candidates
                ):
                    try:
                        ticked_label = await active_page.evaluate(_AGREEMENT_CHECKBOX_JS)
                    except Exception:
                        ticked_label = None
                    if ticked_label:
                        telemetry_bus.record(
                            level="INFO",
                            subsystem="engine:button_follower",
                            message=f"[FOLLOW_AGREEMENT_TICKED] {str(ticked_label)[:80]}",
                            context={"page": active_page.url, "step": step_idx},
                            tier="engine",
                        )
                        await asyncio.sleep(0.2)
                        candidates = await _safe_candidates(active_page, candidate_script)
                best, rejected = pick(candidates, active_page.url, tried, blocked, clicked_triggers=page_triggers,
                                      there_before=other_pages if page_key == hinted_page else frozenset())
            if best is None and pressed and not found_event.is_set():
                released = await _wait_for_release(active_page, candidates, candidate_script, found_event)
                if released:
                    candidates = released
                    best, rejected = pick(candidates, active_page.url, tried, blocked, clicked_triggers=page_triggers,
                                          there_before=other_pages if page_key == hinted_page else frozenset())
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
            if best is None and opener is not None and opener is not active_page and last_click_best and last_click_page_key:
                if not _is_challenge_interstitial_url(active_page.url) and not found and _press_past_advert(
                        last_click_page_key, last_click_best, 0,
                        dead_tab=ElementScorer.extract_host(active_page.url) or active_page.url):
                    # The tab offers nothing: an advert took the press. Press the control itself once more.
                    pending_popunder_retry = (last_click_page_key, dict(last_click_best))
                    telemetry_bus.record(level="INFO", subsystem="engine:button_follower", message="[FOLLOW_PRESS_AGAIN] the new tab was an advert",
                                         context={"page": opener.url, "tab": active_page.url, "control": last_click_best["text"][:60]}, tier="engine")
                    result.hops.append(Step(active_page.url, opener.url, "closed an advert tab"))
                    advert, active_page, opener = active_page, opener, None
                    try:
                        await advert.close()
                    except Exception as exc:
                        logger.info("[FOLLOW_TAB_CLOSE_FAILED] %s", type(exc).__name__)
                    continue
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
                turned_away = await _server_refusal(active_page, answers.get(id(active_page))) if pressed else None
                if turned_away:
                    _emit_hop(hop_index=step_idx, page_url=active_page.url, candidates_list=candidates,
                              chosen_index=None, action="stop", outcome="server_refused")
                    result.error, temporary = turned_away
                    if temporary:
                        result.gated, result.outcome = True, "site_wait"
                    result.hops.append(Step(active_page.url, active_page.url, "the server turned the request down", error=result.error))
                    break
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
                if pressed and any(_held_back(c) for c in candidates) and await check_state(active_page) == "empty":
                    result.captcha, result.captcha_evidence = True, "check_holds_the_button_back"
                    result.hops.append(Step(active_page.url, active_page.url, "stopped at a captcha", captcha_encountered=True))
                    break
                in_dialog = any(c.get("behind") for c in candidates)
                result.error = "the dialog that opened offers no download" if in_dialog else "no download button left on the page"
                break
            # After the selected control opens a mirror chooser, a dedicated
            # provider can take the resolved link without racing a popup.
            href = best["href"]
            if step_idx > 0 and best["tag"] == "a" and not result.links:
                mp_links = _extract_revealed_multipart_links(candidates, best)
                if mp_links:
                    result.links = mp_links
                    telemetry_bus.record(
                        level="INFO",
                        subsystem="engine:button_follower",
                        message=f"[FOLLOW_MULTIPART_REVEALED] captured {len(mp_links)} sequential archive parts",
                        context={"page": active_page.url, "step": step_idx, "parts": len(mp_links)},
                        tier="engine",
                    )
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
                    result.links = list(dict.fromkeys(
                        c["href"] for c in candidates if c.get("visible") and not c.get("behind") and c["href"] not in other_pages
                        and match_dedicated_plugin(plugins, c["href"]) == provider))
                    result.hops.append(Step(active_page.url, href, f"plugin_handoff:{provider}"))
                    telemetry_bus.record(level="INFO", subsystem="engine:button_follower",
                                         message="[FOLLOW_LINK_HANDOFF]",
                                         context={"plugin_provider": provider, "step": step_idx}, tier="engine")
                    break
            trigger_sig = _trigger_signature(best)
            if hint_used and not urllib.parse.urlsplit(href).fragment:
                hinted_page, other_pages = page_key, _other_pages(candidates, active_page.url) - {href}
            tried.add(best["_key"])
            page_triggers.add(trigger_sig)
            before = active_page.url
            last_click_page_key = page_key
            last_click_cands = candidates
            last_click_best = best
            last_click_hint_used = hint_used or (is_popunder_retry and last_click_hint_used)
            blocked_before = popups_blocked_count
            last_click_blocked_before = blocked_before
            popup_blocked_event.clear()
            advert_pressed = announced_here = cleared = False
            passed.clear()
            pressed = True
            if not hint_used and not is_popunder_retry and any(r["reason"].startswith("outscored") for r in rejected):
                if before not in backtrack_stack:
                    if len(backtrack_stack) >= MAX_BACKTRACK_BRANCHES:
                        backtrack_stack.pop(0)
                    backtrack_stack.append(before)
            initial_sig = await _get_dom_signature(active_page)
            before_probe: dict[str, Any] | None = None
            try:
                raw_bp = await active_page.evaluate(CLICK_PROBE_INSTALL_JS)
                if isinstance(raw_bp, dict):
                    before_probe = raw_bp
            except Exception:
                before_probe = None
            last_click_probe = before_probe or {"url": before}
            # Race 5 signals: page load, file capture, legitimate popup, DOM settle, or blocked popunder.
            loaded = asyncio.ensure_future(active_page.wait_for_event("load", timeout=10_000))
            got_file = asyncio.ensure_future(found_event.wait())
            got_popup = asyncio.ensure_future(popup_event.wait())
            dom_settled = asyncio.ensure_future(_wait_dom_settle(active_page, before, initial_sig, timeout=10.0))
            got_popup_blocked = asyncio.ensure_future(popup_blocked_event.wait())
            try:
                if on_before_click is not None:
                    on_before_click()
                page_host = ElementScorer.extract_host(active_page.url)
                form_host = ""
                advert_pressed = (best.get("frame_index", -1) < 0 and not best.get("in_shadow")
                                  and await advert_over(active_page, active_page.locator(f'[data-tm-candidate="{best["index"]}"]')))
                # A file host's own download button often opens an advert tab first and submits only when pressed again.
                if best["tag"] != "a" and download_form(await _capture_trace_html(active_page), active_page.url):
                    advert_pressed, form_host = True, page_host
                if advert_pressed and page_host in boxes_block:  # here they keep every press out, so clear the way at once
                    advert_pressed = not await advert_over(active_page, active_page.locator(f'[data-tm-candidate="{best["index"]}"]'), disable=True)
                    adverts_due.append(time.monotonic() + ADVERT_TAB_WAIT)
                elif not advert_pressed and await _expect_announced_advert(active_page, page_key):
                    announced_here = True
                elif advert_pressed:
                    adverts_due[:] = [*(due for due in adverts_due if due > time.monotonic()), time.monotonic() + ADVERT_TAB_WAIT]
                # A covered control is tried again below, once whatever lies over it is gone.
                await _click_candidate(active_page, best, timeout=5000 if is_popunder_retry and not advert_pressed else 2000)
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
                over = next((line.strip(" -") for line in str(exc).splitlines() if "intercepts pointer events" in line), "")
                telemetry_bus.record(level="WARN", subsystem="engine:button_follower", message="[FOLLOW_CLICK_FAILED]",
                                     context={"page": before, "control": best["text"][:60], "error": error, "covered_by": over[:200]},
                                     tier="engine")
                if announced_here:
                    announced[page_key] += 1
                    adverts_due.pop()
                if advert_pressed:  # it never landed, so it opened nothing
                    advert_pressed = False
                    adverts_due.pop()
                    if is_popunder_retry:  # blocked twice: here the box itself keeps the press out, not a notice above it
                        boxes_block.add(page_host)
                        cleared = True
                        await advert_over(active_page, active_page.locator(f'[data-tm-candidate="{best["index"]}"]'), disable=True)
            finally:
                for waiter in (loaded, got_file, got_popup, dom_settled, got_popup_blocked):
                    waiter.cancel()
                await asyncio.gather(loaded, got_file, got_popup, dom_settled, got_popup_blocked, return_exceptions=True)
            if pending_popups:
                opener = active_page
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
            post_provider, handoff_url = (None, "") if found else _handoff(active_page)
            after_probe: dict[str, Any] | None = None
            if not found and hasattr(active_page, "evaluate"):
                try:
                    raw_ap = await active_page.evaluate(CLICK_PROBE_INSTALL_JS)
                    if isinstance(raw_ap, dict):
                        after_probe = raw_ap
                except Exception:
                    after_probe = None
            click_effect = classify_click_effect(
                before_probe=last_click_probe,
                after_probe=after_probe or {"url": active_page.url},
                before_candidates=candidates,
                after_candidates=candidates if urllib.parse.urldefrag(active_page.url).url == page_key else [],
                key_fn=_control_key,
                download_captured=bool(found),
                popup_blocked_only=(
                    not found
                    and not switched_from_popup
                    and popups_blocked_count > blocked_before
                    and urllib.parse.urldefrag(active_page.url).url == page_key
                ),
            )
            telemetry_bus.record(
                level="DEBUG",
                subsystem="engine:button_follower",
                message=f"[FOLLOW_CLICK_EFFECT] {click_effect.kind}: {click_effect.detail}",
                context={
                    "page": before,
                    "after_url": active_page.url,
                    "control": best["text"][:60],
                    "effect": click_effect.kind,
                    "detail": click_effect.detail,
                    "mutations": int((after_probe or {}).get("n") or 0) - int((last_click_probe or {}).get("n") or 0),
                },
                tier="engine",
            )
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
            advert_key = next((key for n in (1, 2) if (key := (f"{page_key}#advert{n}", trigger_sig)) not in popunder_retried), None)
            if advert_pressed and advert_key and not found and active_page.url == before:
                popunder_retried.add(advert_key)
                pending_popunder_retry = (page_key, dict(best))
            covered_key = (page_key + "#covered", trigger_sig)
            if error and not found and active_page.url == before and covered_key not in popunder_retried:
                popunder_retried.add(covered_key)
                pending_popunder_retry = (page_key, dict(best))
            cleared_key = (page_key + "#cleared", trigger_sig)
            if cleared and not found and cleared_key not in popunder_retried:
                popunder_retried.add(cleared_key)
                pending_popunder_retry = (page_key, dict(best))
            if (
                not found
                and not pending_popups
                and popups_blocked_count > blocked_before
                and urllib.parse.urldefrag(active_page.url).url == page_key
                and (_is_download_like_control(best) or last_click_hint_used)
                and step_idx + 1 < max_steps
                and _press_past_advert(page_key, best, popups_blocked_count - blocked_before,
                                       changed=await _get_dom_signature(active_page) != initial_sig)
            ):
                pending_popunder_retry = (page_key, dict(best))
            if not found:
                if post_provider:
                    result.plugin_provider = post_provider
                    result.final_url = handoff_url
                    result.hops.append(Step(active_page.url, handoff_url, f"plugin_handoff:{post_provider}"))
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
