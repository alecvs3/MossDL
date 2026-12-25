"""Buttons that look like files but open a dialog with a form to fill in first."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from urllib.parse import parse_qs, urlsplit

from .dom_cleaner import CleanedElement
from .element_scorer import MatrixElement
from .telemetry import telemetry_bus

_VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}
_TYPED = {"", "text", "password", "email", "tel", "number", "url"}
_OPENS = re.compile(r"\b(?:open|show|toggle|display|launch)\w*?(?:modal|dialog|popup|pop_?up|form)\w*\s*\(", re.I)
_DIALOG_CLASS = re.compile(r"(?:^|\s)(?:\w+-)?(?:modal|dialog|popup)(?:$|\s)", re.I)

# The interface translates both sentences (src/figma/pages/explore/exploreAsks.ts).
DRIVE_KEY = "The site wants access to your Google Drive before it sends this file. MossDL does not do that for you."


@dataclass
class _Dialog:
    id: str
    depth: int
    asks: list[str] = field(default_factory=list)  # what each required field is called
    links: list[str] = field(default_factory=list)
    labels: set[str] = field(default_factory=set)  # its own buttons and links

    @property
    def wants_drive(self) -> bool:
        for link in self.links:
            parts = urlsplit(link)
            if parts.hostname == "accounts.google.com" and any("/auth/drive" in s for s in parse_qs(parts.query).get("scope", ())):
                return True
        return False


class _Dialogs(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.found: list[_Dialog] = []
        self._open: _Dialog | None = None
        self._depth = 0
        self._named: list[str] | None = None
        self._labels: dict[str, str] = {}
        self._label_for: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = {k: v or "" for k, v in attrs}
        if tag not in _VOID:
            self._depth += 1
        if self._open is None:
            if tag == "dialog" or a.get("role") in {"dialog", "alertdialog"} or (tag == "div" and a.get("id") and _DIALOG_CLASS.search(a.get("class", ""))):
                self._open = _Dialog(a.get("id", ""), self._depth)
            return
        if tag == "input" and "required" in a and a.get("type", "").lower() in _TYPED:
            self._open.asks.append(self._labels.get(a.get("id", "")) or a.get("placeholder") or a.get("name") or "a value")
        elif tag == "label":
            self._label_for = a.get("for", "")
        elif tag in {"a", "button"}:
            self._named = []
            if a.get("href"):
                self._open.links.append(a["href"])

    def handle_data(self, data: str) -> None:
        text = " ".join(data.split())
        if text and self._label_for:
            self._labels[self._label_for] = text
        if text and self._named is not None:
            self._named.append(text)

    def handle_endtag(self, tag: str) -> None:
        if self._open is not None:
            if tag == "label":
                self._label_for = None
            elif tag in {"a", "button"} and self._named is not None:
                self._open.labels.add(" ".join(self._named))
                self._named = None
            if self._depth <= self._open.depth:
                self.found.append(self._open)
                self._open = None
        if tag not in _VOID:
            self._depth -= 1


def _opened_by(script: str, dialogs: list[_Dialog]) -> _Dialog | None:
    if not _OPENS.search(script):
        return None
    called = script.split("(", 1)[0].lower().replace("_", "")
    named = [d for d in dialogs if d.id and (re.search(rf"['\"#]{re.escape(d.id)}['\"]", script) or d.id.lower().replace("_", "") in called)]
    return named[0] if named else dialogs[0] if len(dialogs) == 1 else None


def hold_back_form_dialogs(html: str, raw: list[CleanedElement], items: list[MatrixElement]) -> int:
    """Such an address answers a filled-in form, never a download, so it is listed as a button that says what is asked."""
    openers = {(el.target_url, el.text): str(el.attributes.get("onclick") or "") for el in raw if el.attributes.get("onclick")}
    if not any(_OPENS.search(script) for script in openers.values()):
        return 0
    reader = _Dialogs()
    reader.feed(html)
    held, used = 0, []
    for item in items:
        dialog = _opened_by(openers.get((item.target_url, item.text), ""), reader.found)
        if dialog is None:
            continue
        if not dialog.asks:
            _log("kept: its dialog asks for nothing", text=item.text[:60], dialog=dialog.id)
            continue
        item.unfollowable_reason = DRIVE_KEY if dialog.wants_drive else (
            f"The site asks for “{dialog.asks[0][:40]}” before it sends this file. Open the page in your browser.")
        item.tag, item.target_url, item.file_kind, item.payload_role = "button", "", "other", "other"
        item.followable, item.is_best = False, False
        item.score, item.category = min(item.score, 50), "candidate"
        used.append(dialog)
        held += 1
        _log("held back: its dialog has a form to fill in", text=item.text[:60], dialog=dialog.id, asks=dialog.asks[:3], drive=dialog.wants_drive)
    for item in items:  # the dialog's own "Download" is no download either
        if item.followable and any(item.text in dialog.labels for dialog in used):
            item.score, item.category, item.is_best = 0, "secondary", False
    return held


def _log(outcome: str, **context: object) -> None:
    telemetry_bus.record(level="INFO", subsystem="engine:explore", tier="engine", message=f"[FORM_DIALOG] {outcome}", context=context)
