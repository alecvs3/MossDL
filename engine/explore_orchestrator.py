"""Tiered Explore Orchestrator: Plugin -> Media (yt-dlp/Reddit JSON) -> Static HTTP -> Clearcote -> Camoufox -> Manual.

Keeps normal pages fast (~200ms) via static HTTP while automatically escalating
bot-protected, JS-only, or countdown pages to the warm Clearcote/Patchright daemon,
then to slim Camoufox (Gecko) if Clearcote does not get through, and finally
handing off to manual browser verification if both automated engines remain gated.
Every tier decision is logged via structured telemetry (no silent cascade bails).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from .url_cleanup import strip_tracking_params
from . import route_http
from .dom_cleaner import DomCleaner, is_solver_blocked_embed
from .element_scorer import ElementScorer, MatrixElement
from .explore_auth import ExploreAuth
from .file_classifier import classify_file
from .host_capability import host_capability_cache
from .http_client import clearance_cache
from .live_dom_extractor import extract_structured_media, merge_live_elements
from .telemetry import telemetry_bus

_DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/128.0.0.0 Safari/537.36"
)

_BOT_BODY_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("cloudflare_challenge", re.compile(r"just a moment\.\.\.|cf-browser-verification|cf-turnstile|challenges\.cloudflare\.com", re.I)),
    ("ddos_guard", re.compile(r"ddos-guard|checking your browser before accessing", re.I)),
    ("captcha_gate", re.compile(r"are you a robot|verify you are human|hcaptcha\.com/1/api\.js|g-recaptcha", re.I)),
    ("reddit_block", re.compile(r"whoa there, pardner|you've been blocked by network security|please wait a few minutes before you try again", re.I)),
    ("perimeterx_datadome", re.compile(r"px-captcha|geo\.captcha-delivery\.com|datadome", re.I)),
    ("js_challenge_form", re.compile(r"document\.forms\[0\].{0,200}(?:onsubmit|submit\()", re.I | re.S)),
]

_SPA_SHELL_RE = re.compile(
    r'(<div\s+id=["\'](?:root|app|__next)["\']\s*>\s*</div>|<shreddit-app|window\.__INITIAL_STATE__)',
    re.I,
)

_POST_RENDER_CAPTCHA_RE = re.compile(
    r"(prove your humanity|verify you are human|are you a robot|just a moment\.\.\.|"
    r"cf-turnstile|challenges\.cloudflare\.com|hcaptcha\.com/1/api\.js|px-captcha)",
    re.I,
)

_POST_RENDER_LOGIN_RE = re.compile(
    r"(log in to continue|sign in to continue|you must be logged in|account authentication is required)",
    re.I,
)

_GATE_TITLE_RE = re.compile(
    r"(just a moment|prove your humanity|verify you are human|are you a robot|"
    r"attention required|access denied|security check|ddos-guard|blocked)",
    re.I,
)

_HTML_LIKE_MIME_RE = re.compile(
    r"^(?:text/html|application/xhtml\+xml|application/xml|text/xml|text/plain)\b",
    re.I,
)

_CONTENT_DISPOSITION_FILENAME_RE = re.compile(
    r'filename\*?=(?:UTF-8\'\')?"?([^";\r\n]+)"?',
    re.I,
)


def _parse_html(html: str, base_url: str) -> DomCleaner:
    """Parse HTML with DomCleaner, flush via close(), and merge generic structured media."""
    cleaner = DomCleaner(base_url=base_url)
    if html:
        cleaner.feed(html)
        cleaner.close()
        existing = {el.target_url for el in cleaner.elements if el.target_url}
        for elem in extract_structured_media(html, base_url):
            if elem.target_url not in existing:
                cleaner.elements.append(elem)
                existing.add(elem.target_url)
    return cleaner


def _is_direct_file_response(headers: dict[str, str], final_url: str) -> tuple[bool, str]:
    """Return (is_direct_file, filename_hint) from HTTP response headers without reading body."""
    lower_hdrs = {k.lower(): str(v) for k, v in (headers or {}).items()}
    disp = lower_hdrs.get("content-disposition", "")
    ctype = lower_hdrs.get("content-type", "").strip()
    is_attachment = "attachment" in disp.lower()
    is_non_html = bool(ctype) and not _HTML_LIKE_MIME_RE.search(ctype)
    if not is_attachment and not is_non_html:
        return False, ""
    filename = ""
    m = _CONTENT_DISPOSITION_FILENAME_RE.search(disp)
    if m:
        filename = urllib.parse.unquote(m.group(1).strip())
    if not filename:
        path = urllib.parse.urlsplit(final_url).path
        filename = urllib.parse.unquote(path.rsplit("/", 1)[-1]).strip() or "download"
    return True, filename


def detect_access_gate(
    title: str,
    html: str,
    final_url: str = "",
    *,
    element_count: int = 0,
) -> tuple[str | None, str | None]:
    """Return (gate_type, user_message) if the final rendered page is a CAPTCHA or login gate.

    Content-aware: if the page has a normal (non-gate) title and already yielded
    multiple real links/media elements, incidental footer/comment CAPTCHAs or
    header login prompts will not wipe out the page.
    """
    title_str = (title or "").strip()
    title_is_gate = bool(_GATE_TITLE_RE.search(title_str))
    if element_count >= 3 and not title_is_gate:
        return None, None
    sample = f"{title_str}\n{(html or '')[:40000]}"
    if _POST_RENDER_CAPTCHA_RE.search(sample):
        return (
            "captcha_gate",
            "This site requires human verification — open it in your browser, pass session cookies in the Auth dropdown, or use the MossDL Capture extension.",
        )
    if _POST_RENDER_LOGIN_RE.search(sample):
        return (
            "login_gate",
            "This site requires account login — add your session cookies in the Auth dropdown or capture it from your browser extension.",
        )
    return None, None


def _evaluate_page_gate(
    cleaner: DomCleaner,
    html: str,
    final_url: str,
    render_status: int | None,
    *,
    used_headless: bool,
    static_signals: list[str],
    render_headers: dict[str, str] | None = None,
    missing_browser_driver: bool = False,
    headless_error: str | None = None,
    tried_engines: list[str] | None = None,
) -> tuple[str | None, str | None]:
    """Evaluate whether a rendered (or static) page is still stuck behind an access/bot gate."""
    non_form_elements = sum(1 for el in cleaner.elements if el.tag != "form")
    gate_type, gate_reason = detect_access_gate(
        cleaner.page_title or "",
        html,
        final_url,
        element_count=non_form_elements,
    )
    final_signals = (
        detect_bot_protection(render_status, render_headers or {}, html, cleaner)
        if used_headless
        else static_signals
    )
    if not gate_type and {"challenge_form_only", "js_challenge_form"}.issubset(final_signals):
        page = urllib.parse.urldefrag(final_url).url
        if all(urllib.parse.urldefrag(el.target_url).url == page for el in cleaner.elements):
            gate_type = "verification_gate"
            gate_reason = "The site returned a verification form that points back to this page."
            if used_headless:
                gate_reason += " Browser rendering reached the same verification step."
            elif missing_browser_driver:
                gate_reason += " The engine could not start its browser because the Patchright driver is missing."
            elif headless_error:
                gate_reason += " Browser rendering failed."
            else:
                gate_reason += " No browser-rendered page was available."
    if not gate_type and set(final_signals) - {"spa_empty_shell", "countdown_timer", "challenge_form_only", "js_challenge_form"}:
        if non_form_elements < 3 or (render_status in (401, 403, 429, 503)):
            gate_type = "verification_gate"
            gate_reason = "The site is still blocking Explore. Open the page in your browser to continue."
    if gate_type and gate_reason and tried_engines and len(tried_engines) >= 2:
        gate_reason = f"{gate_reason} (Tried {' -> '.join(tried_engines)} before falling back to manual.)"
    return gate_type, gate_reason


def _format_size(size: int | float | None) -> str:
    if not size or size <= 0:
        return ""
    val = float(size)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if val < 1024 or unit == "TB":
            return f"{val:.1f} {unit}" if unit != "B" else f"{int(val)} B"
        val /= 1024
    return ""


def _elem_id(seed: str) -> str:
    return hashlib.sha256(seed.encode("utf-8", errors="ignore")).hexdigest()[:16]


def detect_bot_protection(
    status: int | None,
    headers: dict[str, str],
    html: str,
    cleaner: DomCleaner,
) -> list[str]:
    """Inspect HTTP status, headers, and HTML/DOM for bot protection or JS-only shells."""
    signals: list[str] = []
    lower_hdrs = {k.lower(): str(v) for k, v in (headers or {}).items()}
    if status in (401, 403, 429, 503):
        signals.append(f"http_{status}")
    if lower_hdrs.get("cf-mitigated", "").lower() == "challenge":
        signals.append("cf_mitigated_header")
    if "x-datadome" in lower_hdrs or "datadome" in lower_hdrs.get("server", "").lower():
        signals.append("datadome_header")
    if "x-px-blocked" in lower_hdrs:
        signals.append("perimeterx_header")
    if html:
        sample = html[:40000]
        for name, pattern in _BOT_BODY_PATTERNS:
            if pattern.search(sample):
                signals.append(name)
        if len(cleaner.elements) == 0:
            is_structural_spa = bool(_SPA_SHELL_RE.search(sample))
            if not is_structural_spa:
                has_noscript_js = bool(re.search(r"<noscript[^>]*>[^<]*(?:javascript|enable\s+js)", sample, re.I))
                script_count = len(re.findall(r"<script\b", sample, re.I))
                visible_text = re.sub(r"<(?:script|style|noscript)[^>]*>.*?</(?:script|style|noscript)>", "", sample, flags=re.I | re.S)
                visible_text = re.sub(r"<[^>]+>", " ", visible_text)
                visible_len = len(" ".join(visible_text.split()))
                is_structural_spa = has_noscript_js or (script_count >= 3 and visible_len < 300)
            if is_structural_spa:
                signals.append("spa_empty_shell")
    if cleaner.elements and all(el.tag == "form" for el in cleaner.elements) and len(cleaner.elements) <= 2:
        # Interstitial pages (e.g. Reddit/WAF JS checks) often contain only a single challenge form and no links.
        signals.append("challenge_form_only")
    if cleaner.has_countdown_timer:
        signals.append("countdown_timer")
    return signals


def _is_reddit_url(url: str) -> bool:
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    return host == "reddit.com" or host.endswith(".reddit.com") or host == "redd.it"


def _fetch_reddit_json_elements(url: str, auth: ExploreAuth) -> tuple[str, list[MatrixElement]]:
    """Lightweight Reddit JSON extraction for galleries, images, and link posts."""
    parsed = urllib.parse.urlsplit(url)
    path = parsed.path.rstrip("/")
    if not path or path.endswith(".json"):
        json_url = url
    else:
        json_url = urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, f"{path}.json", "raw_json=1", ""))
    headers = auth.http_headers(
        json_url,
        base_headers={"User-Agent": _DEFAULT_UA, "Accept": "application/json"},
    )
    req = urllib.request.Request(json_url, headers=headers)
    with route_http.urlopen(req, timeout=10.0) as resp:
        data = json.loads(resp.read(2 * 1024 * 1024).decode("utf-8", errors="replace"))

    post: dict[str, Any] | None = None
    if isinstance(data, list) and data:
        children = data[0].get("data", {}).get("children", [])
        if children and isinstance(children[0], dict):
            post = children[0].get("data")
    elif isinstance(data, dict):
        children = data.get("data", {}).get("children", [])
        if children and isinstance(children[0], dict):
            post = children[0].get("data")
    if not isinstance(post, dict):
        return "", []

    title = str(post.get("title") or "Reddit Post")
    elements: list[MatrixElement] = []

    # 1. Multi-image Reddit gallery
    media_meta = post.get("media_metadata") or {}
    gallery_items = (post.get("gallery_data") or {}).get("items") or []
    ordered_ids = [item.get("media_id") for item in gallery_items if isinstance(item, dict) and item.get("media_id")]
    if not ordered_ids and isinstance(media_meta, dict):
        ordered_ids = list(media_meta.keys())
    for idx, media_id in enumerate(ordered_ids, start=1):
        meta = media_meta.get(media_id)
        if not isinstance(meta, dict):
            continue
        src = meta.get("s") or {}
        img_url = src.get("u") or src.get("gif") or src.get("mp4")
        if not img_url:
            continue
        ext = (str(meta.get("m") or "image/jpeg").split("/")[-1] or "jpg").replace("jpeg", "jpg")
        fname = f"{title[:60].strip()}_{idx}.{ext}"
        elements.append(MatrixElement(
            id=_elem_id(f"reddit:gallery:{img_url}"),
            tag="a",
            text=fname,
            target_url=img_url,
            host=ElementScorer.extract_host(img_url),
            score=92,
            category="high_utility",
            filename_hint=fname,
            file_kind=classify_file(filename=fname, source_url=img_url).category,
            followable=False,
            unfollowable_reason="Direct media file",
            media_extractor="reddit_json",
        ))

    # 2. Direct image/video or outbound link on the post
    post_url = str(post.get("url_overridden_by_dest") or post.get("url") or "").strip()
    if post_url and post_url != url and not any(e.target_url == post_url for e in elements):
        kind = classify_file(source_url=post_url).category
        is_direct = kind != "other"
        elements.append(MatrixElement(
            id=_elem_id(f"reddit:post:{post_url}"),
            tag="a",
            text=title if is_direct else f"Linked page: {ElementScorer.extract_host(post_url) or post_url}",
            target_url=post_url,
            host=ElementScorer.extract_host(post_url),
            score=90 if is_direct else 72,
            category="high_utility" if is_direct else "candidate",
            filename_hint=f"{title[:60].strip()}.{urllib.parse.urlsplit(post_url).path.rsplit('.', 1)[-1]}" if is_direct and "." in urllib.parse.urlsplit(post_url).path else "",
            file_kind=kind,
            followable=not is_direct,
            unfollowable_reason="Direct media file" if is_direct else None,
            media_extractor="reddit_json",
        ))
    return title, elements


def _media_result_to_elements(url: str, result: dict[str, Any]) -> list[MatrixElement]:
    """Convert MediaExtractor.extract() formats into selectable Explore MatrixElements."""
    title = str(result.get("title") or "media")
    formats = result.get("formats") or []
    extractor = str((result.get("resolved_item").metadata or {}).get("extractor") or "yt-dlp") if result.get("resolved_item") else "yt-dlp"
    picked: list[dict[str, Any]] = []
    seen_labels: set[str] = set()

    progressive = [f for f in formats if f.get("is_video") and f.get("is_audio") and f.get("protocol") in ("https", "http")]
    progressive.sort(key=lambda f: (f.get("height") or 0, f.get("filesize") or 0), reverse=True)
    video_only = [f for f in formats if f.get("is_video") and not f.get("is_audio") and f.get("protocol") in ("https", "http", "m3u8_native", "m3u8")]
    video_only.sort(key=lambda f: (f.get("height") or 0, f.get("filesize") or 0), reverse=True)
    audio_only = [f for f in formats if f.get("is_audio") and not f.get("is_video")]
    audio_only.sort(key=lambda f: (f.get("filesize") or 0), reverse=True)

    for bucket, limit in ((progressive, 3), (video_only, 2), (audio_only, 1)):
        count = 0
        for fmt in bucket:
            res = fmt.get("resolution") or "stream"
            ext = fmt.get("ext") or "mp4"
            key = f"{res}:{ext}:{fmt.get('is_video')}:{fmt.get('is_audio')}"
            if key in seen_labels:
                continue
            seen_labels.add(key)
            picked.append(fmt)
            count += 1
            if count >= limit:
                break

    if not picked and result.get("selected_format"):
        picked.append(result["selected_format"])

    elements: list[MatrixElement] = []
    for idx, fmt in enumerate(picked):
        ext = fmt.get("ext") or "mp4"
        res = fmt.get("resolution") or "best"
        is_audio_only = fmt.get("is_audio") and not fmt.get("is_video")
        suffix = "audio" if is_audio_only else res
        safe_title = re.sub(r'[<>:"/\\|?*]+', "_", title)[:70].strip() or "media"
        fname = f"{safe_title} ({suffix}).{ext}"
        score = max(75, 96 - idx * 4)
        elements.append(MatrixElement(
            id=_elem_id(f"media:{url}:{fmt.get('format_id')}:{idx}"),
            tag="a",
            text=fname,
            target_url=str(fmt.get("url") or url),
            host=ElementScorer.extract_host(url),
            score=score,
            category="high_utility",
            filename_hint=fname,
            size_hint=_format_size(fmt.get("filesize")),
            file_kind="audio" if is_audio_only else "video",
            followable=False,
            unfollowable_reason="Direct media stream",
            format_id=str(fmt.get("format_id") or "") or None,
            media_extractor=extractor,
        ))
    return elements


def orchestrate_explore(
    url: str,
    *,
    force_headless: bool = False,
    auth: ExploreAuth | None = None,
    plugins: Any | None = None,
    media_extractor: Any | None = None,
    solver_daemon: Any | None = None,
    flaresolverr: Any | None = None,
    event_loop: asyncio.AbstractEventLoop | None = None,
    adblock: Any | None = None,
    favicons: Any | None = None,
) -> dict[str, Any]:
    """Run the 4-tier Explore cascade and return a CrawlPageMatrixResponse dict."""
    url = strip_tracking_params(url.strip())
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme not in ("http", "https"):
        raise ValueError("URL must have http or https scheme")

    eff_auth = auth or ExploreAuth()
    tier_used = "static"
    bot_signals: list[str] = []

    def _log(stage: str, detail: dict[str, Any]) -> None:
        telemetry_bus.record(
            level="INFO",
            subsystem="engine:explore",
            message=f"[EXPLORE_CASCADE] {stage}",
            context={"url": url, "stage": stage, **detail},
            tier="engine",
        )

    # â”€â”€ Tier 0: Dedicated site plugin fast-path â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€
    if not force_headless and plugins is not None:
        try:
            provider = plugins.provider_for(url)
        except Exception as exc:
            provider = "generic"
            _log("tier0_provider_error", {"error": str(exc)})
        if provider and provider not in ("generic", "page", "media", "shortlink"):
            try:
                resolved = plugins.resolve(url)
                if resolved:
                    elems = [
                        MatrixElement(
                            id=_elem_id(f"plugin:{provider}:{item.item_id or item.direct_url or item.source_url}"),
                            tag="a",
                            text=item.display_name or item.source_url,
                            target_url=item.direct_url or item.source_url,
                            host=ElementScorer.extract_host(item.direct_url or item.source_url),
                            score=95,
                            category="high_utility",
                            filename_hint=item.display_name or "",
                            size_hint=_format_size(item.size),
                            file_kind=classify_file(filename=item.display_name, source_url=item.direct_url or item.source_url).category,
                            followable=False,
                            unfollowable_reason="Resolved by site plugin",
                        )
                        for item in resolved
                    ]
                    _log("tier0_plugin_hit", {"provider": provider, "count": len(elems)})
                    return {
                        "url": url,
                        "title": resolved[0].display_name or parsed.netloc,
                        "favicon": "",
                        "total_elements": len(elems),
                        "ads_stripped": 0,
                        "used_headless": False,
                        "has_countdown_timer": False,
                        "tier_used": f"plugin:{provider}",
                        "bot_signals": [],
                        "terminal": len(elems) == 0,
                        "terminal_reason": None,
                        "elements": [e.to_dict() for e in elems],
                    }
                _log("tier0_plugin_empty", {"provider": provider})
            except Exception as exc:
                _log("tier0_plugin_fallback", {"provider": provider, "error": str(exc)})

    # â”€â”€ Tier 1: Universal Media Extractor (yt-dlp + Reddit JSON galleries) â”€â”€â”€
    if not force_headless and media_extractor is not None and getattr(media_extractor, "available", False):
        if media_extractor.can_handle(url):
            yt_opts = eff_auth.ytdlp_options(url)
            extracted = media_extractor.extract(url, extra_opts=yt_opts)
            if extracted:
                media_elems = _media_result_to_elements(url, extracted)
                if media_elems:
                    _log("tier1_media_hit", {"count": len(media_elems)})
                    return {
                        "url": url,
                        "title": str(extracted.get("title") or parsed.netloc),
                        "favicon": "",
                        "total_elements": len(media_elems),
                        "ads_stripped": 0,
                        "used_headless": False,
                        "has_countdown_timer": False,
                        "tier_used": "media",
                        "bot_signals": [],
                        "terminal": False,
                        "terminal_reason": None,
                        "elements": [e.to_dict() for e in media_elems],
                    }
            _log("tier1_media_empty", {"reason": "no_formats"})

    if not force_headless and _is_reddit_url(url):
        try:
            reddit_title, reddit_elems = _fetch_reddit_json_elements(url, eff_auth)
            if reddit_elems:
                _log("tier1_reddit_json_hit", {"count": len(reddit_elems)})
                return {
                    "url": url,
                    "title": reddit_title or parsed.netloc,
                    "favicon": "",
                    "total_elements": len(reddit_elems),
                    "ads_stripped": 0,
                    "used_headless": False,
                    "has_countdown_timer": False,
                    "tier_used": "reddit_json",
                    "bot_signals": [],
                    "terminal": False,
                    "terminal_reason": None,
                    "elements": [e.to_dict() for e in reddit_elems],
                }
            _log("tier1_reddit_json_empty", {"reason": "no_media_or_links"})
        except Exception as exc:
            _log("tier1_reddit_json_fallback", {"error": str(exc)})

    # -- Tier 2: Fast Static HTTP Probe + Direct-File Short-Circuit + Bot Fingerprinting
    used_headless = False
    html_content = ""
    fetch_error: str | None = None
    http_status: int | None = None
    resp_headers: dict[str, str] = {}
    static_final_url = url
    stage_errors: dict[str, str] = {}

    cached_cap = host_capability_cache.get(url) if (not force_headless and solver_daemon is not None) else None
    skip_static = bool(cached_cap and cached_cap.requires_headless)
    prefer_camoufox_first = bool(cached_cap and cached_cap.preferred_engine == "camoufox")
    if skip_static and cached_cap is not None:
        _log("tier_shortcut_host_memory", {
            "host": cached_cap.host,
            "preferred_engine": cached_cap.preferred_engine,
        })

    if not force_headless and not skip_static:
        req_headers = eff_auth.http_headers(
            url,
            base_headers={
                "User-Agent": _DEFAULT_UA,
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "Accept-Language": "en-US,en;q=0.9",
            },
        )
        try:
            req = urllib.request.Request(url, headers=req_headers)
            with route_http.urlopen(req, timeout=12.0) as resp:
                raw_status = getattr(resp, "status", 200)
                http_status = raw_status if isinstance(raw_status, int) else 200
                resp_headers = dict(resp.headers.items())
                raw_final_url = getattr(resp, "geturl", lambda: url)()
                static_final_url = raw_final_url if isinstance(raw_final_url, str) and raw_final_url else url
                is_direct, direct_name = _is_direct_file_response(resp_headers, static_final_url)
                if is_direct:
                    size_hdr = resp.headers.get("Content-Length")
                    size_hint = _format_size(int(size_hdr)) if (size_hdr and size_hdr.isdigit()) else ""
                    direct_elem = MatrixElement(
                        id=_elem_id(f"direct:{static_final_url}"),
                        tag="a",
                        text=direct_name,
                        target_url=static_final_url,
                        host=ElementScorer.extract_host(static_final_url),
                        score=98,
                        category="high_utility",
                        filename_hint=direct_name,
                        size_hint=size_hint,
                        file_kind=classify_file(filename=direct_name, source_url=static_final_url).category,
                        followable=False,
                        unfollowable_reason="Direct downloadable file",
                    )
                    _log("tier2_direct_file_hit", {"final_url": static_final_url, "filename": direct_name})
                    return {
                        "url": url,
                        "title": direct_name,
                        "favicon": None,
                        "total_elements": 1,
                        "ads_stripped": 0,
                        "used_headless": False,
                        "has_countdown_timer": False,
                        "tier_used": "static_direct",
                        "outcome": "direct_file",
                        "stage_errors": {},
                        "bot_signals": [],
                        "terminal": False,
                        "terminal_reason": None,
                        "elements": [direct_elem.to_dict()],
                    }
                raw_bytes = resp.read(2 * 1024 * 1024)
                charset = "utf-8"
                content_type = resp.headers.get("Content-Type", "")
                if "charset=" in content_type.lower():
                    match = re.search(r"charset=([\w-]+)", content_type, re.I)
                    if match:
                        charset = match.group(1)
                html_content = raw_bytes.decode(charset, errors="replace")
        except urllib.error.HTTPError as exc:
            http_status = exc.code
            resp_headers = dict(exc.headers.items()) if exc.headers else {}
            static_final_url = getattr(exc, "geturl", lambda: url)() or url
            fetch_error = f"HTTP {exc.code}: {exc.reason}"
            try:
                html_content = exc.read(256 * 1024).decode("utf-8", errors="replace")
            except Exception:
                html_content = ""
        except Exception as exc:
            fetch_error = str(exc)
            stage_errors["static"] = fetch_error

    cleaner = DomCleaner(base_url=static_final_url)
    if html_content:
        try:
            cleaner = _parse_html(html_content, static_final_url)
        except Exception as exc:
            stage_errors["static_parse"] = str(exc)
            _log("tier2_parse_error", {"error": str(exc)})

    bot_signals = detect_bot_protection(http_status, resp_headers, html_content, cleaner)
    static_non_form = sum(1 for el in cleaner.elements if el.tag != "form")
    static_gate, _ = detect_access_gate(cleaner.page_title, html_content, static_final_url, element_count=static_non_form)
    blocked = bool(static_gate or set(bot_signals) - {"spa_empty_shell", "countdown_timer", "challenge_form_only"})
    needs_headless = (
        force_headless
        or skip_static
        or not html_content
        or len(cleaner.elements) == 0
        or bool(bot_signals)
        or blocked
    )

    # -- Tier 3a: Warm Clearcote / Patchright Escalation -> Tier 3b: Slim Camoufox (Gecko) -> Manual
    headless_error: str | None = None
    missing_browser_driver = False
    final_html = html_content
    final_url = static_final_url
    render_status: int | None = None
    render_headers: dict[str, str] = {}
    tried_engines: list[str] = []
    got_through = False
    primary_engine_name = ""

    def _run_browser_tier(
        label: str,
        engine_arg: str,
        render_kwargs: dict[str, Any],
    ) -> tuple[bool, str | None, str]:
        """Run one isolated browser tier (render -> parse -> gate_eval).

        Returns (got_through, gate_type, reported_engine).
        """
        nonlocal cleaner, final_html, final_url, render_status, render_headers
        nonlocal used_headless, tier_used, missing_browser_driver, headless_error

        tried_engines.append(label)
        call_kwargs = dict(render_kwargs)
        if engine_arg != "auto":
            call_kwargs["engine"] = engine_arg

        # 1. Isolated render stage
        try:
            rendered = solver_daemon.render_page_sync(url, **call_kwargs)
        except Exception as exc:
            if isinstance(exc, ModuleNotFoundError) and exc.name == "patchright":
                missing_browser_driver = True
            err_str = str(exc)
            stage_errors[label.lower()] = err_str
            if not headless_error:
                headless_error = err_str
            _log(f"tier3_{label.lower()}_render_error", {"error": err_str})
            return False, None, ""

        rendered_html = (rendered or {}).get("html") or ""
        reported_engine = str((rendered or {}).get("engine") or engine_arg)
        if not rendered_html:
            stage_errors[label.lower()] = "empty_html"
            _log(f"tier3_{label.lower()}_empty", {"reason": "empty_html"})
            return False, None, reported_engine

        cand_url = (rendered or {}).get("final_url") or url
        cand_status = (rendered or {}).get("status")
        cand_headers = dict((rendered or {}).get("headers") or {})

        # 2. Isolated parse stage (never conflated with WAF block!)
        try:
            cand_cleaner = _parse_html(rendered_html, cand_url)
            merge_live_elements(
                cand_cleaner,
                (rendered or {}).get("live_elements"),
                (rendered or {}).get("network_media"),
                cand_url,
            )
        except Exception as exc:
            err_str = str(exc)
            stage_errors[f"{label.lower()}_parse"] = err_str
            _log(f"tier3_{label.lower()}_parse_error", {"error": err_str})
            return False, None, reported_engine

        # 3. Isolated gate evaluation
        cand_gate, _ = _evaluate_page_gate(
            cand_cleaner,
            rendered_html,
            cand_url,
            cand_status,
            used_headless=True,
            static_signals=bot_signals,
            render_headers=cand_headers,
        )
        tier_label = "camoufox:gecko" if (engine_arg == "camoufox" or reported_engine == "camoufox") else f"clearcote:{reported_engine}"
        if cand_gate is None or not used_headless:
            cleaner = cand_cleaner
            final_html = rendered_html
            final_url = cand_url
            render_status = cand_status
            render_headers = cand_headers
            used_headless = True
            tier_used = tier_label

        if cand_gate is None:
            # Only commit cookies and host capability memory when confirmed ungated!
            cookies_dict = (rendered or {}).get("cookies") or {}
            if cookies_dict:
                try:
                    clearance_cache.set_clearance(cand_url, cookies_dict, str((rendered or {}).get("user_agent") or ""))
                except Exception:
                    pass
            remembered_engine = "camoufox" if (engine_arg == "camoufox" or reported_engine == "camoufox") else "clearcote"
            host_capability_cache.remember(url, preferred_engine=remembered_engine, requires_headless=True)
            _log(f"tier3_{label.lower()}_hit", {
                "engine": reported_engine,
                "elements": len(cand_cleaner.elements),
                "got_through": True,
            })
            return True, None, reported_engine

        _log(f"tier3_{label.lower()}_gated", {
            "engine": reported_engine,
            "gate": cand_gate,
            "elements": len(cand_cleaner.elements),
        })
        return False, cand_gate, reported_engine

    if needs_headless:
        _log("tier3_escalate", {"force_headless": force_headless, "bot_signals": bot_signals, "static_elements": len(cleaner.elements)})
        wait_sec = float(cleaner.countdown_seconds + 2) if cleaner.countdown_seconds else 0.0
        render_kwargs = {
            "timeout_seconds": max(35.0, wait_sec + 15.0),
            "initial_cookies": eff_auth.playwright_cookies(url) or None,
            "http_credentials": eff_auth.playwright_credentials(),
            "wait_seconds": wait_sec,
            "allow_media_embeds": is_solver_blocked_embed(url),
        }

        if solver_daemon is not None:
            if prefer_camoufox_first:
                # Host memory says Camoufox won recently -> jump straight to Camoufox
                got_through, camou_gate, primary_engine_name = _run_browser_tier("Camoufox", "camoufox", render_kwargs)
                if not got_through:
                    host_capability_cache.invalidate(url)
                    _log("tier_shortcut_invalidated", {"reason": camou_gate or stage_errors.get("camoufox") or "failed"})
                    got_through, _, _ = _run_browser_tier("Clearcote", "auto", render_kwargs)
            else:
                # Standard cascade: Clearcote primary -> Camoufox secondary
                got_through, clearcote_gate, primary_engine_name = _run_browser_tier("Clearcote", "auto", render_kwargs)
                if not got_through and primary_engine_name != "camoufox":
                    escalate_reason = clearcote_gate or stage_errors.get("clearcote") or stage_errors.get("clearcote_parse") or "empty_render"
                    _log("tier3b_camoufox_escalate", {"reason": escalate_reason, "primary_engine": primary_engine_name or "clearcote"})
                    got_through, _, _ = _run_browser_tier("Camoufox", "camoufox", render_kwargs)

        if blocked and not used_headless:
            _log("manual_verification_required", {"reason": headless_error or "No browser-rendered page available", "tried": tried_engines})
        elif not used_headless and flaresolverr is not None and flaresolverr.is_available():
            try:
                timeout_ms = 45000
                if cleaner.countdown_seconds and cleaner.countdown_seconds > 0:
                    timeout_ms = max(45000, (cleaner.countdown_seconds + 5) * 1000)
                coro = flaresolverr.resolve(url=url, method="GET", max_timeout_ms=timeout_ms)
                if event_loop and event_loop.is_running():
                    resolution = asyncio.run_coroutine_threadsafe(coro, event_loop).result(timeout=float(timeout_ms) / 1000.0 + 5.0)
                else:
                    resolution = asyncio.run(coro)
                if resolution and resolution.response_html:
                    fs_cleaner = _parse_html(resolution.response_html, url)
                    if len(fs_cleaner.elements) > 0 or not html_content:
                        cleaner = fs_cleaner
                        final_html = resolution.response_html
                        used_headless = True
                        tier_used = "flaresolverr"
                        _log("tier3_flaresolverr_hit", {"elements": len(cleaner.elements)})
            except Exception as exc:
                headless_error = headless_error or str(exc)
                stage_errors["flaresolverr"] = str(exc)
                _log("tier3_flaresolverr_error", {"error": str(exc)})

    if not html_content and not used_headless and not blocked:
        detail = headless_error or fetch_error or "Unable to fetch page"
        raise RuntimeError(f"Failed to fetch page: {detail}")

    # Distinguish parse crash or pure browser launch crash from an actual site gate
    has_parse_crash = any(k.endswith("_parse") for k in stage_errors)
    if not used_headless and has_parse_crash and not got_through:
        parse_err = next(v for k, v in stage_errors.items() if k.endswith("_parse"))
        _log("explore_parse_error", {"error": parse_err, "tried": tried_engines})
        return {
            "url": url,
            "title": parsed.netloc,
            "favicon": None,
            "total_elements": 0,
            "ads_stripped": 0,
            "used_headless": False,
            "has_countdown_timer": False,
            "tier_used": tier_used,
            "outcome": "parse_error",
            "stage_errors": stage_errors,
            "bot_signals": bot_signals,
            "gated": False,
            "terminal": True,
            "terminal_reason": f"Explore received the page but failed to parse its HTML: {parse_err}",
            "elements": [],
        }

    gate_type, gate_reason = _evaluate_page_gate(
        cleaner,
        final_html,
        final_url,
        render_status,
        used_headless=used_headless,
        static_signals=bot_signals,
        render_headers=render_headers,
        missing_browser_driver=missing_browser_driver,
        headless_error=headless_error,
        tried_engines=tried_engines,
    )
    if gate_type:
        if not used_headless and headless_error and not html_content:
            outcome = "render_error"
        elif gate_type == "captcha_gate":
            outcome = "gated_captcha"
        elif gate_type == "login_gate":
            outcome = "gated_login"
        else:
            outcome = "gated_waf"
        _log("post_render_gate_detected", {"gate_type": gate_type, "outcome": outcome, "title": cleaner.page_title or "", "tried": tried_engines})
        return {
            "url": url,
            "title": cleaner.page_title or parsed.netloc,
            "favicon": cleaner.favicon_url,
            "total_elements": 0,
            "ads_stripped": len(cleaner.stripped_ads),
            "used_headless": used_headless,
            "has_countdown_timer": cleaner.has_countdown_timer,
            "tier_used": tier_used,
            "outcome": outcome,
            "stage_errors": stage_errors,
            "bot_signals": bot_signals,
            "gated": True,
            "gate_type": gate_type,
            "terminal": True,
            "terminal_reason": gate_reason,
            "elements": [],
        }

    if not used_headless and html_content and not bot_signals:
        host_capability_cache.remember(url, preferred_engine="static", requires_headless=False)

    if adblock is not None:
        adblock.strip_page(cleaner, final_url)
    scored_elements = ElementScorer.score_all(
        cleaner.elements, source_url=final_url, page_title=cleaner.page_title or "",
    )
    if favicons is not None:
        favicons.remember_hint(final_url, cleaner.favicon_url)

    best_elem = next((e for e in scored_elements if getattr(e, "is_best", False)), None)
    telemetry_bus.record(
        level="INFO",
        subsystem="engine:explore",
        message=(
            f"[EXPLORE_RANKED] {final_url}: {len(scored_elements)} elements, "
            f"winner={best_elem.package_name or best_elem.filename_hint or best_elem.text if best_elem else 'none'} "
            f"host={best_elem.mirror_host or best_elem.host if best_elem else 'none'}"
        ),
        context={
            "url": final_url,
            "page_title": (cleaner.page_title or "")[:120],
            "total_elements": len(scored_elements),
            "high_utility": sum(1 for e in scored_elements if e.category == "high_utility"),
            "chrome_demoted": sum(1 for e in scored_elements if getattr(e, "is_chrome", False)),
            "winner_package": best_elem.package_name if best_elem else "",
            "winner_host": (best_elem.mirror_host or best_elem.host) if best_elem else "",
            "winner_role": getattr(best_elem, "payload_role", "") if best_elem else "",
        },
        tier="engine",
    )

    has_actionable = any(e.followable or e.file_kind != "other" for e in scored_elements)
    terminal = len(scored_elements) == 0 or not has_actionable
    terminal_reason = (
        "No downloadable files or followable links were found on this page."
        if terminal
        else None
    )

    return {
        "url": url,
        "title": cleaner.page_title or parsed.netloc,
        "favicon": cleaner.favicon_url,
        "total_elements": len(scored_elements),
        "ads_stripped": len(cleaner.stripped_ads),
        "used_headless": used_headless,
        "has_countdown_timer": cleaner.has_countdown_timer,
        "tier_used": tier_used,
        "outcome": "no_assets" if terminal else "ok",
        "stage_errors": stage_errors,
        "bot_signals": bot_signals,
        "terminal": terminal,
        "terminal_reason": terminal_reason,
        "elements": [elem.to_dict() for elem in scored_elements],
    }
