"""Puts the current version of a file above older, beta and archived versions of the same file on the page.

Only file names are compared, and only between files that are the same but for their version: same words, ending, system
and chip. When a name does not say its version plainly, the order is left alone. Nothing is hidden.
"""

from __future__ import annotations

import re
from collections import defaultdict
from typing import NamedTuple
from urllib.parse import unquote, urlparse

from .element_scorer import MatrixElement
from .explore_systems import SHOWN_SCORE, system_of
from .telemetry import telemetry_bus

_NOT_VERSIONED = ("pictures", "checksums", "video", "audio", "music", "subtitles")
_ENDING = re.compile(r"\.(tar\.(?:gz|xz|bz2|zst|lz)|(?=\d*[a-z])[a-z0-9]{2,8})$", re.I)
_CHIP = re.compile(r"(?<![a-z0-9])(?:x86[-_.]?64|x86|x64|amd64|i[36]86|arm64|aarch64|armv\d\w*|armhf|universal|(?:32|64)[-_ ]?bits?|(?:win|linux|mac|osx)[-_]?(?:32|64))(?![a-z0-9])|(?:win|linux)(?:32|64)(?![a-z0-9])", re.I)
# "Ubuntu-24.04", "macos11.0": the system a file needs, not its version.
_NEEDS = re.compile(r"(?<![a-z])(ubuntu|debian|fedora|centos|rhel|el|opensuse|mac ?os(?: ?x)?|osx|windows|win|android|ios|qt|java|jdk|python|py)[-_ ]?v?(\d+(?:\.\d+)*)(?![a-z0-9])", re.I)
# A film, an episode or an album: its numbers are years, sound channels and resolutions.
_MEDIA = re.compile(r"(?<![a-z0-9])(?:\d{3,4}[pi]|[48]k|[hx]\.?26[45]|hevc|xvid|av1|web-?dl|web-?rip|blu-?ray|b[dr]rip|dvd(?:rip)?|hdtv|s\d{1,2}e\d{1,3}|flac|mp3|\d+kbps)(?![a-z0-9])", re.I)
# Pieces of one thing, or steps that each need the one before: a higher number does not replace a lower one.
_PIECE = re.compile(r"(?<![a-z])(?:part|dis[ck]|cd|episode|ep|vol(?:ume)?|chapter|season|track|book|update|patch|hotfix|crackfix|dlc)(?![a-z])", re.I)
_VERSION = re.compile(r"(?<![a-z0-9])(?<!\d\.)(?:v(?:er(?:sion)?)?[-_. ]?(\d+(?:\.\d+)+|\d+(?:_\d+)*)|(\d+(?:\.\d+)+|\d+(?:_\d+)+))(?=[a-z]?(?![a-z0-9])|[-_.]?(?:alpha|beta|rc|pre|dev))", re.I)
_STAGE = re.compile(r"(?<![a-z])(?:alpha|beta|nightly|preview|canary|testing|snapshot|unstable|development|dev|pre|rc)[-_.]?\d*(?![a-z0-9])", re.I)
_CURRENT = re.compile(r"(?<![a-z])(?:latest|current|stable|release)(?![a-z])", re.I)
_VOUCHED = re.compile(r"(?<![a-z])(?:current|latest|stable|recommended)(?![a-z])", re.I)
_OLD_PAGE = re.compile(r"(?<![a-z])(?:previous|old|older|past|deprecated|legacy)(?: [\w']+)? (?:versions?|releases?|builds?)(?![a-z])", re.I)
_LATEST = re.compile(r"(?<![a-z])latest(?![a-z])", re.I)


class Version(NamedTuple):
    latest: bool
    finished: bool
    number: tuple[int, ...]


def _numbers(text: str) -> list[tuple[int, ...]]:
    found = [tuple(int(part) for part in re.split(r"[._]", m[1] or m[2])) for m in _VERSION.finditer(text)]
    return list(dict.fromkeys(found))


def _file_name(url: str) -> tuple[str, list[str]]:
    parts = [unquote(part) for part in urlparse(url).path.split("/") if part]
    if len(parts) > 1 and parts[-1].lower() == "download":  # ".../Tool-1.2.exe/download"
        parts.pop()
    return (parts[-1], parts[:-1]) if parts else ("", [])


def _folders(folders: list[str]) -> tuple[tuple[str, ...], tuple[int, ...]]:
    """The folders without what names a release ("beta", "latest", "v2.1"), and the one version they name."""
    kept, numbers = [], []
    for folder in folders:
        plain = _CURRENT.sub(" ", _STAGE.sub(" ", folder))
        numbers += _numbers(plain)
        plain = re.sub(r"(?<![a-z])builds?(?![a-z])|[-_. ]+", " ", _VERSION.sub(" ", plain), flags=re.I).strip()
        kept += [plain.lower()] if plain else []
    return tuple(kept), numbers[0] if len(set(numbers)) == 1 else ()


def read(url: str) -> tuple[tuple, Version] | None:
    """What the file is without its version, and that version. None when the name leaves either open."""
    name, folders = _file_name(url)
    ending = _ENDING.search(name)
    if not ending or _MEDIA.search(name) or _PIECE.search(name.replace("_", " ")):
        return None
    stem = name[:ending.start()]
    chips = tuple(sorted({re.sub(r"[-_. ]", "", chip.lower()) for chip in _CHIP.findall(stem)}))
    stem = _CHIP.sub(" ", stem)
    needs = tuple(sorted(f"{m[1]}{m[2]}".lower() for m in _NEEDS.finditer(stem)))
    stem = _NEEDS.sub(" ", stem)
    numbers = _numbers(stem)
    if len(numbers) > 1:  # "mod-1.4-for-1.21": which one is the version?
        return None
    rest = _CURRENT.sub(" ", _STAGE.sub(" ", _VERSION.sub(" ", stem)))
    words = tuple(sorted(word for word in re.findall(r"[^\W\d_]+|\d+", rest.lower()) if len(word) > 1 or word.isdigit()))
    if not any(word.isalpha() for word in words):
        return None
    number, place = numbers[0] if numbers else (), ()
    if not number and not _LATEST.search(stem):  # "v2.1/Setup.exe": the folder tells, so the other folders have to agree
        place, number = _folders([urlparse(url).netloc, *folders])
    version = Version(any(_LATEST.search(part) for part in (name, *folders)), not any(_STAGE.search(part) for part in (stem, *folders)), number)
    return (words, ending[1].lower(), system_of(url), chips, needs, place), version


def _comparable(versions: list[Version]) -> bool:
    """"2024.1" against "3.2" are two ways of counting. A file without a number is only told apart by "beta" or "latest"."""
    numbers = [version.number for version in versions if not version.latest]
    return len({bool(number) for number in numbers}) <= 1 and len({number[0] >= 1000 for number in numbers if number}) <= 1


def _asked_for(page: str, versions: list[Version], newest: Version) -> bool:
    """The page was opened for an older version: its title or address names one, and not the newest."""
    if _OLD_PAGE.search(re.sub(r"[-_/+]", " ", page)):
        return True
    named = _numbers(page)
    names = lambda number: any(number[:len(n)] == n or n[:len(number)] == number for n in named if len(n) > 1 or n == number)
    return any(version.number and names(version.number) for version in versions if version != newest) and not (newest.number and names(newest.number))


def prefer_current_version(items: list[MatrixElement], headings: dict[str, str], title: str, *addresses: str) -> int:
    """Lower older versions below the newest one of the same file, and move the star with it. Returns how many.

    `headings` gives the heading above each address. It can lag behind on some pages, so "Development builds" there only
    keeps a file from being lifted.
    """
    families: dict[tuple, list[tuple[MatrixElement, Version]]] = defaultdict(list)
    for item in items:
        if (item.is_chrome or item.is_multipart or item.group_path or item.score < SHOWN_SCORE or item.file_kind in _NOT_VERSIONED
                or not item.target_url.startswith("http")):
            continue
        if found := read(item.target_url):
            families[found[0]].append((item, found[1]))
    page, lowered = " ".join([title, *(unquote(address) for address in addresses)]), 0
    for family, members in families.items():
        versions = [version for _, version in members]
        newest = max(versions)
        older = [item for item, version in members if version != newest]
        if not older:
            continue
        current = max((item for item, version in members if version == newest), key=lambda item: (item.is_best, item.score))
        ahead = [item for item in older if item.is_best or item.score >= current.score]
        if not ahead:
            continue
        why = "" if _comparable(versions) else "versions_not_comparable"
        why = why or ("page_names_an_older_version" if _asked_for(page, versions, newest) else "")
        unfinished = lambda item: bool(_STAGE.search(f"{headings.get(item.target_url.strip(), '')} {item.text[:80]}"))
        if not why and newest.finished and not newest.latest and unfinished(current) and not all(unfinished(item) for item in ahead):
            why = "page_calls_the_newest_unfinished"
        if not why and any(_VOUCHED.search(item.text[:80]) for item, version in members
                           if version != newest and version.finished == newest.finished and (item.is_best or item.score >= current.score)):
            why = "page_calls_an_older_one_current"  # as with a stable and a development line side by side
        if not why:
            current.score = max(SHOWN_SCORE + 1, current.score, *(item.score for item in ahead))
            current.is_best = current.is_best or any(item.is_best for item in ahead)
            for item in ahead:
                item.score, item.is_best = min(item.score, current.score - 1), False
            lowered += len(ahead)
        telemetry_bus.record(level="INFO", subsystem="engine:explore", tier="engine",
                             message=f"[EXPLORE_VERSION] {'left as ranked: ' + why if why else 'put the current version first'}",
                             context={"file": " ".join(family[0])[:80], "current": current.target_url[:200], "older": ahead[0].target_url[:200], "count": len(ahead)})
    return lowered
