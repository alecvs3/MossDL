"""Modular Explore V2 Feature Families (F1-F6 + S1/S2) — exact parity with Rust `explore_features_v2.rs`.

Computes 28 O(n) relational, provenance, information-density, template/sequence,
context-aware platform/version (F6), and corpus-IDF lexical/char-trigram (S1/S2)
features for additive and leave-one-family-out ablation alongside F0 (36 features).
"""
from __future__ import annotations

import json
import math
import re
import urllib.parse
from collections import Counter, defaultdict
from functools import lru_cache
from pathlib import Path
from typing import Any, Mapping, Sequence

V2_FEATURE_NAMES: tuple[str, ...] = (
    # F1: Extension type & provenance (6)
    "anchor_has_video_audio_ext",
    "url_has_video_audio_ext",
    "has_image_ext",
    "anchor_has_payload_ext",
    "url_has_html_ext",
    "anchor_url_ext_disagree",
    # F2: Filename structure, information density & page-relative z-scores (4)
    "filename_info_density",
    "filename_info_zscore",
    "title_overlap_zscore",
    "alnum_transition_ratio",
    # F3: O(n) Template discovery, Shannon entropy & sequence completeness (5)
    "template_cluster_log",
    "template_consistency",
    "slot_entropy_norm",
    "sequence_completeness",
    "cluster_distinct_url_ratio",
    # F4: Clean DOM context & site-asset recognition (2)
    "is_site_theme_asset",
    "in_negative_section",
    # F5: Host-independent URL structure (1)
    "has_hoster_id_path",
    # F6: Context-aware platform, artifact-role & version recency (6)
    "matches_intended_os",
    "wrong_os_with_alt",
    "is_source_pkg_unexpected",
    "is_prereq_runtime_unexpected",
    "is_translation_pack",
    "version_recency_rank",
    # S1/S2: Train-fitted corpus-IDF lexical & character 3-gram semantics (4)
    "corpus_idf_title_overlap",
    "char_trigram_jaccard",
    "heading_intent_overlap",
    "lexical_match_zscore",
    # C1 (V7 Track #9): Container / card anchor-vs-context variation contrast (4)
    "anchor_uniformity",
    "context_diversity",
    "anchor_context_contrast",
    "has_distinct_container_heading",
)

V2_FEATURE_FAMILIES: dict[str, tuple[int, ...]] = {
    "F1": (0, 1, 2, 3, 4, 5),
    "F2": (6, 7, 8, 9),
    "F3": (10, 11, 12, 13, 14),
    "F4": (15, 16),
    "F5": (17,),
    "F6": (18, 19, 20, 21, 22, 23),
    "S12": (24, 25, 26, 27),
    "C1": (28, 29, 30, 31),
}

_IDF_JSON_PATH = (
    Path(__file__).resolve().parents[1]
    / "src-tauri"
    / "crates"
    / "transfer-core"
    / "src"
    / "transfer_core"
    / "explore_corpus_idf.json"
)

_VIDEO_AUDIO_EXTS = (".mkv", ".mp4", ".webm", ".avi", ".mov", ".m4v", ".mp3", ".flac", ".wav", ".ogg", ".m4a", ".aac")
_IMAGE_EXTS = (".jpg", ".jpeg", ".png", ".gif", ".webp", ".svg", ".ico", ".bmp")
_ARCHIVE_EXEC_EXTS = (
    ".zip", ".rar", ".7z", ".tar", ".gz", ".tgz", ".xz", ".bz2", ".iso", ".img", ".001", ".r00",
    ".exe", ".msi", ".dmg", ".pkg", ".deb", ".rpm", ".appimage", ".apk", ".ipa", ".bin", ".msix",
)
_PAYLOAD_EXTS = _VIDEO_AUDIO_EXTS + _ARCHIVE_EXEC_EXTS
_HTML_EXTS = (".html", ".htm", ".php", ".asp", ".aspx", ".jsp", ".shtml", ".xhtml")
_RELEASE_TAGS = frozenset({
    "1080p", "720p", "2160p", "4k", "bluray", "bdrip", "webrip", "webdl", "hdr", "hevc",
    "x265", "x264", "av1", "flac", "aac", "ddp5", "dual", "multi", "repack", "gog", "iso", "mkv", "rar",
})
_THEME_ASSET_SEGS = (
    "/styles/", "/themes/", "/assets/", "/static/", "/wp-content/themes/",
    "/wp-content/plugins/", "/xenforo/", "/skins/", "/images/icons/",
)
_NEG_SECTION_HINTS = (
    "screenshot", "screenshots", "preview", "trailer", "related", "comment",
    "comments", "changelog", "older version", "how to install", "faq", "guide", "donate", "sponsor",
)
_POS_SECTION_HINTS = (
    "download", "mirror", "mirrors", "direct link", "installer", "release",
    "assets", "files", "episodes", "season", "links",
)
_STOPWORDS = frozenset({"the", "and", "for", "with", "from", "this", "that", "free", "download", "http", "https", "www", "com", "net", "org"})
_DIGIT_RUN_RE = re.compile(r"\d+")
_HOSTER_ID_PATH_RE = re.compile(
    r"^/(?:(?:f|d|file|s|v|e|dl|files|download)/)?[a-zA-Z0-9_-]{8,24}(?:\.html?)?$"
)
_VERSION_RE = re.compile(
    r"(?<![a-z0-9])v?(\d{1,4})\.(\d{1,3})(?:\.(\d{1,4}))?(?![a-z0-9]*?(?:gb|mb|kb|tb|p\b|bit))",
    re.IGNORECASE,
)

_SOURCE_CUES = (
    "-src.", "_src.", ".src.", "source code", "source-code", "source_code",
    "sources.tar", "sources.zip", "/archive/refs/tags/", "/archive/refs/heads/",
)
_PREREQ_CUES = (
    "vc_redist", "vcredist", "directx", "dotnet", ".net runtime", "webview2",
    "redistributable", "runtime-installer", "xnafx", "openal",
)
_TRANSLATION_CUES = (
    "langpack", "language-pack", "language_pack", "language pack", "translation",
    "subtitles", "fg-selective-", "selective-",
    "_hungarian", "_russian", "_german", "_french", "_spanish", "_polish",
    "_italian", "_chinese", "_japanese", "_korean", "_portuguese", "_turkish",
)
_WIN_CUES = (".exe", ".msi", ".msix", "win64", "win32", "win-x64", "win_x64", "windows", "mingw", "msvc")
_MAC_CUES = (".dmg", ".pkg", "macos", "mac-os", "mac_os", "osx", "darwin", "apple-silicon", "-mac", "_mac")
_LINUX_CUES = (".appimage", ".deb", ".rpm", "linux", "ubuntu", "fedora", "debian", "flatpak")
_ANDROID_CUES = (".apk", "android")
_ARM64_CUES = ("arm64", "aarch64", "apple-silicon", "apple_silicon")
_X64_CUES = ("x86_64", "amd64", "win64", "x64", "64-bit", "64bit")
_X86_CUES = ("win32", "i386", "i686", "32-bit", "32bit")


@lru_cache(maxsize=1)
def _load_corpus_idf() -> tuple[dict[str, float], float]:
    if _IDF_JSON_PATH.is_file():
        try:
            data = json.loads(_IDF_JSON_PATH.read_text(encoding="utf-8"))
            return {str(k): float(v) for k, v in (data.get("idf") or {}).items()}, float(data.get("default_idf", 1.0))
        except Exception:
            pass
    return {}, 1.0


def _norm_os(raw: str) -> str:
    s = (raw or "").strip().lower()
    if s in {"win", "win32", "win64", "windows", "arm64"}:
        return "windows"
    if s in {"mac", "macos", "darwin", "osx", "mac-intel"}:
        return "macos"
    if s in {"linux", "ubuntu", "debian"}:
        return "linux"
    if s in {"android"}:
        return "android"
    return "windows"


def _norm_arch(raw: str) -> str:
    s = (raw or "").strip().lower()
    if s in {"arm64", "aarch64", "mac"}:
        return "arm64"
    if s in {"x86", "i386", "i686", "32bit"}:
        return "x86"
    return "x64"


def _detect_arch(text_lower: str) -> str:
    if not text_lower:
        return ""
    has_arm = any(c in text_lower for c in _ARM64_CUES)
    has_x64 = any(c in text_lower for c in _X64_CUES)
    if has_arm and has_x64:
        return ""  # universal binary
    if has_arm:
        return "arm64"
    if has_x64:
        return "x64"
    if any(c in text_lower for c in _X86_CUES):
        return "x86"
    return ""


def _detect_os(text_lower: str) -> str:
    if not text_lower:
        return ""
    if any(c in text_lower for c in _ANDROID_CUES):
        return "android"
    if any(c in text_lower for c in _MAC_CUES):
        return "macos"
    if any(c in text_lower for c in _LINUX_CUES):
        return "linux"
    if any(c in text_lower for c in _WIN_CUES):
        return "windows"
    return ""


def _parse_version_tuple(text: str) -> tuple[int, int, int, int] | None:
    low = (text or "").lower()
    if not low:
        return None
    # Mask out common non-version patterns (Windows 10/11, resolutions, episode tags, 7-zip)
    cleaned = low.replace("windows 11", " ").replace("windows 10", " ").replace("7-zip", " ")
    best: tuple[int, int, int, int] | None = None
    for m in _VERSION_RE.finditer(cleaned):
        try:
            maj = int(m.group(1))
            mn = int(m.group(2))
            pat = int(m.group(3)) if m.group(3) is not None else 0
        except ValueError:
            continue
        if maj > 2099:
            continue
        # Look at tiny trailing slice for release channel
        tail = cleaned[m.end() : m.end() + 12]
        if any(k in tail for k in ("nightly", "alpha", "canary", "dev")):
            chan = 0
        elif any(k in tail for k in ("beta", "rc", "pre")):
            chan = 1
        else:
            chan = 2
        cand_v = (maj, mn, pat, chan)
        if best is None or cand_v > best:
            best = cand_v
    return best


def _norm_host(url_or_host: str) -> str:
    raw = str(url_or_host or "").strip().lower()
    if not raw:
        return ""
    if "://" in raw:
        host = (urllib.parse.urlsplit(raw).hostname or "").lower()
    else:
        host = raw.split("/", 1)[0].split(":", 1)[0].lower()
    return host[4:] if host.startswith("www.") and host.count(".") >= 2 else host


def _tokens(text: str) -> list[str]:
    out: list[str] = []
    cur: list[str] = []
    for ch in (text or "").lower():
        if ch.isalnum():
            cur.append(ch)
        elif cur:
            tok = "".join(cur)
            if len(tok) >= 2 and tok not in _STOPWORDS:
                out.append(tok)
            cur.clear()
    if cur:
        tok = "".join(cur)
        if len(tok) >= 2 and tok not in _STOPWORDS:
            out.append(tok)
    return out


def _char_trigrams(text: str) -> set[str]:
    buf: list[str] = []
    prev_sp = True
    for ch in (text or "").lower():
        if ch.isalnum():
            buf.append(ch)
            prev_sp = False
        elif not prev_sp:
            buf.append(" ")
            prev_sp = True
        if len(buf) >= 120:
            break
    s = "".join(buf).strip()
    if len(s) < 3:
        return {s} if s else set()
    return {s[i : i + 3] for i in range(len(s) - 2)}


def _ends_or_contains_ext(text: str, exts: tuple[str, ...]) -> bool:
    low = (text or "").strip().lower()
    if not low:
        return False
    for ext in exts:
        if low.endswith(ext):
            return True
        idx = low.find(ext)
        if idx > 0:
            end = idx + len(ext)
            if end == len(low) or not low[end].isalnum():
                return True
    return False


def _filename_density(text: str) -> tuple[float, float]:
    s = (text or "").strip()
    if not s:
        return 0.0, 0.0
    toks = _tokens(s)
    uniq = set(toks)
    # Guard pure random hex strings (single long token with hex chars only)
    if len(uniq) == 1 and len(s) >= 16 and all(c in "0123456789abcdefABCDEF-_" for c in s):
        return 0.05, 0.0
    rel_hits = sum(1 for t in uniq if t in _RELEASE_TAGS)
    density = min(1.0, (len(uniq) / 10.0) * 0.65 + min(1.0, rel_hits / 3.0) * 0.35)
    transitions = 0
    prev_kind = 0  # 1=alpha, 2=digit
    for ch in s:
        kind = 1 if ch.isalpha() else (2 if ch.isdigit() else 0)
        if kind and prev_kind and kind != prev_kind:
            transitions += 1
        if kind:
            prev_kind = kind
    trans_ratio = min(1.0, transitions / max(6.0, len(s) / 4.0))
    return density, trans_ratio


def _zscores(vals: list[float]) -> list[float]:
    n = len(vals)
    if n <= 1:
        return [0.0] * n
    mean = sum(vals) / n
    var = sum((v - mean) ** 2 for v in vals) / n
    std = math.sqrt(var)
    if std < 1e-6:
        return [0.0] * n
    return [max(-3.0, min(3.0, (v - mean) / std)) for v in vals]


def _template_mask(text: str) -> tuple[str, list[int]]:
    clean = " ".join((text or "").strip().split())
    nums: list[int] = []

    def _repl(m: re.Match[str]) -> str:
        try:
            nums.append(int(m.group(0)))
        except ValueError:
            nums.append(0)
        return "{#}"

    masked = _DIGIT_RUN_RE.sub(_repl, clean)
    return masked, nums


def _url_slug(url: str) -> str:
    if not url:
        return ""
    try:
        path = urllib.parse.urlsplit(url).path or ""
    except ValueError:
        return ""
    segs = [urllib.parse.unquote(s) for s in path.split("/") if s]
    return " ".join(segs[-2:])


def extract_v2_features(
    candidates: Sequence[Mapping[str, Any]],
    *,
    page_title: str = "",
    source_url: str = "",
    goal_title: str = "",
    target_os: str = "windows",
    target_arch: str = "x86_64",
) -> list[list[float]]:
    """Compute the 28 V2 features (F1-F6 + S1/S2) in O(n) for every candidate on a page."""
    n = len(candidates)
    if n == 0:
        return []

    source_host = _norm_host(source_url)
    title_toks = set(_tokens(page_title))
    idf_map, default_idf = _load_corpus_idf()

    # Intent hierarchy: document/goal OS+arch cue overrides device host prior
    user_os = _norm_os(target_os)
    user_arch = _norm_arch(target_arch if target_arch else target_os)
    slug = _url_slug(source_url)
    doc_intent = f"{page_title} {goal_title} {slug}".strip()
    doc_intent_low = doc_intent.lower()
    page_os = _detect_os(doc_intent_low)
    page_arch = _detect_arch(doc_intent_low)
    intended_os = page_os if page_os else user_os
    intended_arch = page_arch if page_arch else user_arch

    page_expects_source = any(k in doc_intent_low for k in ("source code", "source-code", "tarball", "src"))
    page_expects_prereq = any(k in doc_intent_low for k in _PREREQ_CUES)
    page_expects_translation = any(k in doc_intent_low for k in ("subtitle", "subtitles", "translation", "language pack", "langpack"))

    doc_toks = set(_tokens(doc_intent))
    doc_idf_denom = sum(idf_map.get(t, default_idf) for t in doc_toks)
    doc_trigrams = _char_trigrams(doc_intent)

    densities: list[float] = []
    trans_ratios: list[float] = []
    title_overlaps: list[float] = []
    idf_overlaps: list[float] = []
    tri_jaccards: list[float] = []
    lex_combined: list[float] = []

    # Pre-pass for F2 z-scores, F3 O(n) template bucketing, F6 OS/version
    bucket_keys: list[tuple[str, str, str]] = []
    bucket_nums: dict[tuple[str, str, str], list[list[int]]] = defaultdict(list)
    bucket_sec_nums: dict[tuple[str, str, str], dict[str, list[list[int]]]] = defaultdict(lambda: defaultdict(list))
    bucket_urls: dict[tuple[str, str, str], set[str]] = defaultdict(set)
    bucket_const_ratio: dict[tuple[str, str, str], float] = {}
    bucket_versions: dict[tuple[str, str, str], set[tuple[int, int, int, int]]] = defaultdict(set)
    bucket_raw_anchors: dict[tuple[str, str, str], list[str]] = defaultdict(list)
    bucket_raw_headings: dict[tuple[str, str, str], list[str]] = defaultdict(list)

    parsed_rows: list[dict[str, Any]] = []
    page_has_intended_or_generic = False
    page_has_intended_arch = False

    for c in candidates:
        url = str(c.get("url") or "")
        if not url and c.get("href_host"):
            url = f"https://{c['href_host']}{c.get('href_path_shape') or ''}"
        text = str(c.get("text") or "")
        fname = str(c.get("filename_hint") or "")
        anchor_text = fname if len(fname) >= len(text) else text
        host = _norm_host(str(c.get("host") or c.get("href_host") or url))
        dom_region = str(c.get("dom_region") or "").strip().lower()
        section_heading = str(c.get("section_heading") or "").strip().lower()

        split = urllib.parse.urlsplit(url)
        url_path = (split.path or "").lower()
        url_frag = (split.fragment or "").lower()

        dens, tr = _filename_density(anchor_text)
        densities.append(dens)
        trans_ratios.append(tr)

        ctoks = set(_tokens(anchor_text))
        if title_toks and ctoks:
            jacc = len(title_toks & ctoks) / len(title_toks | ctoks)
        else:
            jacc = 0.0
        title_overlaps.append(jacc)

        # S1/S2: Corpus-IDF overlap + char 3-gram Jaccard
        cand_sem = f"{anchor_text} {section_heading}".strip()
        sem_toks = set(_tokens(cand_sem))
        if doc_toks and sem_toks and doc_idf_denom > 1e-6:
            inter_idf = sum(idf_map.get(t, default_idf) for t in (doc_toks & sem_toks))
            idf_ov = min(1.0, inter_idf / doc_idf_denom)
        else:
            idf_ov = 0.0
        idf_overlaps.append(idf_ov)

        ctri = _char_trigrams(cand_sem)
        if doc_trigrams and ctri:
            tri_j = len(doc_trigrams & ctri) / len(doc_trigrams | ctri)
        else:
            tri_j = 0.0
        tri_jaccards.append(tri_j)
        lex_combined.append(0.6 * idf_ov + 0.4 * tri_j)

        masked, nums = _template_mask(anchor_text)
        bkey = (host, dom_region, masked.lower())
        bucket_keys.append(bkey)
        if masked and len(masked) >= 4:
            bucket_nums[bkey].append(nums)
            bucket_urls[bkey].add(url)
            bucket_raw_anchors[bkey].append(anchor_text.strip().lower())
            bucket_raw_headings[bkey].append(section_heading)
            if section_heading and dom_region not in ("aside", "nav", "header", "footer", "sidebar", "comments", "related"):
                sec_masked, sec_nums = _template_mask(section_heading)
                if sec_nums and len(sec_masked) >= 4:
                    bucket_sec_nums[bkey][sec_masked.lower()].append(sec_nums)
            if bkey not in bucket_const_ratio:
                raw_len = max(1, len(anchor_text.strip()))
                const_len = len(masked.replace("{#}", ""))
                bucket_const_ratio[bkey] = min(1.0, const_len / raw_len)

        cand_blob_low = f"{anchor_text} {url_path} {url_frag}".lower()
        cand_os = _detect_os(cand_blob_low)
        cand_arch = _detect_arch(cand_blob_low)
        cand_is_payload = _ends_or_contains_ext(anchor_text, _PAYLOAD_EXTS) or any(
            url_path.endswith(e) for e in _PAYLOAD_EXTS
        )
        if cand_os == intended_os or (cand_os == "" and cand_is_payload):
            page_has_intended_or_generic = True
            if cand_arch == intended_arch:
                page_has_intended_arch = True

        ver = _parse_version_tuple(f"{anchor_text} {url_path}")
        if ver is not None and masked and len(masked) >= 4:
            bucket_versions[bkey].add(ver)

        parsed_rows.append({
            "url": url,
            "url_path": url_path,
            "url_frag": url_frag,
            "anchor_text": anchor_text,
            "host": host,
            "dom_region": dom_region,
            "section_heading": section_heading,
            "cand_blob_low": cand_blob_low,
            "cand_os": cand_os,
            "cand_arch": cand_arch,
            "version": ver,
        })

    dens_z = _zscores(densities)
    title_z = _zscores(title_overlaps)
    lex_z = _zscores(lex_combined)

    # Pre-sort distinct versions per bucket for O(n) recency rank
    bucket_ver_sorted: dict[tuple[str, str, str], list[tuple[int, int, int, int]]] = {
        k: sorted(vs) for k, vs in bucket_versions.items() if len(vs) >= 2
    }

    # Compute O(n) per-bucket Shannon entropy & sequence completeness
    bucket_stats: dict[tuple[str, str, str], tuple[float, float, float, float, float]] = {}
    for bkey, num_lists in bucket_nums.items():
        m = len(num_lists)
        if m < 2:
            bucket_stats[bkey] = (0.0, 0.0, 0.0, 0.0, 1.0)
            continue
        cluster_log = min(1.0, math.log1p(m) / math.log1p(32.0))
        const_ratio = bucket_const_ratio.get(bkey, 0.0)
        distinct_ratio = min(1.0, len(bucket_urls[bkey]) / m)
        slot_count = min(len(nl) for nl in num_lists) if num_lists else 0
        best_entropy = 0.0
        best_seq = 0.0
        for s_idx in range(slot_count):
            vals = [nl[s_idx] for nl in num_lists]
            counts = Counter(vals)
            if len(counts) < 2:
                continue
            ent = -sum((cnt / m) * math.log2(cnt / m) for cnt in counts.values())
            if ent > best_entropy:
                best_entropy = ent
                vmin, vmax = min(counts), max(counts)
                span = (vmax - vmin) + 1
                best_seq = len(counts) / span if span > 0 else 0.0
        # Anchor-vs-context contrast (Track #9): identical button labels inside
        # sequentially numbered section/card headings (e.g. "HSA 1" under "Episode 1..6").
        if distinct_ratio >= 0.5:
            for sec_lists in bucket_sec_nums.get(bkey, {}).values():
                sm = len(sec_lists)
                if sm < 2:
                    continue
                sec_slots = min(len(nl) for nl in sec_lists)
                for s_idx in range(sec_slots):
                    counts = Counter(nl[s_idx] for nl in sec_lists)
                    if len(counts) < 2:
                        continue
                    ent = -sum((cnt / sm) * math.log2(cnt / sm) for cnt in counts.values())
                    if ent > best_entropy:
                        best_entropy = ent
                        vmin, vmax = min(counts), max(counts)
                        span = (vmax - vmin) + 1
                        best_seq = len(counts) / span if span > 0 else 0.0
        bucket_stats[bkey] = (
            cluster_log,
            const_ratio,
            min(1.0, best_entropy / 5.0),
            min(1.0, best_seq),
            distinct_ratio,
        )

    # Compute O(n) per-bucket C1 anchor-vs-context variation contrast (V7 Track #9)
    _CHROME_REGIONS = frozenset({"aside", "nav", "header", "footer", "sidebar", "comments", "related"})
    bucket_c1: dict[tuple[str, str, str], tuple[float, float, float]] = {}
    for bkey, anchors in bucket_raw_anchors.items():
        m = len(anchors)
        if m < 2 or bkey[1] in _CHROME_REGIONS:
            bucket_c1[bkey] = (0.0, 0.0, 0.0)
            continue
        uniq_a = len(set(a for a in anchors if a))
        anchor_unif = max(0.0, min(1.0, 1.0 - (max(1, uniq_a) - 1.0) / max(1.0, m - 1.0)))
        heads = [h for h in bucket_raw_headings.get(bkey, []) if h]
        uniq_h = len(set(heads))
        ctx_div = (uniq_h / m) if (len(heads) >= 2 and uniq_h >= 2) else 0.0
        dist_r = min(1.0, len(bucket_urls.get(bkey, set())) / m)
        contrast = anchor_unif * ctx_div * dist_r
        bucket_c1[bkey] = (anchor_unif, min(1.0, ctx_div), min(1.0, contrast))

    out: list[list[float]] = []
    for i, r in enumerate(parsed_rows):
        url_path = r["url_path"]
        url_frag = r["url_frag"]
        anchor_text = r["anchor_text"]
        host = r["host"]
        section = r["section_heading"]
        blob_low = r["cand_blob_low"]
        cand_os = r["cand_os"]
        bkey = bucket_keys[i]

        # F1: Extension type & provenance
        a_va = 1.0 if _ends_or_contains_ext(anchor_text, _VIDEO_AUDIO_EXTS) else 0.0
        u_va = 1.0 if (any(url_path.endswith(e) for e in _VIDEO_AUDIO_EXTS) or any(url_frag.endswith(e) for e in _VIDEO_AUDIO_EXTS)) else 0.0
        img_ext = 1.0 if (
            _ends_or_contains_ext(anchor_text, _IMAGE_EXTS)
            or any(url_path.endswith(e) for e in _IMAGE_EXTS)
            or any(url_frag.endswith(e) for e in _IMAGE_EXTS)
        ) else 0.0
        a_pay = 1.0 if _ends_or_contains_ext(anchor_text, _PAYLOAD_EXTS) else 0.0
        u_html = 1.0 if any(url_path.endswith(e) for e in _HTML_EXTS) else 0.0
        disagree = 1.0 if (a_pay > 0.5 and u_html > 0.5) else 0.0

        # F3: Template & sequence stats
        c_log, c_const, s_ent, s_seq, c_dist = bucket_stats.get(bkey, (0.0, 0.0, 0.0, 0.0, 1.0))

        # F4: Clean DOM context & site-asset recognition
        is_same_origin = bool(source_host and host == source_host)
        theme_asset = 1.0 if (is_same_origin and any(seg in url_path for seg in _THEME_ASSET_SEGS)) else 0.0
        neg_sec = 1.0 if any(h in section for h in _NEG_SECTION_HINTS) else 0.0

        # F5: Host-independent URL structure
        is_external = bool(host and (not source_host or host != source_host))
        hoster_id = 1.0 if (is_external and bool(_HOSTER_ID_PATH_RE.match(url_path))) else 0.0

        # F6: Context-aware platform (OS + arch), artifact-role & version recency
        cand_arch = r["cand_arch"]
        arch_conflict = bool(cand_arch and cand_arch != intended_arch and page_has_intended_arch)
        os_conflict = bool(cand_os and cand_os != intended_os and page_has_intended_or_generic)
        matches_os = 1.0 if ((cand_os == intended_os or (not cand_os and cand_arch == intended_arch)) and not arch_conflict) else 0.0
        wrong_os = 1.0 if (os_conflict or (arch_conflict and (not cand_os or cand_os == intended_os))) else 0.0
        is_src = 1.0 if (not page_expects_source and any(c in blob_low for c in _SOURCE_CUES)) else 0.0
        is_prereq = 1.0 if (not page_expects_prereq and any(c in blob_low for c in _PREREQ_CUES)) else 0.0
        is_trans = 1.0 if (not page_expects_translation and s_seq < 0.5 and any(c in blob_low for c in _TRANSLATION_CUES)) else 0.0

        ver = r["version"]
        vs_sorted = bucket_ver_sorted.get(bkey)
        if ver is not None and vs_sorted is not None:
            v_idx = vs_sorted.index(ver)
            ver_recency = v_idx / (len(vs_sorted) - 1)
        else:
            ver_recency = 0.5

        # S1/S2: Heading intent
        if neg_sec > 0.5:
            head_intent = -1.0
        elif any(h in section for h in _POS_SECTION_HINTS):
            head_intent = 1.0
        else:
            head_intent = 0.0

        # C1 (V7 Track #9): Container/card anchor-vs-context variation contrast
        a_unif, ctx_div, a_ctx_contrast = bucket_c1.get(bkey, (0.0, 0.0, 0.0))
        a_low = anchor_text.strip().lower()
        has_dist_head = 1.0 if (
            section
            and neg_sec < 0.5
            and r["dom_region"] not in _CHROME_REGIONS
            and section != a_low
            and section not in a_low
        ) else 0.0

        out.append([
            a_va, u_va, img_ext, a_pay, u_html, disagree,
            densities[i], dens_z[i], title_z[i], trans_ratios[i],
            c_log, c_const, s_ent, s_seq, c_dist,
            theme_asset, neg_sec,
            hoster_id,
            matches_os, wrong_os, is_src, is_prereq, is_trans, ver_recency,
            idf_overlaps[i], tri_jaccards[i], head_intent, lex_z[i],
            a_unif, ctx_div, a_ctx_contrast, has_dist_head,
        ])
    return out
