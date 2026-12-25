"""Puts downloads for this computer above the same page's downloads for other systems.

Nothing is hidden: a .dmg stays listed, below the Windows file. A page without a file for this computer is left alone.
"""

from __future__ import annotations

import platform
import re
import sys
from urllib.parse import unquote, urlparse

from .element_scorer import MatrixElement
from .telemetry import telemetry_bus

SHOWN_SCORE = 70  # the page lists this and above under its downloads
_BY_EXTENSION = {"exe": "windows", "msi": "windows", "msix": "windows", "appx": "windows", "msixbundle": "windows", "dmg": "macos", "pkg": "macos",
                 "deb": "linux", "rpm": "linux", "appimage": "linux", "flatpak": "linux", "snap": "linux", "apk": "android", "xapk": "android",
                 "ipa": "ios"}
_word = lambda words: re.compile(rf"(?<![a-z])(?:{words})(?![a-z])", re.I)
_BY_WORD = {
    "windows": _word(r"windows|win|win[-_ ]?(?:32|64|xp|7|8|10|11)"),
    "macos": _word(r"mac ?os ?x?|mac|osx|os x|darwin|apple silicon"),
    "linux": _word(r"linux(?:32|64)?|ubuntu|debian|fedora|red ?hat|rhel|opensuse|appimage|flatpak"),
    "android": _word("android"),
    "ios": _word("ios|iphone|ipad"),
}
_CHIPS = {"x86_64": _word(r"x86[-_]64|x64|amd64|win64|64[-_ ]?bit"), "aarch64": _word(r"arm64|aarch64"),
          "x86": _word(r"x86(?![-_]64)|win32|i[36]86|32[-_ ]?bit")}


def this_computer() -> tuple[str, str]:
    chip = platform.machine().lower()
    return {"win32": "windows", "darwin": "macos"}.get(sys.platform, "linux"), {"amd64": "x86_64", "arm64": "aarch64"}.get(chip, chip)


def _only(found: list[str]) -> str:
    return found[0] if len(found) == 1 else ""


def system_of(url: str, text: str = "") -> str:
    """The one system a file is for, from its ending, else its name, its folders or its label. "" when unknown or several."""
    parts = [unquote(part) for part in urlparse(url).path.split("/") if part]
    name = parts[-1].lower() if parts else ""
    if system := _BY_EXTENSION.get(name.rpartition(".")[2]):
        return system
    for place in (name, "/".join(parts[:-1]), text):
        found = [system for system, words in _BY_WORD.items() if words.search(place.replace("_", " "))]
        if found:
            return _only(found)
    return ""


def not_for_here(item: MatrixElement) -> bool:
    """Orders rows of equal score: a file that names this computer's system goes before a link that names none."""
    return system_of(item.target_url, item.text) != this_computer()[0]


def _fits_chip(item: MatrixElement, chip: str) -> int:
    place = f"{item.target_url} {item.text}"
    named = {name for name, words in _CHIPS.items() if words.search(place)}
    return 0 if not named else 1 if chip in named else -1


def prefer_this_system(items: list[MatrixElement]) -> bool:
    """Move the star and the first place from another system's file to this computer's. Returns whether it did."""
    system, chip = this_computer()
    files = [
        item for item in items
        if not item.is_chrome
        and item.score >= SHOWN_SCORE
        and (item.target_url.startswith("http") or (item.tag == "button" and item.score >= 70))
        and not item.is_multipart
        and item.file_kind not in ("pictures", "checksums")
    ]
    systems = {id(item): system_of(item.target_url, item.text) for item in files}
    ours = [item for item in files if systems[id(item)] == system]
    others = [item for item in files if systems[id(item)] not in ("", system)]
    top = max((item.score for item in ours), default=0)
    ahead = [item for item in others if item.is_best or item.score >= top]
    if not ours or not ahead:
        return False
    best = max(ours, key=lambda item: (item.score, _fits_chip(item, chip)))
    starred = [item for item in ahead if item.is_best]
    best.score = max(best.score, *(item.score for item in ahead))
    for item in ahead:
        item.score = max(SHOWN_SCORE, min(item.score, best.score - 1))
        item.is_best = False
    if starred:
        best.is_best = True
    telemetry_bus.record(level="INFO", subsystem="engine:explore", tier="engine", message="[EXPLORE_SYSTEM] put this computer's file first",
                         context={"system": system, "first": (best.target_url or best.text)[:200], "was": ((starred or ahead)[0].target_url or (starred or ahead)[0].text)[:200], "lowered": len(ahead)})
    return True
