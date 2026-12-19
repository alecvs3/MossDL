"""Link wrapper unwrapping, shortcut parsing, and IDM `.ef2` import helpers.

Handles:
- `thunder://`, `flashget://`, and `qqdl://` base64-wrapped links (strictly
  allowing only `http`, `https`, `ftp`, or `magnet` inner targets)
- Windows `.url` (`[InternetShortcut]`) and Linux `.desktop` (`Type=Link`) files
- IDM `.ef2` export blocks, including sanitized `filename:` extraction
"""
from __future__ import annotations

import base64
import binascii
import re
from dataclasses import dataclass
from typing import Iterable
from urllib.parse import urlsplit

_ALLOWED_INNER_SCHEMES = {"http", "https", "ftp", "magnet"}
_URL_IN_TEXT_RE = re.compile(
    r"(?:https?|ftp|thunder|flashget|qqdl)://[^\s<>\"'\)\]]+|magnet:\?[^\s<>\"'\)\]]+",
    re.I,
)
_WINDOWS_RESERVED = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


@dataclass(frozen=True)
class ImportedLink:
    url: str
    filename: str | None = None
    referer: str | None = None
    user_agent: str | None = None
    cookie: str | None = None


def _decode_b64_bytes(token: str) -> bytes | None:
    cleaned = "".join(token.split())
    pad = (-len(cleaned)) % 4
    try:
        return base64.b64decode(cleaned + ("=" * pad), validate=False)
    except (binascii.Error, ValueError):
        return None


def _validate_inner_url(candidate: str) -> str | None:
    text = candidate.strip()
    if not text or any(ord(c) < 32 for c in text):
        return None
    scheme = urlsplit(text).scheme.lower()
    if scheme not in _ALLOWED_INNER_SCHEMES:
        return None
    return text


def unwrap_link(raw_url: str) -> str | None:
    """Unwrap `thunder://`, `flashget://`, or `qqdl://` into a plain allowed URL.

    Plain `http`/`https`/`ftp`/`magnet` URLs are returned stripped. Invalid or
    disallowed inner schemes (e.g., `javascript:`, `file:`) return ``None``.
    """
    text = (raw_url or "").strip()
    if not text:
        return None
    low = text.lower()
    if low.startswith("thunder://"):
        decoded = _decode_b64_bytes(text[10:])
        if not decoded:
            return None
        inner = decoded.decode("utf-8", errors="ignore")
        if inner.startswith("AA") and inner.endswith("ZZ"):
            inner = inner[2:-2]
        return _validate_inner_url(inner)
    if low.startswith("flashget://"):
        payload = text[11:].split("&", 1)[0]
        decoded = _decode_b64_bytes(payload)
        if not decoded:
            return None
        inner = decoded.decode("utf-8", errors="ignore")
        if inner.startswith("[FLASHGET]") and inner.endswith("[FLASHGET]"):
            inner = inner[10:-10]
        return _validate_inner_url(inner)
    if low.startswith("qqdl://"):
        decoded = _decode_b64_bytes(text[7:])
        if not decoded:
            return None
        return _validate_inner_url(decoded.decode("utf-8", errors="ignore"))
    return _validate_inner_url(text)


def sanitize_imported_filename(raw: str | None) -> str | None:
    """Strip directory components, drive letters, illegal Win32 chars, and reserved names."""
    if not raw:
        return None
    leaf = raw.replace("\\", "/").rsplit("/", 1)[-1]
    if ":" in leaf:
        leaf = leaf.rsplit(":", 1)[-1]
    leaf = re.sub(r'[<>:"|?*\x00-\x1f]', "_", leaf).strip().rstrip(". ")
    if not leaf or leaf in {".", ".."}:
        return None
    stem = leaf.split(".", 1)[0].rstrip(" ").upper()
    if stem in _WINDOWS_RESERVED:
        if "." in leaf:
            first, rest = leaf.split(".", 1)
            leaf = f"{first}_.{rest}"
        else:
            leaf = f"{leaf}_"
    return leaf


def parse_shortcut_file_text(text: str) -> str | None:
    """Extract and unwrap the target URL from a `.url` or `.desktop` link file."""
    for line in (text or "").splitlines():
        stripped = line.strip()
        if stripped.lower().startswith("url="):
            return unwrap_link(stripped.split("=", 1)[1])
    return None


def parse_ef2_blocks(text: str) -> list[ImportedLink]:
    """Parse IDM `.ef2` blocks (`< ... >`), keeping sanitized `filename:` hints."""
    entries: list[ImportedLink] = []
    seen: set[str] = set()
    for match in re.finditer(r"<\s*(.*?)\s*>", text or "", re.S):
        lines = [ln.strip() for ln in match.group(1).splitlines() if ln.strip()]
        if not lines:
            continue
        url = unwrap_link(lines[0])
        if not url or url in seen:
            continue
        filename: str | None = None
        referer: str | None = None
        user_agent: str | None = None
        cookie: str | None = None
        for ln in lines[1:]:
            low = ln.lower()
            if low.startswith("filename:"):
                filename = sanitize_imported_filename(ln.split(":", 1)[1].strip())
            elif low.startswith("referer:"):
                referer = ln.split(":", 1)[1].strip() or None
            elif low.startswith("user-agent:"):
                user_agent = ln.split(":", 1)[1].strip() or None
            elif low.startswith("cookie:"):
                cookie = ln.split(":", 1)[1].strip() or None
        seen.add(url)
        entries.append(ImportedLink(url=url, filename=filename, referer=referer, user_agent=user_agent, cookie=cookie))
    return entries


def extract_links_from_text(text: str, *, existing_urls: Iterable[str] = ()) -> list[str]:
    """Extract, unwrap, validate, and deduplicate download links from clipboard/text."""
    known = {u.strip() for u in existing_urls if u}
    out: list[str] = []
    for match in _URL_IN_TEXT_RE.finditer(text or ""):
        token = match.group(0).rstrip(".,;:!?")
        unwrapped = unwrap_link(token)
        if unwrapped and unwrapped not in known:
            known.add(unwrapped)
            out.append(unwrapped)
    return out
