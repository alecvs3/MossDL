"""Visible-text-only archive password hint extraction and source-origin normalization.

Never logs candidate values. Skips scripts, styles, comments, and hidden DOM subtrees.
"""
from __future__ import annotations

import re
from html.parser import HTMLParser
from urllib.parse import urlsplit

MAX_PASSWORD_HINTS = 5
MAX_PASSWORD_LEN = 128

_SKIP_TAGS = frozenset({"script", "style", "noscript", "template", "svg", "head"})
_HIDDEN_STYLE_RE = re.compile(
    r"(?:^|;)\s*(?:display\s*:\s*none|visibility\s*:\s*hidden|opacity\s*:\s*0(?:\.0+)?(?:\s*!important)?\s*(?:;|$))",
    re.I,
)
_BLOCK_TAGS = frozenset({
    "p", "div", "li", "br", "tr", "td", "th", "h1", "h2", "h3", "h4", "h5", "h6",
    "section", "article", "header", "footer", "blockquote", "pre",
})
_LABELS = (
    r"archive\s+password", r"unzip\s+password", r"rar\s+password", r"extract\s+password",
    r"password", r"passwort", r"kennwort", r"mot\s+de\s+passe", r"contrase(?:ñ|n)a",
    r"clave", r"senha", r"wachtwoord", r"has(?:ł|l)o", r"(?:ş|s)ifre", r"parola",
    r"пароль", r"解压密码", r"解壓密碼", r"密码", r"密碼", r"解凍パス", r"パスワード",
    r"비밀번호", r"암호", r"pwd", r"pass", r"pw", r"mdp",
)
_HINT_RE = re.compile(
    r"(?<![\w])(?:" + "|".join(_LABELS) + r")\s*(?:[:=：]|[-—–]|\bis\b)\s*([^\r\n]{1,160})",
    re.I,
)
_PLACEHOLDERS = frozenset({
    "none", "no", "no password", "n/a", "na", "free", "yes", "here", "click",
    "click here", "login", "log in", "register", "sign up", "required", "protected",
    "encrypted", "unknown", "hidden", "see below", "below", "above", "link",
    "not required", "without password", "no pass", "nil", "null", "-", "—",
})
_TRAILING_LABEL_RE = re.compile(
    r"\s+(?:link|mirror|download|size|file|version|notes?|source|updated|status|how|please|note)\b.*$",
    re.I,
)
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")


def normalize_source_origin(url: str | None) -> str | None:
    """Return canonical ``scheme://host[:port]`` for http(s) URLs, stripping default ports."""
    if not url or not isinstance(url, str):
        return None
    try:
        parsed = urlsplit(url.strip())
    except ValueError:
        return None
    scheme = (parsed.scheme or "").lower()
    if scheme not in {"http", "https"} or not parsed.hostname:
        return None
    host = parsed.hostname.lower().rstrip(".")
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    try:
        port = parsed.port
    except ValueError:
        return None
    if port and not ((scheme == "http" and port == 80) or (scheme == "https" and port == 443)):
        return f"{scheme}://{host}:{port}"
    return f"{scheme}://{host}"


class _VisibleTextParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._skip_depth = 0
        self._chunks: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if self._skip_depth > 0:
            if t not in {"br", "hr", "img", "input", "meta", "link"}:
                self._skip_depth += 1
            return
        if t in _SKIP_TAGS:
            self._skip_depth = 1
            return
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        if (
            "hidden" in attr_map
            or attr_map.get("aria-hidden", "").strip().lower() == "true"
            or "inert" in attr_map
            or _HIDDEN_STYLE_RE.search(attr_map.get("style", ""))
        ):
            if t not in {"br", "hr", "img", "input", "meta", "link"}:
                self._skip_depth = 1
            return
        if t in _BLOCK_TAGS:
            self._chunks.append("\n")

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if self._skip_depth > 0:
            self._skip_depth -= 1
            return
        if t in _BLOCK_TAGS:
            self._chunks.append("\n")

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if self._skip_depth == 0 and tag.lower() in _BLOCK_TAGS:
            self._chunks.append("\n")

    def handle_data(self, data: str) -> None:
        if self._skip_depth == 0 and data:
            self._chunks.append(data)

    def visible_text(self) -> str:
        return "".join(self._chunks)


def sanitize_candidate(raw: str, *, max_len: int = MAX_PASSWORD_LEN) -> str | None:
    """Normalize a scraped candidate string and reject empty, control, or placeholder values."""
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text or _CONTROL_RE.search(text):
        return None
    text = _TRAILING_LABEL_RE.sub("", text).strip()
    # Strip balanced surrounding quotes/brackets, keeping interior punctuation & dots intact.
    for left, right in (('"', '"'), ("'", "'"), ("`", "`"), ("(", ")"), ("[", "]")):
        if len(text) >= 2 and text.startswith(left) and text.endswith(right):
            text = text[1:-1].strip()
    text = text.rstrip(",;!?")
    # Strip a lone trailing period only if it looks like sentence prose (contains spaces).
    if " " in text and text.endswith("."):
        text = text[:-1].rstrip()
    if not text or len(text) > max_len:
        return None
    if text.lower() in _PLACEHOLDERS:
        return None
    # Reject query-token URLs that are almost certainly leaked page links, not archive passwords.
    if ("?" in text and ("http://" in text.lower() or "https://" in text.lower())):
        return None
    # Reject long multi-word prose sentences (>4 spaces).
    if text.count(" ") > 4:
        return None
    return text


def extract_password_hints(
    html: str,
    *,
    max_candidates: int = MAX_PASSWORD_HINTS,
    max_len: int = MAX_PASSWORD_LEN,
) -> list[str]:
    """Extract up to ``max_candidates`` unique archive-password hints from visible HTML text."""
    if not html or not isinstance(html, str):
        return []
    parser = _VisibleTextParser()
    parser.feed(html)
    parser.close()
    text = parser.visible_text()
    seen: set[str] = set()
    out: list[str] = []
    for match in _HINT_RE.finditer(text):
        candidate = sanitize_candidate(match.group(1), max_len=max_len)
        if not candidate or candidate in seen:
            continue
        seen.add(candidate)
        out.append(candidate)
        if len(out) >= max_candidates:
            break
    return out
