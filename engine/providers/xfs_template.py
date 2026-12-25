"""Shared XFileSharing Pro (XFS) backend template helpers.

Dozens of file hosters (DDownload, FileKeeper, KatFile, Uploady, HexLoad,
UserDrive, DevUploads, etc.) run the same XFS form flow (`name="F1"`,
`op=download1|download2`, hidden `id`/`rand`, countdown span, optional
Cloudflare Turnstile). Keeping the form/state parsing in one module avoids
duplicating regexes across plugins and lets GenericProvider recognize XFS
pages on unknown domains cleanly instead of saving HTML as a file.
"""
from __future__ import annotations

import html
import re
from dataclasses import dataclass
from typing import Any

from ..telemetry import telemetry_bus

XFS_FORM_RE = re.compile(r"""<form\b[^>]*\bname=["']F1["'].*?</form>""", re.I | re.S)
XFS_HIDDEN_RE = re.compile(r"""<input\b[^>]*type=["']hidden["'][^>]*>""", re.I)
_ATTR_NAME_RE = re.compile(r"""\bname=["']([^"']+)["']""", re.I)
_ATTR_VAL_RE = re.compile(r"""\bvalue=["']([^"']*)["']""", re.I)
XFS_TURNSTILE_RE = re.compile(r"""class=["'][^"']*cf-turnstile[^"']*["'][^>]*data-sitekey=["']([^"']+)""", re.I)
XFS_COUNTDOWN_RE = re.compile(r"""<[^>]*(?:class|id)=["'][^"']*countdown[^"']*["'][^>]*>\s*(\d{1,3})\s*<""", re.I)
XFS_GONE_RE = re.compile(r"File Not Found|no longer available|File was deleted|has been removed", re.I)


@dataclass(frozen=True)
class XfsFormInfo:
    fields: dict[str, str]
    turnstile_site_key: str | None
    countdown_seconds: int | None
    op: str


def parse_xfs_form(text: str) -> XfsFormInfo | None:
    """Parse an XFileSharing Pro `F1` form from HTML, or return None if absent."""
    match = XFS_FORM_RE.search(text or "")
    if not match:
        return None
    block = match.group(0)
    fields: dict[str, str] = {}
    for tag in XFS_HIDDEN_RE.findall(block):
        nm = _ATTR_NAME_RE.search(tag)
        if not nm:
            continue
        vm = _ATTR_VAL_RE.search(tag)
        fields[nm.group(1)] = html.unescape(vm.group(1)) if vm else ""
    op = str(fields.get("op") or "").lower()
    if not (op in {"download1", "download2"} or fields.get("rand") or fields.get("id")):
        return None
    sk = XFS_TURNSTILE_RE.search(block)
    cd = XFS_COUNTDOWN_RE.search(block)
    return XfsFormInfo(
        fields=fields,
        turnstile_site_key=sk.group(1) if sk else None,
        countdown_seconds=int(cd.group(1)) if cd else None,
        op=op,
    )


def detect_xfs_page(url: str, html_text: str) -> XfsFormInfo | None:
    """Detect an XFileSharing Pro download page on an arbitrary host and log structured telemetry."""
    info = parse_xfs_form(html_text)
    if info is None:
        return None
    telemetry_bus.record(
        level="INFO",
        subsystem="engine:providers",
        tier="engine",
        message=f"[TEMPLATE_MATCHED] xfilesharing form detected on {url[:120]}",
        context={
            "template": "xfilesharing",
            "url": url[:160],
            "op": info.op,
            "has_turnstile": bool(info.turnstile_site_key),
            "countdown_seconds": info.countdown_seconds,
        },
    )
    return info


def xfs_is_gone(html_text: str) -> bool:
    return bool(not XFS_FORM_RE.search(html_text or "") and XFS_GONE_RE.search(html_text or ""))
