"""Deterministic 36-feature page-relative extractor for Explore GBDT ranking.

Exact parity with `src-tauri/crates/transfer-core/src/transfer_core/explore_features.rs`.
"""
from __future__ import annotations

from bisect import bisect_left, bisect_right
import math
import urllib.parse
from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

FEATURE_NAMES: tuple[str, ...] = (
    "base_score_norm", "base_score_zscore", "base_score_rank_pct", "base_score_gap_to_top",
    "area_ratio_to_median", "candidate_count_log", "page_has_real_downloads", "sibling_cluster_ratio",
    "is_main_region", "is_chrome_region", "spoiler_depth_norm", "is_button_tag",
    "is_form_post", "has_cta_class", "above_fold", "is_visible", "is_disabled",
    "title_token_overlap", "filename_title_overlap", "has_archive_ext", "has_exec_ext",
    "has_media_ext", "has_html_landing_ext", "is_known_hoster", "is_shortlink",
    "is_same_origin", "has_signed_token_params", "has_size_hint", "has_version_hint",
    "is_high_intent_text", "is_step_word_text", "is_penalty_signal",
    "newly_appeared", "became_enabled", "href_mutated", "hop_index_norm",
)
FEATURE_COUNT = len(FEATURE_NAMES)

_ARCHIVE_EXTS = (".zip", ".rar", ".7z", ".tar", ".gz", ".tgz", ".xz", ".bz2", ".iso", ".img", ".001", ".r00")
_EXEC_EXTS = (".exe", ".msi", ".dmg", ".pkg", ".deb", ".rpm", ".appimage", ".apk", ".ipa", ".bin", ".run", ".sh", ".bat", ".msix")
_MEDIA_EXTS = (".mp4", ".mkv", ".webm", ".avi", ".mov", ".m4v", ".mp3", ".flac", ".wav", ".ogg", ".m4a", ".aac", ".jpg", ".jpeg", ".png", ".gif", ".webp", ".svg")
_HTML_EXTS = (".html", ".htm", ".php", ".asp", ".aspx", ".jsp", ".shtml", ".xhtml")
_CHECKSUM_EXTS = (".sha256", ".sha512", ".sha1", ".md5", ".sig", ".asc", ".gpg", ".sfv", ".minisig")
_SIGNED_KEYS = frozenset({"token", "sig", "signature", "expires", "exp", "x-amz-signature", "x-amz-credential", "x-goog-signature", "hash", "key", "auth", "hdnts", "policy", "st", "e", "md5", "s", "download_token", "dl_token"})
_CTA_HINTS = ("btn", "button", "cta", "download", "dl-", "primary", "submit", "action")
_HIGH_INTENT = (
    "download", "direct link", "get file", "save file", "mirror",
    "telecharger", "télécharger", "descargar", "herunterladen",
    "baixar", "scarica", "scaricare", "pobierz", "indir",
    "скачать", "загрузить", "завантажити",
    "下载", "下載", "ダウンロード", "다운로드", "تحميل",
    "installer", "setup",
)
_STEP_WORDS = ("continue", "proceed", "next step", "create download", "generate link", "get link", "skip ad", "unlock", "free download", "slow download", "start download", "click here", "verify", "i am human", "go to link")
_PENALTY_TEXT = ("upgrade to premium", "buy premium", "get premium", "go premium", "go pro", "premium download", "high-speed premium", "unlock fast download", "follow us", "join our", "subscribe", "share on", "patreon", "ko-fi", "donate", "support us")
_PENALTY_URL = ("x.com/intent", "twitter.com/intent", "facebook.com/sharer", "reddit.com/submit", "t.me/share", "wa.me/", "doubleclick.net", "googlesyndication", "googleadservices", "adnxs.com", "popads.", "propellerads", "/login", "/register", "/signup", "/contact", "/privacy", "/terms")
_CHROME_REGIONS = frozenset({"aside", "nav", "header", "footer", "sidebar", "comments", "related"})
_MAIN_REGIONS = frozenset({"main", "article", "content", "section", "body"})
_STOPWORDS = frozenset({"the", "and", "for", "bin", "rar", "zip", "site", "repacks", "fitgirl", "download", "free", "www", "http", "https", "com", "net", "org"})
_SIZE_UNITS = (
    "bytes", "kib", "mib", "gib", "tib", "kb", "mb", "gb", "tb",
    "байтов", "байта", "байт", "киб", "миб", "гиб", "тиб", "кб", "мб", "гб", "тб",
)


@dataclass
class ExploreFeatureCandidate:
    id: str = ""
    url: str = ""
    text: str = ""
    host: str = ""
    filename_hint: str = ""
    file_kind: str = ""
    tag: str = "a"
    method: str = "GET"
    dom_region: str = ""
    element_classes: list[str] = field(default_factory=list)
    spoiler_depth: int = 0
    base_score: float = 0.0
    bbox_width: float = 0.0
    bbox_height: float = 0.0
    bbox_top: float | None = None
    above_fold: bool | None = None
    is_visible: bool = True
    is_disabled: bool = False
    is_image: bool = False
    is_known_hoster: bool = False
    is_shortlink: bool = False
    is_ad: bool = False
    size_hint: str = ""
    size_bytes: int | None = None
    cluster_size: int = 0
    newly_appeared: bool = False
    became_enabled: bool = False
    href_mutated: bool = False
    hop_index: int = 0

    @classmethod
    def from_mapping(cls, d: Mapping[str, Any]) -> "ExploreFeatureCandidate":
        return cls(
            id=str(d.get("id", "")), url=str(d.get("url", "")), text=str(d.get("text", "")),
            host=str(d.get("host", "")), filename_hint=str(d.get("filename_hint", "")),
            file_kind=str(d.get("file_kind", "")), tag=str(d.get("tag", "a")),
            method=str(d.get("method", "GET")), dom_region=str(d.get("dom_region", "")),
            element_classes=list(d.get("element_classes") or []),
            spoiler_depth=int(d.get("spoiler_depth", 0)), base_score=float(d.get("base_score", 0.0)),
            bbox_width=float(d.get("bbox_width", 0.0)), bbox_height=float(d.get("bbox_height", 0.0)),
            bbox_top=None if d.get("bbox_top") is None else float(d["bbox_top"]),
            above_fold=None if d.get("above_fold") is None else bool(d["above_fold"]),
            is_visible=bool(d.get("is_visible", True)), is_disabled=bool(d.get("is_disabled", False)),
            is_image=bool(d.get("is_image", False)), is_known_hoster=bool(d.get("is_known_hoster", False)),
            is_shortlink=bool(d.get("is_shortlink", False)), is_ad=bool(d.get("is_ad", False)),
            size_hint=str(d.get("size_hint", "")),
            size_bytes=None if d.get("size_bytes") is None else int(d["size_bytes"]),
            cluster_size=int(d.get("cluster_size", 0)), newly_appeared=bool(d.get("newly_appeared", False)),
            became_enabled=bool(d.get("became_enabled", False)), href_mutated=bool(d.get("href_mutated", False)),
            hop_index=int(d.get("hop_index", 0)),
        )


@dataclass
class ExploreFeaturePageContext:
    page_title: str = ""
    source_url: str = ""
    viewport_height: float = 900.0
    page_has_real_downloads: bool | None = None


def _clamp(v: float, lo: float, hi: float) -> float: return lo if v < lo else (hi if v > hi else v)
def _bool_f(v: bool) -> float: return 1.0 if v else 0.0
def _ascii_alnum(ch: str) -> bool: o = ord(ch); return (48 <= o <= 57) or (65 <= o <= 90) or (97 <= o <= 122)
def _ascii_digit(ch: str) -> bool: o = ord(ch); return 48 <= o <= 57
_ASCII_LOWER = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")


def _ascii_lower(s: str) -> str:
    return s.lower() if s.isascii() else s.translate(_ASCII_LOWER)


def _score_ranks(scores: list[float]) -> dict[float, float]:
    """Strict lower count plus half the other scores inside the Rust tie tolerance."""
    ordered = sorted(s for s in scores if not math.isnan(s))
    ranks = {}
    for score in set(scores):
        if len(scores) == 1:
            ranks[score] = 1.0
        elif math.isnan(score):
            ranks[score] = -0.5 / (len(scores) - 1)
        else:
            # Compare differences directly to avoid rounding the epsilon at large scores.
            def delta(other):
                return other - score
            tied = bisect_right(ordered, 1e-12, key=delta) - bisect_left(ordered, -1e-12, key=delta)
            ranks[score] = (bisect_left(ordered, score) + 0.5 * (tied - 1)) / (len(scores) - 1)
    return ranks



def _parse_url(url_str: str) -> urllib.parse.SplitResult | None:
    if not url_str or "://" not in url_str:
        return None
    try:
        p = urllib.parse.urlsplit(url_str)
        return p if p.scheme and p.netloc else None
    except ValueError:
        return None


def _extract_host(host: str, url_str: str) -> str:
    h = _ascii_lower(host.strip())
    if h:
        return h[4:] if h.startswith("www.") else h
    p = _parse_url(url_str)
    if p and p.hostname:
        d = _ascii_lower(p.hostname)
        return d[4:] if d.startswith("www.") else d
    return ""


def _effective_filename(hint: str, url_str: str, text: str) -> str:
    if hint.strip():
        return hint.strip()
    p = _parse_url(url_str)
    if p:
        frag = (p.fragment or "").strip()
        if "." in frag and len(frag) >= 4:
            return frag
        last = p.path.rsplit("/", 1)[-1] if p.path else ""
        if "." in last and len(last) >= 4:
            return last
    return text.strip()


def _tokenize(s: str) -> set[str]:
    cleaned = "".join(c if _ascii_alnum(c) else " " for c in _ascii_lower(s))
    return {w for w in cleaned.split() if len(w) >= 2 and w not in _STOPWORDS}


def _jaccard(a: set[str], b: set[str]) -> float:
    return 0.0 if (not a or not b) else len(a & b) / len(a | b)


def _has_signed_token_params(url_str: str) -> bool:
    p = _parse_url(url_str)
    if not p or not p.query:
        return False
    ql = _ascii_lower(p.query)
    return "download=true" in ql or "download=1" in ql or any(kv.split("=", 1)[0] in _SIGNED_KEYS for kv in ql.split("&"))


def _is_word_char(ch: str) -> bool:
    return ch.isalnum() or ch == "_"


def _has_size_pattern(s: str) -> bool:
    low, n, i = s.lower(), len(s), 0
    while i < n:
        if _ascii_digit(low[i]) and (i == 0 or not _is_word_char(low[i - 1])):
            j = i
            while j < n and _ascii_digit(low[j]): j += 1
            if j < n and low[j] in (".", ",") and j + 1 < n and _ascii_digit(low[j + 1]):
                j += 1
                while j < n and _ascii_digit(low[j]): j += 1
            while j < n and low[j].isspace(): j += 1
            for u in _SIZE_UNITS:
                if low[j:].startswith(u) and (j + len(u) == n or not _is_word_char(low[j + len(u)])):
                    return True
            i = j
        else:
            i += 1
    return False


def _has_version_pattern(s: str) -> bool:
    low, n, i = _ascii_lower(s), len(s), 0
    while i < n:
        st = i + 1 if (low[i] == "v" and (i == 0 or not _ascii_alnum(low[i - 1]))) else i
        if st < n and _ascii_digit(low[st]) and (st == 0 or not _ascii_alnum(low[st - 1]) or low[st - 1] == "v"):
            j = st
            while j < n and _ascii_digit(low[j]): j += 1
            if j < n and low[j] == "." and j + 1 < n and _ascii_digit(low[j + 1]):
                return True
            i = j
        else:
            i += 1
    return False


def extract_page_features(
    candidates: Sequence[ExploreFeatureCandidate | Mapping[str, Any]],
    ctx: ExploreFeaturePageContext | Mapping[str, Any] | None = None,
) -> list[list[float]]:
    cands = [c if isinstance(c, ExploreFeatureCandidate) else ExploreFeatureCandidate.from_mapping(c) for c in candidates]
    n = len(cands)
    if n == 0:
        return []
    if isinstance(ctx, ExploreFeaturePageContext):
        pctx = ctx
    elif ctx is None:
        pctx = ExploreFeaturePageContext()
    else:
        pctx = ExploreFeaturePageContext(
            page_title=str(ctx.get("page_title", "")), source_url=str(ctx.get("source_url", "")),
            viewport_height=float(ctx.get("viewport_height", 900.0)),
            page_has_real_downloads=None if ctx.get("page_has_real_downloads") is None else bool(ctx["page_has_real_downloads"]),
        )

    title_tokens = _tokenize(pctx.page_title)
    source_host = _extract_host("", pctx.source_url)
    viewport_h = pctx.viewport_height if pctx.viewport_height > 0.0 else 900.0
    base_scores = [_clamp(float(c.base_score), 0.0, 100.0) for c in cands]
    mean_score = sum(base_scores) / n
    std_score = math.sqrt(sum((s - mean_score) ** 2 for s in base_scores) / n)
    max_score = max(base_scores)
    ranks = _score_ranks(base_scores)

    areas = [max(0.0, float(c.bbox_width)) * max(0.0, float(c.bbox_height)) for c in cands]
    pos_areas = sorted(a for a in areas if a > 0.0)
    median_area = 0.0 if not pos_areas else (
        pos_areas[len(pos_areas) // 2] if len(pos_areas) % 2 == 1
        else 0.5 * (pos_areas[len(pos_areas) // 2 - 1] + pos_areas[len(pos_areas) // 2])
    )

    hosts, regions, tags, eff_names, arch_f, exec_f = [], [], [], [], [], []
    cluster_counts: dict[tuple[str, str, str], int] = {}
    for c in cands:
        h, r, t = _extract_host(c.host, c.url), _ascii_lower(c.dom_region.strip()), _ascii_lower(c.tag.strip())
        ef = _effective_filename(c.filename_hint, c.url, c.text)
        ef_l = _ascii_lower(ef)
        p = _parse_url(c.url)
        path_l, fk = (_ascii_lower(p.path) if p else ""), _ascii_lower(c.file_kind.strip())
        cluster_counts[(h, r, t)] = cluster_counts.get((h, r, t), 0) + 1
        arch_f.append(ef_l.endswith(_ARCHIVE_EXTS) or path_l.endswith(_ARCHIVE_EXTS) or fk in ("archives", "disk_images"))
        exec_f.append(ef_l.endswith(_EXEC_EXTS) or path_l.endswith(_EXEC_EXTS) or fk == "applications")
        hosts.append(h); regions.append(r); tags.append(t); eff_names.append(ef)

    page_has_real = pctx.page_has_real_downloads if pctx.page_has_real_downloads is not None else any(
        (regions[i] not in _CHROME_REGIONS) and (not cands[i].is_image) and (cands[i].is_known_hoster or arch_f[i] or exec_f[i])
        for i in range(n)
    )
    cand_count_log = math.log(1.0 + n)

    out: list[list[float]] = []
    for i, c in enumerate(cands):
        bs = base_scores[i]
        zscore = _clamp((bs - mean_score) / std_score, -4.0, 4.0) if std_score > 1e-6 else 0.0
        rank_pct = ranks[bs]
        area_ratio = _clamp(areas[i] / median_area, 0.0, 10.0) if (median_area > 0.0 and areas[i] > 0.0) else 1.0
        cl_sz = c.cluster_size if c.cluster_size > 0 else cluster_counts.get((hosts[i], regions[i], tags[i]), 1)
        url_l, text_l, ef_l = _ascii_lower(c.url), c.text.lower(), _ascii_lower(eff_names[i])
        p = _parse_url(c.url)
        path_l, query_l, fk = (_ascii_lower(p.path) if p else ""), (_ascii_lower(p.query) if (p and p.query) else ""), _ascii_lower(c.file_kind.strip())
        has_media = c.is_image or ef_l.endswith(_MEDIA_EXTS) or path_l.endswith(_MEDIA_EXTS) or fk in ("pictures", "video", "audio", "music")
        query_direct = any(e in query_l for e in (_ARCHIVE_EXTS + _EXEC_EXTS + _MEDIA_EXTS))
        same_origin = bool(source_host and hosts[i] and (hosts[i] == source_host or hosts[i].endswith("." + source_host)))
        has_cta = any(any(h in _ascii_lower(cl) for h in _CTA_HINTS) for cl in c.element_classes)
        above_fold = _bool_f(c.above_fold) if c.above_fold is not None else (_bool_f(0.0 <= c.bbox_top < viewport_h) if c.bbox_top is not None else 0.5)
        has_size = (c.size_bytes is not None and c.size_bytes > 0) or bool(c.size_hint.strip()) or _has_size_pattern(c.text)
        is_penalty = c.is_ad or fk == "checksums" or ef_l.endswith(_CHECKSUM_EXTS) or any(k in text_l for k in _PENALTY_TEXT) or any(k in url_l for k in _PENALTY_URL)
        out.append([
            bs / 100.0, zscore, rank_pct, (max_score - bs) / 100.0,
            area_ratio, cand_count_log, _bool_f(page_has_real), _clamp(cl_sz / n, 0.0, 1.0),
            _bool_f(regions[i] in _MAIN_REGIONS), _bool_f(regions[i] in _CHROME_REGIONS), _clamp(c.spoiler_depth / 5.0, 0.0, 1.0),
            _bool_f(tags[i] in ("button", "input")), _bool_f(c.method.upper() == "POST" or tags[i] == "form"),
            _bool_f(has_cta), above_fold, _bool_f(c.is_visible), _bool_f(c.is_disabled),
            _jaccard(_tokenize(c.text), title_tokens), _jaccard(_tokenize(eff_names[i]), title_tokens),
            _bool_f(arch_f[i]), _bool_f(exec_f[i]), _bool_f(has_media), _bool_f(path_l.endswith(_HTML_EXTS) and not query_direct),
            _bool_f(c.is_known_hoster), _bool_f(c.is_shortlink), _bool_f(same_origin), _bool_f(_has_signed_token_params(c.url)),
            _bool_f(has_size), _bool_f(_has_version_pattern(f"{c.text} {eff_names[i]}")),
            _bool_f(any(k in text_l for k in _HIGH_INTENT)), _bool_f(any(k in text_l for k in _STEP_WORDS)), _bool_f(is_penalty),
            _bool_f(c.newly_appeared), _bool_f(c.became_enabled), _bool_f(c.href_mutated), _clamp(c.hop_index / 5.0, 0.0, 1.0),
        ])
    return out
