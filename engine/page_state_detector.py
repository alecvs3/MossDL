"""Authoritative bot-protection, WAF, CAPTCHA, and waiting/countdown page detector."""

from __future__ import annotations

import re
from urllib.parse import urlsplit
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Any

from .element_scorer import ElementScorer
from .explore_login import login_evidence
from .telemetry import telemetry_bus

# These intermediary services require user interaction even when the
# initial response is an empty JS shell. Match DNS labels, never URL text.
_MONETIZED_HOSTS = (
    "linkvertise.com", "direct-link.net", "link-hub.net", "link-target.net",
    "link-center.net", "lootlabs.gg", "loot-link.com", "bstlar.com", "ouo.io",
    "cuty.io", "cuttty.com",
)


def is_monetized_gate_host(url: str) -> bool:
    host = ElementScorer.extract_host(url).rstrip(".")
    return any(host == domain or host.endswith("." + domain) for domain in _MONETIZED_HOSTS)


_TRUSTED_NON_MONETIZER_HOSTS = (
    "github.com", "gitlab.com", "sourceforge.net", "archive.org", "modrinth.com",
    "curseforge.com", "nexusmods.com", "itch.io", "huggingface.co", "pypi.org",
    "npmjs.com", "crates.io", "debian.org", "ubuntu.com", "kernel.org",
)
_DIRECT_FILE_EXT_RE = re.compile(
    r"\.(?:zip|rar|7z|tar|gz|tgz|bz2|xz|iso|img|bin|exe|msi|dmg|pkg|apk|ipa|deb|rpm|"
    r"mkv|mp4|webm|avi|mov|mp3|flac|wav|pdf|epub|torrent)(?:$|[?#])",
    re.I,
)
_VISIBLE_FILENAME_RE = re.compile(
    r"\b[\w.-]{2,80}\.(?:zip|rar|7z|mkv|mp4|iso|img|exe|msi|dmg|apk|bin|tar\.gz)\b",
    re.I,
)
_VISIBLE_FILESIZE_RE = re.compile(r"\b\d+(?:[.,]\d+)?\s*(?:MB|GB|TB|MiB|GiB|TiB)\b", re.I)
_ENABLED_DL_CTA_RE = re.compile(
    r"\b(?:free\s+download|slow\s+download|direct\s+download|start\s+download|"
    r"download\s+now|download\s+file|get\s+file|regular\s+download)\b",
    re.I,
)
_PUBLISHER_MONETIZER_RE = re.compile(
    r"\b(?:payout\s+rates?|payment\s+rates?|cpm\s+rates?|earn\s+money|"
    r"monetize\s+(?:your\s+)?links?|shrink\s+(?:and|&)\s+earn|publisher\s+rates?)\b",
    re.I,
)
_ADS_FOR_ACCESS_RE = re.compile(
    r"\b(?:free\s+access\s+with\s+ads|continue\s+with\s+ads|watch\s+ads(?:\s+and\s+complete)?|"
    r"discover\s+interesting\s+articles|complete\s+(?:the\s+)?(?:ads?|tasks?|steps?)\s+to\s+(?:continue|unlock)|"
    r"disable\s+(?:your\s+)?ad[- ]?block(?:er)?\s+to\s+continue)\b",
    re.I,
)
_AD_SCRIPT_DISABLED_SUBMIT_RE = re.compile(
    r"<button\b[^>]*\b(?:aria-disabled\s*=\s*[\"']true[\"']|disabled\b)[^>]*>"
    r"[\s\S]{0,240}?(?:loading|please\s+wait|checking)",
    re.I,
)
_AD_WAIT_ATTR_RE = re.compile(r"\bdata-(?:wait-for|held-by|claimed-by)\s*=", re.I)
_OPAQUE_SHORT_SLUG_RE = re.compile(r"^/[A-Za-z0-9_-]{3,16}/?$")


def monetized_gate_features(
    url: str,
    html: str = "",
    *,
    candidates: list[dict[str, Any]] | None = None,
    blocked_ads: int = 0,
    popups_blocked: int = 0,
    plugin_matched: bool = False,
) -> dict[str, Any]:
    """Extract interpretable structural features for monetized ad-wall detection (also reusable for GBDT training)."""
    host = ElementScorer.extract_host(url).rstrip(".") if url else ""
    path = urlsplit(url).path if url else ""
    sample = (html or "")[:65536]
    cand_list = candidates or []

    known_host = is_monetized_gate_host(url)
    trusted_host = any(host == d or host.endswith("." + d) for d in _TRUSTED_NON_MONETIZER_HOSTS)
    direct_file_candidate = any(
        _DIRECT_FILE_EXT_RE.search(str(c.get("href") or ""))
        for c in cand_list
    )
    enabled_download_cta = any(
        c.get("visible", True)
        and not c.get("disabled", False)
        and _ENABLED_DL_CTA_RE.search(str(c.get("text") or ""))
        for c in cand_list
    )
    # Strip <script>/<style> noise before checking file metadata or copy
    text_sample = re.sub(r"<(?:script|style)\b[\s\S]*?</(?:script|style)>", " ", sample, flags=re.I)
    file_metadata_present = bool(_VISIBLE_FILENAME_RE.search(text_sample) and _VISIBLE_FILESIZE_RE.search(text_sample))

    publisher_chrome = bool(_PUBLISHER_MONETIZER_RE.search(text_sample))
    ads_for_access = bool(_ADS_FOR_ACCESS_RE.search(text_sample))
    ad_script_disabled_submit = bool(
        _AD_SCRIPT_DISABLED_SUBMIT_RE.search(sample)
        or (_AD_WAIT_ATTR_RE.search(sample) and "aria-disabled" in sample.lower())
        or any(
            c.get("visible", True)
            and c.get("disabled", False)
            and c.get("tag") == "button"
            and re.search(r"\b(?:loading|please\s+wait)\b", str(c.get("text") or ""), re.I)
            for c in cand_list
        )
    )
    opaque_short_slug = bool(path and _OPAQUE_SHORT_SLUG_RE.match(path) and "." not in path)
    high_ad_pressure = blocked_ads >= 5 or popups_blocked >= 2

    return {
        "known_host": known_host,
        "plugin_matched": plugin_matched,
        "trusted_host": trusted_host,
        "direct_file_candidate": direct_file_candidate,
        "enabled_download_cta": enabled_download_cta,
        "file_metadata_present": file_metadata_present,
        "publisher_chrome": publisher_chrome,
        "ads_for_access": ads_for_access,
        "ad_script_disabled_submit": ad_script_disabled_submit,
        "opaque_short_slug": opaque_short_slug,
        "high_ad_pressure": high_ad_pressure,
        "blocked_ads": int(blocked_ads),
        "popups_blocked": int(popups_blocked),
    }


def classify_monetized_gate(
    url: str,
    html: str = "",
    *,
    candidates: list[dict[str, Any]] | None = None,
    blocked_ads: int = 0,
    popups_blocked: int = 0,
    plugin_matched: bool = False,
) -> dict[str, Any]:
    """High-precision, domain-agnostic monetized ad-gate classifier with hard anti-false-positive vetoes."""
    feats = monetized_gate_features(
        url,
        html,
        candidates=candidates,
        blocked_ads=blocked_ads,
        popups_blocked=popups_blocked,
        plugin_matched=plugin_matched,
    )
    # Hard vetoes: never misclassify a real file download or supported filehoster.
    if feats["plugin_matched"]:
        return {"is_monetized_gate": False, "score": 0, "families": 0, "vetoed_by": "plugin_matched", "features": feats}
    if feats["direct_file_candidate"]:
        return {"is_monetized_gate": False, "score": 0, "families": 0, "vetoed_by": "direct_file_candidate", "features": feats}
    if feats["known_host"]:
        return {"is_monetized_gate": True, "score": 6, "families": 3, "vetoed_by": None, "features": feats}
    if feats["trusted_host"]:
        return {"is_monetized_gate": False, "score": 0, "families": 0, "vetoed_by": "trusted_host", "features": feats}
    if feats["enabled_download_cta"]:
        return {"is_monetized_gate": False, "score": 0, "families": 0, "vetoed_by": "enabled_download_cta", "features": feats}
    if feats["file_metadata_present"]:
        return {"is_monetized_gate": False, "score": 0, "families": 0, "vetoed_by": "file_metadata_present", "features": feats}

    score = 0
    families = 0
    if feats["publisher_chrome"]:
        score += 2
        families += 1
    if feats["ads_for_access"]:
        score += 2
        families += 1
    c_score = (
        int(feats["ad_script_disabled_submit"])
        + int(feats["opaque_short_slug"])
        + int(feats["high_ad_pressure"])
    )
    if c_score > 0:
        score += c_score
        families += 1

    # Require >= 2 independent evidence families AND score >= 4 for unknown hosts.
    is_gate = families >= 2 and score >= 4
    return {
        "is_monetized_gate": is_gate,
        "score": score,
        "families": families,
        "vetoed_by": None,
        "features": feats,
    }


_BLOCK_STATUSES = frozenset({401, 403, 429, 503})
_ARCHIVE_EXTS = (".zip", ".rar", ".7z", ".exe", ".msi", ".jar", ".scs", ".apk", ".dmg", ".iso")

NON_BLOCKING_ESCALATION_SIGNALS: frozenset[str] = frozenset({
    "spa_empty_shell",
    "countdown_timer",
    "challenge_form_only",
    "js_download_card",
    "meta_refresh_wait",
    "js_countdown_unlock",
    "countdown_dom_attr",
    "disabled_download_wait",
})

# A background JS diagnostic or CSS selector alone is not an access gate.
TURNSTILE_WIDGET = re.compile(
    r"""<(?:div|span|section|form|input)\b[^>]*\bclass\s*=\s*["'][^"']*\bcf-turnstile\b"""
    r"""|<iframe\b[^>]*challenges\.cloudflare\.com|\bturnstile\.render\s*\(""", re.I,
)
_FORM = re.compile(r"<form\b([^>]*)>(.*?)</form>", re.I | re.S)
_SEARCH_FORM = re.compile(
    r"""\brole\s*=\s*["']?search\b|\baction\s*=\s*["'][^"']*\bsearch\b""", re.I)
_SEARCH_INPUT = re.compile(r"""<input\b[^>]*\btype\s*=\s*["']?search\b""", re.I)
_NON_GATE_FORM_HINT = re.compile(
    r"""\b(?:comment|reply|respond|newsletter|subscribe|contact|feedback|footer|sidebar|search)\b""",
    re.I,
)
_CHROME_CONTAINER_RE = re.compile(
    r"<(?:footer|aside|nav)\b[^>]*>[\s\S]*?</(?:footer|aside|nav)>",
    re.I,
)
_SUBSTANTIAL_CONTENT_RE = re.compile(
    r"<a\b[^>]*\bhref\s*=\s*[\"']https?://",
    re.I,
)


def without_search_forms(html: str) -> str:
    """Drop non-blocking embedded widget forms (search, comment, newsletter, footer/aside CAPTCHAs).

    H11 (Crawlee Apache-2.0): Embedded CAPTCHA/Turnstile widgets guarding a search bar,
    comment box, or footer newsletter on a real content page are not full-page access gates.
    Full-page interstitials (minimal body or top-level challenge form) are preserved intact.
    """
    if not html:
        return html
    low = html.lower()
    if "captcha" not in low and "cf-turnstile" not in low and "awswaf" not in low:
        return html
    has_rich_links = len(_SUBSTANTIAL_CONTENT_RE.findall(html[:40000])) >= 4

    def keep(match: re.Match[str]) -> str:
        attrs, body = match[1], match[2]
        has_widget = bool(re.search(r"cf-turnstile|h-captcha|g-recaptcha|challenges\.cloudflare\.com", body, re.I))
        if not has_widget:
            return match[0]
        if _SEARCH_FORM.search(attrs) or _SEARCH_INPUT.search(body):
            return ""
        if has_rich_links and (_NON_GATE_FORM_HINT.search(attrs) or _NON_GATE_FORM_HINT.search(body[:300])):
            return ""
        return match[0]

    cleaned = _FORM.sub(keep, html)
    if has_rich_links:
        cleaned = _CHROME_CONTAINER_RE.sub(
            lambda m: "" if re.search(r"cf-turnstile|h-captcha|g-recaptcha", m[0], re.I) else m[0],
            cleaned,
        )
    return cleaned


CLOUDFLARE_CHALLENGE = re.compile(
    r"just a moment\.\.\.|cf-browser-verification|attention required!\s*\|\s*cloudflare"
    r"|\bcf_chl_opt\b|/cdn-cgi/challenge-platform/[^\s\"']*/orchestrate/", re.I,
)

# (signal_name, waf_vendor_or_none, pattern)
_WAF_BODY_RULES: list[tuple[str, str | None, re.Pattern[str]]] = [
    ("cloudflare_challenge", "cloudflare", CLOUDFLARE_CHALLENGE),
    ("cloudflare_challenge", "cloudflare", TURNSTILE_WIDGET),
    ("ddos_guard", "ddos_guard", re.compile(r"ddos-guard|checking your browser before accessing", re.I)),
    ("sucuri_waf", "sucuri", re.compile(r"sucuri-cloudproxy|access denied\s*-\s*sucuri website firewall", re.I)),
    ("imperva_waf", "imperva", re.compile(r"_incapsula_resource|incapsula incident id", re.I)),
    ("aws_waf", "aws_waf", re.compile(r"aws-waf-captcha|\bawswaf\b", re.I)),
    ("datadome_challenge", "datadome", re.compile(r"geo\.captcha-delivery\.com|\bdatadome\b", re.I)),
    ("perimeterx_challenge", "perimeterx", re.compile(r"px-captcha|human security", re.I)),
    ("vercel_checkpoint", "vercel", re.compile(r"vercel security checkpoint", re.I)),
    ("fastly_checkpoint", "fastly", re.compile(r"\bfastly-error\b", re.I)),
    ("monetized_ad_gate", "linkvertise", re.compile(r"free access with ads|watch ads and complete captcha|continue with ads|linkvertise\.com/assets|discover interesting articles.*linkvertise", re.I | re.S)),
    ("pow_gate", "pow_gate", re.compile(r"\banubis\b|anubis_challenge|\bgoaway\b|making sure you['’]?re not a bot|proof of work", re.I)),
    ("captcha_gate", None, re.compile(r"are you a robot|confirm you['’]?re not a robot|verify you are human|prove your humanity|hcaptcha\.com/1/api\.js|g-recaptcha|(?:class|id|name)=[\"'][^\"'<>]*\bcutcaptcha|cutcaptcha\.net|arkoselabs\.com|funcaptcha", re.I)),
    ("reddit_block", "reddit", re.compile(r"whoa there, pardner|you've been blocked by network security|please wait a few minutes before you try again", re.I)),
    ("js_challenge_form", None, re.compile(r"document\.forms\[0\].{0,200}(?:onsubmit|submit\()", re.I | re.S)),
]

_CAPTCHA_BODY_RE = re.compile(
    r"hcaptcha\.com/1/api\.js|g-recaptcha|arkoselabs\.com|funcaptcha|"
    r"verify you are human|are you a robot|confirm you['’]?re not a robot|prove your humanity|(?:class|id|name)=[\"'][^\"'<>]*\bcutcaptcha|cutcaptcha\.net|"
    r"px-captcha|geo\.captcha-delivery\.com|aws-waf-captcha",
    re.I,
)


def login_required(html: str, url: str = "", title: str = "") -> bool:
    return bool(login_evidence(html, url, title))


_SPA_SHELL_RE = re.compile(r'(<div\s+id=["\'](?:root|app|__next|__nuxt|js-[a-z0-9_-]+)["\'][^>]*>\s*</div>|data-vue-|data-reactroot|<shreddit-app|window\.__INITIAL_STATE__)', re.I)
_JS_DOWNLOAD_CARD_RE = re.compile(r'(?:class=["\'][^"\']*(?:download-card|download-actions|verification-placeholder)[^"\']*["\']|<noscript[^>]*>[^<]*(?:javascript\s+required|enable\s+javascript)[^<]*</noscript>)', re.I)
_META_REFRESH_RE = re.compile(
    r'<meta\b[^>]*?(?:http-equiv=["\']?refresh["\']?[^>]*?content=["\']?\s*(\d+)(?:\s*;\s*url=([^"\'>]+))?|'
    r'content=["\']?\s*(\d+)(?:\s*;\s*url=([^"\'>]+))?[^>]*?http-equiv=["\']?refresh["\']?)',
    re.I,
)
_JS_STRING = r""""(?:[^"\\\n]|\\.)*"|'(?:[^'\\\n]|\\.)*'"""
# A script that is one document.write of string literals, and so always writes them.
_PLAIN_WRITE_RE = re.compile(
    rf"\s*(?:<!--\s*)?document\.write(?:ln)?\s*\(\s*((?:{_JS_STRING})(?:\s*\+\s*(?:{_JS_STRING}))*)\s*\)"
    r"\s*;?\s*(?:(?://\s*)?-->)?\s*"
)


class _LiveMetaParser(HTMLParser):
    """Collect the <meta> tags a browser with scripts on would act on."""

    # Text to such a browser, so a tag spelled inside one of these is not a tag.
    CDATA_CONTENT_ELEMENTS = ("script", "style", "noscript", "textarea", "title", "iframe", "noembed", "noframes", "xmp")

    def __init__(self) -> None:
        super().__init__()
        self.tags: list[str] = []
        self._templates = 0
        self._script: list[str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "template":
            self._templates += 1
        elif tag == "meta" and not self._templates:
            self.tags.append(self.get_starttag_text() or "")
        elif tag == "script" and not self._templates:
            values = dict(attrs)
            kind = (values.get("type") or "").strip().lower()
            if "src" not in values and (not kind or kind.endswith(("javascript", "ecmascript"))):
                self._script = []

    def handle_data(self, data: str) -> None:
        if self._script is not None:
            self._script.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "template":
            self._templates = max(0, self._templates - 1)
        elif tag == "script" and self._script is not None:
            written = _PLAIN_WRITE_RE.fullmatch("".join(self._script))
            self._script = None
            if written:
                text = "".join(part[1:-1] for part in re.findall(_JS_STRING, written[1]))
                self.tags.append(live_meta_tags(re.sub(r"\\(.)", r"\1", text)))


def live_meta_tags(html: str) -> str:
    """The page's working <meta> tags, for meta refresh searches.

    A refresh spelled in a script, comment, <noscript> or <template> does nothing.
    """
    if "refresh" not in html.lower():
        return ""
    parser = _LiveMetaParser()
    try:
        parser.feed(html)
    except AssertionError as exc:  # HTMLParser rejects some malformed declarations
        telemetry_bus.record(
            level="WARN",
            subsystem="engine:explore",
            message="[META_PARSE_FAILED] searching the raw page for a meta refresh instead",
            context={"error": str(exc)},
            tier="engine",
        )
        return html
    return "\n".join(parser.tags)


_JS_UNLOCK_RE = re.compile(r'\b(?:setTimeout|setInterval)\s*\((?:.{0,350}?)(?:location(?:\.href|\.replace|\.assign)?\s*[=(]|\.disabled\s*=\s*false|removeAttribute\s*\(\s*["\']disabled["\']|download)', re.I | re.S)
_JS_TIMER_MS_RE = re.compile(r'\bsetTimeout\s*\(.{0,350}?,\s*(\d{3,6})\s*\)', re.I | re.S)
_COUNTDOWN_DATA_RE = re.compile(r'\b(?:data-wait|data-seconds|data-countdown)\s*=\s*["\']?(\d{1,3})', re.I)
_COUNTDOWN_ID_RE = re.compile(r'\bid\s*=\s*["\']countdown["\']', re.I)
_DISABLED_DL_BTN_RE = re.compile(r'<button\b[^>]*\bdisabled\b[^>]*>[^<]{0,120}(?:wait|download|link)[^<]{0,120}</button>', re.I | re.S)

LIVE_UNLOCK_PROBE_JS: str = """() => {
  const dlRe = /\\b(download|get link|continue|proceed|free download|direct link|file)\\b/i;
  const cdRe = /(?:wait|please wait|redirecting|ready in|link in|unlock(?:ing)? in)[^\\d]{0,20}(\\d{1,3})\\s*(?:s|sec|second)/i;
  let countdownSeconds = null;
  const cdEl = document.querySelector('[data-wait],[data-seconds],[data-countdown],[id*="countdown" i],[class*="countdown" i]');
  if (cdEl) {
    const m = String(cdEl.getAttribute('data-wait') || cdEl.getAttribute('data-seconds') || cdEl.getAttribute('data-countdown') || cdEl.textContent || '').match(/(\\d{1,3})/);
    if (m) countdownSeconds = parseInt(m[1], 10);
  }
  if (countdownSeconds === null) {
    const m = ((document.body && document.body.innerText) || '').slice(0, 8000).match(cdRe);
    if (m) countdownSeconds = parseInt(m[1], 10);
  }
  const disabledButtons = [], enabledLinks = [];
  for (const el of document.querySelectorAll('button, input[type="submit"], input[type="button"], a[href]')) {
    const text = (el.innerText || el.value || el.getAttribute('aria-label') || '').trim().slice(0, 120);
    const href = el.tagName === 'A' ? (el.getAttribute('href') || '') : '';
    const disabled = Boolean(el.disabled || el.getAttribute('aria-disabled') === 'true' || /\\bdisabled\\b/i.test(el.className || ''));
    if (disabled && dlRe.test(text)) disabledButtons.push({ tag: el.tagName.toLowerCase(), id: el.id || '', text });
    else if (!disabled && ((href && /^https?:/i.test(el.href) && dlRe.test(text + ' ' + href)) || (el.tagName !== 'A' && dlRe.test(text)))) {
      enabledLinks.push({ tag: el.tagName.toLowerCase(), id: el.id || '', text, href: el.href || '' });
    }
  }
  return { countdown_seconds: countdownSeconds, disabled_count: disabledButtons.length, disabled_buttons: disabledButtons.slice(0, 10), enabled_links: enabledLinks.slice(0, 20), url: location.href };
}"""


@dataclass
class PageGateReport:
    bot_signals: list[str] = field(default_factory=list)
    waiting_signals: list[str] = field(default_factory=list)
    captcha_detected: bool = False
    login_detected: bool = False
    waf_vendor: str | None = None
    wait_seconds_hint: int | None = None
    requires_browser: bool = False
    requires_manual: bool = False


def _add(items: list[str], value: str) -> None:
    if value not in items:
        items.append(value)


def detect_bot_and_waf(
    status: int | None,
    headers: dict[str, str] | None,
    html: str,
    cleaner: Any = None,
) -> tuple[list[str], str | None]:
    """Detect HTTP/WAF/bot-protection signals and identify WAF vendor."""
    signals: list[str] = []
    waf_vendor: str | None = None
    hdrs = {k.lower(): str(v) for k, v in (headers or {}).items()}
    server = hdrs.get("server", "").lower()
    sample = without_search_forms((html or "")[:40000])

    def _vendor(name: str | None) -> None:
        nonlocal waf_vendor
        if name and waf_vendor is None:
            waf_vendor = name

    if status in _BLOCK_STATUSES:
        _add(signals, f"http_{status}")
    header_checks = (
        (hdrs.get("cf-mitigated", "").lower() == "challenge", "cf_mitigated_header", "cloudflare"),
        ("ddos-guard" in server, "ddos_guard", "ddos_guard"),
        ("x-sucuri-id" in hdrs or "sucuri/cloudproxy" in server, "sucuri_header", "sucuri"),
        ("x-iinfo" in hdrs, "imperva_header", "imperva"),
        ("x-amzn-waf-action" in hdrs, "aws_waf_header", "aws_waf"),
        ("x-datadome" in hdrs or "datadome" in server, "datadome_header", "datadome"),
        ("x-px-blocked" in hdrs, "perimeterx_header", "perimeterx"),
        ("x-vercel-mitigated" in hdrs, "vercel_checkpoint", "vercel"),
        ("fastly-error" in hdrs, "fastly_checkpoint", "fastly"),
    )
    for matched, sig, vendor in header_checks:
        if matched:
            _add(signals, sig)
            _vendor(vendor)
    if "x-amzn-waf-action" in hdrs and re.search(r"challenge\.js", sample, re.I):
        _add(signals, "aws_waf")
    if status == 403 and ("akamai-grn" in hdrs or re.search(r"\b(?:_abck|bm_sz)\b", f"{hdrs.get('set-cookie', '')}\n{sample}")):
        _add(signals, "akamai_bot_manager")
        _vendor("akamai")

    if sample:
        has_rich_links = len(_SUBSTANTIAL_CONTENT_RE.findall(sample)) >= 4
        for sig_name, vendor, pattern in _WAF_BODY_RULES:
            if pattern.search(sample):
                # H11: AWS WAF body string inside a rich content page (without x-amzn-waf-action
                # header or block HTTP status) is an embedded script reference, not a full-page gate.
                if sig_name == "aws_waf" and "aws_waf_header" not in signals and status not in _BLOCK_STATUSES and has_rich_links:
                    continue
                _add(signals, sig_name)
                _vendor(vendor)

    if cleaner is not None:
        elements = getattr(cleaner, "elements", None) or []
        if sample and len(elements) == 0:
            is_spa = bool(_SPA_SHELL_RE.search(sample))
            if not is_spa:
                has_noscript = bool(re.search(r"<noscript[^>]*>[^<]*(?:javascript|enable\s+js)", sample, re.I))
                script_count = len(re.findall(r"<script\b", sample, re.I))
                visible = re.sub(r"<(?:script|style|noscript)[^>]*>.*?</(?:script|style|noscript)>", "", sample, flags=re.I | re.S)
                is_spa = has_noscript or (script_count >= 3 and len(" ".join(re.sub(r"<[^>]+>", " ", visible).split())) < 300)
            if is_spa:
                _add(signals, "spa_empty_shell")
        if html and "spa_empty_shell" not in signals:
            has_empty_dl = any(
                el.tag == "button" and not el.target_url and el.dom_region not in ("nav", "header", "footer", "aside")
                and "download" in (el.text or "").lower()
                for el in elements
            )
            if has_empty_dl or _JS_DOWNLOAD_CARD_RE.search(html):
                has_static_dl = any(
                    el.tag == "a" and el.target_url.startswith(("http://", "https://")) and not el.is_image
                    and el.dom_region not in ("nav", "header", "footer", "aside")
                    and (ElementScorer.is_storage_host(ElementScorer.extract_host(el.target_url))
                         or any(el.target_url.lower().split("?", 1)[0].endswith(ext) for ext in _ARCHIVE_EXTS))
                    for el in elements
                )
                if not has_static_dl:
                    _add(signals, "js_download_card")
        if elements and all(el.tag == "form" for el in elements) and len(elements) <= 2:
            _add(signals, "challenge_form_only")

    return signals, waf_vendor


def detect_waiting_page(html: str, cleaner: Any = None) -> tuple[list[str], int | None]:
    """Detect static waiting, countdown, or interstitial unlock patterns."""
    signals: list[str] = []
    hints: list[int] = []
    sample = (html or "")[:60000]

    def _hint(raw: str | int | None) -> None:
        if raw is not None:
            try:
                val = int(raw)
                if 1 <= val <= 180:
                    hints.append(val)
            except (TypeError, ValueError):
                pass

    if sample:
        m_meta = _META_REFRESH_RE.search(live_meta_tags(sample))
        if m_meta:
            secs = m_meta.group(1) or m_meta.group(3)
            if (m_meta.group(2) or m_meta.group(4)) or (secs and int(secs) > 0):
                _add(signals, "meta_refresh_wait")
                _hint(secs)
        if _JS_UNLOCK_RE.search(sample):
            _add(signals, "js_countdown_unlock")
            m_ms = _JS_TIMER_MS_RE.search(sample)
            if m_ms and int(m_ms.group(1)) >= 1000:
                _hint(round(int(m_ms.group(1)) / 1000))
        m_data = _COUNTDOWN_DATA_RE.search(sample)
        if m_data or _COUNTDOWN_ID_RE.search(sample):
            _add(signals, "countdown_dom_attr")
            if m_data:
                _hint(m_data.group(1))
        if _DISABLED_DL_BTN_RE.search(sample):
            _add(signals, "disabled_download_wait")
    if cleaner is not None and getattr(cleaner, "has_countdown_timer", False):
        _add(signals, "countdown_timer")
    return signals, (min(hints) if hints else None)


def analyze_page_state(
    status: int | None,
    headers: dict[str, str] | None,
    html: str,
    cleaner: Any = None,
) -> PageGateReport:
    """Run full WAF/bot/waiting/CAPTCHA/login analysis and emit structured telemetry."""
    bot_signals, waf_vendor = detect_bot_and_waf(status, headers, html, cleaner=cleaner)
    waiting_signals, wait_seconds_hint = detect_waiting_page(html, cleaner=cleaner)
    sample = without_search_forms((html or "")[:40000])
    captcha_detected = "captcha_gate" in bot_signals or bool(_CAPTCHA_BODY_RE.search(sample) or TURNSTILE_WIDGET.search(sample))
    login_reason = login_evidence(html or "")
    login_detected = bool(login_reason)
    report = PageGateReport(
        bot_signals=bot_signals,
        waiting_signals=waiting_signals,
        captcha_detected=captcha_detected,
        login_detected=login_detected,
        waf_vendor=waf_vendor,
        wait_seconds_hint=wait_seconds_hint,
        requires_browser=bool(bot_signals or waiting_signals),
        requires_manual=captcha_detected or login_detected,
    )
    if bot_signals or waiting_signals or captcha_detected or login_detected:
        telemetry_bus.record(
            level="INFO",
            subsystem="engine:explore",
            message="[PAGE_STATE_DETECTED]",
            context={
                "status": status,
                "waf_vendor": waf_vendor,
                "bot_signals": bot_signals,
                "waiting_signals": waiting_signals,
                "captcha_detected": captcha_detected,
                "login_detected": login_detected,
                "login_evidence": login_reason,
                "wait_seconds_hint": wait_seconds_hint,
                "requires_browser": report.requires_browser,
                "requires_manual": report.requires_manual,
            },
            tier="engine",
        )
    return report
