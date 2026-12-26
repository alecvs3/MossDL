from __future__ import annotations

import hashlib
import re
import urllib.parse
from dataclasses import asdict, dataclass, field
from typing import Any

from .archive_joiner import MultiPartDetector
from .dom_cleaner import CleanedElement, is_ad_domain, is_interactive_void_anchor
from .file_classifier import classify_file
from .shortlink_resolver import _DIRECT_FILE_EXTENSIONS, _KNOWN_STORAGE_HOSTS, is_cloudflare_utility_url
from .title_scorer import RE_SITE_TAG
from .telemetry import telemetry_bus

_MULTILINGUAL_DOWNLOAD_VERBS = (
    "download", "telecharger", "télécharger", "descargar", "herunterladen",
    "baixar", "scarica", "scaricare", "pobierz", "indir",
    "скачать", "загрузить", "завантажити",
    "下载", "下載", "ダウンロード", "다운로드", "تحميل",
)

_HIGH_INTENT_KEYWORDS = {
    *_MULTILINGUAL_DOWNLOAD_VERBS,
    "direct download", "mirror", "direct link", "get file",
    "save file", "file download", "download now", "click here to download",
    "download file",
}

_SECONDARY_KEYWORDS = {
    "link", "mirror 1", "mirror 2", "mirror 3", "source", "release",
    "asset", "package", "build", "installer", "setup", "portable"
}

# A site's own file server ("cloud.site.com", "dl.site.com") linked with download wording.
_FILE_SERVER_LABELS = {"cloud", "dl", "download", "downloads", "files", "file", "cdn", "storage", "mirror", "get"}
_PAYLOAD_FILE_ROLES = frozenset({"core_payload", "selective_language", "optional_bonus", "update_patch"})

# "Share this post" links: never the download, however download-like the post title in them is.
_SHARE_LINK_RE = re.compile(
    r"^(?:https?://)?(?:www\.)?(?:x\.com/intent|twitter\.com/intent|pinterest\.com/pin/create|api\.whatsapp\.com/send|"
    r"wa\.me/|facebook\.com/sharer|reddit\.com/submit|t\.me/share|telegram\.me/share|linkedin\.com/share|tumblr\.com/share)",
    re.I,
)

_SIZE_RE = re.compile(
    r"(?<![^\W_])\d+(?:[.,]\d+)?\s*(?:[kKmMgGtT]i?[bB]|bytes|[кКмМгГтТ]и?[бБ]|байт(?:а|ов)?)(?![^\W_])"
)
_VERSION_RE = re.compile(r"\bv?\d+\.\d+(?:\.\d+)*\b")
_FILENAME_HINT_EXTS = (
    ".zip", ".rar", ".7z", ".tar", ".gz", ".iso", ".bin", ".exe",
    ".dmg", ".mp4", ".mkv", ".mp3", ".flac", ".apk", ".msi",
)
_FILENAME_RE = re.compile(r"(?:%[0-9a-fA-F]{2}|(?<![%a-zA-Z0-9_\-.]))([a-zA-Z0-9_\-.]+\.(?:zip|rar|7z|tar|gz|iso|bin|exe|dmg|mp4|mkv|mp3|flac|apk|msi))(?=$|[\s\"'<>)\]])", re.I)

_KNOWN_SHORTLINK_DOMAINS = {
    "ouo.io", "ouo.press", "shrink-service.it", "adshnk.com", "ashnk.com", "linkvertise.com",
    "linkvertise.net", "link-hub.net", "link-target.net", "link-center.net", "direct-link.net",
    "lootlabs.gg", "lootlinks.co", "loot-link.com", "loot-links.com", "lootdest.org", "lootdest.com",
    "lootdest.info", "bstlar.com", "boostellar.com", "boostylink.com", "adfoc.us", "work.ink", "rekonise.com",
    "sub2unlock.com", "sub2unlock.net", "sub4unlock.com", "mboost.me",
    "bit.ly", "tinyurl.com", "t.co", "goo.gl", "adf.ly", "bc.vc", "sh.st", "shorte.st",
    "festyy.com", "gestyy.com", "destyy.com", "v.gd", "is.gd", "rb.gy", "cutt.ly", "shorturl.at", "t.ly",
    "shortener.com", "cuty.io", "cutyion.com", "shrinkme.io", "shrinkme.site", "shrinkearn.com",
    "exe.io", "exey.io", "gplinks.co", "gplinks.in", "droplink.co", "shrtfly.com", "clicksfly.com",
    "fc.lc", "clk.sh", "za.gl",
}

_HTML_PAGE_EXTS = (".html", ".htm", ".php", ".asp", ".aspx", ".jsp", ".shtml", ".xhtml")
_CODE_FORGE_HOSTS = frozenset({"github.com", "gitlab.com", "codeberg.org", "bitbucket.org"})
_GIT_NON_DOWNLOAD_SEGMENTS = (
    "/issues", "/pull", "/pulls", "/commits", "/commit/", "/wiki", "/discussions",
    "/actions", "/security", "/graphs", "/network", "/stargazers", "/watchers",
    "/forks", "/blob/", "/tree/", "/compare/", "/projects", "/pulse",
)
_GIT_DOWNLOAD_SEGMENTS = ("/releases", "/archive/", "/raw/", "/download/", "/packages/")
_HOSTER_NON_FILE_SEGMENTS = frozenset({
    "login", "signin", "signup", "register", "logout", "auth",
    "pricing", "premium", "plans", "upgrade", "billing", "checkout",
    "about", "contact", "faq", "help", "support", "docs", "wiki",
    "terms", "tos", "privacy", "dmca", "abuse", "copyright", "legal",
    "blog", "news", "press", "careers", "status", "upload",
    "account", "profile", "settings", "dashboard", "myfiles",
})
_REPO_DOC_STEMS = frozenset({"readme", "changelog", "license", "copying", "notice", "code_of_conduct", "contributing", "security"})
_LOCALE_PATH_PREFIX_RE = re.compile(
    r"^/(fr|de|es|it|pt|ru|ja|jp|ko|zh|nl|pl|tr|vi|id|th|ar|sv|cs|ro|hu|el|uk|da|fi|no|he)(?:/|$)",
    re.I,
)
_PREMIUM_UPSELL_RE = re.compile(
    r"\b(?:upgrade\s+to\s+premium|buy\s+premium|get\s+premium|go\s+premium|go\s+pro|"
    r"premium\s+(?:download|account|access|membership)|high[- ]speed\s+premium|unlock\s+fast\s+download|"
    r"get\s+allhosters|allhosters)\b",
    re.I,
)
_NON_DOWNLOAD_FORM_RE = re.compile(
    r"(?:/(?:reactions|subscribe|newsletter|contact|report|comment|search|login|register|checkout)(?:$|[/?#])|"
    r"\b(?:search\s+form|submit\s+message|add\s+comment|post\s+comment|subscribe|sign\s+up|all\s+reactions)\b)",
    re.I,
)
_CAPTCHA_FORM_INPUT_KEYS = frozenset({
    "cutcaptcha-response", "g-recaptcha-response", "h-captcha-response",
    "cf-turnstile-response", "pow_data", "pow_nonce", "pow_id", "pow_elapsed",
    "pow_pauses", "pow_x", "captcha", "captcha_response",
})
_SECURITY_CHECK_TEXT_RE = re.compile(
    r"\b(?:security\s+check|confirm\s+you(?:'|’)?re\s+not\s+a\s+robot|"
    r"i\s*(?:am|'m|’m)\s+not\s+a\s+robot|not\s+a\s+robot|"
    r"are\s+you\s+a\s+robot|verify\s+you\s+are\s+human|prove\s+your\s+humanity|"
    r"human\s+verification|complete\s+the\s+captcha)\b",
    re.I,
)


_MIRROR_BRAND_RE = re.compile(
    r"(?<![a-z0-9])(?:filepress|v-?cloud|v-?drive|vegadrive|filebee|gdtot|hubcloud|gdflix|g-drive)(?![a-z0-9])",
    re.I,
)
_TRANSFER_DESCRIPTOR_RE = re.compile(
    r"\[(?:resumable|direct|fast|multi|mirror|instant|g-?drive|high[- ]?speed)\]",
    re.I,
)


_NUMBERED_LINK_CTA_RE = re.compile(
    r"^(?:download\s+)?(?:link|mirror)\s*#?\d{1,3}$",
    re.I,
)


def is_mirror_cta_label(text: str) -> bool:
    """Return True when a short control label advertises a cloud mirror or bracketed transfer mode."""
    cleaned = (text or "").strip()
    if not cleaned or len(cleaned) > 100:
        return False
    if _PREMIUM_UPSELL_RE.search(cleaned) or _SOCIAL_FOLLOW_RE.search(cleaned) or _UI_CHROME_BUTTON_RE.match(cleaned):
        return False
    return bool(
        _MIRROR_BRAND_RE.search(cleaned)
        or _TRANSFER_DESCRIPTOR_RE.search(cleaned)
        or _NUMBERED_LINK_CTA_RE.match(cleaned)
    )


def is_captcha_form_data(
    tag: str,
    method: str,
    form_inputs: dict[str, Any] | None,
    text: str,
) -> bool:
    """Return True when a POST/form control is a CAPTCHA, PoW, or security-check gate."""
    if (tag or "").lower() != "form" and (method or "").upper() != "POST":
        return False
    keys = {str(k).lower() for k in (form_inputs or {}).keys()}
    return bool((keys & _CAPTCHA_FORM_INPUT_KEYS) or _SECURITY_CHECK_TEXT_RE.search(text or ""))

_STORAGE_BRAND_DOMAINS = {
    "mediafire": "mediafire.com",
    "meganz": "mega.nz",
    "mega.nz": "mega.nz",
    "datanodes": "datanodes.to",
    "terabox": "terabox.com",
    "pixeldrain": "pixeldrain.com",
    "viking": "vikingfile.com",
    "vikingfile": "vikingfile.com",
    "1fichier": "1fichier.com",
    "gofile": "gofile.io",
    "rapidgator": "rapidgator.net",
    "google drive": "drive.google.com",
    "gdrive": "drive.google.com",
    "dropbox": "dropbox.com",
    "krakenfiles": "krakenfiles.com",
    "catbox": "catbox.moe",
    "bunkr": "bunkr.cr",
    "buzzheavier": "buzzheavier.com",
    "qiwi": "qiwi.gg",
    "akira": "akira.to",
    "fuckingfast": "fuckingfast.co",
    "filekeeper": "filekeeper.net",
    "filekeeper.net": "filekeeper.net",
    "filecrypt": "filecrypt.cc",
    "multiup": "multiup.io",
    "onedrive": "onedrive.live.com",
    "rootz": "rootz.so",
    "sendcm": "send.now",
    "send.cm": "send.now",
    "send.now": "send.now",
    "ddownload": "ddownload.com",
    "nitroflare": "nitroflare.com",
    "megaup": "megaup.net",
}


def normalize_package_name(base_name: str) -> str:
    """Normalizes multi-part archive base name into a clean, human-readable title."""
    # 1. Clean unicode dashes and replacement chars
    s = re.sub(r'[\u2013\u2014\ufffd]+', ' - ', base_name)
    # 2. Strip known repack / community site tags
    s = RE_SITE_TAG.sub(' ', s)
    s = re.sub(r'(?:[-_ ]+)?(?:www\.)?[a-z0-9-]+\.(?:com|org|site|net|to|cr|is|ru)(?:[-_ ]+)?', ' ', s, flags=re.I)
    # 3. Clean underscores and excessive dashes
    s = re.sub(r'[_]+', ' ', s)
    s = re.sub(r'[-]{2,}', ' ', s)
    s = re.sub(r'\s+', ' ', s).strip(" -_")
    return s or base_name


def apply_multipart_grouping(results: list["MatrixElement"], *, boost_score: bool = True) -> None:
    """Group multipart archive items by (host, multipart_base) and clear false positives (len < 2)."""
    host_base_counts: dict[tuple[str, str], list[MatrixElement]] = {}
    for elem in results:
        if elem.is_multipart and elem.multipart_base:
            key = (elem.host, elem.multipart_base)
            host_base_counts.setdefault(key, []).append(elem)

    for (host, base), items in host_base_counts.items():
        if len(items) >= 2:
            total_parts = max(len(items), max((it.multipart_part for it in items), default=len(items)))
            pkg_name = normalize_package_name(base)
            for it in items:
                it.multipart_total = total_parts
                it.package_name = pkg_name
                it.mirror_host = host
                if boost_score:
                    it.score = min(100, it.score + 15)
                    if it.score >= 70:
                        it.category = "high_utility"
        else:
            for it in items:
                it.is_multipart = False
                it.multipart_base = ""
                it.multipart_part = 0
                it.multipart_total = 0
                it.multipart_format = ""
                it.package_name = ""


@dataclass
class MatrixElement:
    id: str
    tag: str  # 'a', 'button', 'form'
    text: str
    target_url: str
    host: str
    score: int
    category: str  # 'high_utility' | 'candidate' | 'secondary'
    is_shortlink: bool = False
    method: str = "GET"
    form_data: dict[str, str] | None = None
    filename_hint: str = ""
    size_hint: str = ""
    favicon: str = ""
    page_title: str = ""
    is_multipart: bool = False
    multipart_base: str = ""
    multipart_part: int = 0
    multipart_total: int = 0
    multipart_format: str = ""
    package_name: str = ""
    # Appended: what the target file is (engine/file_classifier.py category),
    # separate from `category`, which ranks how useful the link is.
    file_kind: str = "other"
    # Appended: engine-qualified followability so the UI never guesses.
    followable: bool = True
    unfollowable_reason: str | None = None
    # Appended: optional media extractor metadata (e.g. yt-dlp format selection).
    format_id: str | None = None
    media_extractor: str | None = None
    # Appended: Rust explore_ranker structural grouping & role metadata.
    payload_role: str = ""
    logical_group_id: str = ""
    mirror_host: str = ""
    is_best: bool = False
    dom_region: str = ""
    is_chrome: bool = False
    # Appended: DOM identity hints so follow_download clicks the exact button the user chose.
    element_id: str = ""
    element_classes: list[str] = field(default_factory=list)
    # Appended: canonical source URL, nested folder path, and media metadata for Explore unification.
    source_url: str | None = None
    group_path: list[str] = field(default_factory=list)
    collection_subtype: str = ""
    duration: int | None = None
    track_number: int | None = None
    quality_badge: str | None = None
    media_options: dict[str, Any] | None = None
    item_id: str | None = None
    # Appended: position on the page before ranking (-1 when unknown); the request search reads links in this order.
    dom_order: int = -1
    # Appended: other addresses of the same file, as {"host", "url"}; a download falls back to them when this one is dead.
    mirrors: list[dict[str, Any]] = field(default_factory=list)
    # What a free download from this row's host usually meets: {"quota": "none|slows|unknown|limited", "asks": [...] or None}.
    host_terms: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "MatrixElement":
        raw_form = data.get("form_data")
        return cls(
            id=str(data.get("id") or ""),
            tag=str(data.get("tag") or "a"),
            text=str(data.get("text") or ""),
            target_url=str(data.get("target_url") or ""),
            host=str(data.get("host") or ""),
            score=int(data.get("score") or 0),
            category=str(data.get("category") or "secondary"),
            is_shortlink=bool(data.get("is_shortlink", False)),
            method=str(data.get("method") or "GET"),
            form_data=dict(raw_form) if isinstance(raw_form, dict) else None,
            filename_hint=str(data.get("filename_hint") or ""),
            size_hint=str(data.get("size_hint") or ""),
            favicon=str(data.get("favicon") or ""),
            page_title=str(data.get("page_title") or ""),
            is_multipart=bool(data.get("is_multipart", False)),
            multipart_base=str(data.get("multipart_base") or ""),
            multipart_part=int(data.get("multipart_part") or 0),
            multipart_total=int(data.get("multipart_total") or 0),
            multipart_format=str(data.get("multipart_format") or ""),
            package_name=str(data.get("package_name") or ""),
            file_kind=str(data.get("file_kind") or "other"),
            followable=bool(data.get("followable", True)),
            unfollowable_reason=data.get("unfollowable_reason"),
            format_id=data.get("format_id"),
            media_extractor=data.get("media_extractor"),
            payload_role=str(data.get("payload_role") or ""),
            logical_group_id=str(data.get("logical_group_id") or ""),
            mirror_host=str(data.get("mirror_host") or ""),
            is_best=bool(data.get("is_best", False)),
            dom_region=str(data.get("dom_region") or ""),
            is_chrome=bool(data.get("is_chrome", False)),
            element_id=str(data.get("element_id") or ""),
            element_classes=list(data.get("element_classes") or []),
            group_path=list(data.get("group_path") or []),
            collection_subtype=str(data.get("collection_subtype") or ""),
            item_id=str(data["item_id"]) if data.get("item_id") is not None else None,
            mirrors=list(data.get("mirrors") or []),
            host_terms=data.get("host_terms"),
        )


def _record_dom_score_fallback(reason: str, source_url: str, element_count: int, *, level: str = "DEBUG") -> None:
    try:
        telemetry_bus.record(
            level=level,
            subsystem="engine:dom",
            message="[DOM_SCORE_FALLBACK] delegating to Python ElementScorer",
            context={"reason": reason, "source_url": source_url, "element_count": element_count},
            tier="engine",
        )
    except Exception:
        pass


def rust_dom_score(
    elements: list[CleanedElement],
    *,
    source_url: str = "",
    page_title: str = "",
    apply_structural_ranking: bool = True,
    timeout: float = 5.0,
) -> dict[str, Any] | None:
    """Invoke Rust ``dom_score`` via ``transfer-core`` RPC, returning None on fallback."""
    try:
        from .rust_session import CoreUnavailable, session as rust_session
    except Exception as exc:
        _record_dom_score_fallback(f"import_error:{exc}", source_url, len(elements), level="WARN")
        return None
    from .explore_mirror_choice import host_quality
    from . import explore_systems
    try:
        sess = rust_session()
        if not sess.available():
            _record_dom_score_fallback("core_unavailable", source_url, len(elements), level="DEBUG")
            return None
        target_os, target_arch = explore_systems.this_computer()
        payload_elements = [el.to_dict() for el in elements]
        result, _gen = sess.request(
            "dom_score",
            {
                "elements": payload_elements,
                "source_url": source_url or "",
                "page_title": page_title or "",
                "target_os": target_os,
                "target_arch": target_arch,
                "apply_structural_ranking": apply_structural_ranking,
                "host_quality": host_quality(ElementScorer.extract_host(el.target_url) for el in elements if el.target_url),
            },
            timeout=timeout,
        )
        if not isinstance(result, dict) or not isinstance(result.get("elements"), list):
            _record_dom_score_fallback("invalid_response_type", source_url, len(elements), level="WARN")
            return None
        return result
    except CoreUnavailable as exc:
        _record_dom_score_fallback(f"core_unavailable:{exc}", source_url, len(elements), level="DEBUG")
        return None
    except Exception as exc:
        msg = str(exc)
        lvl = "DEBUG" if "dom_score" in msg or "METHOD_NOT_FOUND" in msg else "WARN"
        _record_dom_score_fallback(msg, source_url, len(elements), level=lvl)
        return None


def qualify_followable(
    tag: str,
    target_url: str,
    source_url: str = "",
    method: str = "GET",
    interactive_anchor: bool = False,
) -> tuple[bool, str | None]:
    """Return (is_followable, unfollowable_reason) for an extracted page element."""
    if tag != "a":
        # Buttons and forms can be followed from their parent page even without an href.
        return True, None
    raw = (target_url or "").strip()
    if not raw:
        if interactive_anchor:
            return True, None
        return False, "Link has no destination URL"
    parsed = urllib.parse.urlsplit(raw)
    scheme = (parsed.scheme or "").lower()
    if scheme not in ("http", "https"):
        label = scheme or "unknown"
        return False, f"Cannot follow {label}: link"
    if not parsed.hostname:
        return False, "Link has no valid host"
    if is_cloudflare_utility_url(raw):
        return False, "Cloudflare utility link"
    if source_url and method.upper() != "POST":
        if urllib.parse.urldefrag(source_url)[0].rstrip("/") == urllib.parse.urldefrag(raw)[0].rstrip("/"):
            return False, "Links back to the current page"
    return True, None


_UI_CHROME_BUTTON_RE = re.compile(
    r"^(?:open menu|expand user menu|close|menu|share|reply|replies|\d+\s+more\s+repl(?:y|ies)|"
    r"log\s*in|sign\s*(?:in|up)|register|cancel|back|next|previous|collapse|expand|settings|"
    r"search|home|about|help|report|save|hide|award|upvote|downvote|vote|comment|comments)$",
    re.I,
)

# Social/community follow & promotion links: never the file download.
_SOCIAL_FOLLOW_RE = re.compile(
    r"\b(?:follow\s+us|join\s+(?:our|us)|subscribe|discord|telegram|tiktok|twitter|instagram|"
    r"facebook|patreon|ko-fi|donate|support\s+us|share\s+on)\b",
    re.I,
)

_LIVE_MEDIA_MIME_HINTS = {
    "live-image": "image/jpeg",
    "live-video": "video/mp4",
    "live-audio": "audio/mpeg",
}

_KIND_DEFAULT_EXT = {
    "pictures": ".jpg",
    "video": ".mp4",
    "audio": ".mp3",
    "music": ".mp3",
}


class ElementScorer:
    """
    Evaluates extracted HTML elements and scores them from 0 to 100 based on
    storage host signatures, direct file extensions, high-intent button text,
    metadata clues, and ad/tracker penalties.
    """

    @classmethod
    def extract_host(cls, url: str) -> str:
        if not url:
            return ""
        try:
            parsed = urllib.parse.urlsplit(url)
            host = (parsed.hostname or "").lower()
            if host.startswith("www."):
                host = host[4:]
            return host
        except Exception:
            return ""

    @classmethod
    def is_storage_host(cls, host: str) -> bool:
        if not host:
            return False
        for sh in _KNOWN_STORAGE_HOSTS:
            if host == sh or host.endswith("." + sh):
                return True
        return False

    @classmethod
    def is_git_non_download_url(cls, url: str, host: str, method: str = "GET") -> bool:
        """True for code-forge URLs pointing at repo pages, issues, trees, or blobs rather than downloads."""
        if (host or "").lower() not in _CODE_FORGE_HOSTS:
            return False
        path_lower = (urllib.parse.urlsplit(url or "").path or "").lower()
        return (
            (method or "GET").upper() == "POST"
            or any(seg in path_lower for seg in _GIT_NON_DOWNLOAD_SEGMENTS)
            or (
                not any(seg in path_lower for seg in _GIT_DOWNLOAD_SEGMENTS)
                and len([p for p in path_lower.split("/") if p]) <= 2
            )
        )

    @classmethod
    def is_actionable_storage_url(
        cls,
        url: str,
        host: str,
        *,
        method: str = "GET",
        is_gate_form: bool = False,
    ) -> bool:
        """Single source of truth for whether a URL on a known hoster represents a real file/folder target.

        Excludes bare homepages (`https://vikingfile.com/`), marketing/account routes (`/pricing`, `/tos`),
        Google Forms, and non-download code-forge pages (`github.com/org/repo`, `/issues`, `/blob/...`).
        Used identically by Python base scoring and Rust V7 feature extraction (`is_known_hoster`).
        """
        if is_gate_form or not cls.is_storage_host(host):
            return False
        host_low = (host or "").lower()
        split = urllib.parse.urlsplit(url or "")
        path_low = (split.path or "").lower()
        query_low = (split.query or "").lower()
        frag_low = (split.fragment or "").lower()
        segments = [seg for seg in path_low.split("/") if seg]
        if not segments and not query_low and not frag_low:
            return False
        if cls.is_git_non_download_url(url, host_low, method):
            return False
        if host_low == "docs.google.com" and "/forms/" in path_low:
            return False
        if "/blob/" in path_low:
            return False
        if segments and segments[0] in _HOSTER_NON_FILE_SEGMENTS:
            has_ext = any(path_low.endswith(ext) for ext in _DIRECT_FILE_EXTENSIONS) or any(
                ext in query_low for ext in _DIRECT_FILE_EXTENSIONS
            )
            if not has_ext:
                return False
        return True

    @classmethod
    def is_shortlink_host(cls, host: str) -> bool:
        if not host:
            return False
        for sld in _KNOWN_SHORTLINK_DOMAINS:
            if host == sld or host.endswith("." + sld):
                return True
        return False

    @classmethod
    def score_element(cls, elem: CleanedElement, source_url: str = "") -> MatrixElement:
        host = cls.extract_host(elem.target_url)
        if is_cloudflare_utility_url(elem.target_url):
            seed = f"{elem.tag}:{elem.method}:{elem.target_url}:{elem.text}"
            elem_id = hashlib.sha256(seed.encode("utf-8", errors="ignore")).hexdigest()[:16]
            return MatrixElement(
                id=elem_id,
                tag=elem.tag,
                text=elem.text or host or "Cloudflare link",
                target_url=elem.target_url,
                host=host,
                score=0,
                category="secondary",
                method=elem.method,
                followable=False,
                unfollowable_reason="Cloudflare utility link",
                payload_role="other",
                is_chrome=True,
                is_best=False,
                dom_region=getattr(elem, "dom_region", "") or "",
                element_id=getattr(elem, "element_id", "") or "",
                element_classes=list(getattr(elem, "element_classes", None) or []),
            )
        parsed_target = urllib.parse.urlsplit(elem.target_url) if elem.target_url else None
        target_path = parsed_target.path if parsed_target else ""
        target_fragment = urllib.parse.unquote(parsed_target.fragment).strip() if (parsed_target and parsed_target.fragment) else ""
        text_lower = (elem.text or "").lower()
        combined_text = f"{elem.text} {elem.target_url} {getattr(elem, 'context_hint', '')}".strip()

        # Detect storage brand mention in button or anchor text (external/POST targets only, never on images or same-host catalog pages)
        source_host = cls.extract_host(source_url) if source_url else ""
        is_same_host_get = bool(source_host and host == source_host and elem.method.upper() != "POST")
        detected_brand_domain = None
        if elem.method.upper() == "POST" and text_lower.strip() == "mega":
            detected_brand_domain = "mega.nz"
        elif not getattr(elem, "is_image", False) and not is_same_host_get:
            for brand, brand_domain in _STORAGE_BRAND_DOMAINS.items():
                if re.search(r'\b' + re.escape(brand) + r'\b', text_lower):
                    detected_brand_domain = brand_domain
                    break

        if detected_brand_domain and (not host or elem.method == "POST"):
            host = detected_brand_domain

        score = 0
        # Pre-extract filename_hint (including URL #fragment filenames such as
        # fuckingfast.co/<id>#Cyberpunk_2077...part01.rar) BEFORE classify_file().
        filename_hint = ""
        if target_fragment and "." in target_fragment:
            filename_hint = target_fragment
        else:
            pre_fn = _FILENAME_RE.search(combined_text)
            if pre_fn:
                filename_hint = pre_fn.group(1)
        size_hint = ""

        # 1. Hoster / Direct File / Classified Media Match
        attrs = getattr(elem, "attributes", None) or {}
        classes = getattr(elem, "element_classes", None) or []
        data_source = str(attrs.get("data-source") or "")
        mime_hint = str(attrs.get("content-type") or "").split(";", 1)[0].strip() or None
        if not mime_hint:
            for cls_name, inferred_mime in _LIVE_MEDIA_MIME_HINTS.items():
                if cls_name in classes:
                    mime_hint = inferred_mime
                    break

        target_path_lower = (target_path or "").lower()
        target_query_lower = (parsed_target.query if parsed_target else "").lower()
        query_has_direct_ext = any(ext in target_query_lower for ext in _DIRECT_FILE_EXTENSIONS)
        is_html_page_url = target_path_lower.endswith(_HTML_PAGE_EXTS) and not query_has_direct_ext
        is_git_non_download = cls.is_git_non_download_url(elem.target_url, host, elem.method)
        is_google_form = host == "docs.google.com" and "/forms/" in target_path_lower
        is_direct_api_download = bool(re.search(r"/(?:api/v\d+/mods/\d+/files/\d+/download|files/\d+/download)(?:$|[/?#])", target_path_lower))
        form_keys_lower = {str(k).lower() for k in (elem.form_inputs or {}).keys()}
        is_captcha_form = is_captcha_form_data(elem.tag, elem.method, elem.form_inputs, elem.text)
        is_non_download_form = (
            (elem.method.upper() == "POST" or elem.tag == "form")
            and (
                is_captcha_form
                or bool(_NON_DOWNLOAD_FORM_RE.search(f"{elem.target_url} {elem.text}"))
                or "search_block_form" in form_keys_lower
                or "form_id" in (elem.form_inputs or {}) and "search" in str((elem.form_inputs or {}).get("form_id", "")).lower()
            )
        )
        form_echoes_source = (
            elem.tag == "form"
            and bool(source_url)
            and urllib.parse.urldefrag(source_url)[0] == urllib.parse.urldefrag(elem.target_url)[0]
            and is_non_download_form
        )
        is_blob_viewer = "/blob/" in target_path_lower
        is_resolve_download = "/resolve/" in target_path_lower or "download=true" in target_query_lower or "download" in attrs
        raw_text_stem = (elem.text or "").strip().lower().rsplit(".", 1)[0]
        is_repo_doc = raw_text_stem in _REPO_DOC_STEMS
        source_path_lower = (urllib.parse.urlsplit(source_url).path or "").lower() if source_url else ""
        src_locale = _LOCALE_PATH_PREFIX_RE.match(source_path_lower)
        tgt_locale = _LOCALE_PATH_PREFIX_RE.match(target_path_lower)
        is_cross_locale_same_host = bool(
            is_same_host_get
            and tgt_locale
            and (not src_locale or src_locale.group(1).lower() != tgt_locale.group(1).lower())
        )
        is_locale_switcher = bool(attrs.get("hreflang")) or is_cross_locale_same_host
        is_premium_upsell = bool(_PREMIUM_UPSELL_RE.search(elem.text or ""))

        is_storage = (
            cls.is_actionable_storage_url(
                elem.target_url,
                host,
                method=elem.method,
                is_gate_form=is_non_download_form,
            )
            or bool(detected_brand_domain)
            or is_direct_api_download
        )
        is_direct_file = (not is_html_page_url) and (not form_echoes_source) and (
            any(target_path_lower.endswith(ext) for ext in _DIRECT_FILE_EXTENSIONS)
            or any(target_fragment.lower().endswith(ext) for ext in _DIRECT_FILE_EXTENSIONS)
            or query_has_direct_ext
        )
        prelim_classification = classify_file(
            mime=mime_hint,
            filename=(None if (is_html_page_url or form_echoes_source) else (filename_hint or None)),
            source_url=("" if (is_html_page_url or form_echoes_source) else elem.target_url),
        )
        file_kind = "other" if (is_html_page_url or form_echoes_source) else prelim_classification.category
        is_checksum_sidecar = file_kind == "checksums"
        if is_checksum_sidecar:
            is_direct_file = False
        is_extracted_media = data_source in ("live_dom", "network_sniff", "structured_meta") and file_kind != "other"

        if ((is_storage and not elem.is_image) or is_direct_file) and not is_checksum_sidecar:
            score += 40
        if is_resolve_download and not is_blob_viewer and not is_non_download_form:
            score += 20
        if is_git_non_download or is_blob_viewer or is_repo_doc:
            score -= 35
        if is_checksum_sidecar:
            score -= 45
        if is_locale_switcher:
            score -= 45
        if is_premium_upsell:
            score -= 60
        if is_non_download_form:
            score -= 50
        if is_extracted_media:
            score += 80
        elif file_kind == "documents" and elem.target_url:
            score += 30
        elif elem.is_image and elem.target_url:
            score += 20
        elif file_kind not in ("other", "checksums") and elem.target_url:
            score += 35 if is_direct_file else 70

        if not filename_hint and file_kind != "other" and elem.target_url:
            leaf_clean = urllib.parse.unquote(target_path.rsplit("/", 1)[-1]).strip() if target_path else ""
            if leaf_clean and "." in leaf_clean:
                filename_hint = leaf_clean
            else:
                ext = _KIND_DEFAULT_EXT.get(file_kind, "")
                base_label = re.sub(r"[^a-zA-Z0-9._ -]+", "", (elem.text or "").strip())[:60].strip()
                if base_label:
                    filename_hint = f"{base_label}{ext}" if (ext and not base_label.lower().endswith(ext)) else base_label
                elif leaf_clean:
                    filename_hint = f"{leaf_clean[:60]}{ext}" if ext else leaf_clean[:60]

        # Penalize generic UI chrome buttons or empty URL-less controls so they never dominate results.
        raw_text = (elem.text or "").strip()
        if elem.tag != "a" and not elem.target_url and _UI_CHROME_BUTTON_RE.match(raw_text):
            score -= 40
        if not raw_text and not elem.target_url and not elem.form_inputs:
            score -= 20

        # Penalize social/community follow links (e.g. "Follow us on TikTok") when not a direct file.
        is_social_follow = not is_direct_file and bool(_SOCIAL_FOLLOW_RE.search(raw_text))
        if is_social_follow:
            score -= 45

        # 2. Button / Keyword Anchor (+25 pts for high-intent, +10 for secondary; never on page_media images)
        is_img_elem = bool(getattr(elem, "is_image", False)) or file_kind == "pictures"
        high_intent = (not is_img_elem) and any(keyword in text_lower for keyword in _HIGH_INTENT_KEYWORDS)
        dom_region = str(getattr(elem, "dom_region", "") or "").lower()
        is_mirror_cta = (
            (not is_img_elem)
            and (not is_social_follow)
            and (not is_premium_upsell)
            and (not is_locale_switcher)
            and (not is_non_download_form)
            and (not is_checksum_sidecar)
            and (not elem.is_ad)
            and (not is_ad_domain(elem.target_url))
            and (not _SHARE_LINK_RE.match(elem.target_url or ""))
            and (not _UI_CHROME_BUTTON_RE.match(raw_text))
            and dom_region not in ("nav", "header", "footer", "aside")
            and ((not elem.target_url) or (elem.tag == "a" and bool(elem.target_url) and not is_same_host_get))
            and is_mirror_cta_label(raw_text)
        )
        if detected_brand_domain or high_intent or is_mirror_cta:
            score += 25
        elif (not is_img_elem) and any(keyword in text_lower for keyword in _SECONDARY_KEYWORDS):
            score += 10
        # Script-driven download/mirror controls (no href, non-chrome, main content) and
        # followable main-content download CTAs with explicit file size (e.g. "Download 6,69 Гб")
        # deserve candidate weight so pages aren't stuck at 0–25% behind chrome or page_media links.
        is_main_dl_btn = (
            not elem.target_url
            and (high_intent or is_mirror_cta)
            and bool(raw_text)
            and not is_social_follow
            and not _UI_CHROME_BUTTON_RE.match(raw_text)
            and dom_region not in ("nav", "header", "footer", "aside")
        )
        text_size_match = _SIZE_RE.search(raw_text)
        is_self_get = bool(
            source_url
            and elem.target_url
            and elem.method.upper() != "POST"
            and urllib.parse.urldefrag(source_url)[0].rstrip("/") == urllib.parse.urldefrag(elem.target_url)[0].rstrip("/")
        )
        is_external_mirror_anchor = is_mirror_cta and elem.tag == "a" and dom_region in ("main", "article")
        if is_main_dl_btn or is_external_mirror_anchor or (
            elem.tag == "a"
            and bool(elem.target_url)
            and not is_self_get
            and high_intent
            and bool(text_size_match)
            and not is_img_elem
            and not is_social_follow
            and not is_premium_upsell
            and not is_locale_switcher
            and not is_non_download_form
            and not is_git_non_download
            and not is_blob_viewer
            and not is_repo_doc
            and not is_checksum_sidecar
            and not elem.is_ad
            and not is_ad_domain(elem.target_url)
            and not _SHARE_LINK_RE.match(elem.target_url or "")
            and dom_region in ("main", "article")
        ):
            score += 25
        if high_intent and host.split(".")[0] in _FILE_SERVER_LABELS and len(host.split(".")) > 2:
            score += 25
        if _SHARE_LINK_RE.match(elem.target_url or ""):
            score -= 80

        # 3. Container & Filename Context (+15 pts)
        size_match = _SIZE_RE.search(combined_text)
        if size_match:
            size_hint = size_match.group(0)

        filename_match = _FILENAME_RE.search(combined_text)
        if filename_match and not filename_hint:
            filename_hint = filename_match.group(1)

        version_match = _VERSION_RE.search(combined_text)
        has_filename_ctx = bool(filename_match) or (
            bool(filename_hint) and filename_hint.lower().endswith(_FILENAME_HINT_EXTS)
        )

        if size_match or has_filename_ctx or version_match:
            score += 15

        # Multi-part detection check
        mp_info = None
        target_leaf = urllib.parse.unquote(target_path.split("/")[-1]) if target_path else ""
        candidates = [
            target_fragment,
            target_leaf,
            re.sub(r'[\u2010-\u2015\u2212\ufffd]+', '-', elem.text or ''),
            re.sub(r'[\u2010-\u2015\u2212\ufffd]+', '-', getattr(elem, "context_hint", "")),
            filename_hint,
        ]
        best_info = None
        for cand in candidates:
            cand_clean = cand.strip()
            if cand_clean:
                detected = MultiPartDetector.detect(cand_clean)
                if detected and len(detected.base_name.strip(" _-.")) > 1:
                    best_info = detected
                    break
                elif detected and not best_info:
                    best_info = detected

        if best_info:
            mp_info = best_info
            if not filename_hint or len(filename_hint) < len(best_info.original_name):
                filename_hint = best_info.original_name

        is_multipart = bool(mp_info and mp_info.is_multipart)
        multipart_base = mp_info.base_name if mp_info else ""
        multipart_part = mp_info.part_number if mp_info else 0
        multipart_format = mp_info.format_type if mp_info else ""

        # 4. Penalties (-50 pts for ads, -20 pts for self-referential links)
        if elem.is_ad or is_ad_domain(elem.target_url):
            score -= 50

        if source_url and elem.target_url and elem.method != "POST":
            s_clean = urllib.parse.urldefrag(source_url)[0]
            t_clean = urllib.parse.urldefrag(elem.target_url)[0]
            if s_clean == t_clean:
                score -= 20

        # 5. Form POST bonus (+15 pts if form has action and tokens; +25 extra for XFileSharing/download forms)
        if elem.method == "POST" and elem.form_inputs and not is_non_download_form:
            score += 15
            form_keys = {str(k).lower() for k in elem.form_inputs.keys()}
            form_op = str(elem.form_inputs.get("op") or "").lower()
            if form_op in ("download1", "download2", "download") or "method_free" in form_keys or "dl_token" in form_keys:
                score += 25

        # Clamp score between 0 and 100
        score = max(0, min(100, score))

        # Categorization (Decision D-04)
        if score >= 70:
            category = "high_utility"
        elif score >= 40:
            category = "candidate"
        else:
            category = "secondary"

        # Shortlink detection
        is_shortlink = cls.is_shortlink_host(host)

        # Unique deterministic identifier
        seed = f"{elem.tag}:{elem.method}:{elem.target_url}:{elem.text}"
        elem_id = hashlib.sha256(seed.encode("utf-8", errors="ignore")).hexdigest()[:16]

        final_file_kind = "other" if is_html_page_url else classify_file(
            mime=mime_hint,
            filename=filename_hint or None,
            source_url=elem.target_url,
        ).category
        if final_file_kind in ("pictures", "video", "audio", "music") and elem.target_url:
            followable = False
            unfollowable_reason = "Direct media file"
        else:
            is_interactive_js_anchor = bool(
                elem.tag == "a"
                and not elem.target_url
                and (
                    elem.element_id
                    or is_interactive_void_anchor(
                        text=elem.text,
                        attrs=elem.attributes,
                        element_id=elem.element_id,
                        classes=elem.element_classes,
                        dom_region=getattr(elem, "dom_region", ""),
                        raw_href=str(elem.attributes.get("href", "") or ""),
                    )
                )
            )
            followable, unfollowable_reason = qualify_followable(
                elem.tag,
                elem.target_url,
                source_url=source_url,
                method=elem.method,
                interactive_anchor=is_interactive_js_anchor,
            )

        fallback_label = host or (
            elem.element_id or elem.tag or "Button"
            if (elem.tag != "a" and not elem.target_url)
            else "Download Link"
        )
        return MatrixElement(
            id=elem_id,
            tag=elem.tag,
            text=elem.text or fallback_label,
            target_url=elem.target_url,
            host=host,
            score=score,
            category=category,
            is_shortlink=is_shortlink,
            method=elem.method,
            form_data=elem.form_inputs if elem.form_inputs else None,
            filename_hint=filename_hint,
            size_hint=size_hint,
            is_multipart=is_multipart,
            multipart_base=multipart_base,
            multipart_part=multipart_part,
            multipart_format=multipart_format,
            file_kind=final_file_kind,
            followable=followable,
            unfollowable_reason=unfollowable_reason,
            dom_region=getattr(elem, "dom_region", "") or "",
            element_id=getattr(elem, "element_id", "") or "",
            element_classes=list(getattr(elem, "element_classes", None) or []),
        )

    @classmethod
    def score_all(
        cls,
        elements: list[CleanedElement],
        source_url: str = "",
        page_title: str = "",
        *,
        use_rust: bool = True,
    ) -> list[MatrixElement]:
        if use_rust and elements:
            rust_result = rust_dom_score(
                elements,
                source_url=source_url,
                page_title=page_title,
                apply_structural_ranking=True,
            )
            if rust_result is not None:
                if rust_result.get("star_dropped"):
                    telemetry_bus.record(
                        level="INFO",
                        subsystem="engine:explore",
                        message="[EXPLORE_STAR_DROPPED] ranker winner scored below another download",
                        context=dict(rust_result.get("star_dropped_context") or {}),
                        tier="engine",
                    )
                if rust_result.get("shadow_diff_context"):
                    sd = dict(rust_result["shadow_diff_context"])
                    telemetry_bus.record(
                        level="INFO",
                        subsystem="engine:explore",
                        message=f"[EXPLORE_SHADOW_DIFF] legacy={sd.get('legacy_top_text', '')[:30]}({sd.get('legacy_top_score')}) vs v2={sd.get('v2_top_text', '')[:30]}({sd.get('v2_top_score')})",
                        context=sd,
                        tier="engine",
                    )
                out = [
                    MatrixElement.from_dict(item)
                    for item in rust_result["elements"]
                    if isinstance(item, dict)
                ]
                cls._apply_post_rank_hygiene(out)
                return out

        # 1. Deduplicate exact duplicate elements (target_url, method, text)
        unique_elements: list[CleanedElement] = []
        seen_exact = set()
        for el in elements:
            key = (el.target_url.strip(), el.method.upper(), el.text.strip(), tuple(sorted(el.form_inputs.items())))
            if key in seen_exact:
                continue
            seen_exact.add(key)
            unique_elements.append(el)

        results = [cls.score_element(elem, source_url) for elem in unique_elements]

        # 2. Guarantee unique element IDs across all elements
        seen_ids: set[str] = set()
        for item in results:
            if item.id in seen_ids:
                suffix = 2
                while f"{item.id}-{suffix}" in seen_ids:
                    suffix += 1
                item.id = f"{item.id}-{suffix}"
            seen_ids.add(item.id)

        # 3. Multi-part grouping by host with strict false-positive prevention (len >= 2)
        apply_multipart_grouping(results, boost_score=True)

        # 4. Rust-native structural ranking, archive-set clustering & cross-host
        # mirror entity resolution (falls back to pure-Python parity helper when
        # transfer-core binary is unavailable).
        cls._apply_structural_ranking(unique_elements, results, source_url=source_url, page_title=page_title)

        # 5. Sequential collection grouping (series, episodes, chapters, tracks)
        # for non-multipart items that aren't already in a structured group_path.
        from .explore_collections import apply_collection_grouping
        apply_collection_grouping(results)

        # Sort descending: starred core payload first, then score, then part order.
        results.sort(
            key=lambda item: (
                1 if item.is_best else 0,
                1 if item.payload_role == "core_payload" else 0,
                item.score,
                -(item.multipart_part or 0),
            ),
            reverse=True,
        )
        cls._apply_post_rank_hygiene(results)
        return results

    @staticmethod
    def _apply_post_rank_hygiene(results: list[MatrixElement]) -> None:
        """Demote explicitly labeled dead/deprecated links when a live download exists,
        and keep all sibling parts of a winning multipart package visible together."""
        dead_re = re.compile(
            r"\b(?:dead\s+link|broken\s+link|link\s+(?:dead|broken|removed|expired)|deprecated|decommissioned|defunct)\b",
            re.I,
        )
        has_live_high = any(
            not it.is_chrome and it.score >= 70 and not dead_re.search(it.text or "")
            for it in results
        )
        changed = False
        if has_live_high:
            for it in results:
                if dead_re.search(it.text or ""):
                    it.score = min(it.score, 25)
                    it.category = "secondary"
                    it.is_best = False
                    changed = True

        mp_leaders: dict[str, int] = {}
        for it in results:
            if it.is_multipart and it.multipart_base and not it.is_chrome and it.score >= 70:
                key = it.multipart_base.lower()
                mp_leaders[key] = max(mp_leaders.get(key, 0), it.score)
        for it in results:
            if it.is_multipart and it.multipart_base:
                lead = mp_leaders.get(it.multipart_base.lower())
                if lead is not None and it.is_best:
                    if it.score < lead or it.category != "high_utility":
                        it.score = max(it.score, lead)
                        it.category = "high_utility"
                        changed = True
        if changed:
            results.sort(
                key=lambda item: (
                    1 if item.is_best else 0,
                    1 if item.payload_role == "core_payload" else 0,
                    item.score,
                    -(item.multipart_part or 0),
                ),
                reverse=True,
            )

    @classmethod
    def _apply_structural_ranking(
        cls,
        raw_elements: list[CleanedElement],
        results: list[MatrixElement],
        *,
        source_url: str,
        page_title: str,
    ) -> None:
        if not results:
            return
        from .explore_mirror_choice import host_quality
        from .rust_orchestrator import rust_explore_rank

        payload_elems: list[dict[str, Any]] = []
        for raw, item in zip(raw_elements, results):
            is_gate_form = is_captcha_form_data(item.tag, item.method, item.form_data, item.text) or is_cloudflare_utility_url(item.target_url)
            url_split = urllib.parse.urlsplit(item.target_url or "")
            url_path_low = (url_split.path or "").lower()
            url_frag_low = (url_split.fragment or "").lower()
            url_query_low = (url_split.query or "").lower()
            url_is_html = url_path_low.endswith(_HTML_PAGE_EXTS) and not any(
                ext in url_query_low for ext in _DIRECT_FILE_EXTENSIONS
            )
            url_is_direct_file = (not is_gate_form) and (not url_is_html) and (
                any(url_path_low.endswith(ext) for ext in _DIRECT_FILE_EXTENSIONS)
                or any(url_frag_low.endswith(ext) for ext in _DIRECT_FILE_EXTENSIONS)
                or any(ext in url_query_low for ext in _DIRECT_FILE_EXTENSIONS)
            )
            payload_elems.append({
                "id": item.id,
                "url": item.target_url,
                "text": item.text,
                "host": item.host,
                "filename_hint": item.filename_hint,
                "file_kind": item.file_kind,
                "dom_region": getattr(raw, "dom_region", "") or item.dom_region or "",
                "section_heading": getattr(raw, "section_heading", "") or "",
                "spoiler_depth": int(getattr(raw, "spoiler_depth", 0) or 0),
                "is_image": bool(getattr(raw, "is_image", False)),
                "is_direct_file": url_is_direct_file,
                "is_known_hoster": cls.is_actionable_storage_url(
                    item.target_url,
                    item.host,
                    method=item.method,
                    is_gate_form=is_gate_form,
                ),
                "size_bytes": None,
                "base_score": float(item.score),
                "tag": item.tag,
                "method": item.method,
                "is_shortlink": bool(item.is_shortlink),
                "size_hint": item.size_hint,
                "element_classes": list(getattr(raw, "element_classes", None) or []),
            })

        ranked = rust_explore_rank(
            page_title=page_title or "",
            source_url=source_url or "",
            elements=payload_elems,
            host_quality=host_quality(item.host for item in results),
        )
        if ranked is None:
            ranked = cls._python_structural_fallback(payload_elems, page_title=page_title or "")

        annotations = {ann["id"]: ann for ann in (ranked.get("element_annotations") or []) if isinstance(ann, dict)}
        page_has_real = bool(ranked.get("page_has_real_downloads"))
        v2_auth = bool(ranked.get("v2_authoritative"))
        for item in results:
            ann = annotations.get(item.id)
            if not ann:
                continue
            # Mirror scores are group-level caps unless V2 calibrated ranker is authoritative.
            score = int(ann.get("score", item.score))
            if v2_auth or (ann.get("gbdt_score") is not None and not ann.get("logical_group_id")):
                item.score = score
            else:
                item.score = min(item.score, score)
            item.payload_role = str(ann.get("role") or "")
            item.is_chrome = bool(ann.get("is_chrome", False))
            item.is_best = bool(ann.get("is_best", False))
            if ann.get("logical_group_id"):
                item.logical_group_id = str(ann["logical_group_id"])
            if ann.get("package_name") and item.is_multipart:
                item.package_name = str(ann["package_name"])
            if ann.get("mirror_host"):
                item.mirror_host = str(ann["mirror_host"])
            # A release's payload or optional packs (FitGirl `fg-*.bin`) are installer
            # data the classifier cannot name by extension; they are still files to fetch.
            if (
                item.file_kind == "other"
                and item.payload_role in _PAYLOAD_FILE_ROLES
                and not urllib.parse.urlsplit(item.target_url).path.lower().endswith(_HTML_PAGE_EXTS)
            ):
                item.file_kind = "archives"
            if is_cloudflare_utility_url(item.target_url):
                item.score = 0
                item.category = "secondary"
                item.payload_role = "other"
                item.is_chrome = True
                item.is_best = False
                item.followable = False
                item.unfollowable_reason = "Cloudflare utility link"
                continue
            if is_captcha_form_data(item.tag, item.method, item.form_data, item.text):
                item.score = 0
                item.category = "secondary"
                item.payload_role = "other"
                item.is_best = False
                continue
            # Demote chrome (<aside>/<nav>/<footer>) and incidental page images
            # when real downloads exist so they never flood "Detected downloads".
            if item.is_chrome or (page_has_real and item.payload_role == "page_media"):
                item.category = "secondary"
            elif item.score >= 70:
                item.category = "high_utility"
            elif item.score >= 40:
                item.category = "candidate"
            else:
                item.category = "secondary"

        # Log top GBDT feature attributions for the leading non-chrome candidate (explainability).
        top_non_chrome = max((it for it in results if not it.is_chrome), key=lambda it: it.score, default=None)
        if top_non_chrome is not None:
            top_ann = annotations.get(top_non_chrome.id) or {}
            top_feats = top_ann.get("gbdt_top_features")
            if top_feats:
                telemetry_bus.record(
                    level="INFO",
                    subsystem="engine:explore",
                    message=f"[EXPLORE_GBDT_EXPLAIN] top={top_non_chrome.text[:40] or top_non_chrome.target_url[:40]} score={top_non_chrome.score} gbdt={top_ann.get('gbdt_score')}",
                    context={"url": source_url, "id": top_non_chrome.id, "gbdt_score": top_ann.get("gbdt_score"), "top_features": top_feats},
                    tier="engine",
                )

        # A star on a set that scores below another real download would mislead;
        # drop it and let the UI star the top score instead.
        starred = [item for item in results if item.is_best]
        if starred:
            top_other = max((item.score for item in results if not item.is_best and not item.is_chrome), default=0)
            if max(item.score for item in starred) < top_other:
                telemetry_bus.record(
                    level="INFO",
                    subsystem="engine:explore",
                    message="[EXPLORE_STAR_DROPPED] ranker winner scored below another download",
                    context={"starred_score": max(item.score for item in starred), "top_other_score": top_other},
                    tier="engine",
                )
                for item in starred:
                    item.is_best = False

    @staticmethod
    def _python_structural_fallback(elements: list[dict[str, Any]], *, page_title: str) -> dict[str, Any]:
        """Lightweight pure-Python parity fallback when transfer-core binary is absent."""
        chrome_regions = {"aside", "nav", "header", "footer", "sidebar", "comments", "related"}
        dl_btn_re = re.compile(
            r"download|get file|generate link|create link|"
            + "|".join(re.escape(v) for v in _MULTILINGUAL_DOWNLOAD_VERBS),
            re.I,
        )
        def _is_aside_dl_button(e: dict[str, Any]) -> bool:
            return (e.get("dom_region", "").lower() == "aside"
                    and e.get("tag") == "button"
                    and bool(dl_btn_re.search(e.get("text") or "")))

        page_has_real = any(
            ((e.get("dom_region", "").lower() not in chrome_regions) or _is_aside_dl_button(e))
            and not e.get("is_image")
            and e.get("file_kind") != "pictures"
            and (e.get("file_kind") in {"archives", "applications", "disk_images"}
                 or e.get("is_known_hoster") or e.get("is_shortlink") or e.get("method") == "POST"
                 or (e.get("tag") == "button" and bool(dl_btn_re.search(e.get("text") or ""))))
            for e in elements
        )
        annotations: list[dict[str, Any]] = []
        best_core_idx = -1
        best_core_score = -1
        title_words = {w for w in re.findall(r"[^\W_]{2,}", page_title.lower()) if w not in {"the", "and", "fitgirl", "repacks"}}
        for idx, e in enumerate(elements):
            is_chrome = (e.get("dom_region", "").lower() in chrome_regions) and not _is_aside_dl_button(e)
            fn = (e.get("filename_hint") or e.get("text") or "").lower()
            url_l = (e.get("url") or "").lower()
            if is_chrome or e.get("is_image") or e.get("file_kind") == "pictures" or any(
                m in url_l for m in ("i0.wp.com", "riotpixels.net", "torrent-stats.info", "microtrailer")
            ):
                role = "page_media"
                score = min(int(e.get("base_score", 0)), 15 if is_chrome else (35 if page_has_real else 45))
            elif any(k in fn for k in ("fg-selective-", "selective-", "-vo.bin", "-vo.", "voiceover")):
                role = "selective_language"
                score = min(int(e.get("base_score", 0)), 72)
            elif any(k in fn for k in ("fg-optional-", "optional-", "bonus-content", "credits.bin", "soundtrack")):
                role = "optional_bonus"
                score = min(int(e.get("base_score", 0)), 68)
            elif any(k in fn for k in ("hotfix", "crackfix", "update-only")):
                role = "update_patch"
                score = min(int(e.get("base_score", 0)), 78)
            elif e.get("file_kind") in {"archives", "applications", "disk_images"} or e.get("is_known_hoster"):
                role = "core_payload"
                fn_words = set(re.findall(r"[a-z0-9]{2,}", fn))
                overlap = len(fn_words & title_words)
                score = min(100, max(int(e.get("base_score", 70)), 85 + min(15, overlap * 5)))
                if score > best_core_score:
                    best_core_score = score
                    best_core_idx = idx
            else:
                role = "other"
                score = min(int(e.get("base_score", 0)), 65)
            annotations.append({
                "id": e["id"],
                "score": score,
                "role": role,
                "is_chrome": is_chrome,
                "mirror_host": e.get("host") or "",
                "is_best": False,
            })
        if best_core_idx >= 0:
            annotations[best_core_idx]["is_best"] = True
        return {
            "payload_groups": [],
            "element_annotations": annotations,
            "page_has_real_downloads": page_has_real,
        }
