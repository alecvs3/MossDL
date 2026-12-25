"""score-based title extractor for download tasks.

Workers extract candidate titles from multiple sources; the highest-scoring
candidate wins. Penalises raw hash/numeric IDs, bonus for human-readable names.
"""
from __future__ import annotations

import re
import urllib.parse
from dataclasses import dataclass
from email.message import Message
from typing import Any, Iterable

from . import file_types
from .content_disposition import filename_from_disposition


# ---------------------------------------------------------------------------
# Scoring constants
# ---------------------------------------------------------------------------
_BONUS_WORD_RATIO = 20          # at least 40 % real word characters
_BONUS_MEDIA_EXT = 25           # recognised media / archive extension
_BONUS_RELEASE_TAG = 15         # version or year token present
_BONUS_TITLE_CASE = 10          # at least one capitalised word

_PENALTY_PURE_DIGITS = -45      # entirely numeric slug (e.g. "48194819.bin")
_PENALTY_RANDOM_HEX = -40       # looks like MD5/UUID/sha256 without extension
_PENALTY_GENERIC_WORD = -35     # download / file / archive / stream
_PENALTY_URL_SLUG = -25         # contains % encoding or raw query

_GENERIC_WORDS = frozenset({
    "download", "file", "archive", "attachment", "stream",
    "get", "fetch", "resource", "index", "temp", "tmp", "data",
    "unknown", "unnamed", "untitled", "media",
    "url-generator", "get-url", "redirect", "shortlink", "watch", "go", "out", "jump",
})

_WEB_SCRIPT_EXTENSIONS = frozenset({
    "php", "asp", "aspx", "jsp", "cgi", "cfm",
})

# Any suffix the shared table knows; "bin" has no category but is still a file's.
_MEDIA_EXTENSIONS = frozenset(file_types.EXTENSIONS) | {"bin"}

_RE_HEX_HASH = re.compile(r'^[0-9a-f]{16,}$', re.I)
_RE_UUID = re.compile(
    r'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$', re.I
)
_RE_PURE_DIGITS = re.compile(r'^\d+$')
_RE_VERSION = re.compile(r'\bv?\d+\.\d+(?:\.\d+)*\b|\b(19|20)\d{2}\b')
_RE_WORD_CHARS = re.compile(r'[a-zA-Z]')
_RE_SITE_SUFFIX = re.compile(
    r'(?:\s*[|\-–—]\s*)(?:www\.)?[a-z0-9.-]+\.[a-z]{2,6}\s*$', re.I
)
# A release site's tag in a file name: "Game_--_site.example_--_.part1.rar".
# Any domain between "--" separators, so no site needs naming here; the last
# label must be letters, so versions like "--_v1.2.3" are kept.
RE_SITE_TAG = re.compile(
    r'[-_ ]*--[-_ ]*(?:www\.)?[a-z0-9-]+(?:\.[a-z0-9-]+)*\.[a-z]{2,}(?:[-_ ]*--)?[-_ ]*', re.I
)
_RE_REPACK_TAG = RE_SITE_TAG


@dataclass
class TitleCandidate:
    text: str
    source: str   # "provider"|"header"|"url_param"|"url_path"|"page_title"|"sibling"
    score: int = 0
    rationale: str = ""


# ---------------------------------------------------------------------------
# Candidate extractors
# ---------------------------------------------------------------------------

def extract_header_candidates(headers: dict[str, str] | Message, url: str = "") -> list[TitleCandidate]:
    """Pull filename from Content-Disposition (RFC 5987 UTF-8 and ASCII)."""
    if isinstance(headers, dict):
        disposition = headers.get("Content-Disposition") or headers.get("content-disposition") or ""
    else:
        disposition = headers.get("Content-Disposition") or ""

    candidates: list[TitleCandidate] = []
    name = filename_from_disposition(disposition)
    if name:
        candidates.append(TitleCandidate(name, "header"))
    # Fallback: leaf of URL path
    if not candidates and url:
        leaf = urllib.parse.unquote(urllib.parse.urlsplit(url).path.rstrip("/").rsplit("/", 1)[-1].split("?")[0])
        if leaf and "." in leaf:
            candidates.append(TitleCandidate(leaf, "url_path"))
    return candidates


_CDN_VARIANT_WORDS = frozenset({
    "orig", "original", "large", "medium", "small", "thumb", "thumbnail",
    "preview", "full", "raw", "default", "standard", "auto", "best",
    "high", "low", "hd", "sd", "4096x4096", "900x900", "360x360", "240x240", "120x120",
})

_KNOWN_FORMAT_EXTS = frozenset({
    "jpg", "jpeg", "png", "webp", "gif", "avif", "bmp", "svg", "tiff",
    "mp4", "mkv", "webm", "mov", "mp3", "m4a", "flac", "opus", "ogg", "wav",
    "pdf", "zip", "rar", "7z",
})


def extract_url_candidates(url: str) -> list[TitleCandidate]:
    """Pull filename from query params and URL path."""
    candidates: list[TitleCandidate] = []
    try:
        parsed = urllib.parse.urlsplit(url)
        params = urllib.parse.parse_qs(parsed.query)
        for key in ("filename", "file", "name", "title", "fn", "fname"):
            if key in params and params[key]:
                val = urllib.parse.unquote(params[key][0]).strip()
                # Skip CDN image-size variants like ?name=orig or ?name=large
                if val and val.lower() not in _CDN_VARIANT_WORDS:
                    candidates.append(TitleCandidate(val, "url_param"))
        leaf = urllib.parse.unquote(parsed.path.rstrip("/").rsplit("/", 1)[-1].split("?")[0])
        if leaf and "." in leaf:
            candidates.append(TitleCandidate(leaf, "url_path"))
        elif leaf:
            # Handle CDN URLs like pbs.twimg.com/media/ID?format=jpg&name=orig
            fmt = ""
            for fmt_key in ("format", "fm", "ext"):
                if fmt_key in params and params[fmt_key]:
                    cand_fmt = params[fmt_key][0].strip().lstrip(".").lower()
                    if cand_fmt in _KNOWN_FORMAT_EXTS:
                        fmt = "jpg" if cand_fmt == "jpeg" else cand_fmt
                        break
            if fmt:
                candidates.append(TitleCandidate(f"{leaf}.{fmt}", "url_path"))
    except Exception:
        pass
    return candidates


def extract_page_candidates(page_title: str, meta_tags: dict[str, str] | None = None) -> list[TitleCandidate]:
    """Derive a clean name from an HTML page title."""
    candidates: list[TitleCandidate] = []
    for raw in [page_title, (meta_tags or {}).get("og:title", ""), (meta_tags or {}).get("description", "")]:
        if not raw:
            continue
        # strip "title | SiteName" brand suffix
        cleaned = _RE_SITE_SUFFIX.sub("", raw).strip()
        if cleaned:
            candidates.append(TitleCandidate(cleaned, "page_title"))
    return candidates


def extract_provider_candidates(metadata: dict[str, Any]) -> list[TitleCandidate]:
    """Pull titles from provider-supplied metadata dicts."""
    candidates: list[TitleCandidate] = []
    for key in ("title", "name", "display_name", "filename", "file_name", "subject"):
        val = metadata.get(key)
        if val and isinstance(val, str):
            candidates.append(TitleCandidate(val.strip(), "provider"))
    return candidates


def extract_sibling_candidates(sibling_names: list[str]) -> list[TitleCandidate]:
    """Infer a package title from the common prefix across siblings."""
    if len(sibling_names) < 2:
        return []
    cleaned = []
    for name in sibling_names:
        # drop part suffix: .part01.rar, .001, .r00
        base = re.sub(r'[._-]?(?:part\.?\d+|\d{2,3}|r\d{2,}|z\d{2,})\.[a-z0-9]{1,5}$', '', name, flags=re.I)
        base = re.sub(r'\.[a-z0-9]{2,5}$', '', base, flags=re.I)
        cleaned.append(base.strip())
    # longest common prefix
    prefix = cleaned[0]
    for s in cleaned[1:]:
        while not s.startswith(prefix) and prefix:
            prefix = prefix[:-1]
    prefix = re.sub(r'[-_. ]+$', '', prefix).strip()
    if len(prefix) >= 4:
        return [TitleCandidate(prefix, "sibling")]
    return []


# ---------------------------------------------------------------------------
# Scoring
# ---------------------------------------------------------------------------

def _stem(text: str) -> str:
    """Filename stem without extension."""
    return text.rsplit(".", 1)[0] if "." in text else text


def score_title_candidate(cand: TitleCandidate) -> TitleCandidate:
    """Assign and return the scored candidate (mutates in place)."""
    raw = cand.text.strip()
    stem = _stem(raw)
    ext = raw.rsplit(".", 1)[-1].lower() if "." in raw else ""

    score = 0
    notes: list[str] = []

    # Source baseline
    source_baseline = {"provider": 30, "header": 25, "page_title": 20, "url_param": 18,
                       "sibling": 15, "url_path": 8}.get(cand.source, 5)
    score += source_baseline

    # Penalties
    if _RE_PURE_DIGITS.match(stem):
        score += _PENALTY_PURE_DIGITS
        notes.append("pure_digits")
    elif _RE_HEX_HASH.match(stem) or _RE_UUID.match(stem):
        score += _PENALTY_RANDOM_HEX
        notes.append("hash_or_uuid")

    if stem.lower() in _GENERIC_WORDS:
        score += _PENALTY_GENERIC_WORD
        notes.append("generic_word")

    if cand.source == "url_path" and ext in _WEB_SCRIPT_EXTENSIONS:
        score += _PENALTY_GENERIC_WORD
        notes.append("web_script_ext")

    if "%" in raw or raw.startswith("?"):
        score += _PENALTY_URL_SLUG
        notes.append("url_encoded")

    # Bonuses
    if ext in _MEDIA_EXTENSIONS:
        score += _BONUS_MEDIA_EXT
        notes.append("media_ext")

    letters = len(_RE_WORD_CHARS.findall(stem))
    total = len(stem)
    if total > 0 and letters / total >= 0.4:
        score += _BONUS_WORD_RATIO
        notes.append("word_ratio")

    if _RE_VERSION.search(raw):
        score += _BONUS_RELEASE_TAG
        notes.append("has_version")

    # Check for at least one capitalised word (not all-caps)
    words = re.split(r'[\s_.-]+', stem)
    if any(w[:1].isupper() and not w.isupper() for w in words if len(w) > 1):
        score += _BONUS_TITLE_CASE
        notes.append("title_case")

    cand.score = score
    cand.rationale = ", ".join(notes)
    return cand


def best_title(candidates: list[TitleCandidate], fallback: str = "") -> str:
    """Return the text of the highest-scoring candidate, or `fallback`."""
    if not candidates:
        return fallback
    scored = [score_title_candidate(c) for c in candidates]
    winner = max(scored, key=lambda c: c.score)
    if winner.score < 0 and fallback:
        return fallback
    return winner.text or fallback


def best_package_title(part_names: list[str], provider_title: str = "") -> str:
    """Derive a clean parent package name across a list of part filenames."""
    sibling_cands = extract_sibling_candidates(part_names)
    all_cands: list[TitleCandidate] = []

    # Sibling inference
    all_cands.extend(sibling_cands)

    # Provider override
    if provider_title:
        all_cands.append(TitleCandidate(provider_title, "provider"))

    # Also derive from each part's page title heuristic
    for name in part_names:
        all_cands.extend(extract_url_candidates(name))

    if not all_cands:
        return part_names[0] if part_names else "Package"

    title = best_title(all_cands, part_names[0] if part_names else "Package")

    # Strip repack site tags and normalise whitespace
    title = _RE_REPACK_TAG.sub(" ", title)
    title = re.sub(r'[_]+', ' ', title)
    title = re.sub(r'[-]{2,}', ' ', title)
    title = re.sub(r'\s+', ' ', title).strip(" -_")
    return title or "Package"


def server_name_is_better(current: str, resolved: str, url: str) -> bool:
    """Whether the server's file name should replace a name only guessed from the link.

    Intake names a task after its link (get.php, file.bin) before the server is
    asked. A name the person or a page gave differs from that guess and is kept.
    """
    if not resolved or resolved == current or current != best_title(extract_url_candidates(url)):
        return False
    known = {name: file_types.name_category(file_types.clean_name(name)) for name in (current, resolved)}
    if known[resolved] is None and known[current] is not None:
        return False
    # A name in the link's query (?title=Holiday) was put there on purpose.
    return current in {c.text for c in extract_url_candidates(url) if c.source == "url_path"} or not known[current]


# A file name's ending that must survive a rename, or a split archive no longer unpacks: ".part1.rar", ".7z.001", ".r00".
_RE_ENDING = re.compile(r"^(?P<stem>.+?)(?P<ending>(?:[._-]part\d+)?(?:\.(?:tar|7z|zip|rar))?\.[a-z0-9]{1,8})$", re.I)


def is_random_name(name: str) -> bool:
    """Whether a host's name is only a generated id. Kept strict: a short code, a version or a date is a name.

    src/lib/randomName.ts holds the same rule; tests/random_name_cases.json keeps the two alike.
    """
    parted = _RE_ENDING.match(name.strip())
    stem = parted["stem"] if parted else name.strip()
    if _RE_UUID.match(stem):
        return True
    if re.fullmatch(r"[0-9a-f]{16,}", stem, re.I):
        return bool(re.search(r"\d", stem) and re.search(r"[a-f]", stem, re.I))
    switches = len(re.findall(r"[A-Za-z](?=\d)|\d(?=[A-Za-z])", stem))
    return bool(re.fullmatch(r"[A-Za-z0-9]{20,}", stem) and re.search(r"[a-z]", stem) and re.search(r"[A-Z]", stem) and switches >= 8)


def readable_name(release: str, name: str) -> str:
    """The release's name with the file's own ending when the host only gave an id, else the host's name."""
    parted = _RE_ENDING.match(name.strip())
    return f"{release}{parted['ending']}" if release and parted and is_random_name(name) else name


def rename_item(item: Any, name: str, saved_folder: str = "") -> None:
    """Give a resolved file the task's name.

    Some plugins put the file's name in `relative_path` too. Left there, the file landed in a folder called
    "Star-Kart.rar". A task already saving into such a folder keeps it, so its partial file is still found.
    """
    parts = re.split(r"[\\/]", item.relative_path or "")
    if parts[-1] and parts[-1] == item.display_name and re.split(r"[\\/]", saved_folder)[-1] != parts[-1]:
        item.relative_path = "/".join([*parts[:-1], name])
    item.display_name = name


# Words a button is made of. What is left after them says what the button is for.
_BUTTON_WORDS = _GENERIC_WORDS | frozenset({
    "direct", "link", "links", "mirror", "server", "host", "hoster", "button", "click", "here", "now", "via", "from", "on",
    "free", "fast", "slow", "premium", "alternative", "alt", "option", "backup", "torrentless", "the", "this", "to", "your",
})


_RE_SITE_ADDRESS = re.compile(r"^(?:[a-z0-9-]+\.)+(?:com|net|org|to|io|cc|me|co|ru|info|xyz|site|download)$")


def only_names_the_host(text: str, url: str, known_hosts: Iterable[str] = ()) -> bool:
    """Whether a link's text is just a button's words or a host's name: "Direct link", "Mirror 1", "ViKiNG", "BuzzHeavier"."""
    text = " ".join(t for t in text.lower().split() if not _RE_SITE_ADDRESS.match(t))
    words = [w for w in re.findall(r"[^\W_]+", text) if w not in _BUTTON_WORDS and not w.isdigit()]
    left = "".join(words)
    if not left:
        return True
    own = (urllib.parse.urlsplit(url).hostname or "").lower().removeprefix("www.")
    labels = {re.sub(r"[^a-z0-9]", "", h.removeprefix("www.").split(".")[0]) for h in (own, *known_hosts)}
    whole = re.sub(r"[^a-z0-9]", "", own)
    return left in labels or left == whole or (len(left) >= 5 and re.sub(r"[^a-z0-9]", "", own.split(".")[0]).startswith(left))


def is_real_name(name: str, url: str) -> bool:
    """Whether a reported name says what the file is, rather than repeating an id or a stock word."""
    name = (name or "").strip()
    stem = _stem(name)
    if not name or "://" in name or stem.lower() in _GENERIC_WORDS | _CDN_VARIANT_WORDS:
        return False
    if _RE_PURE_DIGITS.match(stem) or _RE_HEX_HASH.match(stem) or is_random_name(name):
        return False
    parts = urllib.parse.urlsplit(url)
    ids = [urllib.parse.unquote(p) for p in parts.path.split("/") if p]
    ids += [v for values in urllib.parse.parse_qs(parts.query).values() for v in values]
    # A plugin that finds no name makes one from the link's id: "viking_Qw7ErTy2Zx", "google-drive-1AbC".
    made_up = any(re.fullmatch(r"(?:[a-z0-9]+[-_]){1,2}" + re.escape(i), stem, re.I) for i in ids if len(i) > 3)
    known = file_types.name_category(file_types.clean_name(name)) or file_types.is_uncategorized(name)
    return not made_up and (bool(known) or (name not in ids and not only_names_the_host(name, url)))


def name_beats_link_text(resolved: str, url: str, name_source: str) -> bool:
    """A name a plugin or server reports replaces a link's or button's text, but never one a person typed.

    Callers that pass link text say so with `name_source` "link". Tasks without it keep their name.
    """
    return name_source == "link" and is_real_name(resolved, url)


def name_from_items(items: list[Any]) -> str:
    """A task name from what the provider resolved: the file, the shared folder, or the package.

    A shared folder (Transfer.it, MEGA, Gofile) names the task after the folder
    and the selected sub-folder: "Show (1994) - 480p — Season 02".
    """
    names = [str(getattr(i, "display_name", "") or "") for i in items]
    names = [n for n in names if n]
    if not names:
        return ""
    if len(names) == 1:
        return names[0]
    folders = []
    for item in items:
        parts = [p for p in str(getattr(item, "relative_path", "") or "").replace("\\", "/").split("/") if p]
        if parts and parts[-1] == getattr(item, "display_name", None):
            parts = parts[:-1]
        folders.append(parts)
    common: list[str] = []
    for level in zip(*folders):
        if len(set(level)) != 1:
            break
        common.append(level[0])
    if common:
        return common[0] if len(common) == 1 or common[-1] == common[0] else f"{common[0]} — {common[-1]}"
    shared = extract_sibling_candidates(names)  # "Game.part1.rar", "Game.part2.rar" -> "Game"
    if shared:
        prefix = shared[0].text
        if names[0][len(prefix):len(prefix) + 1].isalnum() and prefix[-1:].isalnum():
            prefix = re.sub(r"[^\s._-]*$", "", prefix)  # "Show S01E0" -> "Show"
        prefix = _RE_REPACK_TAG.sub(" ", prefix).strip(" -_.")
        if len(prefix) >= 4:
            return prefix
    return f"{names[0]} (+{len(names) - 1} items)"
