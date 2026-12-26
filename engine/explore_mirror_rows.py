"""Recover declared mirrors for opaque part links from their enclosing download row."""
from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import replace
from html.parser import HTMLParser
from urllib.parse import parse_qs, urldefrag, urljoin, urlsplit

from .element_scorer import MatrixElement
from .explore_session import is_locker_navigation
from .explore_format_links import _MIRROR_WORD, format_link_label, star_best_format
from .explore_mirror_links import group_mirror_links, opens_one_file
from .explore_other_product import hold_back_help, is_other_program_article, is_site_file, marks_main_content, prefer_own_hosted_files
from .explore_intent import creator_post, creator_shop, free_download_button, post_attachment, release_child
from .dom_cleaner import CleanedElement

_PART = re.compile(r"\bpart\s*([1-9]\d{0,2})\b", re.I)
_MIRROR = re.compile(r"(?:link|mirror|host)\s+([\w .-]{1,48}):", re.I)
_HEADINGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
_DOWNLOAD_CONTROL = re.compile(
    r"^(?:"
    r"(?:start|free|direct|regular|slow|fast|mirror)\s+download(?:\s+(?:now|here|file|link))?|"
    r"download(?:\s+(?:now|here|file|link|mod|pack|installer|the\s+installer|latest(?:\s+version)?|"
    r"from\s+[\w .+-]{1,32}|server\s*\d+|for\s+[\w .+-]{1,24}|"
    r"\[[^\]]{1,48}\]|\([^)]{1,36}\)|\"[^\"]{1,48}\"|"
    r"\d+(?:[.,]\d+)?\s*(?:[kKmMgGtT]i?[bB]|bytes|[кКмМгГтТ]и?[бБ]|байт(?:а|ов)?)|"
    r"the\s+zip(?:-?file)?(?:\s+without\s+installer)?|"
    r"[\w .+-]{1,40}\b(?:pack|mod|installer|setup|zip|rar|7z|exe|msi|apk|iso|mcpack|mcaddon)(?:\s+(?:rp|bp))?))?|"
    r"create\s+download\s+link|generate\s+(?:download\s+)?link|get\s+(?:file|link|download)|"
    r"click\s+here\s+to\s+(?:download|continue|proceed)|"
    r"continue\s+to\s+(?:external\s+site|download|link)|"
    r"proceed\s+to\s+(?:external\s+site|download|link)|"
    r"go\s+to\s+(?:external\s+site|download|link)|"
    r"skip\s+(?:ad|to\s+download)|"
    r"no\s+thanks,?\s+just\s+take\s+me\s+to\s+the\s+downloads?|"
    r"take\s+me\s+to\s+the\s+downloads?|"
    r"(?:telecharger|télécharger|descargar|herunterladen|baixar|scarica|scaricare|pobierz|indir|"
    r"скачать|загрузить|завантажити|下载|下載|ダウンロード|다운로드|تحميل)(?:\s+[\w .+-]{1,32})?"
    r")$",
    re.I,
)
_DISPATCH_ENDPOINT_RE = re.compile(
    r"(?:/(?:(?:download|downloads)/(?:mirror|file|mod|pack|version|get|start)/|download-mod/\d+|get-(?:manual|installer|file|mod|shared|download)/|(?:download|dl)/\d+(?:$|/|[?&#])|getfile(?:\.\w+)?|package/download/|mod/[^/]+/download)|[?&](?:act=dl|fileid=\d+))",
    re.I,
)
_GATE_BRAND_LABEL_RE = re.compile(
    r"\b(?:bstlar|boostellar|boostylink|linkvertise|lootlabs|lootlinks|ouo\.io|work\.ink|adfoc\.us|"
    r"modsfire|modsbase|modsfile|sharemods|mediafire|pixeldrain|gofile|datanodes|fuckingfast|buzzheavier|filekeeper|simfileshare|uploadhaven|megaup)\b",
    re.I,
)
_PLATFORM_INSTALLER_RE = re.compile(
    r"\b(?:windows|linux|macos|android)\b.*\b(?:installer|portable|setup|package|zip|exe|msi|apk|appimage|dmg)\b",
    re.I,
)
_SIZE_LABEL = re.compile(r"[\[(]?\s*\d+(?:[.,]\d+)?\s*[KMGT]i?B\s*[\])]?", re.I)
_INTERSTITIAL_URL_HINT = re.compile(r"/(?:download|mirror|go|out|redirect|purchase|link|dl|get)/", re.I)
_INTERSTITIAL_ACTION = re.compile(
    r"^(?:continue|proceed|click\s+here|go\s+to\s+site|visit\s+link|open\s+link|get\s+link)$",
    re.I,
)


_PREREQ_HEADING_RE = re.compile(
    r"\b(?:how\s+to\s+install|install\s+(?:forge|optifine|fabric|iris|neoforge|java|modloader)|"
    r"download\s+(?:forge|optifine|fabric|iris|java)|requirements?|prerequisites?|dependencies|other\s+mods\s+you\s+might)\b",
    re.I,
)
_SPONSOR_TRAP_HOSTS = frozenset({
    "avast.com", "mcafee.com", "norton.com", "avg.com", "opera.com", "totalav.com",
    "youtu.be", "youtube.com", "discord.gg", "discord.com", "patreon.com", "ko-fi.com",
    "addtoany.com", "virustotal.com",
})
_NON_DOWNLOAD_URL_RE = re.compile(
    r"(?:/(?:login|signin|sign-in|register|signup|account|sitemap\.xml|feed|wp-comments-post\.php)(?:$|[/?#])|[?&]mini_login=)",
    re.I,
)
_REPORT_LABEL_RE = re.compile(r"\b(?:i\s+want\s+to\s+report|report\s+(?:this|broken|abuse|spam|link))\b", re.I)
_LOCALE_SEG_RE = re.compile(
    r"^/(fr|de|es|it|pt|ru|ja|jp|ko|zh|nl|pl|tr|vi|id|th|ar|sv|cs|ro|hu|el|uk|da|fi|no|he)(?:/|$)",
    re.I,
)
_STOP_TITLE_WORDS = frozenset({
    "download", "free", "mod", "mods", "pack", "shader", "shaders", "for", "the", "and",
    "with", "from", "latest", "version", "minecraft", "beamng", "gta", "ets2", "ats",
    "windows", "linux", "macos", "android", "official", "full", "file", "files", "all",
})


def _title_tokens(title: str) -> set[str]:
    return {
        w for w in re.findall(r"[^\W_]{2,}", (title or "").lower())
        if (len(w) >= 3 or not w.isascii()) and w not in _STOP_TITLE_WORDS and not w.isdigit()
    }


def is_declared_file_step(source_url: str, target_url: str, label: str) -> bool:
    """A file-specific continue link corroborated by the page's destination parameter."""
    if not target_url.startswith(("https://", "http://")) or not re.fullmatch(
        r"\s*(?:continue|proceed)\s+to\s+(?:your|the)\s+(?:file|download)\s*[\u2192\u00bb>]?\s*", label, re.I
    ):
        return False
    query = parse_qs(urlsplit(source_url).query)
    return any(target_url in query.get(key, ()) for key in ("url", "target", "destination"))


def rank_download_controls(
    raw: list[CleanedElement],
    elements: list[MatrixElement],
    page_title: str = "",
    source_url: str = "",
    original_url: str = "",
) -> None:
    """Use the surviving control's article context to distinguish it from nearby artwork and prerequisites."""
    # Prefer article/main context over empty region when duplicate (target_url, text) controls appear.
    _region_rank = {"article": 3, "main": 2, "": 1}
    evidence: dict[tuple[str, str], CleanedElement] = {}
    for el in raw:
        if el.dom_region not in _region_rank and not el.section_heading:
            continue
        key = (el.target_url, el.text)
        prev = evidence.get(key)
        score = (_region_rank.get(el.dom_region, 0), int(bool(el.section_heading)))
        prev_score = (_region_rank.get(prev.dom_region, 0), int(bool(prev.section_heading))) if prev else (-1, -1)
        if score > prev_score:
            evidence[key] = el
    subject_tokens = _title_tokens(page_title)
    src_parsed = urlsplit(source_url) if source_url else None
    src_host = (src_parsed.hostname or "").lower().removeprefix("www.") if src_parsed else ""
    src_locale = _LOCALE_SEG_RE.match((src_parsed.path or "").lower()) if src_parsed else None
    src_clean = urldefrag(source_url)[0].rstrip("/") if source_url else ""
    has_main = marks_main_content(raw)
    promoted = False
    formats: list[MatrixElement] = []
    for item in elements:
        if is_site_file(item.target_url, source_url, page_title):
            item.score, item.category, item.is_best = min(15, item.score), "secondary", False
            continue
        free_button = (item.dom_region == "aside" and not item.target_url
                       and free_download_button(item.tag, item.text, item.element_classes or []))
        label = re.sub(r"\s+", " ", item.text or "").strip()
        # "1.04 GB" as the whole label. A film's name beside it made the scorer call its landing page the film itself.
        is_size_link = item.tag == "a" and not item.is_chrome and bool(_SIZE_LABEL.fullmatch(label)) and opens_one_file(item.target_url)
        if is_size_link and item.unfollowable_reason == "Direct media file" and "." not in urlsplit(item.target_url).path:
            item.followable, item.unfollowable_reason = True, None
        if is_size_link and not item.size_hint:
            item.size_hint = label.strip("[]() ")
        if (item.is_chrome and not free_button) or not item.followable:
            continue
        tgt_parsed = urlsplit(item.target_url) if item.target_url else None
        tgt_clean = urldefrag(item.target_url)[0].rstrip("/") if item.target_url else ""
        is_self_get = bool(src_clean and tgt_clean == src_clean and item.method.upper() != "POST")
        el = evidence.get((item.target_url, item.text))
        el_attrs = (el.attributes if el else None) or {}
        tgt_locale = _LOCALE_SEG_RE.match((tgt_parsed.path or "").lower()) if tgt_parsed else None
        is_locale = bool(el_attrs.get("hreflang")) or bool(
            src_host
            and item.host == src_host
            and item.method.upper() != "POST"
            and tgt_locale
            and (not src_locale or src_locale.group(1).lower() != tgt_locale.group(1).lower())
        )
        # Keep an explicitly declared storefront discoverable as a navigation
        # candidate, never as a direct file or an automatic provider match.
        if (el and creator_shop(item.target_url)
                and re.fullmatch(r"external downloads?(?: links?)?:?", el.section_heading.strip(), re.I)
                and item.target_url in str(el_attrs.get("title", ""))):
            item.score = 45
            item.category = "candidate"
            item.is_best = False
            promoted = True
            continue
        free_post = bool(el and el.dom_region in {"main", "article"} and creator_post(item.target_url, label))
        attachment = post_attachment(source_url, item.target_url, el_attrs, label)
        sponsor = item.host in _SPONSOR_TRAP_HOSTS or any(item.host.endswith("." + h) for h in _SPONSOR_TRAP_HOSTS)
        if (
            (sponsor and not (free_post or attachment))
            or is_locker_navigation(item.target_url)
            or _NON_DOWNLOAD_URL_RE.search(item.target_url or "")
            or _REPORT_LABEL_RE.search(label)
            or item.file_kind == "checksums"
            or is_self_get
            or is_locale
        ):
            item.score = min(15, item.score)
            item.category = "secondary"
            item.is_best = False
            continue
        heading = (el.section_heading if el else "") or ""
        is_prereq_section = bool(heading and _PREREQ_HEADING_RE.search(heading))
        label_tokens = _title_tokens(f"{label} {item.filename_hint}")
        shares_subject = bool(subject_tokens and (subject_tokens & label_tokens))

        if is_prereq_section and not shares_subject:
            item.score = min(35, item.score)
            item.category = "secondary"
            item.is_best = False
            continue

        in_content = bool(el) and el.dom_region in {"article", "main"}
        # A redirect can replace the original destination query with an opaque ID.
        declared_step = is_declared_file_step(original_url or source_url, item.target_url, label)
        is_release = bool(el and shares_subject and release_child(source_url, item.target_url, label))
        if free_button:
            item.is_chrome = False
            item.payload_role = "other"
        is_explicit_control = declared_step or bool(_DOWNLOAD_CONTROL.fullmatch(label))
        format_label = (format_link_label(label, str(el_attrs.get("title") or ""), item.target_url, source_url)
                        if el and (in_content or heading) else "")
        if format_label and not re.search(r"[^\W\d_]", label):
            item.text = " ".join(format_label.split())
        is_dispatch_link = bool(el) and bool(_DISPATCH_ENDPOINT_RE.search(item.target_url or ""))
        is_gate_brand_control = in_content and bool(_GATE_BRAND_LABEL_RE.search(label)) and len(label) <= 120
        # "PicView 5.3 Win/Mac/Linux + Portable" in a side list is a related article, not this page's installer.
        is_related_article = (has_main and not in_content and item.file_kind == "other"
                              and is_other_program_article(label, page_title))
        is_platform_installer = (bool(el) and bool(_PLATFORM_INSTALLER_RE.search(label)) and len(label) <= 100
                                 and not is_related_article)
        is_interstitial_control = bool(
            _INTERSTITIAL_ACTION.fullmatch(label)
            and (
                in_content
                or _INTERSTITIAL_URL_HINT.search(item.target_url or "")
                or item.is_shortlink
            )
        )
        is_download_post_form = (
            item.method.upper() == "POST"
            and bool(item.form_data)
            and (
                str((item.form_data or {}).get("op") or "").lower() in {"download1", "download2", "download"}
                or "method_free" in {str(k).lower() for k in (item.form_data or {}).keys()}
                or is_explicit_control
            )
        )
        is_article_shortlink = (
            item.is_shortlink
            and bool(el)
            and (in_content or bool(el.section_heading))
            and not any(bad in label.lower() for bad in ("facebook", "twitter", "discord", "youtube", "instagram", "tiktok", "patreon"))
        )
        if (
            free_button or free_post or is_release or attachment
            or (el and is_explicit_control)
            or is_dispatch_link or format_label
            or is_gate_brand_control
            or is_platform_installer
            or is_interstitial_control
            or is_download_post_form
            or is_article_shortlink
            or is_size_link
        ):
            # A form bound to a particular file is stronger evidence than a
            # related article sharing words with the page title.
            file_bound = is_download_post_form and bool(item.form_data.get("file_id"))
            base = 95 if (file_bound or declared_step or attachment) else (82 if is_download_post_form else 80)
            item.score = max(base, item.score)
            item.category = "high_utility"
            if format_label:
                formats.append(item)
            if el and el.section_heading.lower().startswith("via "):
                item.group_path = [el.section_heading]
            promoted = True

        # Boost subject-matching downloads (e.g. "AstraLex_V93.0" on "AstraLex Shaders")
        # over generic/prerequisite downloads on the same page.
        if shares_subject and not is_related_article and (item.category == "high_utility" or item.score >= 55):
            item.score = min(100, item.score + 12)
            item.category = "high_utility"
            promoted = True
    promoted = bool(prefer_own_hosted_files(elements, page_title, source_url)) or promoted
    hold_back_help(elements)
    star_best_format(formats, elements)
    group_mirror_links(raw, elements, evidence, source_url)
    if promoted:
        format_ids = {item.id for item in formats}
        for item in elements:
            if item.payload_role == "page_media" or item.file_kind == "pictures":
                item.score = min(35, item.score)
                item.category = "secondary"
                item.is_best = False
        elements.sort(key=lambda item: (
            not item.is_best,
            -item.score,
            item.id in format_ids and bool(_MIRROR_WORD.search(item.text)),
        ))


class _Rows(HTMLParser):
    def __init__(self, base_url: str):
        super().__init__()
        self.base_url = base_url
        self.section = ""
        self.heading: list[str] | None = None
        self.row = ""
        self.text: list[str] = []
        self.links: set[str] = set()
        self.rows: list[dict] = []

    def handle_starttag(self, tag, attrs):
        if tag in _HEADINGS:
            self.heading = []
        if tag in {"p", "tr", "li"}:
            self.row = tag
            self.text = []
            self.links = set()
        if self.row and tag == "a":
            href = dict(attrs).get("href")
            if href:
                self.links.add(urljoin(self.base_url, href))

    def handle_data(self, data):
        if self.heading is not None:
            self.heading.append(data)
        if self.row:
            self.text.append(data)

    def handle_endtag(self, tag):
        if tag in _HEADINGS and self.heading is not None:
            self.section = " ".join(self.heading).strip()
            self.heading = None
        if tag == self.row:
            label = " ".join(" ".join(self.text).split())
            if _MIRROR.match(label):
                self.rows.append({"section": self.section, "text": label, "links": self.links})
            self.row = ""


def rank_mirror_rows(html: str, url: str, title: str, elements: list[MatrixElement], rows=None) -> int:
    """Annotate admitted anchors only. A printed part number is not evidence of a link."""
    by_url = defaultdict(list)
    for item in elements:
        match = _PART.fullmatch(item.text.strip())
        if match and item.tag == "a" and item.followable and not item.is_chrome:
            by_url[item.target_url].append((int(match[1]), item))
    if not by_url:
        return 0

    if rows is None:
        parser = _Rows(url)
        parser.feed(html)
        parser.close()
        rows = parser.rows
    groups = []
    assigned = set()
    for row in rows:
        label = _MIRROR.match(row["text"])
        if not label:
            continue
        section, mirror = row["section"], label[1].strip()
        expected = {int(n) for n in _PART.findall(row["text"][label.end():])}
        if len(expected) < 2:
            continue
        matches = []
        for link in sorted(set(row["links"])):
            for n, original in by_url.get(link, ()):
                if n in expected:
                    item = original
                    if original.id in assigned:
                        item = replace(original, id=f"{original.id}/mirror-{len(groups)}")
                        elements.append(item)
                    assigned.add(original.id)
                    matches.append((n, item))
        if matches:
            groups.append((section, mirror, max(expected), matches))
    if not groups:
        return 0

    for item in elements:
        item.is_best = False
        if item.payload_role == "page_media" or item.tag == "img":
            item.category = "secondary"
    package_title = re.sub(r"\s+free download(?:\s*[«|–—-].*)?$", "", title, flags=re.I).strip()
    for section, mirror, total, matches in groups:
        present = {n for n, _ in matches}
        complete = len(present) == total
        for n, item in matches:
            item.is_multipart = True
            item.multipart_part = n
            item.multipart_total = total
            item.multipart_base = item.package_name = package_title or section or "Download"
            item.logical_group_id = f"row:{section}:{item.package_name}"
            item.mirror_host = mirror
            item.payload_role = "core_payload"
            item.multipart_format = "linked_parts"
            item.file_kind = "other"  # Intermediary still requires resolution.
            item.score = 98 if complete else 75
            item.category = "high_utility"
    complete_rows = [row for row in groups if len({n for n, _ in row[3]}) == row[2]]
    first = []
    if complete_rows:
        section, mirror, _, first = complete_rows[0]
        if mirror.lower() in {"megaup", "megaup.net"}:
            first = next((parts for label, host, _, parts in complete_rows
                          if label == section and host.lower() in {"gofile", "gofile.io"}), first)
    for _, item in first:
        item.is_best = True
    elements.sort(key=lambda item: (not item.is_best, -item.score, item.multipart_part))
    return len(groups)
