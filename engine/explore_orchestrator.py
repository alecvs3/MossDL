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
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import replace
from typing import Any

from .url_cleanup import strip_tracking_params
from . import route_http
from .content_disposition import filename_from_disposition
from .dom_cleaner import DomCleaner, is_solver_blocked_embed
from .element_scorer import (
    ElementScorer,
    MatrixElement,
    _MULTILINGUAL_DOWNLOAD_VERBS,
    _SIZE_RE,
    is_captcha_form_data,
    is_mirror_cta_label,
)
from .errors import NeedsUser
from .link_protectors import (
    FILECRYPT_CHECK, OpenedPage, ReadCode, as_elements, filecrypt_links, is_filecrypt, is_keeplinks, open_keeplinks, with_real_names,
)
from .explore_auth import ExploreAuth
from .explore_likely import _CODE_HOSTS, star_likely
from .explore_listing import rank_listing
from .explore_session import is_locker_navigation, source_referer
from .host_refusal import refusal
from .late_content import is_incomplete_spa_shell
from .explore_state_machine import compute_confidence_margin
from .file_classifier import classify_file
from .file_details import name_and_size
from .host_capability import host_capability_cache
from .http_client import clearance_cache
from .live_dom_extractor import extract_best_page_title, extract_structured_media, merge_live_elements
from .telemetry import telemetry_bus
from .explore_mirror_choice import host_trouble
from .background_media import hold_back_background_video
from .choice_panels import Choice, find_choices, rank_choices
from .choice_presses import needs_presses, press_choices, pressed_elements
from .download_sidebar import release_from_sidebar
from .encrypted_paste import is_encrypted_paste
from .explore_form_dialogs import hold_back_form_dialogs
from .explore_mirror_rows import rank_download_controls, rank_mirror_rows
from .explore_other_product import hold_back_helpers
from .explore_systems import not_for_here, prefer_this_system
from .explore_versions import prefer_current_version
from .explore_text_links import declared_text_links
from .page_state_detector import (
    NON_BLOCKING_ESCALATION_SIGNALS, TURNSTILE_WIDGET, analyze_page_state, is_monetized_gate_host, login_required, without_search_forms,
)
from .reliability import has_html_prefix
from .carried_address import CLICKS_REASON, ask_again, asks_for_clicks, carried_address
from .explore_locked import has_known_section, is_locked_section, locked_rows, open_section
from .explore_row_names import name_rows_by_section
from .generated_link import generated_link
from .outgoing_links import is_outgoing_script, led_back, outgoing_target, redirect_target
from .shortlink_resolver import FILE_PAGE_HOSTS, RecursiveShortlinkResolver, is_cloudflare_utility_url
from .explore_trace import ExploreTraceSession

_DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/128.0.0.0 Safari/537.36"
)


def _embedded_shortlink_target(url: str) -> str | None:
    """Return a catalogued shortener's openly embedded target URL (e.g. ouo.io/qs/...?s=https://...)."""
    target = RecursiveShortlinkResolver()._extract_embedded_param_url(url)
    if not target:
        return None
    if ElementScorer.extract_host(target) == ElementScorer.extract_host(url):
        return None
    return target


def _merge_cookie_header(existing: str, fresh: dict[str, str]) -> str:
    """Merge fresh clearance cookies onto an existing Cookie header without duplicating names."""
    jar: dict[str, str] = {}
    for part in existing.split(";"):
        if "=" in part:
            name, value = part.split("=", 1)
            if name.strip():
                jar[name.strip()] = value.strip()
    for name, value in fresh.items():
        if name and value is not None:
            jar[str(name).strip()] = str(value)
    return "; ".join(f"{k}={v}" for k, v in jar.items())

_INCLUDE_FRAGMENT_RE = re.compile(
    r'<include-fragment\b[^>]*\bsrc=["\']([^"\']*expanded_assets[^"\']*)["\'][^>]*>',
    re.I,
)

_POST_RENDER_CAPTCHA_RE = re.compile(
    r"(prove your humanity|verify you are human|are you a robot|"
    r"hcaptcha\.com/1/api\.js|px-captcha)",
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


def _parse_html(html: str, base_url: str) -> DomCleaner:
    """Parse HTML with DomCleaner, flush via close(), and merge generic structured media."""
    cleaner = DomCleaner(base_url=base_url)
    if html:
        cleaner.feed(html)
        cleaner.close()
        cleaner.page_title = extract_best_page_title(html, base_url, cleaner.page_title)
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
    if ctype.lower().split(";", 1)[0] in {"text/html", "application/xhtml+xml"}:
        return False, ""
    is_non_html = bool(ctype) and not _HTML_LIKE_MIME_RE.search(ctype)
    if not is_attachment and not is_non_html:
        return False, ""
    filename = filename_from_disposition(disp) or ""
    if not filename:
        path = urllib.parse.urlsplit(final_url).path
        filename = urllib.parse.unquote(path.rsplit("/", 1)[-1]).strip() or "download"
    return True, filename


_HOST_ARCH_X64_RE = re.compile(r"\b(?:x86_64|x64|win64|amd64|64[-_ ]?bit)\b", re.I)
_HOST_ARCH_ALT_RE = re.compile(r"\b(?:win32|x86(?!_64)|i386|i686|32[-_ ]?bit|arm64|aarch64)\b", re.I)
_DATED_SNAPSHOT_RE = re.compile(r"(?:^|[-_.])(?:19|20)?\d{6}(?:[-_.]|$)")
_SIZED_DOWNLOAD_LABEL_RE = re.compile(
    rf"(?:(?:free|direct|fast|slow|regular)\s+)?"
    rf"(?:{'|'.join(re.escape(v) for v in _MULTILINGUAL_DOWNLOAD_VERBS)})"
    rf"(?:\s+[\w .+-]{{1,28}})?[\s(\[]*{_SIZE_RE.pattern}[)\]]*",
    re.I,
)


_KNOWN_HOSTER_MENTIONS = (
    "rapidgator", "nitroflare", "katfile", "ddownload", "1fichier", "turbobit",
    "mega.nz", "gofile", "pixeldrain", "buzzheavier", "fuckingfast", "mediafire",
    "filecrypt", "safelinking", "linkcrypt", "keeplinks", "datanodes", "vikingfile",
)


def _safe_url_path(raw_url: str) -> str:
    if not raw_url:
        return ""
    try:
        return urllib.parse.urlsplit(raw_url).path[:60]
    except ValueError:
        return ""


def _ranked_diagnostics(cleaner: DomCleaner, scored_elements: list[MatrixElement], final_html: str, final_url: str) -> dict[str, Any]:
    page_host = ElementScorer.extract_host(final_url).lower()
    stripped_by_reason: dict[str, int] = {}
    stripped_ordered = sorted(
        cleaner.stripped_ads,
        key=lambda e: 0 if (getattr(e, "filter_reason", "") or "").startswith("filter_list") else 1,
    )
    stripped_samples: list[dict[str, Any]] = []
    seen_stripped: set[tuple[str, str]] = set()
    for elem in stripped_ordered:
        reason = getattr(elem, "filter_reason", "") or "unknown"
        stripped_by_reason[reason] = stripped_by_reason.get(reason, 0) + 1
        host = ElementScorer.extract_host(elem.target_url).lower() if elem.target_url else ""
        key = (reason, host)
        if len(stripped_samples) < 15 and (key not in seen_stripped or reason.startswith("filter_list")):
            seen_stripped.add(key)
            stripped_samples.append({
                "reason": reason,
                "tag": elem.tag,
                "host": host,
                "path": _safe_url_path(elem.target_url),
                "text": (elem.text or "")[:40],
            })

    non_chrome_other_items = [
        {
            "id": e.id,
            "tag": e.tag,
            "text": (e.text or "")[:60],
            "host": e.mirror_host or e.host,
            "path": _safe_url_path(e.target_url),
            "method": e.method,
            "score": e.score,
            "category": e.category,
            "file_kind": e.file_kind,
            "payload_role": getattr(e, "payload_role", ""),
            "is_shortlink": bool(getattr(e, "is_shortlink", False)),
            "followable": bool(getattr(e, "followable", False)),
            "unfollowable_reason": (getattr(e, "unfollowable_reason", "") or "")[:60],
            "element_id": (getattr(e, "element_id", "") or "")[:40],
            "element_classes": list(getattr(e, "element_classes", []) or [])[:5],
        }
        for e in scored_elements
        if not getattr(e, "is_chrome", False) and e.file_kind != "pictures" and e.score < 60
    ][:20]

    aside_host_samples: list[dict[str, str]] = []
    seen_aside: set[tuple[str, str]] = set()
    for e in scored_elements:
        if not getattr(e, "is_chrome", False):
            continue
        if (getattr(e, "dom_region", "") or "").lower() != "aside":
            continue
        if (e.mirror_host or e.host or "").lower() != page_host:
            continue
        txt = (e.text or "")[:50]
        path = _safe_url_path(e.target_url)
        key = (txt, path)
        if key not in seen_aside:
            seen_aside.add(key)
            aside_host_samples.append({"text": txt, "path": path})
            if len(aside_host_samples) >= 8:
                break

    html_low = (final_html or "").lower()
    return {
        "ads_stripped": len(cleaner.stripped_ads),
        "stripped_by_reason": stripped_by_reason,
        "stripped_samples": stripped_samples,
        "non_chrome_other_items": non_chrome_other_items,
        "aside_host_samples": aside_host_samples,
        "plain_hoster_mentions": sorted(h for h in _KNOWN_HOSTER_MENTIONS if h in html_low),
        "has_cfemail": "data-cfemail" in html_low or "/cdn-cgi/l/email-protection" in html_low,
        "html_chars": len(final_html or ""),
    }


def _host_arch_recency_key(item: MatrixElement) -> tuple[int, int]:
    """Deterministic tie-breaker preferring host architecture (x64 on x86_64) and latest over dated snapshots."""
    sig = f"{item.filename_hint} {item.text} {item.target_url}"
    arch_pref = 0
    if _HOST_ARCH_X64_RE.search(sig):
        arch_pref = 1
    elif _HOST_ARCH_ALT_RE.search(sig):
        arch_pref = -1
    recency = 1 if "latest" in sig.lower() else (-1 if _DATED_SNAPSHOT_RE.search(sig) else 0)
    return (arch_pref, recency)


def rank_page_links(cleaner: DomCleaner, html: str, url: str, *, contextual: bool, original_url: str = "",
                    likely_files_only: bool = False, pressed: list[Choice] | None = None):
    title = cleaner.page_title or ""
    choices = (pressed or find_choices(html, url, cleaner.elements)) if contextual else []
    release_from_sidebar(cleaner.elements, choices)
    items = ElementScorer.score_all(cleaner.elements, source_url=url, page_title=title)
    position: dict[str, int] = {}
    for index, element in enumerate(cleaner.elements):
        position.setdefault(element.target_url.strip(), index)
    for item in items:
        item.dom_order = position.get(item.target_url.strip(), -1)
        if is_cloudflare_utility_url(item.target_url):
            item.score = 0
            item.category = "secondary"
            item.payload_role = "other"
            item.is_chrome = True
            item.is_best = False
            item.followable = False
            item.unfollowable_reason = "Cloudflare utility link"
        elif is_captcha_form_data(item.tag, item.method, item.form_data, item.text):
            item.score = 0
            item.category = "secondary"
            item.payload_role = "other"
            item.is_best = False
    rows = 0
    if contextual:
        rank_download_controls(cleaner.elements, items, page_title=title, source_url=url, original_url=original_url)
        src_host = ElementScorer.extract_host(url) if url else ""
        promoted_sized = False
        for item in items:
            item_region = (item.dom_region or "").lower()
            if (
                item.tag == "a"
                and item.followable
                and not item.is_chrome
                and bool(item.target_url)
                and item.file_kind not in ("pictures", "checksums")
                and item.payload_role != "page_media"
                and item_region in ("main", "article")
                and item.score >= 25
            ):
                label = re.sub(r"\s+", " ", item.text or "").strip()
                if len(label) <= 80 and _SIZED_DOWNLOAD_LABEL_RE.fullmatch(label):
                    size_match = _SIZE_RE.search(label)
                    if size_match and not item.size_hint:
                        item.size_hint = size_match.group(0)
                    item.score = max(80, item.score)
                    item.category = "high_utility"
                    promoted_sized = True
            elif (
                not item.is_chrome
                and item.file_kind not in ("pictures", "checksums")
                and item.payload_role != "page_media"
                and item_region in ("main", "article")
                and item.score < 50
                and ((item.tag != "a" and not item.target_url) or (item.tag == "a" and bool(item.target_url) and item.host != src_host))
                and is_mirror_cta_label(item.text)
            ):
                item.score = 50
                item.category = "candidate"
        if promoted_sized:
            for item in items:
                if item.payload_role == "page_media" or item.file_kind == "pictures":
                    item.score = min(35, item.score)
                    item.category = "secondary"
                    item.is_best = False
        listing = rank_listing(html, url, items)
        rows = rank_mirror_rows(html, url, title, items, cleaner.mirror_rows)
        existing = {item.target_url for item in items}
        text_links = [item for item in declared_text_links(html, url) if item.target_url not in existing]
        if text_links:
            for item in items:
                if item.payload_role == "page_media" or item.file_kind == "pictures":
                    item.score = min(35, item.score)
                    item.category = "secondary"
                    item.is_best = False
            items.extend(text_links)
        hold_back_helpers(items, title)
        hold_back_form_dialogs(html, cleaner.elements, items)
        rank_choices(choices, items, url)
        hold_back_background_video(html, url, title, items)
        ElementScorer._apply_post_rank_hygiene(items)
        # Reconcile is_best after contextual promotions so a lower-scored star never outranks a real download.
        starred = [item for item in items if item.is_best]
        if starred:
            top_non_chrome = max((item.score for item in items if not item.is_chrome and not item.is_best), default=0)
            if max(item.score for item in starred) < top_non_chrome:
                for item in starred:
                    item.is_best = False
        # If multiple non-multipart candidates tie at top score, align is_best to host-arch/recency winner.
        non_chrome = [it for it in items if not it.is_chrome and not it.is_multipart]
        if non_chrome:
            top_score = max(it.score for it in non_chrome)
            if top_score >= 85:
                tied = [it for it in non_chrome if it.score == top_score]
                if len(tied) >= 2 and any(it.is_best for it in tied):
                    winner = max(tied, key=_host_arch_recency_key)
                    if _host_arch_recency_key(winner) > (0, 0):
                        for it in tied:
                            it.is_best = (it is winner)
        prefer_current_version(items, {e.target_url.strip(): e.section_heading for e in cleaner.elements}, title, url, original_url)
        prefer_this_system(items)
        star_likely(items, url, listing=listing, files_only=likely_files_only)
        name_rows_by_section(html, url, items, cleaner.elements)
        items.extend(locked_rows(html, url))

        trouble = {host: host_trouble(host) for host in {item.mirror_host or item.host for item in items}}
        items.sort(
            key=lambda item: (
                not item.is_best,
                bool(item.is_chrome),
                -item.score,
                not_for_here(item),
                trouble[item.mirror_host or item.host],
                -_host_arch_recency_key(item)[0],
                -_host_arch_recency_key(item)[1],
                item.multipart_part,
            )
        )
    return items, rows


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
    if login_required(html or "", final_url, title_str):
        return "login_gate", "Sign in on the site, then retry this page."
    if element_count >= 3 and not title_is_gate:
        return None, None
    sample = f"{title_str}\n{without_search_forms((html or '')[:40000])}"
    if TURNSTILE_WIDGET.search(sample) or _POST_RENDER_CAPTCHA_RE.search(sample):
        return (
            "captcha_gate",
            "Complete human verification in your browser, then retry this page.",
        )
    if re.fullmatch(r"just a moment(?:\.{3}|…)?", title_str, re.I) or re.search(
        r"<title[^>]*>\s*just a moment(?:\.{3}|…)?\s*</title>", sample, re.I,
    ):
        return "verification_gate", "The browser check has not finished. Open the site to check its status."
    return None, None


def _offers_download(item: MatrixElement) -> bool:
    """A download, or a link to a file host, that is there without signing in."""
    if item.is_chrome or item.payload_role == "page_media" or item.file_kind in {"pictures", "checksums"}:
        return False
    # A login <form> or "Sign in to unlock this download" button must never dismiss login_gate.
    if item.tag == "form" and item.payload_role != "core_payload":
        return False
    if re.search(r"\b(?:log ?(?:me )?in|sign ?in|log ?out|sign ?up|register)\b", item.text or "", re.I):
        return False
    hosted = item.followable and ElementScorer.is_storage_host(item.host) and not item.host.endswith(_CODE_HOSTS)
    return item.score >= 70 or (hosted and item.score >= _KEEP_BEHIND_GATE_SCORE)


def _is_captcha_form_item(item: MatrixElement) -> bool:
    return is_captcha_form_data(item.tag, item.method, item.form_data, item.text)


def _has_verification_gate_form(cleaner: DomCleaner) -> bool:
    return any(
        is_captcha_form_data(
            getattr(el, "tag", ""),
            getattr(el, "method", ""),
            getattr(el, "form_inputs", None),
            str(getattr(el, "text", "") or ""),
        )
        for el in getattr(cleaner, "elements", None) or ()
        if not re.search(r"/search\b", urllib.parse.urlsplit(getattr(el, "target_url", "") or "").path, re.I)
    )


def _asks_for_verification(cleaner: DomCleaner) -> bool:
    """A form that says it is a security check, not one that only carries CAPTCHA fields."""
    return any(is_captcha_form_data(el.tag, el.method, None, el.text or "") for el in cleaner.elements)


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
    if gate_type == "captcha_gate" and has_known_section(html):
        gate_type, gate_reason = None, None
    if gate_type == "login_gate":
        # The model's favourite page link proves nothing here: on a sign-in page it is a menu entry.
        ranked, _ = rank_page_links(cleaner, html, final_url, contextual=True, likely_files_only=True)
        offered = next((item for item in ranked if _offers_download(item)), None)
        if offered is None:
            gate_type = "login_gate"
            gate_reason = "Sign in on the source page to unlock the download."
        else:
            gate_type, gate_reason = None, None
            telemetry_bus.record(
                level="INFO", subsystem="engine:explore", tier="engine",
                message="[LOGIN_GATE_DISMISSED] the page offers a download without signing in",
                context={"url": final_url, "text": (offered.text or "")[:60], "host": offered.host, "score": offered.score},
            )
    final_signals = (
        detect_bot_protection(render_status, render_headers or {}, html, cleaner)
        if used_headless
        else static_signals
    )
    if not gate_type and (
        bool({"captcha_gate", "pow_gate"} & set(final_signals))
        or _has_verification_gate_form(cleaner)
    ):
        # On a security-check page the model's favourite is only an advert or navigation. Ordinary pages
        # that embed a CAPTCHA, such as a contact form, keep it as evidence of content.
        ranked, _ = rank_page_links(cleaner, html, final_url, contextual=True,
                                    likely_files_only=_asks_for_verification(cleaner))
        if not any(
            not item.is_chrome
            and item.payload_role != "page_media"
            and item.file_kind not in {"pictures", "checksums"}
            and not _is_captcha_form_item(item)
            and item.score >= 70
            for item in ranked
        ):
            gate_type = "captcha_gate"
            gate_reason = "Complete human verification in your browser, then retry this page."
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
    if not gate_type and set(final_signals) - (NON_BLOCKING_ESCALATION_SIGNALS | {"js_challenge_form"}):
        if non_form_elements < 3 or (render_status in (401, 403, 429, 503)):
            gate_type = "verification_gate"
            gate_reason = "The site is still blocking Explore. Open the page in your browser to continue."
    if gate_type and gate_reason and tried_engines and len(tried_engines) >= 2:
        gate_reason = f"{gate_reason} (Tried {' -> '.join(tried_engines)} before falling back to manual.)"
    return gate_type, gate_reason


# Plain links start at 40; recognised mirror and download controls reach 50.
_KEEP_BEHIND_GATE_SCORE = 50


def links_kept_behind_gate(cleaner: DomCleaner, html: str, final_url: str, original_url: str = "") -> list[MatrixElement]:
    """Real candidates already visible on a gated page. The gate is reported beside them, never instead of them."""
    ranked, _ = rank_page_links(
        cleaner, html, final_url, original_url=original_url, likely_files_only=_asks_for_verification(cleaner),
        contextual=os.getenv("MOSSDL_EXPLORE_CONTEXTUAL_LINKS", "1") != "0",
    )
    page = urllib.parse.urldefrag(final_url).url
    return [
        item for item in ranked
        if item.score >= _KEEP_BEHIND_GATE_SCORE
        and not item.is_chrome
        and item.payload_role != "page_media"
        and item.file_kind not in {"pictures", "checksums"}
        and not _is_captcha_form_item(item)
        and bool(item.target_url)
        and urllib.parse.urldefrag(item.target_url).url != page
        and (item.followable or item.file_kind != "other")
    ]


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
    """Inspect HTTP status, headers, and HTML/DOM for bot protection, WAFs, waiting pages, or JS-only shells."""
    report = analyze_page_state(status, headers, html, cleaner=cleaner)
    signals = list(report.bot_signals)
    for sig in report.waiting_signals:
        if sig not in signals:
            signals.append(sig)
    return signals


def _hydrate_include_fragments(
    html_content: str,
    base_url: str,
    auth: ExploreAuth | None = None,
    *,
    max_fragments: int = 3,
    timeout: float = 6.0,
) -> str:
    """Inline same-origin GitHub-style <include-fragment src='.../expanded_assets/...'> HTML statically."""
    if not html_content or "include-fragment" not in html_content.lower():
        return html_content
    base_host = (urllib.parse.urlsplit(base_url).hostname or "").lower()
    if not base_host:
        return html_content
    fragments: list[str] = []
    seen: set[str] = set()
    for match in _INCLUDE_FRAGMENT_RE.finditer(html_content):
        frag_url = urllib.parse.urljoin(base_url, match.group(1).strip())
        parsed = urllib.parse.urlsplit(frag_url)
        if parsed.scheme not in ("http", "https") or (parsed.hostname or "").lower() != base_host:
            continue
        if frag_url in seen:
            continue
        seen.add(frag_url)
        base_headers = {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
            ),
            "Accept": "text/html,application/xhtml+xml,*/*;q=0.8",
            "Referer": base_url,
        }
        headers = auth.http_headers(frag_url, base_headers) if auth is not None else base_headers
        try:
            req = urllib.request.Request(frag_url, headers=headers)
            with route_http.urlopen(req, timeout=timeout) as resp:
                chunk = resp.read(512 * 1024).decode("utf-8", errors="replace")
                if chunk.strip():
                    fragments.append(chunk)
        except Exception as exc:
            telemetry_bus.record(
                level="DEBUG",
                subsystem="engine:explore",
                message="[INCLUDE_FRAGMENT_SKIP] failed to fetch lazy asset fragment",
                context={"fragment_url": frag_url, "error": str(exc)},
                tier="engine",
            )
        if len(fragments) >= max_fragments:
            break
    if not fragments:
        return html_content
    return html_content + "\n<section class=\"expanded-assets-hydrated\">\n" + "\n".join(fragments) + "\n</section>"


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
    source_url: str = "",
    verified_url: str = "",
    read_code: ReadCode | None = None,
    pass_check: bool = False,
    unwrapped: int = 0,
) -> dict[str, Any]:
    """Run the 4-tier Explore cascade and return a CrawlPageMatrixResponse dict."""
    url = strip_tracking_params(url.strip())
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme not in ("http", "https"):
        raise ValueError("URL must have http or https scheme")

    eff_auth = auth or ExploreAuth()
    tier_used = "static"
    bot_signals: list[str] = []
    trace = ExploreTraceSession("crawl", url, extra={"force_headless": force_headless})

    def _log(stage: str, detail: dict[str, Any]) -> None:
        telemetry_bus.record(
            level="INFO",
            subsystem="engine:explore",
            message=f"[EXPLORE_CASCADE] {stage}",
            context={"url": url, "stage": stage, **detail},
            tier="engine",
        )

    # â”€â”€ Tier 0: Dedicated site plugin fast-path â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€
    def _manual_gate(target: str, gate: str = "monetized_ad_gate",
                     reason: str = "Open this link in your browser to complete the ad step.") -> dict[str, Any]:
        _log("manual_gate", {"gate": gate, "target_host": ElementScorer.extract_host(target)})
        return {
            "url": target, "title": ElementScorer.extract_host(target), "favicon": "",
            "total_elements": 0, "ads_stripped": 0, "used_headless": False,
            "has_countdown_timer": False, "tier_used": tier_used, "outcome": "gated_waf",
            "stage_errors": {}, "bot_signals": [gate], "gated": True,
            "gate_type": gate, "terminal": True,
            "terminal_reason": reason,
            "elements": [],
        }

    def _ended(reason: str, landed: str, event: str = "led_back") -> dict[str, Any]:
        _log(event, {"final_url": landed, "reason": reason})
        trace.finish(outcome="no_assets", final_url=landed, summary={"tier_used": tier_used, "total_elements": 0})
        return {
            "url": url, "title": parsed.netloc, "favicon": "", "total_elements": 0, "ads_stripped": 0,
            "used_headless": False, "has_countdown_timer": False, "tier_used": tier_used, "outcome": "no_assets",
            "stage_errors": {}, "bot_signals": [], "gated": False, "terminal": True, "terminal_reason": reason,
            "elements": [],
        }

    def _open_target(target: str) -> dict[str, Any]:
        """Continue at the address an outgoing link leads to. The first site's sign-in stays behind."""
        host = ElementScorer.extract_host(target).removeprefix("www.")
        _log("outgoing_link", {"target_host": host, "step": unwrapped + 1})
        trace.finish(outcome="ok", final_url=target, summary={"tier_used": "outgoing_link"})
        if host in FILE_PAGE_HOSTS:
            name = urllib.parse.unquote(urllib.parse.urlsplit(target).path.strip("/"))
            row = MatrixElement(id=_elem_id(f"outgoing:{target}"), tag="a", text=f"{host}/{name}", target_url=target,
                                host=host, score=80, category="high_utility", mirror_host=host)
            return {
                "url": target, "title": host, "favicon": "", "total_elements": 1, "ads_stripped": 0,
                "used_headless": False, "has_countdown_timer": False, "tier_used": "outgoing_link", "outcome": "ok",
                "stage_errors": {}, "bot_signals": [], "gated": False, "terminal": False, "terminal_reason": None,
                "elements": [row.to_dict()],
            }
        return orchestrate_explore(
            target, source_url=source_url, force_headless=force_headless, plugins=plugins, media_extractor=media_extractor,
            solver_daemon=solver_daemon, flaresolverr=flaresolverr, event_loop=event_loop, adblock=adblock,
            favicons=favicons, verified_url=verified_url, read_code=read_code, pass_check=pass_check, unwrapped=unwrapped + 1,
        )

    if is_locked_section(url):
        def _rank_opened(html: str, page: str) -> list[MatrixElement]:
            opened = _parse_html(html, page)
            if adblock is not None:
                adblock.strip_page(opened, page)
            return [item for item in rank_page_links(opened, html, page, contextual=True)[0] if item.score > 0 and not item.is_chrome]

        result = open_section(url, solver_daemon, pass_check, _rank_opened,
                              initial_cookies=eff_auth.playwright_cookies(url, verified_url=verified_url) or None)
        trace.finish(outcome=result["outcome"], final_url=url, summary={"tier_used": "locked_section", "total_elements": result["total_elements"]})
        return result

    if is_outgoing_script(url):
        if unwrapped >= 4:
            return _ended("This link only leads through more redirect pages.", url)
        target = outgoing_target(url)
        if not target:
            headers = eff_auth.http_headers(url, base_headers={"User-Agent": _DEFAULT_UA})
            if referer := source_referer(source_url, url):
                headers["Referer"] = referer
            landed = redirect_target(url, headers)
            if landed and (reason := led_back(url, landed, source_url)):
                return _ended(reason, landed)
            if landed and ElementScorer.extract_host(landed) != ElementScorer.extract_host(url):
                target = landed
        if target:
            return _open_target(target)

    if not force_headless and is_monetized_gate_host(url):
        if unwrapped < 4 and (embedded := _embedded_shortlink_target(url)):
            return _open_target(embedded)
        return _manual_gate(url)
    if is_cloudflare_utility_url(url):
        _log("cloudflare_utility_rejected", {"target_host": ElementScorer.extract_host(url)})
        return {
            "url": url,
            "title": ElementScorer.extract_host(url),
            "favicon": "",
            "total_elements": 0,
            "ads_stripped": 0,
            "used_headless": False,
            "has_countdown_timer": False,
            "tier_used": tier_used,
            "outcome": "no_assets",
            "stage_errors": {},
            "bot_signals": [],
            "gated": False,
            "terminal": True,
            "terminal_reason": "This is a Cloudflare utility link, not a downloadable page.",
            "elements": [],
        }

    def _describe_file(link: str) -> tuple[str, str]:
        if plugins is None:
            return "", ""
        name, size = name_and_size(plugins, link)
        return name, _format_size(size)

    def _protected_result(page: OpenedPage, tier: str, browser: bool = False) -> dict[str, Any]:
        elements = as_elements(page.links)
        gated = not elements
        _log("link_protector_gated" if gated else "link_protector_hit", {"tier": tier, "count": len(elements)})
        trace.finish(outcome="gated_captcha" if gated else "ok", final_url=url, summary={"tier_used": tier, "total_elements": len(elements)})
        return {
            "url": url, "title": page.title or parsed.netloc, "favicon": "",
            "total_elements": len(elements), "ads_stripped": 0, "used_headless": browser,
            "has_countdown_timer": False, "tier_used": tier, "outcome": "gated_captcha" if gated else "ok",
            "stage_errors": {}, "bot_signals": [], "gated": gated,
            # A browser session would meet the same image code, so nothing is retried automatically.
            **({"gate_type": "captcha_gate", "verification_url": url, "verification_tried": True} if gated else {}),
            "terminal": gated, "terminal_reason": page.problem or None,
            "elements": [item.to_dict() for item in elements],
        }

    if is_keeplinks(url):
        try:
            opened = open_keeplinks(url, _DEFAULT_UA, read_code)
            return _protected_result(replace(opened, links=with_real_names(opened.links, _describe_file)), "protector:keeplinks")
        except (OSError, ValueError) as exc:
            _log("link_protector_fallback", {"site": "keeplinks", "error": str(exc)})

    if is_filecrypt(url) and solver_daemon is not None and pass_check:
        from .filecrypt_visit import FilecryptVisit
        visit = FilecryptVisit()
        try:
            page = solver_daemon.render_page_sync(
                url, timeout_seconds=visit.seconds + 15, visit=visit, referer=source_referer(source_url, url),
                initial_cookies=eff_auth.playwright_cookies(url, verified_url=verified_url) or None)
            opened = OpenedPage(str(page.get("title") or ""), filecrypt_links(page["html"], url, visit.targets), FILECRYPT_CHECK)
            return _protected_result(replace(opened, problem="") if opened.links else opened, "protector:filecrypt", True)
        except Exception as exc:  # no browser installed, or it crashed: the ordinary cascade can still try
            _log("link_protector_fallback", {"site": "filecrypt", "error": str(exc)})

    if not force_headless and plugins is not None and not is_locker_navigation(url):
        try:
            provider = plugins.provider_for(url)
        except Exception as exc:
            provider = "generic"
            _log("tier0_provider_error", {"error": str(exc)})
        if provider and provider not in ("generic", "page", "media", "shortlink"):
            try:
                has_enum = callable(getattr(plugins, "has_operation", None)) and plugins.has_operation(provider, "enumerate") is True
                resolved = None
                if has_enum:
                    try:
                        resolved = plugins.enumerate(url)
                        if not isinstance(resolved, (list, tuple)):
                            resolved = None
                    except Exception as enum_exc:
                        if isinstance(enum_exc, NeedsUser) and enum_exc.challenge.get("reason") == "countdown_gate":
                            raise
                        _log("tier0_enumerate_fallback", {"provider": provider, "error": str(enum_exc)})
                        resolved = None
                if not resolved:
                    resolved = plugins.resolve(url)
                if resolved:
                    from pathlib import PurePosixPath
                    from .archive_joiner import MultiPartDetector
                    from .element_scorer import apply_multipart_grouping

                    folder_items = [it for it in resolved if (it.metadata or {}).get("type") == "folder"]
                    file_items = [it for it in resolved if (it.metadata or {}).get("type") != "folder"]
                    if not file_items:
                        file_items = list(resolved)
                    all_node_ids = {
                        str((it.metadata or {}).get("node") or it.item_id or "")
                        for it in resolved
                    }
                    root_folder_title = ""
                    for f_item in folder_items:
                        parent_id = str((f_item.metadata or {}).get("parent_id") or "")
                        if (not parent_id or parent_id not in all_node_ids) and f_item.display_name:
                            root_folder_title = str(f_item.display_name).strip()
                            break
                    if not root_folder_title and file_items:
                        top_dirs = {
                            PurePosixPath(it.relative_path).parts[0]
                            for it in file_items
                            if it.relative_path and len(PurePosixPath(it.relative_path).parts) >= 2
                        }
                        if len(top_dirs) == 1:
                            root_folder_title = next(iter(top_dirs)).strip()

                    source_counts: dict[str, int] = {}
                    for item in file_items:
                        if item.source_url:
                            source_counts[item.source_url] = source_counts.get(item.source_url, 0) + 1
                    elems: list[MatrixElement] = []
                    all_pictures = bool(file_items) and all(
                        classify_file(filename=it.display_name, source_url=it.direct_url or it.source_url or "").category == "pictures"
                        for it in file_items
                    )
                    plugin_col_title = root_folder_title or parsed.netloc.removeprefix("www.")
                    plugin_col_subtype = "gallery" if all_pictures else "folder"
                    for item_idx, item in enumerate(file_items, start=1):
                        # Preserve canonical plugin source_url whenever possible so Downloads
                        # routes through the site plugin (decryption, auth/cookies, refresh)
                        # instead of a raw/ephemeral CDN URL. Item-level selection is carried
                        # via `item_id` -> `selected_item_ids`.
                        use_source = bool(item.source_url) and (
                            len(file_items) == 1
                            or source_counts.get(item.source_url, 0) == 1
                            or bool(item.postprocess)
                            or bool(item.item_id)
                        )
                        chosen_url = item.source_url if use_source else (item.direct_url or item.source_url)
                        display_name = item.display_name or item.source_url
                        mp = MultiPartDetector.detect(display_name) if display_name else None
                        is_mp = bool(mp and mp.is_multipart and len(mp.base_name.strip(" _-.")) > 1)
                        sub_path: list[str] = []
                        if item.relative_path:
                            parts = list(PurePosixPath(item.relative_path).parts[:-1])
                            if parts and root_folder_title and parts[0] == root_folder_title:
                                parts = parts[1:]
                            sub_path = [seg for seg in parts if seg]
                        if len(file_items) >= 2 and not is_mp:
                            sub_path = [plugin_col_title, *sub_path]
                        elems.append(
                            MatrixElement(
                                id=_elem_id(f"plugin:{provider}:{item.item_id or item.direct_url or item.source_url}"),
                                tag="a",
                                text=display_name,
                                target_url=chosen_url,
                                source_url=chosen_url,
                                host=ElementScorer.extract_host(item.source_url or chosen_url),
                                score=95,
                                category="high_utility",
                                filename_hint=item.display_name or "",
                                size_hint=_format_size(item.size),
                                file_kind=classify_file(filename=item.display_name, source_url=chosen_url).category,
                                followable=False,
                                unfollowable_reason="Resolved by site plugin",
                                is_multipart=is_mp,
                                multipart_base=mp.base_name if is_mp and mp else "",
                                multipart_part=mp.part_number if is_mp and mp else 0,
                                multipart_total=len(file_items) if (len(file_items) >= 2 and not is_mp) else 0,
                                multipart_format=mp.format_type if is_mp and mp else "",
                                package_name=plugin_col_title if (len(file_items) >= 2 and not is_mp) else "",
                                group_path=sub_path,
                                collection_subtype=plugin_col_subtype if (len(file_items) >= 2 and not is_mp) else "",
                                track_number=item_idx if (len(file_items) >= 2 and not is_mp) else None,
                                item_id=str(item.item_id) if item.item_id is not None else None,
                            )
                        )
                    apply_multipart_grouping(elems, boost_score=False)
                    elems.sort(
                        key=lambda el: (
                            (el.package_name or el.multipart_base or "").lower(),
                            el.multipart_part if el.is_multipart else 0,
                            (el.filename_hint or el.text or "").lower(),
                        )
                    )
                    page_title = (
                        root_folder_title
                        or (file_items[0].display_name if len(file_items) == 1 and file_items[0].display_name else "")
                        or next((el.package_name for el in elems if el.package_name), "")
                        or parsed.netloc.removeprefix("www.")
                    )
                    _log("tier0_plugin_hit", {"provider": provider, "count": len(elems), "enumerated": has_enum, "title": page_title})
                    return {
                        "url": url,
                        "title": page_title,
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
                if isinstance(exc, NeedsUser) and exc.challenge.get("reason") == "countdown_gate":
                    return _manual_gate(url, "countdown_gate", "Complete the download countdown on the site, then retry.")
                _log("tier0_plugin_fallback", {"provider": provider, "error": str(exc)})

    # ── Tier 1a: Universal Media Extractor (yt-dlp playlists/albums + single videos) ───
    if not force_headless and media_extractor is not None and getattr(media_extractor, "available", False):
        if media_extractor.can_handle(url):
            yt_opts = eff_auth.ytdlp_options(url)
            low_url = url.lower()
            looks_collection = any(
                k in low_url
                for k in (
                    "/sets/", "/album/", "/albums/", "/playlist", "list=",
                    "/series/", "/season/", "/channels/", "/collection/",
                    "/discography", "/releases",
                )
            )
            inspected = media_extractor.inspect_media(url, extra_opts=yt_opts) if looks_collection else None
            if inspected and inspected.get("tree_items"):
                album_title = str(inspected.get("title") or parsed.netloc)
                media_subtype = "album" if inspected.get("is_audio_collection") else "playlist"
                total_tracks = sum(
                    1
                    for _it in inspected["tree_items"]
                    if (_it.get("metadata") or {}).get("type") != "folder" and not _it.get("drm_protected")
                )
                tree_elems: list[MatrixElement] = []
                for idx, item in enumerate(inspected["tree_items"], start=1):
                    meta = item.get("metadata") or {}
                    if meta.get("type") == "folder" or item.get("drm_protected"):
                        continue
                    src = str(item.get("source_url") or meta.get("source_url") or "").strip()
                    if not src:
                        continue
                    disp = str(item.get("display_name") or src)
                    t_num = item.get("track_number") if isinstance(item.get("track_number"), int) else idx
                    tree_elems.append(
                        MatrixElement(
                            id=_elem_id(f"media_tree:{item.get('item_id') or src}"),
                            tag="a",
                            text=f"{t_num:02d}. {disp}" if isinstance(t_num, int) else disp,
                            target_url=src,
                            source_url=src,
                            host=ElementScorer.extract_host(src),
                            score=95,
                            category="high_utility",
                            filename_hint=disp,
                            file_kind="music" if inspected.get("is_audio_collection") else "video",
                            followable=False,
                            unfollowable_reason="Media track ready to download",
                            media_extractor=str(inspected.get("extractor") or "yt-dlp"),
                            group_path=[album_title],
                            package_name=album_title,
                            collection_subtype=media_subtype,
                            multipart_part=t_num if isinstance(t_num, int) else None,
                            multipart_total=total_tracks if total_tracks > 1 else None,
                            duration=item.get("duration"),
                            track_number=t_num if isinstance(t_num, int) else None,
                            quality_badge=item.get("quality_badge"),
                            media_options={"trackMetadata": meta},
                        )
                    )
                if tree_elems:
                    _log("tier1_media_collection_hit", {"count": len(tree_elems), "title": album_title})
                    return {
                        "url": url,
                        "title": album_title,
                        "favicon": "",
                        "total_elements": len(tree_elems),
                        "ads_stripped": 0,
                        "used_headless": False,
                        "has_countdown_timer": False,
                        "tier_used": "media_collection",
                        "bot_signals": [],
                        "terminal": False,
                        "terminal_reason": None,
                        "elements": [e.to_dict() for e in tree_elems],
                    }

            extracted = media_extractor.extract(url, extra_opts=yt_opts)
            if extracted:
                media_elems = _media_result_to_elements(url, extracted)
                for me in media_elems:
                    me.source_url = url
                    if me.format_id:
                        me.media_options = {"mediaFormatId": me.format_id}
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

    # ── Tier 1b: gallery-dl for 350+ image/art/booru/social galleries ────────
    # Skip general blog/CMS hosts where posts embed file-locker download links
    # (otherwise gallery-dl hijacks the page and returns only blog screenshots).
    _BLOG_CMS_SKIP_GALLERY = ("blogspot.com", "blogger.com", "wordpress.com", "wixsite.com", "medium.com")
    _host_for_gdl = (parsed.hostname or "").lower().removeprefix("www.")
    _skip_gdl_blog = any(_host_for_gdl == b or _host_for_gdl.endswith("." + b) for b in _BLOG_CMS_SKIP_GALLERY)
    if _skip_gdl_blog:
        _log("tier1b_gallery_skipped_blog", {"host": _host_for_gdl})
    if not force_headless and not _skip_gdl_blog:
        try:
            from .gallery_extractor import GalleryExtractor
            gdl = GalleryExtractor()
            if gdl.can_handle(url):
                gal = gdl.enumerate(url)
                if gal and gal.get("resolved_items"):
                    gal_title = str(gal.get("title") or parsed.netloc)
                    gal_total = len(gal["resolved_items"])
                    gal_elems = [
                        MatrixElement(
                            id=_elem_id(f"gdl:{item.item_id or item.direct_url}"),
                            tag="a",
                            text=item.display_name,
                            target_url=item.direct_url or item.source_url,
                            source_url=item.direct_url or item.source_url,
                            host=ElementScorer.extract_host(item.direct_url or item.source_url),
                            score=94,
                            category="high_utility",
                            filename_hint=item.display_name,
                            file_kind=classify_file(filename=item.display_name, source_url=item.direct_url or "").category,
                            followable=False,
                            unfollowable_reason="Gallery asset ready to download",
                            media_extractor=str(gal.get("extractor") or "gallery-dl"),
                            group_path=[gal_title],
                            package_name=gal_title,
                            collection_subtype="gallery",
                            multipart_total=gal_total if gal_total > 1 else 0,
                            track_number=(item.metadata or {}).get("track_number") or idx,
                        )
                        for idx, item in enumerate(gal["resolved_items"], start=1)
                    ]
                    # Mixed creator posts often list the cover before the actual
                    # attachment. Preserve provider order within each group.
                    if any(e.file_kind in {"archives", "applications", "disk_images"}
                           or e.filename_hint.lower().endswith((".package", ".ts4script")) for e in gal_elems):
                        for elem in gal_elems:
                            if elem.file_kind == "pictures":
                                elem.score = 35
                                elem.category = "secondary"
                                elem.payload_role = "page_media"
                        gal_elems.sort(key=lambda elem: elem.score, reverse=True)
                    _log("tier1b_gallery_hit", {"count": len(gal_elems), "extractor": gal.get("extractor")})
                    return {
                        "url": url,
                        "title": gal_title,
                        "favicon": "",
                        "total_elements": len(gal_elems),
                        "ads_stripped": 0,
                        "used_headless": False,
                        "has_countdown_timer": False,
                        "tier_used": f"gallery:{gal.get('extractor', 'gallery-dl')}",
                        "bot_signals": [],
                        "terminal": False,
                        "terminal_reason": None,
                        "elements": [e.to_dict() for e in gal_elems],
                    }
                _log("tier1b_gallery_empty", {"url": url})
        except Exception as exc:
            _log("tier1b_gallery_fallback", {"error": str(exc)})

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
        referer = source_referer(source_url, url)
        try:
            req = urllib.request.Request(url, headers=req_headers)
            if referer:
                req.add_header("Referer", referer)
            with route_http.urlopen(req, timeout=12.0) as resp:
                raw_status = getattr(resp, "status", 200)
                http_status = raw_status if isinstance(raw_status, int) else 200
                resp_headers = dict(resp.headers.items())
                raw_final_url = getattr(resp, "geturl", lambda: url)()
                static_final_url = raw_final_url if isinstance(raw_final_url, str) and raw_final_url else url
                set_cookies = resp.headers.get_all("Set-Cookie") if hasattr(resp.headers, "get_all") else []
                if set_cookies:
                    from http.cookies import SimpleCookie
                    from .http_client import clearance_cache as _static_cl_cache
                    parsed_ck: dict[str, str] = {}
                    for raw_sc in set_cookies:
                        jar = SimpleCookie()
                        try:
                            jar.load(raw_sc)
                        except Exception:
                            continue
                        for ck_name, morsel in jar.items():
                            if morsel.value:
                                parsed_ck[ck_name] = morsel.value
                    if parsed_ck:
                        existing_cl = _static_cl_cache.get_clearance(static_final_url)
                        merged_ck = {**(existing_cl.cookies if existing_cl else {}), **parsed_ck}
                        _static_cl_cache.set_clearance(static_final_url, merged_ck, _DEFAULT_UA)
                is_direct, direct_name = _is_direct_file_response(resp_headers, static_final_url)
                prefix = resp.read(512) if is_direct else b""
                if is_direct and has_html_prefix(prefix):
                    _log("tier2_file_probe_rejected", {"reason": "HTML signature in advertised file"})
                    is_direct = False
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
                raw_bytes = prefix + resp.read(2 * 1024 * 1024 - len(prefix))
                content_type = resp.headers.get("Content-Type", "")
                # Early structured collection sniff (S3 XML, RSS/Atom/Sitemap XML, Open-Dir HTML)
                # Prevents DomCleaner / headless browser launch on XML feeds or autoindex listings.
                from .feed_extractor import is_xml_feed_response, parse_feed_bytes
                from .opendir_extractor import (
                    is_open_directory_html,
                    is_s3_bucket_xml,
                    parse_open_directory_html,
                    parse_s3_bucket_xml,
                )
                col_res = None
                if is_s3_bucket_xml(raw_bytes):
                    col_res = parse_s3_bucket_xml(raw_bytes, static_final_url)
                elif is_xml_feed_response(content_type, raw_bytes):
                    col_res = parse_feed_bytes(raw_bytes, static_final_url)
                elif is_open_directory_html(raw_bytes):
                    col_res = parse_open_directory_html(raw_bytes, static_final_url)
                if col_res and col_res.get("resolved_items"):
                    col_title = str(col_res.get("title") or parsed.netloc)
                    col_kind = str(col_res.get("kind") or "collection")
                    col_subtype = "feed" if col_kind == "feed" else "folder"
                    col_total = len(col_res["resolved_items"])
                    col_elems = [
                        MatrixElement(
                            id=_elem_id(f"{col_kind}:{item.item_id or item.direct_url}"),
                            tag="a",
                            text=item.display_name,
                            target_url=item.direct_url or item.source_url,
                            source_url=item.direct_url or item.source_url,
                            host=ElementScorer.extract_host(item.direct_url or item.source_url),
                            score=96,
                            category="high_utility",
                            filename_hint=item.display_name,
                            size_hint=_format_size(item.size),
                            file_kind=classify_file(filename=item.display_name, source_url=item.direct_url or "").category,
                            followable=False,
                            unfollowable_reason=f"Listed in {col_kind}",
                            group_path=[seg for seg in (item.relative_path or col_title).split("/") if seg],
                            package_name=col_title,
                            collection_subtype=col_subtype,
                            multipart_total=col_total if col_total > 1 else 0,
                            duration=(item.metadata or {}).get("duration"),
                            track_number=(item.metadata or {}).get("track_number") or idx,
                        )
                        for idx, item in enumerate(col_res["resolved_items"], start=1)
                    ]
                    _log("tier2_structured_collection_hit", {"kind": col_kind, "count": len(col_elems)})
                    return {
                        "url": url,
                        "title": col_title,
                        "favicon": "",
                        "total_elements": len(col_elems),
                        "ads_stripped": 0,
                        "used_headless": False,
                        "has_countdown_timer": False,
                        "tier_used": f"structured:{col_kind}",
                        "bot_signals": [],
                        "terminal": False,
                        "terminal_reason": None,
                        "elements": [e.to_dict() for e in col_elems],
                    }

                charset = "utf-8"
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
        html_content = _hydrate_include_fragments(html_content, static_final_url, eff_auth)
        try:
            cleaner = _parse_html(html_content, static_final_url)
        except Exception as exc:
            stage_errors["static_parse"] = str(exc)
            _log("tier2_parse_error", {"error": str(exc)})

    if is_monetized_gate_host(static_final_url) and not force_headless:
        if unwrapped < 4 and (embedded := _embedded_shortlink_target(static_final_url)):
            return _open_target(embedded)
        return _manual_gate(static_final_url)
    if unwrapped < 4 and (target := carried_address(html_content, static_final_url, url)
                          or generated_link(cleaner.elements, cleaner.page_title or "", static_final_url)):
        return _open_target(target)
    if is_filecrypt(static_final_url) and (links := filecrypt_links(html_content, static_final_url)):
        return _protected_result(OpenedPage(cleaner.page_title or "", links), "protector:filecrypt")
    bot_signals = detect_bot_protection(http_status, resp_headers, html_content, cleaner)
    # Permanent HTTP gone responses (without WAF/challenge signals) will never recover
    # in a headless browser; fail immediately instead of burning Clearcote + Camoufox.
    # Keep soft-404 pages that still contain extracted links alive.
    if not force_headless and not bot_signals and (
        http_status in (410, 451) or (http_status == 404 and len(cleaner.elements) == 0)
    ):
        _log("permanent_http_error", {"http_status": http_status, "error": fetch_error or f"HTTP {http_status}"})
        raise RuntimeError(f"Failed to fetch page: {fetch_error or f'HTTP {http_status}'}")
    static_non_form = sum(1 for el in cleaner.elements if el.tag != "form")
    static_gate, _ = detect_access_gate(cleaner.page_title, html_content, static_final_url, element_count=static_non_form)
    blocked = bool(static_gate or set(bot_signals) - NON_BLOCKING_ESCALATION_SIGNALS)
    # A lone POST unlock button flagged only with disabled_download_wait cannot be clicked
    # by a passive render; skip the wasted browser launch and return it directly.
    only_post_unlock = (
        not force_headless
        and not skip_static
        and not is_encrypted_paste(url)
        and not static_gate
        and set(bot_signals) == {"disabled_download_wait"}
        and len(cleaner.elements) == 1
        and cleaner.elements[0].tag == "button"
        and (cleaner.elements[0].method or "").upper() == "POST"
    )
    if only_post_unlock:
        _log("static_post_button_skip_render", {
            "url": static_final_url,
            "button_text": (cleaner.elements[0].text or "")[:60],
        })
    needs_headless = (
        not only_post_unlock
        and (
            force_headless
            or skip_static
            or is_encrypted_paste(url)
            or not html_content
            or len(cleaner.elements) == 0
            or bool(bot_signals)
            or blocked
        )
    )
    has_browser_solver = solver_daemon is not None or (flaresolverr is not None and flaresolverr.is_available())
    low_confidence_triggered = False
    if not needs_headless and not only_post_unlock and html_content and has_browser_solver:
        has_scripts = bool(re.search(r"<script\b", html_content, re.I))
        has_js_controls = any(el.tag in ("button", "form") for el in cleaner.elements)
        has_iframes = bool(re.search(r"<iframe\b", html_content, re.I))
        if has_scripts or has_js_controls or has_iframes:
            static_items, _ = rank_page_links(
                cleaner,
                html_content,
                static_final_url, original_url=url,
                contextual=os.getenv("MOSSDL_EXPLORE_CONTEXTUAL_LINKS", "1") != "0",
            )
            margin_info = compute_confidence_margin(static_items, has_scripts=has_scripts)
            _legacy_re = re.compile(
                r"\b(?:legacy|old\s+version|archived|deprecated|decommissioned|retired|defunct|discontinued|dead\s+link|offline)\b|/legacy/",
                re.I,
            )
            static_hi = [it for it in static_items if not it.is_chrome and it.score >= 70]
            only_legacy_with_dynamic = (
                (has_js_controls or has_iframes)
                and (has_scripts or has_iframes)
                and bool(static_hi)
                and all(_legacy_re.search(f"{it.text} {it.target_url}") for it in static_hi)
            )
            if margin_info["low_confidence"] or only_legacy_with_dynamic:
                telemetry_bus.record(
                    level="INFO",
                    subsystem="engine:explore",
                    message=f"[EXPLORE_CASCADE] low_confidence_escalate: {static_final_url}",
                    context={
                        "url": static_final_url,
                        "top_score": margin_info["top_score"],
                        "runner_up_score": margin_info["runner_up_score"],
                        "margin": margin_info["margin"],
                        "has_scripts": has_scripts,
                        "has_js_controls": has_js_controls,
                    },
                    tier="engine",
                )
                low_confidence_triggered = True
                needs_headless = True

    def _classify_launch_reason() -> str:
        if force_headless:
            return "force_headless"
        if skip_static:
            return "host_memory"
        if is_encrypted_paste(url):
            return "encrypted_paste"
        if bot_signals:
            return "bot_signals:" + ",".join(sorted(set(bot_signals)))
        if static_gate:
            return f"static_gate:{static_gate}"
        if low_confidence_triggered:
            return "low_confidence"
        if fetch_error:
            return "fetch_error"
        if not html_content:
            return "empty_html"
        if len(cleaner.elements) == 0:
            return "no_static_elements"
        return "other"

    browser_launch_reason = _classify_launch_reason() if needs_headless else ""
    static_urls = {
        str(getattr(el, "target_url", "") or "").strip()
        for el in cleaner.elements
        if getattr(el, "target_url", "")
    }
    static_element_count = len(cleaner.elements)

    def _build_direct_download_result(
        dl_url: str,
        filename: str,
        *,
        tier_label: str,
        mime_hint: str | None = None,
        size_hint: str = "",
        used_browser: bool = True,
    ) -> dict[str, Any]:
        resolved_name = (filename or "").strip() or urllib.parse.unquote(
            urllib.parse.urlsplit(dl_url).path.rsplit("/", 1)[-1]
        ).strip() or "download"
        classified = classify_file(mime=mime_hint, filename=resolved_name, source_url=dl_url).category
        file_kind = classified if classified != "other" else "archives"
        reason = (
            "Direct .torrent file (BitTorrent swarm downloads are not supported)"
            if file_kind == "torrents"
            else "Direct downloadable file"
        )
        direct_elem = MatrixElement(
            id=_elem_id(f"direct:{dl_url}"),
            tag="a",
            text=resolved_name,
            target_url=dl_url,
            source_url=None,
            host=ElementScorer.extract_host(dl_url),
            score=100,
            category="high_utility",
            filename_hint=resolved_name,
            size_hint=size_hint,
            file_kind=file_kind,
            followable=False,
            unfollowable_reason=reason,
            is_best=True,
        )
        return {
            "url": url,
            "title": resolved_name,
            "favicon": None,
            "total_elements": 1,
            "ads_stripped": 0,
            "used_headless": used_browser,
            "has_countdown_timer": False,
            "tier_used": tier_label,
            "outcome": "direct_file",
            "stage_errors": stage_errors,
            "bot_signals": bot_signals,
            "gated": False,
            "terminal": False,
            "terminal_reason": None,
            "elements": [direct_elem.to_dict()],
        }

    def _probe_direct_download(target_url: str) -> tuple[str, str, str | None, str, bool]:
        """Best-effort short Range probe after browser hit 'Download is starting'."""
        probe_headers = eff_auth.http_headers(
            target_url,
            base_headers={
                "User-Agent": _DEFAULT_UA,
                "Range": "bytes=0-511",
            },
        )
        referer = source_referer(source_url, target_url)
        try:
            req = urllib.request.Request(target_url, headers=probe_headers)
            if referer:
                req.add_header("Referer", referer)
            with route_http.urlopen(req, timeout=8.0) as resp:
                hdrs = dict(resp.headers.items())
                p_final = getattr(resp, "geturl", lambda: target_url)() or target_url
                is_direct, d_name = _is_direct_file_response(hdrs, p_final)
                prefix = resp.read(512) if is_direct else b""
                if is_direct and not has_html_prefix(prefix):
                    lower_h = {k.lower(): str(v) for k, v in hdrs.items()}
                    ctype = lower_h.get("content-type", "").split(";", 1)[0].strip() or None
                    clen = lower_h.get("content-length", "")
                    if not clen.isdigit():
                        crange = lower_h.get("content-range", "")
                        if "/" in crange and crange.rsplit("/", 1)[-1].strip().isdigit():
                            clen = crange.rsplit("/", 1)[-1].strip()
                    sz = _format_size(int(clen)) if clen.isdigit() else ""
                    return p_final, d_name, ctype, sz, True
        except Exception as probe_exc:
            _log("tier3_direct_download_probe_failed", {"url": target_url, "error": str(probe_exc)})
        fallback_name = urllib.parse.unquote(
            urllib.parse.urlsplit(target_url).path.rsplit("/", 1)[-1]
        ).strip() or "download"
        return target_url, fallback_name, None, "", False

    # -- Tier 3a: Warm Clearcote / Patchright Escalation -> Tier 3b: Slim Camoufox (Gecko) -> Manual
    headless_error: str | None = None
    missing_browser_driver = False
    final_html = html_content
    final_url = static_final_url
    if trace.enabled and html_content:
        trace.record_step(
            "static",
            url=static_final_url,
            title=cleaner.page_title or "",
            html=html_content,
            meta={"bot_signals": list(bot_signals), "elements": len(cleaner.elements)},
        )
    render_status: int | None = None
    render_headers: dict[str, str] = {}
    tried_engines: list[str] = []
    got_through = False
    solver_tried = False
    primary_engine_name = ""
    direct_download_result: dict[str, Any] | None = None
    incomplete_shell_reason = ""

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
        nonlocal direct_download_result, incomplete_shell_reason

        tried_engines.append(label)
        call_kwargs = dict(render_kwargs)
        if engine_arg != "auto":
            call_kwargs["engine"] = engine_arg

        # 1. Isolated render stage
        render_t0 = time.perf_counter()
        try:
            rendered = solver_daemon.render_page_sync(url, **call_kwargs)
        except Exception as exc:
            if isinstance(exc, ModuleNotFoundError) and exc.name == "patchright":
                missing_browser_driver = True
            err_str = str(exc)
            if "download is starting" in err_str.lower():
                tier_label = (
                    "camoufox:gecko:direct_download"
                    if engine_arg == "camoufox"
                    else f"clearcote:{label.lower()}:direct_download"
                )
                dl_url, dl_name, dl_mime, dl_size, probed_ok = _probe_direct_download(url)
                direct_download_result = _build_direct_download_result(
                    dl_url,
                    dl_name,
                    tier_label=tier_label,
                    mime_hint=dl_mime,
                    size_hint=dl_size,
                    used_browser=True,
                )
                _log("tier3_direct_download_detected", {
                    "engine": label,
                    "url": dl_url,
                    "filename": dl_name,
                    "file_kind": direct_download_result["elements"][0]["file_kind"],
                    "probed": probed_ok,
                })
                return False, "direct_download", engine_arg
            stage_errors[label.lower()] = err_str
            if not headless_error:
                headless_error = err_str
            _log(f"tier3_{label.lower()}_render_error", {"error": err_str})
            return False, None, ""

        reported_engine = str((rendered or {}).get("engine") or engine_arg)
        if isinstance(rendered, dict) and rendered.get("is_direct_download"):
            dl_url = str(rendered.get("download_url") or rendered.get("final_url") or url)
            dl_hdrs = {str(k).lower(): str(v) for k, v in (rendered.get("headers") or {}).items()}
            dl_name = str(rendered.get("suggested_filename") or "").strip()
            if not dl_name:
                _, dl_name = _is_direct_file_response(dl_hdrs, dl_url)
            dl_mime = dl_hdrs.get("content-type", "").split(";", 1)[0].strip() or None
            clen = dl_hdrs.get("content-length", "")
            dl_size = _format_size(int(clen)) if clen.isdigit() else ""
            cookies_dict = rendered.get("cookies") or {}
            if cookies_dict:
                try:
                    clearance_cache.set_clearance(dl_url, cookies_dict, str(rendered.get("user_agent") or ""))
                except Exception:
                    pass
            tier_label = (
                "camoufox:gecko:direct_download"
                if (engine_arg == "camoufox" or reported_engine == "camoufox")
                else f"clearcote:{reported_engine}:direct_download"
            )
            direct_download_result = _build_direct_download_result(
                dl_url,
                dl_name,
                tier_label=tier_label,
                mime_hint=dl_mime,
                size_hint=dl_size,
                used_browser=True,
            )
            _log("tier3_direct_download_detected", {
                "engine": reported_engine,
                "url": dl_url,
                "filename": direct_download_result["title"],
                "file_kind": direct_download_result["elements"][0]["file_kind"],
                "probed": False,
            })
            return False, "direct_download", reported_engine

        rendered_html = (rendered or {}).get("html") or ""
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
        if trace.enabled:
            trace.record_step(
                label.lower(),
                url=cand_url,
                title=cand_cleaner.page_title or "",
                html=rendered_html,
                meta={
                    "engine": reported_engine,
                    "tier_label": tier_label,
                    "status": cand_status,
                    "gate": cand_gate,
                    "elements": len(cand_cleaner.elements),
                },
            )
        if cand_gate is None or not used_headless:
            cleaner = cand_cleaner
            final_html = rendered_html
            final_url = cand_url
            render_status = cand_status
            render_headers = cand_headers
            used_headless = True
            tier_used = tier_label

        render_elapsed_ms = int((time.perf_counter() - render_t0) * 1000)
        cand_urls = {
            str(getattr(el, "target_url", "") or "").strip()
            for el in cand_cleaner.elements
            if getattr(el, "target_url", "")
        }
        browser_added_link_count = len(cand_urls - static_urls)
        browser_added_elements = max(0, len(cand_cleaner.elements) - static_element_count)

        cand_shell_reason = (
            is_incomplete_spa_shell(rendered_html, cand_cleaner.elements)
            if cand_gate is None
            else ""
        )
        shell_retried = False
        if cand_shell_reason and float(call_kwargs.get("wait_seconds") or 0.0) < 2.0:
            shell_retried = True
            retry_kwargs = dict(call_kwargs)
            retry_kwargs["wait_seconds"] = max(float(call_kwargs.get("wait_seconds") or 0.0), 2.5)
            fresh_cookies = (rendered or {}).get("cookies") or {}
            if fresh_cookies:
                merged_cookies = dict(retry_kwargs.get("initial_cookies") or {})
                merged_cookies.update(fresh_cookies)
                retry_kwargs["initial_cookies"] = merged_cookies
            _log(f"tier3_{label.lower()}_incomplete_shell_retry", {
                "engine": reported_engine,
                "reason": cand_shell_reason,
                "elements": len(cand_cleaner.elements),
                "html_chars": len(rendered_html),
                "wait_seconds": retry_kwargs["wait_seconds"],
            })
            try:
                retry_rendered = solver_daemon.render_page_sync(url, **retry_kwargs)
                retry_html = (retry_rendered or {}).get("html") or ""
                if retry_html:
                    retry_url = (retry_rendered or {}).get("final_url") or cand_url
                    retry_status = (retry_rendered or {}).get("status")
                    retry_headers = dict((retry_rendered or {}).get("headers") or {})
                    retry_cleaner = _parse_html(retry_html, retry_url)
                    merge_live_elements(
                        retry_cleaner,
                        (retry_rendered or {}).get("live_elements"),
                        (retry_rendered or {}).get("network_media"),
                        retry_url,
                    )
                    retry_gate, _ = _evaluate_page_gate(
                        retry_cleaner,
                        retry_html,
                        retry_url,
                        retry_status,
                        used_headless=True,
                        static_signals=bot_signals,
                        render_headers=retry_headers,
                    )
                    rendered = retry_rendered
                    rendered_html = retry_html
                    cand_url = retry_url
                    cand_status = retry_status
                    cand_headers = retry_headers
                    cand_cleaner = retry_cleaner
                    cand_gate = retry_gate
                    reported_engine = str((rendered or {}).get("engine") or reported_engine)
                    if cand_gate is None or not used_headless:
                        cleaner = cand_cleaner
                        final_html = rendered_html
                        final_url = cand_url
                        render_status = cand_status
                        render_headers = cand_headers
                        used_headless = True
                        tier_used = (
                            "camoufox:gecko"
                            if (engine_arg == "camoufox" or reported_engine == "camoufox")
                            else f"clearcote:{reported_engine}"
                        )
                    cand_urls = {
                        str(getattr(el, "target_url", "") or "").strip()
                        for el in cand_cleaner.elements
                        if getattr(el, "target_url", "")
                    }
                    browser_added_link_count = len(cand_urls - static_urls)
                    browser_added_elements = max(0, len(cand_cleaner.elements) - static_element_count)
                    render_elapsed_ms = int((time.perf_counter() - render_t0) * 1000)
                    cand_shell_reason = (
                        is_incomplete_spa_shell(rendered_html, cand_cleaner.elements)
                        if cand_gate is None
                        else ""
                    )
            except Exception as exc:
                _log(f"tier3_{label.lower()}_incomplete_shell_retry_error", {
                    "engine": reported_engine,
                    "error": f"{type(exc).__name__}: {exc}"[:160],
                })

        if cand_gate is None:
            # Only commit cookies when confirmed ungated.
            cookies_dict = (rendered or {}).get("cookies") or {}
            if cookies_dict:
                try:
                    clearance_cache.set_clearance(cand_url, cookies_dict, str((rendered or {}).get("user_agent") or ""))
                except Exception:
                    pass
            if cand_shell_reason:
                incomplete_shell_reason = cand_shell_reason
                stage_errors[f"{label.lower()}_shell"] = cand_shell_reason
                _log(f"tier3_{label.lower()}_incomplete_shell", {
                    "engine": reported_engine,
                    "reason": cand_shell_reason,
                    "retried": shell_retried,
                    "elements": len(cand_cleaner.elements),
                    "html_chars": len(rendered_html),
                    "browser_launch_reason": browser_launch_reason,
                    "static_link_count": len(static_urls),
                    "browser_added_link_count": browser_added_link_count,
                    "render_elapsed_ms": render_elapsed_ms,
                })
                return False, "incomplete_shell", reported_engine
            remembered_engine = "camoufox" if (engine_arg == "camoufox" or reported_engine == "camoufox") else "clearcote"
            browser_provided_value = (
                skip_static
                or blocked
                or not html_content
                or static_element_count == 0
                or browser_added_link_count > 0
            )
            if browser_provided_value:
                host_capability_cache.remember(url, preferred_engine=remembered_engine, requires_headless=True)
            else:
                _log("tier_shortcut_skipped_no_gain", {
                    "engine": reported_engine,
                    "browser_launch_reason": browser_launch_reason,
                    "static_link_count": len(static_urls),
                    "browser_added_link_count": browser_added_link_count,
                })
            _log(f"tier3_{label.lower()}_hit", {
                "engine": reported_engine,
                "elements": len(cand_cleaner.elements),
                "got_through": True,
                "browser_launch_reason": browser_launch_reason,
                "static_link_count": len(static_urls),
                "browser_added_link_count": browser_added_link_count,
                "browser_added_elements": browser_added_elements,
                "render_elapsed_ms": render_elapsed_ms,
            })
            return True, None, reported_engine

        _log(f"tier3_{label.lower()}_gated", {
            "engine": reported_engine,
            "gate": cand_gate,
            "elements": len(cand_cleaner.elements),
            "browser_launch_reason": browser_launch_reason,
            "static_link_count": len(static_urls),
            "browser_added_link_count": browser_added_link_count,
            "render_elapsed_ms": render_elapsed_ms,
        })
        return False, cand_gate, reported_engine

    if needs_headless:
        _log("tier3_escalate", {
            "force_headless": force_headless,
            "browser_launch_reason": browser_launch_reason,
            "bot_signals": bot_signals,
            "static_elements": static_element_count,
            "static_link_count": len(static_urls),
            "http_status": http_status,
            "fetch_error": fetch_error,
        })
        wait_sec = float(cleaner.countdown_seconds + 2) if cleaner.countdown_seconds else 0.0
        render_kwargs = {
            "timeout_seconds": max(35.0, wait_sec + 15.0),
            "initial_cookies": eff_auth.playwright_cookies(url, verified_url=verified_url) or None,
            "http_credentials": eff_auth.playwright_credentials(),
            "wait_seconds": wait_sec,
            "allow_media_embeds": is_solver_blocked_embed(url),
            "referer": source_referer(source_url, url),
        }

        if solver_daemon is not None:
            if prefer_camoufox_first:
                # Host memory says Camoufox won recently -> jump straight to Camoufox
                got_through, camou_gate, primary_engine_name = _run_browser_tier("Camoufox", "camoufox", render_kwargs)
                if not got_through and camou_gate not in ("login_gate", "direct_download"):
                    host_capability_cache.invalidate(url)
                    _log("tier_shortcut_invalidated", {"reason": camou_gate or stage_errors.get("camoufox") or "failed"})
                    got_through, _, _ = _run_browser_tier("Clearcote", "auto", render_kwargs)
            else:
                # Standard cascade: Clearcote primary -> Clearcote solver (reuse live HTML) -> Camoufox secondary
                got_through, clearcote_gate, primary_engine_name = _run_browser_tier("Clearcote", "auto", render_kwargs)
                solver_site_down = False
                if (
                    not got_through
                    and clearcote_gate in ("verification_gate", "captcha_gate")
                    and pass_check
                    and hasattr(solver_daemon, "solve_challenge_sync")
                ):
                    solver_tried = True
                    try:
                        solved = solver_daemon.solve_challenge_sync(
                            url,
                            timeout_seconds=35.0,
                            initial_cookies=render_kwargs.get("initial_cookies"),
                        )
                    except Exception as exc:
                        solved = None
                        _log("tier3_clearcote_solver_error", {"error": f"{type(exc).__name__}: {exc}"[:160]})
                    if isinstance(solved, dict) and (
                        solved.get("site_down")
                        or "server error" in str(solved.get("error") or "").lower()
                    ):
                        solver_site_down = True
                    if isinstance(solved, dict) and solved.get("success"):
                        solved_url = str(solved.get("url") or url)
                        solved_html = str(solved.get("html") or "")
                        solved_status = 200
                        solved_headers: dict[str, str] = {}
                        reused_html = bool(solved_html)
                        cookies_dict = solved.get("cookies") or {}
                        solved_ua = str(solved.get("user_agent") or "")
                        # If the solver returned clearance cookies without HTML (e.g. page.content() failed),
                        # retry once over HTTP with those cookies instead of dropping them and blocking retry.
                        if not solved_html and cookies_dict and urllib.parse.urlsplit(solved_url).scheme in ("http", "https"):
                            retry_headers = eff_auth.http_headers(
                                solved_url,
                                base_headers={
                                    "User-Agent": solved_ua or _DEFAULT_UA,
                                    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                                    "Accept-Language": "en-US,en;q=0.9",
                                },
                            )
                            merged_cookie = _merge_cookie_header(retry_headers.get("Cookie", ""), cookies_dict)
                            if merged_cookie:
                                retry_headers["Cookie"] = merged_cookie
                            try:
                                retry_req = urllib.request.Request(solved_url, headers=retry_headers)
                                with route_http.urlopen(retry_req, timeout=12.0) as retry_resp:
                                    raw_st = getattr(retry_resp, "status", 200)
                                    solved_status = raw_st if isinstance(raw_st, int) else 200
                                    solved_headers = dict(retry_resp.headers.items())
                                    raw_final = getattr(retry_resp, "geturl", lambda: solved_url)()
                                    if isinstance(raw_final, str) and raw_final:
                                        solved_url = raw_final
                                    solved_html = retry_resp.read().decode("utf-8", errors="replace")
                            except Exception as exc:
                                _log("tier3_clearcote_cookie_retry_error", {"error": f"{type(exc).__name__}: {exc}"[:160]})
                        if solved_html:
                            try:
                                solved_cleaner = _parse_html(solved_html, solved_url)
                                solved_signals = (
                                    bot_signals
                                    if reused_html
                                    else detect_bot_protection(solved_status, solved_headers, solved_html, solved_cleaner)
                                )
                                solved_gate, _ = _evaluate_page_gate(
                                    solved_cleaner,
                                    solved_html,
                                    solved_url,
                                    solved_status,
                                    used_headless=reused_html,
                                    static_signals=solved_signals,
                                    render_headers=solved_headers,
                                )
                            except Exception as exc:
                                solved_cleaner = None
                                solved_signals = bot_signals
                                solved_gate = f"parse_error:{type(exc).__name__}"
                            if solved_cleaner is not None and solved_gate is None:
                                cleaner = solved_cleaner
                                final_html = solved_html
                                final_url = solved_url
                                render_status = solved_status
                                render_headers = solved_headers
                                bot_signals = solved_signals
                                used_headless = reused_html
                                solved_engine = str(solved.get("engine") or "clearcote")
                                tier_used = f"clearcote:{solved_engine}"
                                got_through = True
                                if cookies_dict:
                                    try:
                                        clearance_cache.set_clearance(solved_url, cookies_dict, solved_ua)
                                    except Exception:
                                        pass
                                host_capability_cache.remember(
                                    url,
                                    preferred_engine="camoufox" if solved_engine == "camoufox" else "clearcote",
                                    requires_headless=True,
                                )
                                _log("tier3_clearcote_solver_hit", {
                                    "engine": solved_engine,
                                    "elements": len(cleaner.elements),
                                    "reused_html": reused_html,
                                })
                if not got_through and clearcote_gate not in ("login_gate", "direct_download") and primary_engine_name != "camoufox":
                    # Only escalate to Camoufox on genuine bot/WAF/challenge blocks or Clearcote launch
                    # failures — never burn an 8s cold start on 404s, timeouts, or plain empty renders.
                    clearcote_err = str(stage_errors.get("clearcote") or "")
                    is_challenge_gate = bool(clearcote_gate) and clearcote_gate not in (
                        "not_found",
                        "http_error",
                        "timeout",
                        "empty_render",
                        "incomplete_shell",
                    )
                    is_launch_err = bool(clearcote_err) and not any(k in clearcote_err.lower() for k in ("timeout", "timed out", "err_name_not_resolved", "err_connection_refused", "404"))
                    is_real_daemon = type(solver_daemon).__name__ == "BrowserSolverDaemon"
                    if solver_site_down:
                        _log("tier3b_camoufox_skipped", {"reason": "site_down", "gate": clearcote_gate or "none"})
                    elif not (is_challenge_gate or is_launch_err):
                        _log("tier3b_camoufox_skipped", {"reason": "non_challenge_failure", "gate": clearcote_gate or "none"})
                    elif is_real_daemon and not __import__("engine.camoufox_manager", fromlist=["get_camoufox_executable"]).get_camoufox_executable():
                        _log("tier3b_camoufox_skipped", {"reason": "camoufox_not_installed", "gate": clearcote_gate or "none"})
                    else:
                        escalate_reason = clearcote_gate or clearcote_err or stage_errors.get("clearcote_parse") or "challenge_gate"
                        _log("tier3b_camoufox_escalate", {"reason": escalate_reason, "primary_engine": primary_engine_name or "clearcote"})
                        got_through, _, _ = _run_browser_tier("Camoufox", "camoufox", render_kwargs)

        if direct_download_result is not None:
            return direct_download_result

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
        if gate_type in {"captcha_gate", "verification_gate"} and is_filecrypt(final_url):
            gate_reason = FILECRYPT_CHECK
        kept = links_kept_behind_gate(cleaner, final_html, final_url, url)
        _log("post_render_gate_detected", {"gate_type": gate_type, "outcome": outcome, "title": cleaner.page_title or "", "tried": tried_engines, "links_kept": len(kept)})
        trace.finish(
            outcome=outcome,
            final_url=final_url,
            summary={"gate_type": gate_type, "gate_reason": gate_reason, "tried": tried_engines},
        )
        return {
            "url": url,
            "title": cleaner.page_title or parsed.netloc,
            "favicon": cleaner.favicon_url,
            "total_elements": len(kept),
            "ads_stripped": len(cleaner.stripped_ads),
            "used_headless": used_headless,
            "has_countdown_timer": cleaner.has_countdown_timer,
            "tier_used": tier_used,
            "outcome": outcome,
            "stage_errors": stage_errors,
            "bot_signals": bot_signals,
            "gated": True,
            "gate_type": gate_type,
            "gate_host": ElementScorer.extract_host(final_url),
            "verification_url": final_url,
            "verification_tried": solver_tried,
            "terminal": not kept,
            "terminal_reason": gate_reason,
            "elements": [item.to_dict() for item in kept],
        }

    if reason := refusal(final_url):
        return _ended(reason, final_url, "host_refused")
    if reason := led_back(url, final_url, source_url):
        elsewhere = ElementScorer.extract_host(static_final_url) != ElementScorer.extract_host(url)
        if elsewhere and unwrapped < 4:  # the plain request got out; only the browser was sent back
            return _open_target(static_final_url)
        return _ended(reason, final_url)
    if used_headless and unwrapped < 4:
        if target := generated_link(cleaner.elements, cleaner.page_title or "", final_url):
            return _open_target(target)
        if skip_static and final_url != url and asks_for_clicks(final_html) and (
                target := ask_again(url, eff_auth.http_headers(url, base_headers={"User-Agent": _DEFAULT_UA}))):
            return _open_target(target)

    if is_filecrypt(final_url) and (links := filecrypt_links(final_html, final_url)):
        return _protected_result(OpenedPage(cleaner.page_title or "", links), "protector:filecrypt", used_headless)

    if not used_headless and html_content and not bot_signals:
        host_capability_cache.remember(url, preferred_engine="static", requires_headless=False)

    raw_elements_before_adblock = len(cleaner.elements)
    adblock_removed = adblock.strip_page(cleaner, final_url) if adblock is not None else 0
    contextual = os.getenv("MOSSDL_EXPLORE_CONTEXTUAL_LINKS", "1") != "0"
    scored_elements, mirror_rows = rank_page_links(cleaner, final_html, final_url, original_url=url, contextual=contextual)
    if contextual and solver_daemon is not None and needs_presses(final_html, cleaner.page_title or "", scored_elements):
        pressed = press_choices(
            solver_daemon.render_page_sync, final_url, referer=source_referer(source_url, final_url),
            initial_cookies=eff_auth.playwright_cookies(final_url, verified_url=verified_url) or None,
            http_credentials=eff_auth.playwright_credentials() if final_url == url else None,
        )
        if pressed:
            from .explore_stage2 import rerank_with_pressed_outcomes
            cleaner.elements.extend(pressed_elements(pressed))
            scored_elements, mirror_rows = rank_page_links(cleaner, final_html, final_url, original_url=url, contextual=True, pressed=pressed)
            scored_elements = rerank_with_pressed_outcomes(scored_elements, pressed, page_url=final_url)
    if used_headless and final_url != url and not any(item.score >= 50 for item in scored_elements) and asks_for_clicks(final_html):
        return _ended(CLICKS_REASON, final_url, "advert_clicks")
    if favicons is not None:
        favicons.remember_hint(final_url, cleaner.favicon_url)

    best_elem = next((e for e in scored_elements if getattr(e, "is_best", False)), None)
    top_candidates = [
        {
            "id": e.id,
            "tag": e.tag,
            "text": (e.text or "")[:80],
            "host": e.mirror_host or e.host,
            "score": e.score,
            "category": e.category,
            "file_kind": e.file_kind,
            "payload_role": getattr(e, "payload_role", ""),
            "dom_region": getattr(e, "dom_region", ""),
            "is_best": bool(getattr(e, "is_best", False)),
        }
        for e in sorted(scored_elements, key=lambda x: x.score, reverse=True)[:10]
    ]
    chrome_host_regions: dict[tuple[str, str], int] = {}
    other_host_regions: dict[tuple[str, str], int] = {}
    for e in scored_elements:
        h = (e.mirror_host or e.host or "").lower()
        reg = (getattr(e, "dom_region", "") or "none").lower()
        if getattr(e, "is_chrome", False):
            chrome_host_regions[(h, reg)] = chrome_host_regions.get((h, reg), 0) + 1
        elif e.file_kind != "pictures" and e.score < 60:
            other_host_regions[(h, reg)] = other_host_regions.get((h, reg), 0) + 1
    chrome_summary = [
        {"host": h, "region": reg, "count": cnt}
        for (h, reg), cnt in sorted(chrome_host_regions.items(), key=lambda kv: kv[1], reverse=True)[:10]
    ]
    other_summary = [
        {"host": h, "region": reg, "count": cnt}
        for (h, reg), cnt in sorted(other_host_regions.items(), key=lambda kv: kv[1], reverse=True)[:10]
    ]
    from .explore_route_probe import probe_top_routes
    probe_top_routes(scored_elements, final_url)

    diagnostics = _ranked_diagnostics(cleaner, scored_elements, final_html, final_url)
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
            "raw_elements_before_adblock": raw_elements_before_adblock,
            "adblock_removed": adblock_removed,
            "total_elements": len(scored_elements),
            "declared_mirror_rows": mirror_rows,
            "high_utility": sum(1 for e in scored_elements if e.category == "high_utility"),
            "chrome_demoted": sum(1 for e in scored_elements if getattr(e, "is_chrome", False)),
            "winner_package": best_elem.package_name if best_elem else "",
            "winner_host": (best_elem.mirror_host or best_elem.host) if best_elem else "",
            "winner_role": getattr(best_elem, "payload_role", "") if best_elem else "",
            "top_candidates": top_candidates,
            "chrome_summary": chrome_summary,
            "other_summary": other_summary,
            **diagnostics,
        },
        tier="engine",
    )

    has_real_dom_item = any(
        "structured-media" not in (getattr(e, "element_classes", None) or ())
        for e in scored_elements
    )
    shell_incomplete = bool(incomplete_shell_reason and not has_real_dom_item)
    has_actionable = any(e.followable or e.file_kind != "other" for e in scored_elements)
    terminal = shell_incomplete or len(scored_elements) == 0 or not has_actionable
    if shell_incomplete:
        terminal_reason = (
            "Page passed the bot check but did not finish rendering its content "
            f"({incomplete_shell_reason}). Try retrying or opening in browser."
        )
    elif terminal:
        terminal_reason = "No downloadable files or followable links were found on this page."
    else:
        terminal_reason = None

    from .password_hints import extract_password_hints
    password_hints = extract_password_hints(final_html)
    if password_hints:
        telemetry_bus.record(
            level="DEBUG",
            subsystem="engine:explore",
            message=f"[EXPLORE_PASSWORD_HINTS] {len(password_hints)} candidate(s) extracted",
            context={"url": final_url, "hint_count": len(password_hints)},
            tier="engine",
        )

    if trace.enabled:
        trace.record_step(
            "ranked",
            url=final_url,
            title=cleaner.page_title or "",
            html=final_html if not used_headless and not html_content else None,
            elements=[elem.to_dict() for elem in scored_elements],
            meta={
                "tier_used": tier_used,
                "raw_elements_before_adblock": raw_elements_before_adblock,
                "adblock_removed": adblock_removed,
                "ads_stripped": len(cleaner.stripped_ads),
                "high_utility": sum(1 for e in scored_elements if e.category == "high_utility"),
                "winner": (best_elem.package_name or best_elem.filename_hint or best_elem.text) if best_elem else None,
                "winner_host": (best_elem.mirror_host or best_elem.host) if best_elem else None,
            },
        )
        trace.finish(
            outcome="no_assets" if terminal else "ok",
            final_url=final_url,
            summary={
                "tier_used": tier_used,
                "total_elements": len(scored_elements),
                "high_utility": sum(1 for e in scored_elements if e.category == "high_utility"),
                "adblock_removed": adblock_removed,
                "ads_stripped": len(cleaner.stripped_ads),
                "winner": (best_elem.package_name or best_elem.filename_hint or best_elem.text) if best_elem else None,
                "plain_hoster_mentions": diagnostics.get("plain_hoster_mentions", []),
                "incomplete_shell": incomplete_shell_reason or None,
            },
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
        "password_hints": password_hints,
        "elements": [elem.to_dict() for elem in scored_elements],
    }
