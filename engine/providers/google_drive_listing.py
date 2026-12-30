"""Paged, recursive Google Drive folder listing (the caller supplies the I/O)."""
from __future__ import annotations

import json
import re
import time
import urllib.parse
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from ..errors import ProviderMappedError, ProviderUnavailable
from ..models import ResolvedItem

PROVIDER_ID = "google-drive"
PAGE_SIZE = 1000
PAGE_FIELDS = "nextPageToken,files(id,name,mimeType,size,shortcutDetails(targetId,targetMimeType))"

# A plugin worker reply is rejected above 4 MiB and killed after 120 s, so the
# listing has to stop itself first and say so rather than lose everything.
MAX_ENTRIES = 5000
MAX_FOLDERS = 500
MAX_REPLY_BYTES = 3_500_000
MAX_SECONDS = 90.0

_APPS = "application/vnd.google-apps."
_OFFICE = "application/vnd.openxmlformats-officedocument."
FOLDER_MIME = _APPS + "folder"
SHORTCUT_MIME = _APPS + "shortcut"
# native mime -> (docs.google.com path kind, extension, Drive API export mime)
EXPORTS: dict[str, tuple[str, str, str]] = {
    _APPS + "document": ("document", "docx", _OFFICE + "wordprocessingml.document"),
    _APPS + "spreadsheet": ("spreadsheets", "xlsx", _OFFICE + "spreadsheetml.sheet"),
    _APPS + "presentation": ("presentation", "pptx", _OFFICE + "presentationml.presentation"),
    _APPS + "drawing": ("drawings", "png", "image/png"),
}


def record(level: str, message: str, **context: Any) -> None:
    from ..telemetry import telemetry_bus

    telemetry_bus.record(level=level, subsystem="google-drive", message=message, context=context)


def page_url(folder_id: str, page_token: str | None = None, api_key: str | None = None,
             page_size: int = PAGE_SIZE) -> str:
    params = {"q": f"'{folder_id}' in parents and trashed = false", "fields": PAGE_FIELDS, "pageSize": str(page_size)}
    if page_token:
        params["pageToken"] = page_token
    if api_key:
        params["key"] = api_key
    return "https://www.googleapis.com/drive/v3/files?" + urllib.parse.urlencode(params, quote_via=urllib.parse.quote)


def unsupported_reason(mime: str) -> str | None:
    """Why a Google-native type has no downloadable or exportable form, if it has none."""
    if not mime.startswith(_APPS) or mime in EXPORTS or mime in {FOLDER_MIME, SHORTCUT_MIME}:
        return None
    return f"Google {mime[len(_APPS):]} items cannot be downloaded"


def download_url(file_id: str, mime: str = "", authenticated: bool = False) -> str:
    """Direct link for a blob, or the export link for an exportable native document."""
    quoted = urllib.parse.quote(file_id)
    if mime in EXPORTS:
        kind, extension, export_mime = EXPORTS[mime]
        if authenticated:
            export_type = urllib.parse.quote(export_mime, safe="")
            return f"https://www.googleapis.com/drive/v3/files/{quoted}/export?mimeType={export_type}"
        suffix = f"/{extension}" if kind in {"presentation", "drawings"} else f"?format={extension}"
        return f"https://docs.google.com/{kind}/d/{quoted}/export{suffix}"
    if authenticated:
        return f"https://www.googleapis.com/drive/v3/files/{quoted}?alt=media"
    return f"https://drive.usercontent.google.com/download?id={quoted}&export=download&confirm=t"


def native_mime_from_url(url: str, file_id: str) -> str:
    """Native mime implied by a docs.google.com link.

    Uploaded Office files open under the same paths but keep ordinary blob IDs
    (28 or 33 characters); native documents have 44-character IDs.
    """
    if len(file_id) < 40:
        return ""
    path = urllib.parse.urlsplit(url).path
    return next((mime for mime, (kind, _, _) in EXPORTS.items() if f"/{kind}/d/" in path), "")


def export_name(name: str, mime: str) -> str:
    extension = EXPORTS[mime][1] if mime in EXPORTS else ""
    return f"{name}.{extension}" if extension and not name.lower().endswith(f".{extension}") else name


def path_component(name: str) -> str:
    """A Drive title as one file or folder name. Titles may hold `/` and `:`, which must not split it."""
    cleaned = re.sub(r'[\x00-\x1f<>:"/\\|?*]', "_", name).strip(". ")
    if re.fullmatch(r"CON|PRN|AUX|NUL|(?:COM|LPT)[1-9]", cleaned.split(".")[0].strip().upper()):
        cleaned = f"_{cleaned}"
    return cleaned or "file"


def notice(source: str, item_id: str, parent_id: str, text: str, **metadata: Any) -> ResolvedItem:
    """A visible, unselectable tree row explaining what the listing left out."""
    return ResolvedItem(PROVIDER_ID, source, text, text, item_id=item_id,
                        metadata={"type": "unsupported", "unsupported_reason": text, "parent_id": parent_id, **metadata})


@dataclass(slots=True)
class FolderLister:
    source: str
    root_id: str
    fetch_page: Callable[[str, str | None], dict[str, Any]]
    headers: dict[str, str]
    items: list[ResolvedItem] = field(default_factory=list)
    _reply_bytes: int = 0
    _ids: set[str] = field(default_factory=set)
    _paths: set[str] = field(default_factory=set)
    _folders: set[str] = field(default_factory=set)
    _queue: deque[tuple[str, str, str]] = field(default_factory=deque)  # folder id, tree node id, path

    def run(self) -> list[ResolvedItem]:
        """List breadth-first, so a cap costs the deepest entries, never the top level."""
        deadline = time.monotonic() + MAX_SECONDS
        self._folders.add(self.root_id)
        self._queue.append((self.root_id, self.root_id, ""))
        listed_folders = 0
        while self._queue:
            if listed_folders >= MAX_FOLDERS:
                return self._stop("folders", MAX_FOLDERS)
            folder_id, node_id, prefix = self._queue.popleft()
            limit = self._list_one(folder_id, node_id, prefix, deadline)
            if limit:
                return self._stop(*limit)
            listed_folders += 1
        return self.items

    def _list_one(self, folder_id: str, node_id: str, prefix: str, deadline: float) -> tuple[str, float] | None:
        """List every page of one folder; returns the cap that stopped it, if any."""
        token: str | None = None
        used_tokens: set[str] = set()
        while True:
            if time.monotonic() > deadline:
                return "seconds", MAX_SECONDS
            try:
                data = self.fetch_page(folder_id, token)
            except ProviderMappedError as exc:
                if folder_id == self.root_id or exc.category not in {"authentication_required", "not_found"}:
                    raise
                record("WARN", "[DRIVE_FOLDER_UNREADABLE] Subfolder could not be listed",
                       folder_id=folder_id, category=exc.category, status=exc.status_code)
                self.items.append(notice(self.source, f"{node_id}:unreadable", node_id,
                                         "This folder could not be fully listed", listing="unreadable"))
                return None
            for node in data.get("files", []):
                if len(self.items) >= MAX_ENTRIES:
                    return "entries", MAX_ENTRIES
                if not self._add(node, node_id, prefix):
                    return "reply_bytes", MAX_REPLY_BYTES
            token = data.get("nextPageToken")
            if not token:
                return None
            if token in used_tokens:
                raise ProviderUnavailable("Google Drive repeated a listing page; the folder could not be listed in full")
            used_tokens.add(token)

    def _stop(self, limit: str, value: float) -> list[ResolvedItem]:
        listed = len(self.items)
        record("WARN", "[DRIVE_LISTING_TRUNCATED] Folder listing stopped at a safety cap", folder_id=self.root_id,
               limit=limit, value=value, listed=listed, folders_waiting=len(self._queue))
        self.items.append(notice(self.source, f"{self.root_id}:truncated", self.root_id,
                                 f"Listing stopped after {listed} entries. Add subfolders separately for the rest",
                                 listing="truncated", limit=limit))
        return self.items

    def _unique_path(self, prefix: str, name: str, node_id: str) -> tuple[str, str]:
        """Drive allows same-named siblings; a filesystem does not."""
        path = f"{prefix}/{name}".lstrip("/")
        if path.casefold() in self._paths:
            stem, dot, extension = name.rpartition(".")
            name = f"{stem} ({node_id}).{extension}" if dot and stem else f"{name} ({node_id})"
            path = f"{prefix}/{name}".lstrip("/")
        self._paths.add(path.casefold())
        return name, path

    def _add(self, node: dict[str, Any], parent_id: str, prefix: str) -> bool:
        """Append one entry; False when it would overflow the worker reply."""
        node_id = str(node.get("id") or node.get("name") or "node")
        if node_id in self._ids:
            record("INFO", "[DRIVE_ENTRY_REPEATED] Entry already listed", node_id=node_id, parent_id=parent_id)
            return True
        target_id, mime, reason = node_id, str(node.get("mimeType") or ""), None
        if mime == SHORTCUT_MIME:
            shortcut = node.get("shortcutDetails") or {}
            target_id, mime = str(shortcut.get("targetId") or ""), str(shortcut.get("targetMimeType") or "")
            reason = None if target_id else "The shortcut's target is not accessible"
        reason = reason or unsupported_reason(mime)
        kind = "unsupported" if reason else "folder" if mime == FOLDER_MIME else "file"
        name = path_component(export_name(str(node.get("name") or node_id), mime))
        name, path = self._unique_path(prefix, name, node_id)
        metadata: dict[str, Any] = {"type": kind, "mode": "tree", "parent_id": parent_id, "file_id": target_id}
        if reason:
            metadata["unsupported_reason"] = reason
        if mime in EXPORTS:
            metadata["exported_from"] = mime
        item = ResolvedItem(PROVIDER_ID, self.source, name, path, item_id=node_id, metadata=metadata)
        if kind == "file":
            size = str(node.get("size") or "")
            # An export's length is unknown until Google generates it.
            item.size = int(size) if size.isdigit() and mime not in EXPORTS else None
            item.direct_url = download_url(target_id, mime, bool(self.headers))
            item.headers = dict(self.headers)
        self._reply_bytes += len(json.dumps(item.to_dict())) + 2
        if self._reply_bytes > MAX_REPLY_BYTES:
            return False
        self._ids.add(node_id)
        self.items.append(item)
        if reason:
            record("INFO", "[DRIVE_ENTRY_UNSUPPORTED] Entry cannot be downloaded", node_id=node_id, reason=reason)
        elif kind == "folder" and target_id in self._folders:
            record("INFO", "[DRIVE_FOLDER_REPEATED] Folder already listed; not descending again",
                   folder_id=target_id, parent_id=parent_id)
        elif kind == "folder":
            self._folders.add(target_id)
            self._queue.append((target_id, node_id, path))
        return True
