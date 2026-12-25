"""The file name in a Content-Disposition header (RFC 6266 / RFC 8187)."""
from __future__ import annotations

import re
from email.errors import HeaderParseError
from email.header import decode_header, make_header
from urllib.parse import unquote, unquote_to_bytes

# name=value pairs; a quoted value may hold ";" and escaped quotes.
_PARAM = re.compile(r';?\s*([\w!#$&+.^`|~-]+\*?)\s*=\s*("(?:\\.|[^"\\])*"|[^;]*)')


def _unquote(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] == '"':
        # A lone backslash is a Windows path, not an escape.
        return re.sub(r'\\(["\\])', r"\1", value[1:-1])
    return value.strip("\"'")


def _extended(value: str) -> str:
    parts = value.split("'", 2)
    if len(parts) != 3:
        return unquote(value)  # filename*=name.zip: the charset is missing
    raw = unquote_to_bytes(_unquote(parts[2]))
    for charset in (parts[0].strip() or "utf-8", "utf-8", "latin-1"):
        try:
            return raw.decode(charset)
        except (LookupError, UnicodeDecodeError):
            continue
    return raw.decode("utf-8", errors="replace")


def _plain(value: str) -> str:
    if "=?" in value:
        try:
            value = str(make_header(decode_header(value)))
        except (HeaderParseError, LookupError, UnicodeDecodeError):
            pass  # not an encoded word after all: keep the text as sent
    try:
        # HTTP libraries read header bytes as Latin-1; most servers send UTF-8.
        value = value.encode("latin-1").decode("utf-8")
    except (UnicodeEncodeError, UnicodeDecodeError):
        pass  # already text, or really Latin-1
    return unquote(value) if re.search(r"%[0-9a-fA-F]{2}", value) else value


def filename_from_disposition(header: str | None) -> str | None:
    """``filename*`` wins over ``filename``; any folder part is dropped."""
    params = {key.lower(): _unquote(value) for key, value in _PARAM.findall(header or "")}
    for key, read in (("filename*", _extended), ("filename", _plain)):
        if params.get(key):
            name = re.split(r"[\\/]", read(params[key]))[-1].strip()
            if name and name not in {".", ".."}:
                return name
    return None
