"""Where a gateway page itself sends the visitor next: its one "Continue" form, or its script's redirect.

The form is read as a browser would send it. Only a POST form to the page's own site with nothing for a person to fill in qualifies, and only when it
is the page's single such form. Logins, searches, orders and anything with a check are left alone.

A file host's page is told by its download form, which only a person's browser is meant to work through.
"""
from __future__ import annotations

import base64
import binascii
import re
import urllib.parse
from dataclasses import dataclass, field
from html.parser import HTMLParser

from .telemetry import telemetry_bus

_GO_ON = re.compile(r"\b(?:continue|proceed|next|get\s+(?:the\s+)?(?:link|file)|go\s+to|download|free|unlock|generate)\b", re.I)
_NOT_THIS = re.compile(r"premium|buy|pay\b|order|cart|subscri|sign|log\s*(?:in|out)|register|delete|remove|report|comment", re.I)


@dataclass
class _Form:
    action: str
    post: bool
    inputs: dict[str, str] = field(default_factory=dict)
    submit: dict[str, str] = field(default_factory=dict)
    label: str = ""
    buttons: int = 0
    needs_person: bool = False
    submit_names: set[str] = field(default_factory=set)


class _Forms(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.forms: list[_Form] = []
        self._form: _Form | None = None
        self._in_button = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {key: value or "" for key, value in attrs}
        if tag == "form":
            self._form = _Form(values.get("action", ""), values.get("method", "").lower() == "post")
            self.forms.append(self._form)
        elif self._form is None:
            return
        elif tag in {"select", "textarea"}:
            self._form.needs_person = True
        elif tag in {"input", "button"}:
            kind = values.get("type", "submit" if tag == "button" else "text").lower()
            name = values.get("name", "")
            if kind in {"submit", "image"}:
                self._form.buttons += 1
                self._form.action = values.get("formaction") or self._form.action
                self._form.label += " " + values.get("value", "")
                self._in_button = tag == "button"
                if name:
                    self._form.submit_names.add(name)
                    self._form.submit = {name: values.get("value", "")}
            elif kind == "hidden":
                if name:
                    self._form.inputs[name] = values.get("value", "")
            elif kind not in {"button", "reset"}:
                self._form.needs_person = True

    def handle_data(self, data: str) -> None:
        if self._in_button and self._form is not None:
            self._form.label += " " + data

    def handle_endtag(self, tag: str) -> None:
        if tag == "form":
            self._form = None
        if tag in {"form", "button"}:
            self._in_button = False


def continue_form(page: str, page_url: str) -> tuple[str, dict[str, str]] | None:
    """(address, fields) of the page's continue form. An absent or empty action means the page's full address."""
    parser = _Forms()
    parser.feed(page)
    host = urllib.parse.urlsplit(page_url).hostname
    found = []
    for form in parser.forms:
        address = urllib.parse.urldefrag(urllib.parse.urljoin(page_url, form.action.strip())).url
        target = urllib.parse.urlsplit(address)
        if (form.post and form.buttons == 1 and not form.needs_person and (form.inputs or form.submit)
                and target.scheme in {"http", "https"} and target.hostname == host
                and _GO_ON.search(form.label) and not _NOT_THIS.search(f"{form.label} {target.path}")):
            found.append((address, {**form.inputs, **form.submit}))
    if len(found) != 1 and parser.forms:
        _log("[CONTINUE_FORM_NOT_USED]", host=host, forms=len(parser.forms), eligible=len(found))
    return found[0] if len(found) == 1 else None


def says_go_on(wording: str) -> bool:
    """A short label that offers the next step."""
    return len(wording.split()) <= 8 and bool(_GO_ON.search(wording)) and not _NOT_THIS.search(wording)


def download_form(page: str, page_url: str) -> bool:
    """Whether the page is a file host's own page for one file (the XFileSharing form, used by many hosts)."""
    parser = _Forms()
    parser.feed(page)
    host = urllib.parse.urlsplit(page_url).hostname
    return any(
        form.post and urllib.parse.urlsplit(urllib.parse.urljoin(page_url, form.action.strip())).hostname == host
        and ("method_free" in form.submit_names
             or (re.fullmatch(r"download\d", form.inputs.get("op", "")) and form.inputs.get("id")))
        for form in parser.forms)


def _log(message: str, **context: object) -> None:
    telemetry_bus.record(level="DEBUG", subsystem="provider:shortlink", tier="engine", message=message, context=context)


_SCRIPT = re.compile(r"<script\b(?![^>]*\bsrc=)[^>]*>(.*?)</script>", re.I | re.S)
_ENCODED_URL = re.compile(r"""["'](aHR0c[\w+/-]{8,}={0,2})["']""")  # base64 of "http"


def scripted_target(page: str) -> str | None:
    """The one address, plainly base64, that a page without a single link or form keeps in its script to move on to."""
    if re.search(r"<(?:a|area|form|button)\b", page, re.I):
        return None
    found = set()
    for encoded in _ENCODED_URL.findall("\n".join(_SCRIPT.findall(page))):
        try:
            address = base64.b64decode(encoded + "=" * (-len(encoded) % 4), altchars=b"-_" if re.search("[-_]", encoded) else None).decode()
        except (binascii.Error, UnicodeDecodeError):
            _log("[SCRIPTED_TARGET_REJECTED]", reason="not_text", length=len(encoded))
            continue
        if re.fullmatch(r"https?://[^\s\"'<>]+", address):
            found.add(address)
    if len(found) > 1:
        _log("[SCRIPTED_TARGET_REJECTED]", reason="several_addresses", count=len(found))
    return found.pop() if len(found) == 1 else None
