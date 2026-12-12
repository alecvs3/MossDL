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

import asyncio
import hashlib
import json
import re
import time
import urllib.parse
from dataclasses import asdict, dataclass, field
from typing import Any

from .dom_cleaner import CleanedElement
from .element_scorer import ElementScorer, _SOCIAL_FOLLOW_RE
from .explore_intent import free_download_button
from .explore_mirror_rows import is_declared_file_step
from .explore_session import match_dedicated_plugin
from .shortlinks import _is_resource_candidate
from .shortlink_resolver import _SOCIAL_MEDIA_HOSTS, is_download_step, is_navigation_noise
from .page_state_detector import is_monetized_gate_host
from .telemetry import telemetry_bus
from .reliability import has_html_prefix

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
    r"\.(?:zip|rar|7z|tar|gz|tgz|bz2|xz|iso|img|bin|exe|msi|dmg|pkg|apk|ipa|deb|rpm|"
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
_MAX_JSON_INSPECT_BYTES = 65_536

_CANDIDATES = """() => {
  const SEL = 'a[href], button, input[type=submit], input[type=button], [role=button], [onclick]';
  const out = [];
  let index = 0;
  let nextFrameIdx = 0;
  const seen = new Set();
  const visit = (root, frameIndex, inShadow) => {
    if (!root) return;
    const win = (root.ownerDocument || root).defaultView || window;
    const els = root === document ? document.querySelectorAll(SEL) : root.querySelectorAll(SEL);
    for (const el of els) {
      if (seen.has(el)) continue;
      seen.add(el);
      const r = el.getBoundingClientRect();
      const st = win.getComputedStyle(el);
      el.setAttribute('data-tm-candidate', String(index));
      out.push({
        index: index++, tag: el.tagName.toLowerCase(),
        text: (el.innerText || el.value || el.getAttribute('aria-label') || el.title || '').trim().slice(0, 120),
        href: el.href || '', id: el.id || '', classes: [...el.classList],
        dom_region: el.closest('footer,nav,aside,header')?.tagName.toLowerCase() || '',
        link_key: el.getAttribute('data-link-key') || '',
        disabled: !!el.disabled || el.getAttribute('aria-disabled') === 'true',
        visible: r.width > 2 && r.height > 2 && st.visibility !== 'hidden' && st.display !== 'none' && parseFloat(st.opacity || '1') > 0.1,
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
          const doc = node.contentDocument;
          if (doc) visit(doc, fIdx, false);
        } catch (_) {}
      }
    }
  };
  visit(document, -1, false);
  return out;
}"""

_CLICK_CANDIDATE_JS = """(idx) => {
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
  const el = findEl(document);
  if (!el) return false;
  if (el.tagName && el.tagName.toLowerCase() === 'a' && el.href && el.target === '_blank') {
    el.target = '_self';
  }
  el.click();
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
  const scan = (root, inShadow) => {
    if (!root) return false;
    const win = (root.ownerDocument || root).defaultView || window;
    if (inShadow) {
      const turnstile = root.querySelector('.cf-turnstile, [data-sitekey], input[name="cf-turnstile-response"]');
      if (turnstile) {
        const hostEl = root.host || turnstile;
        if (isVisible(hostEl, win) || isVisible(turnstile, win)) return true;
      }
      for (const frame of root.querySelectorAll('iframe')) {
        const src = frame.getAttribute('src') || '';
        if (CAPTCHA_HOSTS.some(h => src.includes(h)) && isVisible(frame, win)) return true;
      }
    }
    for (const node of root.querySelectorAll('*')) {
      if (node.shadowRoot && scan(node.shadowRoot, true)) return true;
    }
    return false;
  };
  return scan(document, false);
}"""

_DOM_SIGNATURE_JS = """() => {
  const SEL = 'a[href], button, input[type=submit], input[type=button], [role=button], [onclick]';
  let total = 0;
  let enabled = 0;
  let realHrefs = 0;
  const sample = [];
  const visit = (root) => {
    if (!root) return;
    for (const el of root.querySelectorAll(SEL)) {
      total++;
      const dis = !!el.disabled || el.getAttribute('aria-disabled') === 'true';
      if (!dis) enabled++;
      const h = el.getAttribute('href') || '';
      if (h && h !== '#' && !h.toLowerCase().startsWith('javascript:')) realHrefs++;
      if (sample.length < 25) {
        sample.push((el.tagName || '') + ':' + (dis ? '0' : '1') + ':' + h.slice(0, 40) + ':' + (el.innerText || el.value || '').trim().slice(0, 20));
      }
    }
    for (const node of root.querySelectorAll('*')) {
      if (node.shadowRoot) visit(node.shadowRoot);
    }
  };
  visit(document);
  return total + '|' + enabled + '|' + realHrefs + '|' + sample.join(';');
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

    def to_dict(self) -> dict[str, Any]:
        out = asdict(self)
        # Same hop shape as the shortlink resolver, so Explore draws both alike.
        for number, hop in enumerate(out["hops"], 1):
            hop["hop_number"] = number
            hop["status"] = "captcha" if hop["captcha_encountered"] else "error" if hop["error"] else "ok"
        return out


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
    hint_text = re.sub(r"\s+", " ", str(hint.get("text") or "")).strip().lower()
    hint_tag = str(hint.get("tag") or "").strip().lower()
    hint_classes = {str(c).strip() for c in (hint.get("classes") or []) if str(c).strip()}

    eligible = [
        c for c in candidates
        if c.get("visible") and not c.get("disabled")
        and f"{c['href']}|{c['text']}" not in tried
        and not (c["href"] and c["href"] in blocked)
    ]
    if hint.get("link_key"):
        eligible = [c for c in eligible if c.get("link_key") == hint["link_key"]]
    if hint.get("href"):
        eligible = [c for c in eligible if c["href"] == hint["href"]]
        if len(eligible) == 1:
            cand = eligible[0]
            cand["_key"] = f"{cand['href']}|{cand['text']}"
            return cand
    if hint_id:
        for cand in eligible:
            if cand.get("id") == hint_id:
                cand["_key"] = f"{cand['href']}|{cand['text']}"
                return cand
    if not hint_text:
        return None

    best_match: dict[str, Any] | None = None
    best_rank = (-1, -1)
    for cand in eligible:
        cand_text = re.sub(r"\s+", " ", str(cand.get("text") or "")).strip().lower()
        if cand_text != hint_text:
            continue
        tag_ok = 1 if (hint_tag and cand.get("tag") == hint_tag) else 0
        class_overlap = len(hint_classes.intersection(cand.get("classes") or []))
        rank = (tag_ok, class_overlap)
        if rank > best_rank:
            best_rank = rank
            best_match = cand
        elif rank == best_rank and best_match is not None and cand["href"] != best_match["href"]:
            best_match = None
    if best_match is not None:
        best_match["_key"] = f"{best_match['href']}|{best_match['text']}"
    return best_match


def pick(candidates: list[dict[str, Any]], page_url: str, tried: set[str], blocked: set[str]) -> tuple[dict | None, list[dict]]:
    """The best candidate to click, and every other one with why it was passed over."""
    eligible = []
    rejected = []
    for cand in candidates:
        label = cand["text"] or cand["href"] or cand["id"] or cand["tag"]
        key = f"{cand['href']}|{cand['text']}"
        if not cand["visible"]:
            reason = "hidden"
        elif cand.get("disabled"):
            reason = "disabled"
        elif re.search(r"/(?:tag|category|author)/", urllib.parse.urlsplit(cand["href"]).path, re.I):
            reason = "taxonomy navigation"
        elif key in tried:
            reason = "already clicked"
        elif cand["href"] and cand["href"] in blocked:
            reason = "ad (filter lists)"
        elif _is_social_candidate(cand):
            reason = "social/community link"
        elif cand.get("dom_region") in {"aside", "header", "footer"} and not cand["href"] and (
            free_download_button(cand["tag"], cand["text"], cand["classes"])
            or (
                cand["tag"] in {"button", "input"}
                and not {"locked", "disabled", "premium"}.intersection(cand.get("classes") or [])
                and any("download" in c.lower() for c in (cand.get("classes") or []))
                and _STEP_WORDS.search(cand["text"])
            )
        ):
            eligible.append(cand)
            continue
        elif cand.get("dom_region") in {"nav", "footer", "aside", "header"}:
            reason = "page navigation"
        else:
            eligible.append(cand)
            continue
        rejected.append({"text": label[:60], "url": cand["href"], "reason": reason})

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
            if score >= MIN_SCORE:
                choices.append((score, cand))
                continue
            reason = f"score {score} below {MIN_SCORE}"
        rejected.append({"text": (text or href)[:60], "url": href, "reason": reason})

    best = None
    if choices:
        choices.sort(key=lambda pair: (pair[0], pair[1]["area"]), reverse=True)
        top, best = choices[0]
        best["_key"] = f"{best['href']}|{best['text']}"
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


def _is_download_like_control(cand: dict[str, Any]) -> bool:
    text = (cand.get("text") or "").strip()
    if text and (_STEP_WORDS.search(text) or "download" in text.lower()):
        return True
    ident = f"{cand.get('id') or ''} {' '.join(cand.get('classes') or [])}".lower()
    return "download" in ident


def _candidates_fingerprint(candidates: list[dict[str, Any]]) -> str:
    """Stable hash of visible candidates on the page for loop detection."""
    parts: list[str] = []
    for c in candidates:
        if not c.get("visible"):
            continue
        parts.append(
            f"{c.get('tag','')}|{c.get('text','')[:40]}|{c.get('href','')[:80]}|"
            f"{int(bool(c.get('disabled')))}|{c.get('frame_index', -1)}|{int(bool(c.get('in_shadow')))}"
        )
    parts.sort()
    raw = "\n".join(parts[:60]).encode("utf-8", errors="ignore")
    return hashlib.sha1(raw).hexdigest()[:16]


async def _safe_candidates(page: Any) -> list[dict[str, Any]]:
    try:
        res = await page.evaluate(_CANDIDATES)
        return res if isinstance(res, list) else []
    except Exception:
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
    """Return True when a visible CAPTCHA iframe or shadow-DOM Turnstile widget is present."""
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
        shadow_hit = await page.evaluate(_SHADOW_CAPTCHA_JS)
        if shadow_hit is True:
            if result is not None:
                result.captcha_evidence = "shadow_widget"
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

    initial_cands = await _safe_candidates(page)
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

    effective_wait = max_wait if wait_kind == "countdown" else min(max_wait, _AUTOSTART_MAX_WAIT)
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


async def _probe(page: Any, request: Any) -> str | None:
    """Ask for one byte of a GET navigation, with the browser's cookies: a file
    answers with file headers. The browser is never handed the file itself."""
    from . import http_client
    cookies = await page.context.cookies(request.url)
    headers = {k: v for k, v in request.headers.items() if k.lower() not in {"range", "cookie"}}
    if cookies:
        headers["Cookie"] = "; ".join(f"{c['name']}={c['value']}" for c in cookies)
    headers["Range"] = "bytes=0-511"

    def inspect_response() -> str | None:
        response = http_client.request("GET", request.url, headers=headers, timeout=20, stream=True)
        try:
            if 200 <= response.status < 300:
                name = is_file_response({k.lower(): v for k, v in response.headers.items()})
                if name is not None and not has_html_prefix(response.read(512)):
                    return name
            return None
        finally:
            response.close()

    return await asyncio.to_thread(inspect_response)


async def follow(
    page: Any,
    start_url: str,
    blocker: Any = None,
    *,
    max_steps: int = MAX_STEPS,
    button_hint: dict[str, Any] | None = None,
    plugins: Any = None,
) -> FollowResult:
    """Click through from `start_url` until a navigation, download event, popup, or XHR leads to a file."""
    from .browser_solver import hide_ads, list_verdicts

    result = FollowResult(start_url=start_url)
    found: dict[str, Any] = {}
    found_event = asyncio.Event()
    popup_event = asyncio.Event()
    pending_popups: list[Any] = []
    attached_page_ids: set[int] = set()
    cleanups: list[tuple[Any, str, Any]] = []
    bg_tasks: set[asyncio.Task[Any]] = set()
    active_page = page
    started = False

    def _spawn(coro: Any) -> None:
        task = asyncio.ensure_future(coro)
        bg_tasks.add(task)
        task.add_done_callback(bg_tasks.discard)

    def _record_found(url: str, filename: str | None = None, *, channel: str, method: str = "GET") -> None:
        if found_event.is_set() or not url:
            return
        if _is_resource_candidate(url, start_url):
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
            request = route.request
            if await blocked_request(request):
                await route.abort("blockedbyclient")
                return
            if started and request.is_navigation_request() and request.frame == target_page.main_frame:
                if request.method == "GET":
                    name = await _probe(target_page, request)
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
        if new_page is active_page:
            return
        if (not getattr(new_page, "url", "") or new_page.url == "about:blank") and hasattr(new_page, "wait_for_load_state"):
            try:
                await new_page.wait_for_load_state("domcontentloaded", timeout=2000)
            except Exception:
                pass
        popup_url = getattr(new_page, "url", "") or ""
        if blocker is not None and popup_url:
            try:
                blocked_set = await asyncio.to_thread(blocker.blocked_urls, [popup_url])
            except Exception:
                blocked_set = set()
            if popup_url in blocked_set:
                telemetry_bus.record(
                    level="INFO",
                    subsystem="engine:button_follower",
                    message=f"[FOLLOW_POPUP_BLOCKED] {popup_url}",
                    context={"popup_url": popup_url},
                    tier="engine",
                )
                try:
                    await new_page.close()
                except Exception:
                    pass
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
        await active_page.goto(start_url, wait_until="domcontentloaded")
        started = True
        attempts: dict[str, set[str]] = {}
        visited: set[str] = set()
        visited_states: set[tuple[str, str]] = set()
        backtrack_stack: list[str] = []
        just_backtracked = False

        for step_idx in range(max_steps):
            if found:
                break
            matched_provider = match_dedicated_plugin(plugins, active_page.url)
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
                result.error = "Open this link in your browser to complete the ad step."
                result.hops.append(Step(active_page.url, active_page.url, "monetized_ad_gate"))
                telemetry_bus.record(level="INFO", subsystem="engine:button_follower",
                                     message="[FOLLOW_MANUAL_GATE]", context={"step": step_idx}, tier="engine")
                break
            if await _has_captcha(active_page, result=result):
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
            await _wait_countdown(active_page, found_event=found_event)
            if found:
                break
            candidates = await active_page.evaluate(_CANDIDATES)
            if (step_idx == 0 and button_hint and button_hint.get("tag") == "button"
                    and button_hint.get("text") and hasattr(active_page, "get_by_role")
                    and not _match_hint(candidates, button_hint, set(), set())):
                # Hydration can replace a placeholder after DOMContentLoaded.
                # Re-read the live candidates and apply all click filters below.
                try:
                    locator = active_page.get_by_role("button", name=button_hint["text"], exact=True)
                    await locator.first.wait_for(state="visible", timeout=5000)
                    candidates = await active_page.evaluate(_CANDIDATES)
                except Exception as exc:
                    telemetry_bus.record(level="DEBUG", subsystem="engine:button_follower",
                                         message="[FOLLOW_HINT_WAIT_FAILED]",
                                         context={"error": type(exc).__name__}, tier="engine")
            page_key = urllib.parse.urldefrag(active_page.url).url
            dom_fp = _candidates_fingerprint(candidates)
            state_key = (page_key, dom_fp)
            if not just_backtracked and state_key in visited_states:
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
                        result.hops.append(Step(active_page.url, previous, "backtrack (loop detected)"))
                        await active_page.goto(previous, wait_until="domcontentloaded")
                        just_backtracked = True
                        continue
                else:
                    result.error = "loop detected with no remaining alternatives"
                    break
            just_backtracked = False
            visited.add(page_key)
            visited_states.add(state_key)
            tried = attempts.setdefault(page_key, set())
            hrefs = [c["href"] for c in candidates if c["href"]]
            blocked = await asyncio.to_thread(blocker.blocked_urls, hrefs) if blocker is not None and hrefs else set()
            hint_used = False
            best: dict[str, Any] | None = None
            rejected: list[dict[str, Any]] = []
            if step_idx == 0 and button_hint:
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
                        context={"page": active_page.url, "hint": button_hint, "candidates": len(candidates)},
                        tier="engine",
                    )
                    result.error = "The selected control changed. Refresh Explore and select it again."
                    break
            if best is None:
                for cand in candidates:
                    href = cand["href"]
                    if href and urllib.parse.urldefrag(href).url in visited and urllib.parse.urldefrag(href).url != page_key:
                        tried.add(f"{href}|{cand['text']}")
                best, rejected = pick(candidates, active_page.url, tried, blocked)
            result.rejected.extend(r | {"page": active_page.url} for r in rejected[:40])
            telemetry_bus.record(level="INFO", subsystem="engine:button_follower",
                                 message=f"[FOLLOW_STEP] {active_page.url} -> {best['text'][:40] if best else 'nothing to click'}",
                                 context={"page": active_page.url, "chosen": best and best["text"], "hint_used": hint_used,
                                          "candidates": len(candidates), "rejected": rejected[:20]}, tier="engine")
            if best is None:
                if step_idx > 0 and not found_event.is_set():
                    # Many sites trigger the file via a short post-click setTimeout
                    # (e.g. "If your download does not start automatically, click here")
                    # after hiding the clicked button.
                    try:
                        await asyncio.wait_for(found_event.wait(), timeout=4.0)
                    except asyncio.TimeoutError:
                        pass
                    if found:
                        break
                if backtrack_stack:
                    previous = backtrack_stack.pop()
                    result.hops.append(Step(active_page.url, previous, "return to remaining candidates"))
                    await active_page.goto(previous, wait_until="domcontentloaded")
                    just_backtracked = True
                    continue
                result.error = "no download button left on the page"
                break
            # After the selected control opens a mirror chooser, a dedicated
            # provider can take the resolved link without racing a popup.
            href = best["href"]
            if step_idx and best["tag"] == "a" and href.startswith(("https://", "http://")):
                provider = match_dedicated_plugin(plugins, href)
                if provider:
                    result.plugin_provider = provider
                    result.final_url = href
                    result.hops.append(Step(active_page.url, href, f"plugin_handoff:{provider}"))
                    telemetry_bus.record(level="INFO", subsystem="engine:button_follower",
                                         message="[FOLLOW_LINK_HANDOFF]",
                                         context={"plugin_provider": provider, "step": step_idx}, tier="engine")
                    break
            tried.add(best["_key"])
            before = active_page.url
            if not hint_used and any(r["reason"].startswith("outscored") for r in rejected):
                if before not in backtrack_stack:
                    if len(backtrack_stack) >= MAX_BACKTRACK_BRANCHES:
                        backtrack_stack.pop(0)
                    backtrack_stack.append(before)
            initial_sig = await _get_dom_signature(active_page)
            # Race 4 signals: page load, file capture (any channel), legitimate popup, or DOM settle.
            loaded = asyncio.ensure_future(active_page.wait_for_event("load", timeout=10_000))
            got_file = asyncio.ensure_future(found_event.wait())
            got_popup = asyncio.ensure_future(popup_event.wait())
            dom_settled = asyncio.ensure_future(_wait_dom_settle(active_page, before, initial_sig, timeout=10.0))
            try:
                await _click_candidate(active_page, best)
                await asyncio.wait({loaded, got_file, got_popup, dom_settled}, timeout=11, return_when=asyncio.FIRST_COMPLETED)
                error = None
            except Exception as exc:
                error = str(exc).splitlines()[0][:160]
            finally:
                for waiter in (loaded, got_file, got_popup, dom_settled):
                    waiter.cancel()
                await asyncio.gather(loaded, got_file, got_popup, dom_settled, return_exceptions=True)
            if pending_popups:
                active_page = pending_popups.pop()
                if not pending_popups:
                    popup_event.clear()
            result.hops.append(Step(before, found.get("url") or active_page.url, f"clicked “{best['text'][:40] or 'button'}”", error=error))
            if not found:
                post_provider = match_dedicated_plugin(plugins, active_page.url)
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
    if not result.direct_url and not result.plugin_provider and not result.error and not result.captcha:
        result.error = f"no file after {max_steps} steps"
    return result
