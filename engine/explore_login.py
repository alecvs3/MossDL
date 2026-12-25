"""Decide whether a page is itself a sign-in step, or only offers an account beside its content.

Many sites carry a login box in a menu, popup or side column of every page, and tell guests to sign in to comment.
Neither blocks a download. A page is gated when a notice ties the content to an account, or when a sign-in form is
what the page is about.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from urllib.parse import urlsplit

_HEADER, _OVERLAY = 1, 2  # layers above the page itself
_VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}
_HEADINGS = {"title", "h1", "h2"}
# Text either side of these belongs to one sentence: "You must be <a>logged in</a> to download".
_INLINE = {"a", "abbr", "b", "bdi", "em", "font", "i", "img", "mark", "small", "span", "strong", "u", "wbr"}
_CLOSES_ITSELF = {"p", "li", "option", "td", "th", "tr", "dt", "dd"}
_NEVER = {"nav", "footer", "template", "dialog", "aside", "script", "style", "noscript", "svg", "select"}
_ROOTS = {"html", "body", "main", "article", "form"}  # "modal-open" or "has-sidebar" here describes the page

_COMMENT_AREA = re.compile(r"(?:^|\s)(?:comments?|respond|comment-?(?:s|list|form|respond|area|section|wrapper))(?:$|\s)", re.I)
_PANEL = re.compile(
    r"(?:^|[\s_-])(?:modal|pop-?up|off-?canvas|dropdown|drawer|lightbox|overlay|side-?bar|flyout|mfp-hide)(?:$|[\s_-])", re.I)
_HIDDEN_STYLE = re.compile(r"(?:^|;)\s*(?:display\s*:\s*none|visibility\s*:\s*hidden)", re.I)
_OTHER_FORM = re.compile(r"search|newsletter|subscri|mailing|mailchimp|mc4wp|comment|contact|feedback|regist|sign-?_?up", re.I)

_OTHER_SUBMIT = re.compile(r"search|subscri|newsletter|comment", re.I)

_SIGN_IN = r"(?:sign|log)(?:ged|ed)?[ -]?in"
_CONTEXT = re.compile(rf"\b(?:{_SIGN_IN}|two.factor|verify your identity|enter (?:your )?code)\b", re.I)
_IS_SIGN_IN_TITLE = re.compile(
    r"\s*(?:(?:please|user|member|account|customer|client)\s+)?(?:(?:sign|log)[ -]?in|two.factor\b.*|verify your identity|enter (?:your )?code)"
    r"(?:\s+(?:page|form|required|(?:to|or)\b.*))?\s*", re.I)
_SITE_SIGN_IN_TITLE = re.compile(r"\s*(?:[\w.&'-]+\s+){1,2}(?:sign|log)[ -]?in\s*", re.I)  # "WordPress.org Login"
_TITLE_PARTS = re.compile(r"\s+[-–—|·•»«:/]+\s+|[|»«]")
_SIGN_IN_PATH = re.compile(
    r"/(?:(?:wp-|user-?|member-?)?(?:log|sign)[-_]?in|two[-_]factor|verify[-_](?:identity|code))(?:\.\w{2,5})?(?=/|$)", re.I)

# A notice, up to the words that say what the account is for.
_NOTICE = re.compile(
    rf"(?:\b(?:(?:sign|log)[ -]?in|register)(?: or (?:register|sign ?up|log ?in|sign ?in|create an? (?:free )?account))?"
    rf"(?: first)?(?: in order)? to\b"
    rf"|\byou (?:must|need to|have to) (?:first )?(?:be )?(?:{_SIGN_IN}|register(?:ed)?)(?: (?:and|or) (?:{_SIGN_IN}|register(?:ed)?))?"
    rf"(?: first)?(?: in order)?(?: to| for)?\b"
    rf"|\baccount authentication is required\b)(?P<purpose>[^.!?]{{0,60}})", re.I)
_NOT_ALLOWED = re.compile(
    r"\byou (?:are not allowed|do not have (?:the )?(?:required )?permissions?) to (?:view|see|access|download)\b"
    r"[^.!?]{0,20}\b(?:hidden|files?|links?|attachments?|downloads?)\b", re.I)
_CONTENT_PURPOSE = re.compile(
    r"^\s*(?:your account (?:to|and) )?(?:(?:continue|proceed)\s*$|(?:download|unlock)\b"
    r"|(?:access|view|see|get|reveal|show)\b(?! (?:your|my|all your)\b).{0,30}"
    r"\b(?:downloads?|links?|files?|content|attachments?|page|mirrors?)\b)", re.I)
_CONTINUE = re.compile(r"^\s*(?:continue|proceed)\b", re.I)
_EXTRAS = re.compile(r"\b(?:faster|unlimited|without|premium|ad-?free|(?:high|full|max\w*) speed)\b", re.I)
_OTHER_ACTION = re.compile(
    r"\b(?:comments?|reply|replies|posts?|vote|rate|reviews?|like|favou?rites?|bookmark|wishlist|follow|report|upload|edit|"
    r"add|create|submit|send|write|leave|join|participate|chat|ask|save|share|manage|track|subscribe|message|buy|order)\b", re.I)
_NEGATED = re.compile(r"\b(?:not|no need|never|without|don.t|doesn.t|unless|whether)\b[^.!?]{0,40}$", re.I)

_VERBS = ("sign", "log", "register")  # an invitation, not a demand
_NOTICE_LENGTH = 220  # a notice is a line or two; longer blocks are articles that mention accounts
_ONLY_A_PANEL = 200  # characters of text outside panels below which the open panel is the page
_BARE_MENTION_TEXT = 600  # "You must be logged in." counts only where little else is said
_FORM_PAGE_TEXT = 1500  # sign-in pages carry terms and help text, content pages carry more


def _spaced(text: str) -> str:
    return " ".join(text.split())


@dataclass
class _Form:
    other: bool = False  # search, newsletter, comment, contact or registration form
    fields: set[str] = field(default_factory=set)

    def signs_in(self) -> bool:
        if "new-password" in self.fields and "current-password" not in self.fields:
            return False
        if self.fields & {"password", "current-password", "one-time-code"}:
            return True
        return not self.other and bool(self.fields & {"username", "email"})


@dataclass
class _Evidence:
    """What one layer of the page shows. Panels are kept apart from the page beneath them."""

    context: bool = False
    notice: bool = False  # content is tied to an account
    mention: bool = False  # an account is asked for, without saying what for
    text: int = 0
    forms: list[_Form] = field(default_factory=lambda: [_Form()])

    def gated(self, titled: bool) -> bool:
        return (self.notice or (self.mention and self.text < _BARE_MENTION_TEXT)
                or ((titled or (self.context and self.text < _FORM_PAGE_TEXT)) and any(form.signs_in() for form in self.forms)))


class _LoginEvidence(HTMLParser):
    """Only inspect form structure, labels and notices. Never retain input values."""

    def __init__(self):
        super().__init__()
        self.stack: list[tuple[str, bool, int]] = []  # tag, skipped, layer
        self.page = _Evidence()
        self.panel = _Evidence()
        self.title = ""
        self.block: list[str] = []

    @property
    def _state(self) -> tuple[bool, int]:
        return self.stack[-1][1:] if self.stack else (False, 0)

    def _layer(self) -> _Evidence:
        return self.panel if self._state[1] else self.page

    def flush(self) -> None:
        text, self.block = _spaced("".join(self.block)), []
        skipped, _ = self._state
        if not text or skipped:
            return
        layer = self._layer()
        tags = {tag for tag, _, _ in self.stack}
        if "title" in tags:
            self.title += text
            return
        layer.text += len(text)
        if tags & _HEADINGS and _CONTEXT.search(text):
            (self.panel if self._state[1] == _OVERLAY else self.page).context = True
        if "form" in tags and "button" in tags and _OTHER_SUBMIT.search(text):
            layer.forms[-1].other = True
        if _NOT_ALLOWED.search(text) and len(text) <= _NOTICE_LENGTH:
            layer.notice = True
        for match in _NOTICE.finditer(text):
            purpose = match["purpose"]
            if _EXTRAS.search(purpose) or _NEGATED.search(text[:match.start()]):
                continue
            if _CONTENT_PURPOSE.search(purpose):
                layer.notice = layer.notice or len(text) <= _NOTICE_LENGTH
                layer.mention = True
            elif not _OTHER_ACTION.search(purpose) and (_CONTINUE.search(purpose) or not match[0].lower().startswith(_VERBS)):
                layer.mention = True  # "you must be logged in", without saying what for

    def _pop_to(self, tag: str) -> None:
        for index in range(len(self.stack) - 1, -1, -1):
            if self.stack[index][0] == tag:
                del self.stack[index:]
                return

    def handle_starttag(self, tag, attrs):
        data = {key: (val or "").lower() for key, val in attrs if key != "value"}
        if tag not in _INLINE:
            self.flush()
        if tag in _CLOSES_ITSELF and self.stack and self.stack[-1][0] == tag:
            self.stack.pop()
        skipped, panel = self._state
        if tag == "input" and not skipped:
            self._input(data, dict(attrs).get("value") or "")
        if tag in _VOID:
            return
        names = f"{data.get('id', '')} {data.get('class', '')}"
        skipped = (skipped or tag in _NEVER or "hidden" in data or "inert" in data or data.get("aria-hidden") == "true"
                   or bool(_HIDDEN_STYLE.search(data.get("style", "")))
                   or (tag not in _ROOTS and bool(_COMMENT_AREA.search(names))))
        if (data.get("role") in {"dialog", "alertdialog"} or data.get("aria-modal") == "true"
                or (tag not in _ROOTS and _PANEL.search(names))):
            panel = _OVERLAY
        elif tag == "header":
            panel = panel or _HEADER
        self.stack.append((tag, skipped, panel))
        if tag == "form" and not skipped:
            self._layer().forms.append(_Form(other=bool(_OTHER_FORM.search(
                f"{names} {data.get('action', '')} {data.get('role', '')} {data.get('name', '')}"))))
        elif tag == "textarea" and not skipped:
            self._layer().forms[-1].other = True

    def _input(self, data: dict[str, str], label: str) -> None:
        if "disabled" in data or "hidden" in data or data.get("type") == "hidden":
            return
        form = self._layer().forms[-1]
        if data.get("type") == "submit" and _OTHER_SUBMIT.search(label):
            form.other = True
        if _OTHER_FORM.search(f"{data.get('name', '')} {data.get('id', '')} {data.get('placeholder', '')}"):
            return
        form.fields.update(data.get("autocomplete", "").split())
        form.fields.add(data.get("type", ""))

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)  # HTML ignores the slash on ordinary tags

    def handle_endtag(self, tag):
        if tag not in _INLINE:
            self.flush()
        if tag == "form" and not self._state[0]:
            self._layer().forms.append(_Form())  # fields after the form belong to no form
        self._pop_to(tag)

    def handle_data(self, data):
        if not self._state[0]:
            self.block.append(data)


def login_evidence(html: str, url: str = "", title: str = "") -> str:
    """Name what makes this page a sign-in step, or "" when an account is optional."""
    if not re.search(rf"<input\b|{_SIGN_IN}|regist|authentication|not allowed|permission", html, re.I):
        return ""
    parser = _LoginEvidence()
    try:
        parser.feed(html)
        parser.close()
        parser.flush()
    except AssertionError:  # HTMLParser can reject malformed declarations.
        return ""
    title = title or parser.title
    titled = (any(_IS_SIGN_IN_TITLE.fullmatch(part) or _SITE_SIGN_IN_TITLE.fullmatch(part) for part in _TITLE_PARTS.split(title))
              or bool(_SIGN_IN_PATH.search(urlsplit(url).path)))
    page, panel = parser.page, parser.panel
    page.context = page.context or bool(_CONTEXT.search(title))
    if page.gated(titled):
        return "notice" if page.notice or page.mention else "form"
    # Little else on the page: the open panel is the page.
    if page.text < _ONLY_A_PANEL:
        panel.context = panel.context or page.context
        panel.forms += page.forms
        if panel.gated(titled):
            return "panel"
    return ""
