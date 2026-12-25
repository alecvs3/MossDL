"""Detect sequential collections (series, anime, manga/comics, dated shows, tracks) on crawled pages.

Follows established Sonarr/Jellyfin/GuessIt/Kavita/Komga filename conventions and
runs after multipart archive grouping and structural ranking so split archives
(.part1.rar, .001, .r00, etc.) and OS duplicate suffixes like ``hi (1).py`` are
never misclassified as collections.
"""
from __future__ import annotations

import re
from collections import defaultdict
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .element_scorer import MatrixElement

# Leading fansub / release-group bracket tags: [SubsPlease], [HorribleSubs], 【Group】
_LEADING_GROUP_RE = re.compile(r"^(?:\[[^\]\r\n]{1,40}\]|【[^】\r\n]{1,40}】)[\s._-]+")

# Ordered most-specific to least-specific.
# Pattern kinds:
#   - series_se:   S01E02 / 1x02 (also handles multi-ep S01E01E02 / S01E01-E02)
#   - dated:       YYYY-MM-DD / YYYY.MM.DD daily shows & podcasts
#   - manga_vc:    v01 c003 / vol. 1 ch. 3.5
#   - series:      Episode / Ep. / Chapter / Ch. / Volume / Vol. / Tome / Issue / Book / Lecture / Lesson / #001
#   - manga_short: v01 / c001 (bounded shorthand)
#   - album:       Track 01
#   - anime_abs:   Title - 01 [1080p].mkv / [Group] Title - 12v2 (1080p).mkv
_SERIES_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    # TV Season+Episode: Show.Name.S01E02 / Show Name - S01E02-E03 / Show Name 1x02
    (re.compile(r"^(.+?)[._\s-]+s(\d{1,2})[._\s-]?e(\d{1,3})\b", re.I), "series_se"),
    (re.compile(r"^(.+?)[._\s-]+(\d{1,2})x(\d{2,3})\b", re.I), "series_se"),
    # Daily / Date-based shows & podcasts: Show.Name.2026.04.12 / Podcast - 2026-04-12
    (re.compile(r"^(.+?)[._\s-]+((?:199|20\d)\d)[._-](\d{2})[._-](\d{2})(?=$|[._\s\-\[(])", re.I), "dated"),
    # Manga Volume + Chapter combo: Berserk v01 c003 / Title Vol. 2 Ch. 12.5
    (
        re.compile(
            r"^(.+?)[._\s-]+(?:volume|vol\.?|v)[._\s-]*(\d{1,3}(?:\.\d{1,2})?)[._\s-]+(?:chapter|ch\.?|c)[._\s#-]*(\d{1,4}(?:\.\d{1,2})?)\b",
            re.I,
        ),
        "manga_vc",
    ),
    # Explicit Episode / Chapter / Volume / Tome / Issue / Book / Lecture / Lesson (supports decimals like 12.5)
    (re.compile(r"^(.+?)[._\s-]+(?:episode|ep\.?)[._\s#-]*(\d{1,4}(?:\.\d{1,2})?)\b", re.I), "series"),
    (re.compile(r"^(.+?)[._\s-]+(?:chapter|ch\.?)[._\s#-]*(\d{1,4}(?:\.\d{1,2})?)\b", re.I), "series"),
    (re.compile(r"^(.+?)[._\s-]+(?:volume|vol\.?|tome)[._\s#-]*(\d{1,4}(?:\.\d{1,2})?)\b", re.I), "series"),
    (re.compile(r"^(.+?)[._\s-]+(?:issue|book)[._\s#-]*(\d{1,4}(?:\.\d{1,2})?)\b", re.I), "series"),
    (re.compile(r"^(.+?)[._\s-]+(?:lecture|lesson)[._\s#-]*(\d{1,4}(?:\.\d{1,2})?)\b", re.I), "series"),
    # Comic issue shorthand: Batman #001.cbz / Saga #12
    (re.compile(r"^(.+?)\s+#(\d{1,4}(?:\.\d{1,2})?)(?=$|[._\s\-\[(])", re.I), "series"),
    # Manga shorthand: One Piece v02.cbz / Chainsaw Man c105.5.cbz (digits required immediately after v/c)
    (re.compile(r"^(.+?)[._\s-]+v(\d{1,3}(?:\.\d{1,2})?)(?=$|[._\s\-\[(])", re.I), "manga_short"),
    (re.compile(r"^(.+?)[._\s-]+c(\d{1,4}(?:\.\d{1,2})?)(?=$|[._\s\-\[(])", re.I), "manga_short"),
    # Audio track: Album - Track 01
    (re.compile(r"^(.+?)[._\s-]+track[._\s#-]*(\d{1,3})\b", re.I), "album"),
    # Anime fansub absolute episode: [SubsPlease] Frieren - 12 (1080p).mkv / Show - 04v2 [720p].mkv
    (
        re.compile(
            r"^(.+?)\s+[-–—]\s+(\d{1,4}(?:\.\d)?)(?:v\d)?(?=\s*(?:\[|\(|\.(?:mkv|mp4|avi|webm|mov|m4v)\b))",
            re.I,
        ),
        "anime_abs",
    ),
)

_CLEAN_SEP_RE = re.compile(r"[._]+")
_MULTISPACE_RE = re.compile(r"\s+")
_TRAILING_DELIM_RE = re.compile(r"[\s\-–—:|/]+$")
_MULTIPART_GUARD_RE = re.compile(
    r"(?:[._-]part\d+\.(?:rar|7z|zip|tar|iso)$|\.\d{3}$|\.r\d{2,}$|\.z\d{2,}$)",
    re.I,
)
_ARCHIVE_OR_DOC_EXT_RE = re.compile(r"\.(?:cbz|cbr|cb7|cbt|pdf|epub|mobi|azw3|zip|rar|7z)$", re.I)


def _clean_title(raw: str) -> str:
    s = _CLEAN_SEP_RE.sub(" ", raw or "")
    s = _MULTISPACE_RE.sub(" ", s).strip()
    s = _TRAILING_DELIM_RE.sub("", s).strip()
    return s


def detect_series_item(label: str) -> tuple[str, float, str] | None:
    """Parse a filename/link label into ``(collection_title, seq_num, subtype)`` or ``None``."""
    raw = (label or "").strip()
    if len(raw) < 5 or _MULTIPART_GUARD_RE.search(raw):
        return None
    text = _LEADING_GROUP_RE.sub("", raw).strip()
    if len(text) < 4:
        return None

    for pattern, kind in _SERIES_PATTERNS:
        m = pattern.match(text)
        if not m:
            continue
        if kind == "series_se":
            base = _clean_title(m.group(1))
            season = int(m.group(2))
            ep = int(m.group(3))
            if len(base) < 2:
                continue
            return f"{base} — Season {season}", float(season * 1000 + ep), "series"
        if kind == "dated":
            base = _clean_title(m.group(1))
            year, month, day = int(m.group(2)), int(m.group(3)), int(m.group(4))
            if len(base) < 2 or not (1 <= month <= 12 and 1 <= day <= 31):
                continue
            return base, float(year * 10000 + month * 100 + day), "series"
        if kind == "manga_vc":
            base = _clean_title(m.group(1))
            vol, ch = float(m.group(2)), float(m.group(3))
            if len(base) < 2:
                continue
            return base, vol * 10000.0 + ch, "series"
        if kind == "manga_short":
            # Avoid matching software versions like "app v2.0.exe" unless it looks like a comic/book/archive or has no extra dot-segment
            if not _ARCHIVE_OR_DOC_EXT_RE.search(text) and re.search(r"\.(?:exe|msi|dmg|pkg|deb|rpm|apk|appimage|iso|bin|sh|py|js|ts|whl|tar|gz|xz)$", text, re.I):
                continue
            base = _clean_title(m.group(1))
            num = float(m.group(2))
            if len(base) < 2:
                continue
            return base, num, "series"
        if kind == "anime_abs":
            base = _clean_title(m.group(1))
            num = float(m.group(2))
            # Never confuse a 4-digit release year (e.g. "Movie - 2024 [1080p].mkv") with an episode number.
            if len(base) < 2 or (1900 <= num <= 2099 and num == int(num)):
                continue
            return base, num, "series"
        base = _clean_title(m.group(1))
        num = float(m.group(2))
        if len(base) < 2:
            continue
        return base, num, kind
    return None


def apply_collection_grouping(results: list["MatrixElement"], *, min_items: int = 2) -> None:
    """Group sequential non-multipart items on a crawled page into collapsible subfolders."""
    if len(results) < min_items:
        return

    buckets: dict[tuple[str, str, str], list[tuple["MatrixElement", float, str, str]]] = defaultdict(list)
    for item in results:
        if item.is_chrome or item.is_multipart or item.group_path:
            continue
        if item.score < 50:
            continue
        candidate_name = (item.filename_hint or item.text or "").strip()
        parsed = detect_series_item(candidate_name)
        if not parsed:
            continue
        title, seq, subtype = parsed
        # Scope bucket by normalized title + file kind + host/mirror so unrelated
        # hosts or file types don't accidentally merge.
        host_scope = (item.mirror_host or item.host or "").lower()
        kind_scope = (item.file_kind or "other").lower()
        buckets[(title.lower(), kind_scope, host_scope)].append((item, seq, title, subtype))

    for (_norm_title, _kind_scope, _host_scope), members in buckets.items():
        if len(members) < min_items:
            continue
        # Require at least 2 distinct sequence numbers so identical mirror links
        # to the same episode don't look like a multi-episode series.
        distinct_seqs = {seq for _, seq, _, _ in members}
        if len(distinct_seqs) < min_items:
            continue
        members.sort(key=lambda entry: entry[1])
        display_title = members[0][2]
        subtype = members[0][3]
        total = len(members)
        for idx, (item, _seq, _title, _sub) in enumerate(members, start=1):
            item.group_path = [display_title]
            if not item.package_name:
                item.package_name = display_title
            if not item.collection_subtype:
                item.collection_subtype = subtype
            if item.track_number is None:
                item.track_number = idx
            if not item.multipart_total:
                item.multipart_total = total
