"""Remove cookies, tokens, passwords and addresses from a copied trace. Links keep their shape for the ranking."""
from __future__ import annotations

import re
from typing import Any

GONE = "REDACTED"
_SECRET = r"(?:cookie|token|authori[sz]ation|secret|passw(?:or)?d|api[_-]?key|session[_-]?(?:id|key)|csrf|xsrf|nonce|credential)"
_KEY = re.compile(_SECRET, re.I)
_PARAM = re.compile(
    r"([?&;](?:[\w-]*(?:token|secret|passw(?:or)?d|signature|session|nonce|csrf)[\w-]*|"
    r"auth|sig|key|apikey|api_key|sid|pass|hash)=)[^&#\"'<>\s\\]+", re.I)
_PATTERNS = (
    (re.compile(r"(\b(?:Set-)?Cookie:\s*)[^\r\n<\"']+", re.I), r"\1" + GONE),
    (re.compile(r"(\b(?:Bearer|Basic)\s+)[A-Za-z0-9._~+/=-]{12,}"), r"\1" + GONE),
    (re.compile(r"\beyJ[\w-]{5,}\.[\w-]{5,}\.[\w-]*"), GONE),
    (re.compile(r"(document\.cookie\s*=\s*)([\"'`])(?:(?!\2).)*\2"), r"\1\2" + GONE + r"\2"),
    (re.compile(r"(\b[a-z][\w+.-]*://)[^/\s\"'<>@]+:[^/\s\"'<>@]+@", re.I), r"\1"),
    # "csrfToken": "...", nonce = '...', data-token="..."
    (re.compile(r"([\w-]*" + _SECRET + r"[\w-]*[\"']?\s*[:=]\s*)([\"'])(?:(?!\2)[^\\\r\n]){4,}\2", re.I),
     r"\1\2" + GONE + r"\2"),
    (re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)*\.[a-z]{2,}(?![\w/])", re.I), GONE),
)
_TAG = re.compile(r"<(?:input|meta)\b[^>]*>", re.I)
_VALUE = re.compile(r"(\b(?:value|content)\s*=\s*)(\"[^\"]*\"|'[^']*'|[^\s>]+)", re.I)


def _tag(match: re.Match) -> str:
    tag = match.group(0)
    named = " ".join(re.findall(r"\b(?:name|id|property|http-equiv)\s*=\s*[\"']?([^\"'\s>]+)", tag, re.I))
    if _KEY.search(named) or re.search(r"type\s*=\s*[\"']?(?:hidden|password|email)\b", tag, re.I):
        return _VALUE.sub(r'\1"' + GONE + '"', tag)
    return tag


def scrub_text(text: str) -> str:
    text = _PARAM.sub(r"\1" + GONE, text)
    for pattern, replacement in _PATTERNS:
        text = pattern.sub(replacement, text)
    return text


def scrub_html(html: str) -> str:
    return scrub_text(_TAG.sub(_tag, html))


def scrub_json(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: scrub_json(item) for key, item in value.items() if not _KEY.search(str(key))}
    if isinstance(value, list):
        return [scrub_json(item) for item in value]
    return scrub_html(value) if isinstance(value, str) else value
