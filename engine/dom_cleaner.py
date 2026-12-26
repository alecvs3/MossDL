from __future__ import annotations

import html
import re
import urllib.parse
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Any

# Community adblock & deceptive network domain filters (EasyList, uBlock Origin, Peter Lowe)
EASYLIST_AD_DOMAINS = {
    "adsterra.com", "popads.net", "popcash.net", "propellerads.com",
    "exoclick.com", "monetag.com", "hilltopads.com", "adcash.com",
    "clickadu.com", "trafficjunky.net", "juicyads.com", "admaven.com",
    "bidgear.com", "yllix.com", "revenuehits.com", "mgid.com",
    "taboola.com", "outbrain.com", "revcontent.com", "criteo.com",
    "doubleclick.net", "googlesyndication.com", "googleadservices.com",
    "adskeeper.co.uk", "adskeeper.com", "adrecover.com", "zergnet.com",
    "onclickprediction.com", "alwingulla.com", "whomeeno.com",
    "shoptonten.club", "highcpmrevenuenetwork.com", "directrev.com",
    "adtrue.com", "ad-maven.com", "clicksor.com", "infolinks.com",
    "adclx.com", "adnxs.com", "rubiconproject.com", "openx.net",
    "casalemedia.com", "pubmatic.com", "bidswitch.net", "smartadserver.com",
    "yieldmo.com", "sovrn.com", "contextweb.com", "exponential.com",
    "adblade.com", "inmobi.com", "applovin.com", "ironsrc.com",
    "unityads.unity3d.com", "startapp.com", "vungle.com", "chartboost.com",
    "leadbolt.com", "airpush.com", "tapjoy.com", "fyber.com",
    # Hoster interstitial / popunder networks observed on datanodes.to
    "dlhaven.com", "dlhaven.net", "linkpoi.me", "doubleverify.com", "adsrvr.org",
    # Ad SDK & consent-banner script hosts that masquerade as media/download URLs
    "imasdk.googleapis.com", "fundingchoicesmessages.google.com",
    "privacymanager.io", "cookielaw.org", "onetrust.com", "consentmanager.net", "quantcast.com",
    "googletagservices.com", "googletagmanager.com", "google-analytics.com",
    "trafficbass.com", "amazon-adsystem.com", "2mdn.net", "scorecardresearch.com",
}

# Not ads: real media hosts whose embeds a solver browser should not load on a
# hoster's interstitial page (they cost seconds and never lead to the file).
# Crawl results keep these links; only headless page loads skip them.
SOLVER_BLOCKED_EMBED_DOMAINS = {"youtube.com", "youtu.be", "googlevideo.com", "ytimg.com"}

# Cosmetic selector regex patterns matching classes, IDs, or names
_COSMETIC_AD_RE = re.compile(
    r"(?:^|[-_])(ad|ads|adbanner|ad-banner|ad-container|ad-wrapper|ad-box|advertisement|"
    r"sponsored|sponsor|fake-download|fake_download|fakebtn|popads|adsterra|monetag|clickjacking|"
    r"direct-ad|ad-unit|adsbygoogle|banner-ad|native-ad|taboola|outbrain|criteo|"
    r"ad-placement|ad-slot|ad-holder|ad-content|ad-sidebar|promo-banner)(?:$|[-_])",
    re.I,
)

_UI_IMG_NOISE_RE = re.compile(
    r"(favicon|avatar|emoji|badge|sprite|spinner|loader|pixel|spacer|blank|icon|logo|thumb(?:nail)?_?(?:small|xs|sm))",
    re.I,
)
_CONTENT_IMG_EXT_RE = re.compile(r"\.(?:jpe?g|png|webp|gif|avif)(?:$|[?#])", re.I)
_CONTENT_MEDIA_HOSTS = ("i.redd.it", "preview.redd.it", "i.imgur.com", "pbs.twimg.com", "media.giphy.com", "v.redd.it")


_EMBEDDED_HTTP_URL_RE = re.compile(r"https?://[^\s'\"<>)\]]+", re.I)


_VOID_HREF_PREFIXES = ("javascript:", "data:", "vbscript:", "#", "void(0)")
_VOID_DOWNLOAD_CTA_RE = re.compile(
    r"^(?:"
    r"(?:start|free|direct|regular|slow|fast|mirror)\s+download(?:\s+(?:now|here|file|link))?|"
    r"download(?:\s+(?:now|here|file|link|patch|rom|mod|pack|installer|latest(?:\s+version)?|"
    r"from\s+[\w .+-]{1,32}|server\s*\d+|for\s+[\w .+-]{1,24}|"
    r"\[[^\]]{1,48}\]|\([^)]{1,36}\)|"
    r"\d+(?:[.,]\d+)?\s*(?:[kKmMgGtT]i?[bB]|bytes)))?|"
    r"get\s+(?:file|link|download)|"
    r"(?:create|generate)\s+(?:download\s+)?link|"
    r"(?:download\s+)?mirror\s*#?\d{1,3}|"
    r"(?:telecharger|télécharger|descargar|herunterladen|baixar|scarica|scaricare|pobierz|indir|"
    r"скачать|загрузить|завантажити|下载|下載|ダウンロード|다운로드|تحميل)(?:\s+[\w .+-]{1,32})?"
    r")$",
    re.I,
)
_STD_ANCHOR_ATTRS = frozenset({
    "href", "id", "class", "style", "title", "target", "rel",
    "role", "tabindex", "name", "lang", "dir", "draggable", "hidden",
})


def is_void_href(raw_href: str) -> bool:
    """True when an anchor href is empty or a non-navigable placeholder (javascript:, #, etc.)."""
    low = (raw_href or "").strip().lower()
    return not low or low.startswith(_VOID_HREF_PREFIXES)


def is_js_placeholder_href(raw_href: str) -> bool:
    """True for JS-driven placeholder hrefs ('', '#', '#!', '#0', 'javascript:...', 'void(0)'),
    excluding named in-page scroll anchors like '#downloads'."""
    low = (raw_href or "").strip().lower()
    return (
        not low
        or low in ("#", "#!", "#0")
        or low.startswith(("javascript:", "void(0)"))
    )


def is_interactive_void_anchor(
    *,
    text: str,
    attrs: dict[str, str],
    element_id: str = "",
    classes: list[str] | None = None,
    dom_region: str = "",
    raw_href: str = "",
) -> bool:
    """Single source of truth for whether a void/JS-driven `<a>` is a clickable control."""
    label = " ".join((text or "").split()).strip()
    if not label:
        return False
    cls_list = classes or []
    has_custom_payload_attr = any(
        k not in _STD_ANCHOR_ATTRS and not k.startswith("aria-") and str(v or "").strip()
        for k, v in attrs.items()
    )
    if (
        "data-host" in attrs
        or "data-sealed-link" in attrs
        or "aria-controls" in attrs
        or "onclick" in attrs
        or str(attrs.get("target", "")).strip().lower() == "_blank"
        or str(attrs.get("role", "")).strip().lower() == "button"
        or (is_js_placeholder_href(raw_href) and any("download" in c.lower() or "mirror" in c.lower() for c in cls_list))
        or (bool(element_id) and has_custom_payload_attr)
    ):
        return True
    # JS-bound download/mirror CTAs (addEventListener / jQuery / SPA handlers) outside site nav chrome,
    # only for true JS placeholder hrefs (never named in-page scroll links like href="#downloads").
    return (
        is_js_placeholder_href(raw_href)
        and (dom_region or "").lower() not in ("nav", "header", "footer")
        and bool(_VOID_DOWNLOAD_CTA_RE.fullmatch(label))
    )


def _extract_embedded_http_url(raw: str) -> str:
    m = _EMBEDDED_HTTP_URL_RE.search(raw or "")
    return m.group(0).rstrip(".,;:") if m else ""


def _parse_int_attr(val: str | None) -> int | None:
    if not val:
        return None
    m = re.match(r"^\s*(\d+)", str(val))
    return int(m.group(1)) if m else None


def _is_content_media_img(src: str, attrs: dict[str, str], classes: str, element_id: str) -> bool:
    """True for real embedded content images (filters out SVG icons, avatars, and tiny UI graphics)."""
    if not src:
        return False
    parsed = urllib.parse.urlsplit(src)
    if (parsed.scheme or "").lower() not in ("http", "https") or not parsed.hostname:
        return False
    if is_ad_domain(src):
        return False
    lower_path = (parsed.path or "").lower()
    if lower_path.endswith((".svg", ".ico")):
        return False
    w = _parse_int_attr(attrs.get("width"))
    h = _parse_int_attr(attrs.get("height"))
    if (w is not None and w <= 64) or (h is not None and h <= 64):
        return False
    sig = f"{parsed.path} {classes} {element_id} {attrs.get('alt', '')}"
    if _UI_IMG_NOISE_RE.search(sig):
        return False
    host = parsed.hostname.lower()
    if any(host == mh or host.endswith("." + mh) for mh in _CONTENT_MEDIA_HOSTS):
        return True
    return bool(_CONTENT_IMG_EXT_RE.search(src))


def _media_leaf_name(url: str, fallback: str) -> str:
    path = urllib.parse.urlsplit(url).path
    leaf = urllib.parse.unquote(path.rsplit("/", 1)[-1]).strip() if path else ""
    return leaf if leaf and "." in leaf else fallback


_COUNTDOWN_RE = re.compile(
    r"(?:wait|please wait|ready in|countdown|remaining|timer)\s*(?:is|:)?\s*(\d+)\s*(?:s|sec|seconds)?",
    re.I,
)


def _host_in(url: str, domains: set[str]) -> bool:
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    return bool(host) and any(host == domain or host.endswith("." + domain) for domain in domains)


def is_solver_blocked_embed(url: str) -> bool:
    """True for heavy media embeds a headless solver page load should skip."""
    try:
        return bool(url) and _host_in(url, SOLVER_BLOCKED_EMBED_DOMAINS)
    except ValueError:
        return False


def is_ad_domain(url: str) -> bool:
    """Check whether the URL points to a known ad network or tracking redirector."""
    if not url:
        return False
    try:
        return _host_in(url, EASYLIST_AD_DOMAINS)
    except ValueError:  # malformed URL (e.g. bad IPv6 literal): not an ad host
        return False


def is_cosmetic_ad_attribute(val: str | None) -> bool:
    """Check whether a class or id attribute matches cosmetic ad patterns (excluding layout modifiers)."""
    if not val:
        return False
    for token in str(val).split():
        tl = token.lower()
        if any(mod in tl for mod in ("--ads", "--ad", "has-ads", "with-ads", "no-ads", "layout__main", "main-content")):
            continue
        if _COSMETIC_AD_RE.search(token):
            return True
    return False


def is_clickjacking_overlay(style: str | None) -> bool:
    """Detect transparent or full-viewport interceptor overlays."""
    if not style:
        return False
    s = style.lower().replace(" ", "")
    is_fullscreen = (
        ("width:100%" in s or "width:100vw" in s or "right:0;left:0" in s or "inset:0" in s) and
        ("height:100%" in s or "height:100vh" in s or "bottom:0;top:0" in s)
    )
    is_positioned = "position:fixed" in s or "position:absolute" in s
    has_high_z = bool(re.search(r"z-index\s*:\s*(?:999\d+|[1-9]\d{4,})", style, re.I))
    is_transparent = "opacity:0" in s or "rgba(0,0,0,0)" in s or "transparent" in s

    if is_positioned and (has_high_z or is_fullscreen) and (is_transparent or is_fullscreen):
        return True
    return False


@dataclass
class CleanedElement:
    tag: str  # 'a', 'button', 'form'
    text: str
    target_url: str
    method: str = "GET"
    form_inputs: dict[str, str] = field(default_factory=dict)
    element_id: str = ""
    element_classes: list[str] = field(default_factory=list)
    attributes: dict[str, str] = field(default_factory=dict)
    is_ad: bool = False
    filter_reason: str = ""
    context_hint: str = ""
    dom_region: str = ""
    section_heading: str = ""
    spoiler_depth: int = 0
    is_image: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "tag": self.tag,
            "text": self.text,
            "target_url": self.target_url,
            "method": self.method,
            "form_inputs": dict(self.form_inputs),
            "element_id": self.element_id,
            "element_classes": list(self.element_classes),
            "attributes": dict(self.attributes),
            "is_ad": self.is_ad,
            "filter_reason": self.filter_reason,
            "context_hint": self.context_hint,
            "dom_region": self.dom_region,
            "section_heading": self.section_heading,
            "spoiler_depth": self.spoiler_depth,
            "is_image": self.is_image,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "CleanedElement":
        return cls(
            tag=str(data.get("tag") or "a"),
            text=str(data.get("text") or ""),
            target_url=str(data.get("target_url") or ""),
            method=str(data.get("method") or "GET"),
            form_inputs=dict(data.get("form_inputs") or {}),
            element_id=str(data.get("element_id") or ""),
            element_classes=list(data.get("element_classes") or []),
            attributes=dict(data.get("attributes") or {}),
            is_ad=bool(data.get("is_ad", False)),
            filter_reason=str(data.get("filter_reason") or ""),
            context_hint=str(data.get("context_hint") or ""),
            dom_region=str(data.get("dom_region") or ""),
            section_heading=str(data.get("section_heading") or ""),
            spoiler_depth=int(data.get("spoiler_depth") or 0),
            is_image=bool(data.get("is_image", False)),
        )


def _record_dom_clean_fallback(reason: str, base_url: str, *, level: str = "DEBUG") -> None:
    try:
        from .telemetry import telemetry_bus
        telemetry_bus.record(
            level=level,
            subsystem="engine:dom",
            message="[DOM_CLEAN_FALLBACK] delegating to Python HTMLParser",
            context={"reason": reason, "base_url": base_url},
            tier="engine",
        )
    except Exception:
        pass


def rust_dom_clean(html_text: str, base_url: str = "", *, timeout: float = 5.0) -> dict[str, Any] | None:
    """Invoke Rust ``dom_clean`` via ``transfer-core`` RPC, returning None on fallback."""
    try:
        from .rust_session import CoreUnavailable, session as rust_session
    except Exception as exc:
        _record_dom_clean_fallback(f"import_error:{exc}", base_url, level="WARN")
        return None
    try:
        sess = rust_session()
        if not sess.available():
            _record_dom_clean_fallback("core_unavailable", base_url, level="DEBUG")
            return None
        result, _gen = sess.request(
            "dom_clean",
            {"html": html_text, "base_url": base_url or ""},
            timeout=timeout,
        )
        if not isinstance(result, dict):
            _record_dom_clean_fallback("invalid_response_type", base_url, level="WARN")
            return None
        return result
    except CoreUnavailable as exc:
        _record_dom_clean_fallback(f"core_unavailable:{exc}", base_url, level="DEBUG")
        return None
    except Exception as exc:
        msg = str(exc)
        lvl = "DEBUG" if "dom_clean" in msg or "METHOD_NOT_FOUND" in msg else "WARN"
        _record_dom_clean_fallback(msg, base_url, level=lvl)
        return None


class DomCleaner(HTMLParser):
    """
    Extracts interactive links, buttons, and forms from HTML pages while stripping
    cosmetic ad banners, deceptive fake download buttons, clickjacking overlays,
    and ad network URLs using EasyList/uBlock Origin rules and structural heuristics.
    """

    def __init__(self, base_url: str = "", *, use_rust: bool = True) -> None:
        super().__init__()
        self.base_url = base_url
        self._use_rust = use_rust
        self._used_rust = False
        self.mirror_rows: list[dict] | None = None
        self._html_chunks: list[str] = []
        self.page_title = ""
        self.favicon_url = ""
        self.elements: list[CleanedElement] = []
        self.stripped_ads: list[CleanedElement] = []
        self.has_countdown_timer = False
        self.countdown_seconds: int | None = None
        self.countdown_source: str = ""
        self.countdown_parse_miss: bool = False
        self._line_context = ""

        # Parsing state
        self._in_title = False
        self._title_chunks: list[str] = []
        self._tag_stack: list[dict[str, Any]] = []
        self._ad_depth = 0
        self._countdown_depth = 0
        self._region_stack: list[str] = []
        self._spoiler_depth = 0
        self._in_heading = False
        self._heading_chunks: list[str] = []
        self._current_heading = ""

        # Current active interactive element collectors
        self._current_anchor: dict[str, Any] | None = None
        self._current_button: dict[str, Any] | None = None
        self._current_form: dict[str, Any] | None = None

    def feed(self, data: str) -> None:
        if self._use_rust and data:
            self._html_chunks.append(data)
            res = rust_dom_clean("".join(self._html_chunks), base_url=self.base_url)
            if res is not None:
                self._used_rust = True
                self.mirror_rows = res.get("mirror_rows")
                self.page_title = str(res.get("page_title") or "")
                self.favicon_url = str(res.get("favicon_url") or "")
                self.elements = [
                    CleanedElement.from_dict(item)
                    for item in (res.get("elements") or [])
                    if isinstance(item, dict)
                ]
                self.stripped_ads = [
                    CleanedElement.from_dict(item)
                    for item in (res.get("stripped_ads") or [])
                    if isinstance(item, dict)
                ]
                self.has_countdown_timer = bool(res.get("has_countdown_timer", False))
                raw_secs = res.get("countdown_seconds")
                self.countdown_seconds = int(raw_secs) if raw_secs is not None else None
                self.countdown_source = str(res.get("countdown_source") or "")
                if res.get("countdown_parse_miss"):
                    self._emit_countdown_parse_miss()
                return
            # Fallback to Python HTMLParser for this cleaner instance
            self._use_rust = False
            self._used_rust = False
            for chunk in self._html_chunks:
                super().feed(chunk)
            return
        super().feed(data)

    def handle_starttag(self, tag: str, raw_attrs: list[tuple[str, str | None]]) -> None:
        tag_lower = tag.lower()
        attrs = {k.lower(): v or "" for k, v in raw_attrs}

        # Check for cosmetic ad classes/IDs or clickjacking styles
        is_ad_element = False
        reason = ""

        classes = attrs.get("class", "").split()
        element_id = attrs.get("id", "")
        style = attrs.get("style", "")

        if is_cosmetic_ad_attribute(attrs.get("class")) or is_cosmetic_ad_attribute(element_id):
            is_ad_element = True
            reason = "cosmetic_selector_match"
        elif is_clickjacking_overlay(style):
            is_ad_element = True
            reason = "clickjacking_overlay"

        if is_ad_element:
            self._ad_depth += 1

        is_countdown_container = bool(
            any("countdown" in c.lower() or "timer" in c.lower() for c in classes)
            or "countdown" in element_id.lower()
        )
        cls_joined = " ".join(classes).lower()
        id_lower = element_id.lower()
        region_tag = ""
        if tag_lower in ("aside", "nav", "header", "footer", "main", "article"):
            region_tag = tag_lower
        elif tag_lower not in ("body", "html"):
            cls_tokens = [c.lower() for c in classes]
            has_chrome_class = any(
                c in ("sidebar", "left-sidebar", "right-sidebar", "widget-area", "site-footer", "site-header", "related-posts", "comments-area", "comment-list", "message-user", "message-userdetails", "message-cell--user", "author-box", "post-author", "message-signature")
                or (
                    "sidebar" in c
                    and not any(neg in c for neg in ("no-sidebar", "has-sidebar", "with-sidebar", "without-sidebar", "sidebar-open", "sidebar-collapsed", "layout-"))
                )
                for c in cls_tokens
            )
            has_chrome_id = any(
                tok in id_lower for tok in ("widget-area", "site-footer", "site-header", "related-posts", "comments-area")
            ) or (
                "sidebar" in id_lower
                and not any(neg in id_lower for neg in ("no-sidebar", "has-sidebar", "with-sidebar", "without-sidebar"))
            )
            if has_chrome_class or has_chrome_id:
                region_tag = "aside"
            elif any(tok in cls_joined or tok in id_lower for tok in ("entry-content", "post-content", "article-content")):
                region_tag = "article"
        if region_tag:
            self._region_stack.append(region_tag)

        is_spoiler = tag_lower == "details" or "su-spoiler" in cls_joined
        if is_spoiler:
            self._spoiler_depth += 1

        is_heading_tag = tag_lower in ("h1", "h2", "h3", "h4", "h5", "h6", "summary") or "su-spoiler-title" in cls_joined
        if is_heading_tag:
            self._in_heading = True
            self._heading_chunks = []

        self._tag_stack.append({
            "tag": tag_lower,
            "is_ad": is_ad_element,
            "attrs": attrs,
            "countdown": is_countdown_container,
            "region": region_tag,
            "spoiler": is_spoiler,
            "heading": is_heading_tag,
        })

        if is_countdown_container:
            self.has_countdown_timer = True
            self._countdown_depth += 1
            if self.countdown_seconds is None:
                for attr_name in ("data-seconds", "data-timer", "data-countdown", "data-wait"):
                    raw_val = attrs.get(attr_name, "").strip()
                    if raw_val.isdigit() and int(raw_val) > 0:
                        self.countdown_seconds = int(raw_val)
                        self.countdown_source = f"attribute:{attr_name}"
                        break

        if tag_lower == "svg":
            self._svg_depth = getattr(self, "_svg_depth", 0) + 1
            return

        if tag_lower == "title":
            if getattr(self, "_svg_depth", 0) == 0 and not self.page_title:
                self._in_title = True
                self._title_chunks = []
            return

        if tag_lower == "base":
            href = attrs.get("href", "").strip()
            if href and not getattr(self, "_base_href_applied", False):
                self.base_url = urllib.parse.urljoin(self.base_url, href) if self.base_url else href
                self._base_href_applied = True
            return

        if tag_lower == "link":
            rel = (attrs.get("rel") or "").lower()
            if "icon" in rel:
                href = attrs.get("href", "").strip()
                if href:
                    self.favicon_url = urllib.parse.urljoin(self.base_url, href) if self.base_url else href
            return

        if tag_lower in ("br", "p", "tr", "div", "li", "hr", "section", "article", "h1", "h2", "h3", "h4", "h5", "h6"):
            self._line_context = ""

        # Form tracking
        if tag_lower == "form":
            raw_action = attrs.get("action", "")
            action_url = urllib.parse.urljoin(self.base_url, raw_action) if self.base_url else raw_action
            self._current_form = {
                "action": action_url,
                "method": attrs.get("method", "GET").upper(),
                "id": element_id,
                "classes": classes,
                "attrs": attrs,
                "inputs": {},
                "text_chunks": [],
                "is_ad": self._ad_depth > 0,
                "reason": reason or ("ad_container_child" if self._ad_depth > 0 else ""),
                "context_hint": self._line_context,
                "dom_region": self._effective_region(),
                "section_heading": self._current_heading,
                "spoiler_depth": self._spoiler_depth,
            }
            return

        # Track nested interactive elements inside a synthetic clickable non-button (e.g. <div onclick>)
        if (
            self._current_button
            and self._current_button.get("is_synthetic")
            and tag_lower in ("a", "button", "form", "input", "select", "textarea")
        ):
            self._current_button["has_nested_interactive"] = True

        # Input tracking (hidden tokens, session keys inside forms)
        if tag_lower == "input":
            name = attrs.get("name")
            val = attrs.get("value", "")
            if self._current_form and name:
                self._current_form["inputs"][name] = val
            return

        # Anchor tracking
        if tag_lower == "a":
            raw_href = attrs.get("href", "").strip()
            anchor_method = "GET"
            if not raw_href or raw_href.lower().startswith(("javascript:", "data:", "vbscript:", "#", "void(0)")):
                for candidate_attr in ("hx-get", "hx-post", "data-url", "data-href", "data-download-url", "data-target", "data-link", "data-destination"):
                    val = attrs.get(candidate_attr, "").strip()
                    if val and not val.lower().startswith(("javascript:", "#")):
                        raw_href = val
                        if candidate_attr == "hx-post":
                            anchor_method = "POST"
                        break
            if not raw_href or raw_href.lower().startswith(("javascript:", "data:", "vbscript:", "#", "void(0)")):
                for fallback_attr in ("title", "onclick"):
                    extracted = _extract_embedded_http_url(attrs.get(fallback_attr, ""))
                    if extracted:
                        raw_href = extracted
                        break
            target_url = urllib.parse.urljoin(self.base_url, raw_href) if self.base_url and raw_href else raw_href
            self._current_anchor = {
                "href": target_url,
                "raw_href": raw_href,
                "method": anchor_method,
                "id": element_id,
                "classes": classes,
                "attrs": attrs,
                "text_chunks": [],
                "is_ad": self._ad_depth > 0 or is_ad_domain(target_url),
                "reason": reason or ("ad_network_domain" if is_ad_domain(target_url) else ("ad_container_child" if self._ad_depth > 0 else "")),
                "context_hint": self._line_context,
                "dom_region": self._effective_region(),
                "section_heading": self._current_heading,
                "spoiler_depth": self._spoiler_depth,
            }
            return

        # Button tracking
        if tag_lower == "button":
            formaction = attrs.get("formaction", "")
            data_link_key = attrs.get("data-link-key")
            data_post_id = attrs.get("data-post-id")
            data_shortcode_id = attrs.get("data-shortcode-id")

            form_inputs: dict[str, str] = {}
            method = "GET"
            target_url = ""

            # Safelink / processing button pattern (e.g. Ryuugames safelink buttons)
            if data_link_key and data_post_id:
                target_url = urllib.parse.urljoin(self.base_url, "/processing/") if self.base_url else "/processing/"
                method = "POST"
                form_inputs = {
                    "ryuu_sl_action": "process",
                    "post_id": data_post_id,
                    "shortcode_id": data_shortcode_id or "",
                    "link_key": data_link_key,
                }
            elif formaction:
                target_url = urllib.parse.urljoin(self.base_url, formaction) if self.base_url else formaction
            elif self._current_form:
                target_url = self._current_form["action"]
                method = self._current_form["method"]
            else:
                for candidate_attr in ("hx-get", "hx-post", "data-url", "data-href", "data-download-url", "data-target", "data-link", "data-destination"):
                    val = attrs.get(candidate_attr, "").strip()
                    if val and not val.lower().startswith(("javascript:", "#")):
                        target_url = urllib.parse.urljoin(self.base_url, val) if self.base_url else val
                        if candidate_attr == "hx-post":
                            method = "POST"
                        break

            self._current_button = {
                "type": attrs.get("type", "button").lower(),
                "target_url": target_url,
                "method": method,
                "form_inputs": form_inputs,
                "id": element_id,
                "classes": classes,
                "attrs": attrs,
                "text_chunks": [],
                "is_ad": self._ad_depth > 0,
                "reason": reason or ("ad_container_child" if self._ad_depth > 0 else ""),
                "context_hint": self._line_context,
                "dom_region": self._effective_region(),
                "section_heading": self._current_heading,
                "spoiler_depth": self._spoiler_depth,
            }
            return

        # Image inside anchor or button (capturing alt/title text) + standalone content images
        if tag_lower == "img":
            alt_text = (attrs.get("alt") or attrs.get("title") or "").strip()
            if alt_text:
                if self._current_anchor:
                    self._current_anchor["text_chunks"].append(alt_text)
                if self._current_button:
                    self._current_button["text_chunks"].append(alt_text)
                if self._current_form:
                    self._current_form["text_chunks"].append(alt_text)
            if self._ad_depth == 0:
                raw_src = (attrs.get("src") or attrs.get("data-src") or "").strip()
                resolved_src = urllib.parse.urljoin(self.base_url, raw_src) if self.base_url and raw_src else raw_src
                if _is_content_media_img(resolved_src, attrs, classes, element_id):
                    if not (self._current_anchor and self._current_anchor.get("href") == resolved_src):
                        self.elements.append(
                            CleanedElement(
                                tag="a",
                                text=alt_text or _media_leaf_name(resolved_src, "Embedded image"),
                                target_url=resolved_src,
                                element_id=element_id,
                                element_classes=list(classes) if isinstance(classes, list) else (classes.split() if classes else []),
                                attributes=attrs,
                                context_hint=self._line_context,
                                dom_region=self._effective_region(),
                                section_heading=self._current_heading,
                                spoiler_depth=self._spoiler_depth,
                                is_image=True,
                            )
                        )
            return

        # Embedded <video>, <audio>, and <source> streams
        if tag_lower in ("video", "audio", "source") and self._ad_depth == 0:
            raw_src = (attrs.get("src") or attrs.get("data-src") or "").strip()
            resolved_src = urllib.parse.urljoin(self.base_url, raw_src) if self.base_url and raw_src else raw_src
            parsed_src = urllib.parse.urlsplit(resolved_src)
            if (parsed_src.scheme or "").lower() in ("http", "https") and parsed_src.hostname and not is_ad_domain(resolved_src):
                default_label = "Embedded audio" if tag_lower == "audio" else "Embedded video"
                self.elements.append(
                    CleanedElement(
                        tag="a",
                        text=_media_leaf_name(resolved_src, default_label),
                        target_url=resolved_src,
                        element_id=element_id,
                        element_classes=list(classes) if isinstance(classes, list) else (classes.split() if classes else []),
                        attributes=attrs,
                        context_hint=self._line_context,
                    )
                )
            return

        # Clickable non-anchor/non-button controls (e.g. <span class="btn" onclick="...">, <div role="button">)
        if (
            not self._current_anchor
            and not self._current_button
            and tag_lower in ("span", "div", "li", "label", "p", "i", "b", "strong", "em", "small")
        ):
            raw_onclick = attrs.get("onclick", "").strip().lower().rstrip(";").strip()
            has_onclick = bool(
                raw_onclick
                and raw_onclick not in (
                    "return false", "return true", "void(0)", "javascript:void(0)",
                    "this.select()", "window.print()", "history.back()", "history.go(-1)",
                )
            )
            has_button_role = attrs.get("role", "").strip().lower() == "button"
            has_action_attr = any(
                bool(attrs.get(k, "").strip())
                for k in ("hx-get", "hx-post", "data-download-url", "data-sealed-link", "data-host")
            )
            if has_button_role or has_onclick or has_action_attr:
                target_url = ""
                method = "GET"
                for candidate_attr in ("hx-get", "hx-post", "data-url", "data-href", "data-download-url", "data-target", "data-link", "data-destination"):
                    val = attrs.get(candidate_attr, "").strip()
                    if val and not val.lower().startswith(("javascript:", "#")):
                        target_url = urllib.parse.urljoin(self.base_url, val) if self.base_url else val
                        if candidate_attr == "hx-post":
                            method = "POST"
                        break
                self._current_button = {
                    "type": "button",
                    "target_url": target_url,
                    "method": method,
                    "form_inputs": {},
                    "id": element_id,
                    "classes": classes,
                    "attrs": attrs,
                    "text_chunks": [],
                    "is_ad": self._ad_depth > 0,
                    "reason": reason or ("ad_container_child" if self._ad_depth > 0 else ""),
                    "context_hint": self._line_context,
                    "dom_region": self._effective_region(),
                    "section_heading": self._current_heading,
                    "spoiler_depth": self._spoiler_depth,
                    "is_synthetic": True,
                    "synthetic_tag": tag_lower,
                    "stack_depth": len(self._tag_stack),
                    "has_nested_interactive": False,
                }
                return

    def handle_data(self, data: str) -> None:
        text = data.strip()
        if not text:
            return

        if self._in_title:
            self._title_chunks.append(text)
            return
        if self._in_heading:
            self._heading_chunks.append(text)

        # Check for countdown timers in text
        match = _COUNTDOWN_RE.search(text)
        if match:
            self.has_countdown_timer = True
            try:
                self.countdown_seconds = int(match.group(1))
                self.countdown_source = self.countdown_source or "text"
            except (ValueError, TypeError):
                pass
        elif self._countdown_depth > 0 and self.countdown_seconds is None:
            # The container itself only holds a bare number (e.g. <div class="countdown">10</div>)
            bare = re.search(r"(\d{1,4})", text)
            if bare:
                self.countdown_seconds = int(bare.group(1))
                self.countdown_source = "container_text"

        if not self._current_anchor and not self._current_button and not self._current_form:
            m = re.search(r'([A-Za-z0-9_\-\.]+\.(?:7z\.\d{3}|part\d+\.rar|\d{3}|rar|zip|7z|tar|gz|iso|bin|exe))', text, re.I)
            if m:
                self._line_context = m.group(1)
            elif not self._line_context:
                self._line_context = text[:120]

        if self._current_anchor:
            self._current_anchor["text_chunks"].append(text)
        if self._current_button:
            self._current_button["text_chunks"].append(text)
        if self._current_form:
            self._current_form["text_chunks"].append(text)

    def _effective_region(self) -> str:
        """Return the innermost semantic DOM region (inner main/article overrides outer layout wrappers)."""
        return self._region_stack[-1] if self._region_stack else ""

    def handle_endtag(self, tag: str) -> None:
        tag_lower = tag.lower()

        if tag_lower == "svg":
            self._svg_depth = max(0, getattr(self, "_svg_depth", 0) - 1)
            return

        if tag_lower == "title":
            if self._in_title:
                self._in_title = False
                if not self.page_title:
                    self.page_title = " ".join(self._title_chunks).strip()
            return

        # Pop from tag stack and adjust ad depth
        if self._tag_stack:
            item = self._tag_stack.pop()
            if item.get("is_ad"):
                self._ad_depth = max(0, self._ad_depth - 1)
            if item.get("countdown"):
                self._countdown_depth = max(0, self._countdown_depth - 1)
                if self._countdown_depth == 0 and self.countdown_seconds is None:
                    self._emit_countdown_parse_miss()
            if item.get("region") and self._region_stack:
                self._region_stack.pop()
            if item.get("spoiler"):
                self._spoiler_depth = max(0, self._spoiler_depth - 1)
            if item.get("heading"):
                self._in_heading = False
                heading_text = " ".join(self._heading_chunks).strip()[:160]
                h_region = self._effective_region()
                h_cls = " ".join((item.get("attrs") or {}).get("class", "").lower().split())
                is_author_meta = (
                    h_region in ("aside", "nav", "header", "footer")
                    or any(tok in h_cls for tok in ("usertitle", "userbanner", "message-name", "author", "signature", "badge", "breadcrumb"))
                    or heading_text.lower() in {
                        "moderator", "administrator", "admin", "staff", "staff member",
                        "member", "well-known member", "new member", "active member",
                        "vip", "donator", "guest", "author", "banned", "original poster",
                    }
                )
                if heading_text and not is_author_meta:
                    self._current_heading = heading_text
                self._heading_chunks = []

        # Finalize anchor
        if tag_lower == "a" and self._current_anchor:
            data = self._current_anchor
            self._current_anchor = None

            full_text = " ".join(data["text_chunks"]).strip()
            if not full_text:
                full_text = (data["attrs"].get("aria-label") or data["attrs"].get("title") or "").strip()
            target_url = data["href"]
            raw_href = data["raw_href"]

            # Check if href is javascript:, void, or empty
            is_void = is_void_href(raw_href)

            is_ad = data["is_ad"] or is_ad_domain(target_url)
            reason = data["reason"] or ("ad_network_domain" if is_ad_domain(target_url) else "")
            is_interactive_anchor = bool(
                is_void
                and is_interactive_void_anchor(
                    text=full_text,
                    attrs=data["attrs"],
                    element_id=data["id"],
                    classes=data["classes"],
                    dom_region=data.get("dom_region", ""),
                    raw_href=raw_href,
                )
            )
            # A void/JS placeholder ("javascript:void(0)", "#") is not a destination URL;
            # clearing target_url lets scorer, ranker, and browser follower treat it as a JS button.
            if is_void and is_interactive_anchor:
                target_url = ""

            elem = CleanedElement(
                tag="a",
                text=full_text,
                target_url=target_url,
                method=data.get("method", "GET"),
                element_id=data["id"],
                element_classes=data["classes"],
                attributes=data["attrs"],
                is_ad=is_ad,
                filter_reason=reason,
                context_hint=data.get("context_hint", ""),
                dom_region=data.get("dom_region", ""),
                section_heading=data.get("section_heading", ""),
                spoiler_depth=int(data.get("spoiler_depth", 0)),
            )

            if is_ad:
                self.stripped_ads.append(elem)
            elif not is_void or is_interactive_anchor:
                self.elements.append(elem)
            return

        # Finalize button (native <button> or synthetic clickable control)
        is_closing_button = bool(
            self._current_button
            and (
                (tag_lower == "button" and not self._current_button.get("is_synthetic"))
                or (
                    self._current_button.get("is_synthetic")
                    and tag_lower == self._current_button.get("synthetic_tag")
                    and len(self._tag_stack) == self._current_button.get("stack_depth", -1) - 1
                )
            )
        )
        if is_closing_button and self._current_button:
            data = self._current_button
            self._current_button = None

            full_text = " ".join(data["text_chunks"]).strip()
            if not full_text:
                full_text = (data["attrs"].get("aria-label") or data["attrs"].get("title") or "").strip()
            if data.get("is_synthetic") and (
                data.get("has_nested_interactive") or not full_text or len(full_text) > 120
            ):
                return
            target_url = data["target_url"]

            is_ad = data["is_ad"] or is_ad_domain(target_url)
            reason = data["reason"] or ("ad_network_domain" if is_ad_domain(target_url) else "")

            # Pull form inputs from button data and form container if present
            form_inputs = dict(data.get("form_inputs", {}))
            method = data.get("method", "GET")
            if self._current_form:
                form_inputs.update(self._current_form["inputs"])
                method = self._current_form["method"]
                if not target_url:
                    target_url = self._current_form["action"]

            elem = CleanedElement(
                tag="button",
                text=full_text,
                target_url=target_url,
                method=method,
                form_inputs=form_inputs,
                element_id=data["id"],
                element_classes=data["classes"],
                attributes=data["attrs"],
                is_ad=is_ad,
                filter_reason=reason,
                context_hint=data.get("context_hint", ""),
                dom_region=data.get("dom_region", ""),
                section_heading=data.get("section_heading", ""),
                spoiler_depth=int(data.get("spoiler_depth", 0)),
            )

            if is_ad:
                self.stripped_ads.append(elem)
            else:
                self.elements.append(elem)
            return

        # Finalize form
        if tag_lower == "form" and self._current_form:
            data = self._current_form
            self._current_form = None

            full_text = " ".join(data["text_chunks"]).strip()
            if not full_text:
                full_text = (data["attrs"].get("aria-label") or data["attrs"].get("title") or "").strip()
            target_url = data["action"]

            is_ad = data["is_ad"] or is_ad_domain(target_url)
            reason = data["reason"] or ("ad_network_domain" if is_ad_domain(target_url) else "")

            # Only append the standalone form element if we didn't already extract a button inside it
            button_already_extracted = any(
                e.tag == "button" and e.target_url == target_url
                for e in self.elements
            )

            elem = CleanedElement(
                tag="form",
                text=full_text,
                target_url=target_url,
                method=data["method"],
                form_inputs=data["inputs"],
                element_id=data["id"],
                element_classes=data["classes"],
                attributes=data["attrs"],
                is_ad=is_ad,
                filter_reason=reason,
                context_hint=data.get("context_hint", ""),
                dom_region=data.get("dom_region", ""),
                section_heading=data.get("section_heading", ""),
                spoiler_depth=int(data.get("spoiler_depth", 0)),
            )

            if is_ad:
                self.stripped_ads.append(elem)
            elif not button_already_extracted:
                self.elements.append(elem)
            return

    def _emit_countdown_parse_miss(self) -> None:
        """Emits a structured [TIMER_PARSE_MISS] when a countdown yielded no seconds."""
        if self.countdown_parse_miss:
            return
        self.countdown_parse_miss = True
        try:
            from .telemetry import telemetry_bus
            telemetry_bus.record(
                level="WARN",
                subsystem="engine:timer",
                message="[TIMER_PARSE_MISS] countdown element detected but no seconds value parsed",
                context={
                    "url": self.base_url,
                    "title": self.page_title,
                    "countdown_source": self.countdown_source or "none",
                },
                tier="engine",
            )
        except Exception:
            pass

    def close(self) -> None:
        if not self._used_rust:
            super().close()
        if not self.favicon_url and self.base_url:
            try:
                parsed = urllib.parse.urlsplit(self.base_url)
                if parsed.scheme and parsed.netloc:
                    self.favicon_url = f"{parsed.scheme}://{parsed.netloc}/favicon.ico"
            except Exception:
                pass
        if self.has_countdown_timer and self.countdown_seconds is None:
            self._emit_countdown_parse_miss()

