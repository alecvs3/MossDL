"""Authoritative bot-protection, WAF, CAPTCHA, and waiting/countdown page detector."""

from __future__ import annotations

import re
from html.parser import HTMLParser
from urllib.parse import urlsplit
from dataclasses import dataclass, field
from typing import Any

from .element_scorer import ElementScorer
from .telemetry import telemetry_bus

# These intermediary services require user interaction even when the
# initial response is an empty JS shell. Match DNS labels, never URL text.
_MONETIZED_HOSTS = (
    "linkvertise.com", "direct-link.net", "link-hub.net", "link-target.net",
    "link-center.net", "lootlabs.gg", "loot-link.com", "bstlar.com", "ouo.io",
)


def is_monetized_gate_host(url: str) -> bool:
    host = ElementScorer.extract_host(url).rstrip(".")
    return any(host == domain or host.endswith("." + domain) for domain in _MONETIZED_HOSTS)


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
    ("monetized_ad_gate", "linkvertise", re.compile(r"free access with ads|linkvertise\.com/assets|discover interesting articles.*linkvertise", re.I | re.S)),
    ("pow_gate", "pow_gate", re.compile(r"\banubis\b|anubis_challenge|\bgoaway\b|making sure you['’]?re not a bot|proof of work", re.I)),
    ("captcha_gate", None, re.compile(r"are you a robot|verify you are human|prove your humanity|hcaptcha\.com/1/api\.js|g-recaptcha|arkoselabs\.com|funcaptcha", re.I)),
    ("reddit_block", "reddit", re.compile(r"whoa there, pardner|you've been blocked by network security|please wait a few minutes before you try again", re.I)),
    ("js_challenge_form", None, re.compile(r"document\.forms\[0\].{0,200}(?:onsubmit|submit\()", re.I | re.S)),
]

_CAPTCHA_BODY_RE = re.compile(
    r"hcaptcha\.com/1/api\.js|g-recaptcha|arkoselabs\.com|funcaptcha|"
    r"verify you are human|are you a robot|prove your humanity|"
    r"px-captcha|geo\.captcha-delivery\.com|aws-waf-captcha",
    re.I,
)
_LOGIN_BODY_RE = re.compile(r"log in to continue|sign in to continue|you must be logged in|account authentication is required", re.I)
_LOGIN_CONTEXT = re.compile(r"\b(?:sign[ -]?in|log[ -]?in|two.factor|verify your identity|enter (?:your )?code)\b", re.I)


_LOGIN_EXCLUDED = {"nav", "footer", "template", "dialog", "aside", "script", "style", "noscript"}


class _LoginEvidence(HTMLParser):
    """Only inspect form structure and labels. Never retain input values."""

    def __init__(self):
        super().__init__()
        self.fields = set()
        self.heading = False
        self.context = False
        self.required = False
        self.excluded = 0

    def handle_starttag(self, tag, attrs):
        if tag in _LOGIN_EXCLUDED:
            self.excluded += 1
        if not self.excluded:
            if tag in {"title", "h1", "h2"}:
                self.heading = True
            elif tag == "input":
                data = {key: (val or "").lower() for key, val in attrs if key != "value"}
                if "disabled" not in data and "hidden" not in data and data.get("type") != "hidden":
                    self.fields.update(data.get("autocomplete", "").split())
                    self.fields.add(data.get("type", ""))

    def handle_endtag(self, tag):
        if tag in _LOGIN_EXCLUDED:
            self.excluded = max(0, self.excluded - 1)
        if tag in {"title", "h1", "h2"}:
            self.heading = False

    def handle_data(self, data):
        if self.excluded:
            return
        if _LOGIN_BODY_RE.search(data):
            self.required = True
        if self.heading and _LOGIN_CONTEXT.search(data):
            self.context = True


def login_required(html: str, url: str = "", title: str = "") -> bool:
    if not _LOGIN_BODY_RE.search(html[:40000]) and not re.search(r"<input\b", html, re.I):
        return False
    evidence = _LoginEvidence()
    try:
        evidence.feed(html)
        evidence.close()
    except AssertionError:  # HTMLParser can reject malformed declarations.
        return False
    if evidence.required:
        return True
    fields = evidence.fields
    if "new-password" in fields and "current-password" not in fields:
        return False
    context = evidence.context or _LOGIN_CONTEXT.search(title) or _LOGIN_CONTEXT.search(urlsplit(url).path)
    return bool(context and fields.intersection({"password", "current-password", "username", "email", "one-time-code"}))


_SPA_SHELL_RE = re.compile(r'(<div\s+id=["\'](?:root|app|__next|__nuxt|js-[a-z0-9_-]+)["\'][^>]*>\s*</div>|data-vue-|data-reactroot|<shreddit-app|window\.__INITIAL_STATE__)', re.I)
_JS_DOWNLOAD_CARD_RE = re.compile(r'(?:class=["\'][^"\']*(?:download-card|download-actions|verification-placeholder)[^"\']*["\']|<noscript[^>]*>[^<]*(?:javascript\s+required|enable\s+javascript)[^<]*</noscript>)', re.I)
_META_REFRESH_RE = re.compile(
    r'<meta\b[^>]*?(?:http-equiv=["\']?refresh["\']?[^>]*?content=["\']?\s*(\d+)(?:\s*;\s*url=([^"\'>]+))?|'
    r'content=["\']?\s*(\d+)(?:\s*;\s*url=([^"\'>]+))?[^>]*?http-equiv=["\']?refresh["\']?)',
    re.I,
)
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
    sample = (html or "")[:40000]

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
        for sig_name, vendor, pattern in _WAF_BODY_RULES:
            if pattern.search(sample):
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
        m_meta = _META_REFRESH_RE.search(sample)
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
    sample = (html or "")[:40000]
    captcha_detected = "captcha_gate" in bot_signals or bool(_CAPTCHA_BODY_RE.search(sample) or TURNSTILE_WIDGET.search(sample))
    login_detected = login_required(html or "")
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
                "wait_seconds_hint": wait_seconds_hint,
                "requires_browser": report.requires_browser,
                "requires_manual": report.requires_manual,
            },
            tier="engine",
        )
    return report
