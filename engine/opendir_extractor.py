"""Open-Directory HTML (`Index of /`) and S3/MinIO/GCS XML bucket parser.

Zero external dependencies: uses stdlib `xml.etree.ElementTree` and `html.parser`
to convert Apache/Nginx/Caddy/rclone autoindex pages and S3 `<ListBucketResult>`
buckets into `ProviderTreeItem` hierarchies + `ResolvedItem` lists.
"""
from __future__ import annotations

import logging
import re
import urllib.parse
import xml.etree.ElementTree as ET
from html.parser import HTMLParser
from typing import Any

from .models import ResolvedItem

logger = logging.getLogger(__name__)

_S3_PREFIX_RE = re.compile(rb"<\s*ListBucketResult\b", re.I)
_INDEX_TITLE_RE = re.compile(rb"<(?:title|h1)[^>]*>\s*(?:Index of|Directory listing for)\s+([^<]+)", re.I)


def is_s3_bucket_xml(body_prefix: bytes) -> bool:
    return bool(_S3_PREFIX_RE.search(body_prefix[:4096]))


def is_open_directory_html(body_prefix: bytes) -> bool:
    return bool(_INDEX_TITLE_RE.search(body_prefix[:8192]))


def parse_s3_bucket_xml(xml_bytes: bytes, source_url: str, *, max_items: int = 500) -> dict[str, Any] | None:
    """Parse an S3 / MinIO / GCS `<ListBucketResult>` XML response into a folder tree."""
    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError:
        return None
    if root.tag.rsplit("}", 1)[-1] != "ListBucketResult":
        return None

    bucket_name = ""
    for child in root:
        if child.tag.rsplit("}", 1)[-1] == "Name" and child.text:
            bucket_name = child.text.strip()
            break

    base = source_url.split("?", 1)[0].rstrip("/") + "/"
    root_label = bucket_name or urllib.parse.urlsplit(source_url).hostname or "S3 Bucket"
    root_id = "s3-root"
    tree_items: list[dict[str, Any]] = [{
        "item_id": root_id,
        "display_name": root_label,
        "relative_path": root_label,
        "size": None,
        "metadata": {"type": "folder", "node": root_id, "extractor": "s3"},
    }]
    folder_ids: dict[str, str] = {"": root_id}
    resolved: list[ResolvedItem] = []

    def _ensure_folder(rel_dir: str) -> str:
        if rel_dir in folder_ids:
            return folder_ids[rel_dir]
        parent_dir = rel_dir.rsplit("/", 1)[0] if "/" in rel_dir else ""
        parent_id = _ensure_folder(parent_dir)
        fid = f"s3-dir-{len(folder_ids)}"
        folder_ids[rel_dir] = fid
        tree_items.append({
            "item_id": fid,
            "display_name": rel_dir.rsplit("/", 1)[-1],
            "relative_path": f"{root_label}/{rel_dir}",
            "size": None,
            "metadata": {"type": "folder", "node": fid, "parent_id": parent_id, "extractor": "s3"},
        })
        return fid

    count = 0
    for elem in root:
        if elem.tag.rsplit("}", 1)[-1] != "Contents":
            continue
        key = ""
        size: int | None = None
        for sub in elem:
            name = sub.tag.rsplit("}", 1)[-1]
            if name == "Key" and sub.text:
                key = sub.text.strip()
            elif name == "Size" and sub.text and sub.text.strip().isdigit():
                size = int(sub.text.strip())
        if not key or key.endswith("/"):
            continue
        count += 1
        if count > max_items:
            break
        parts = key.strip("/").split("/")
        leaf = parts[-1]
        rel_dir = "/".join(parts[:-1])
        parent_id = _ensure_folder(rel_dir)
        direct_url = urllib.parse.urljoin(base, urllib.parse.quote(key.lstrip("/"), safe="/"))
        item_id = f"s3-{count}"
        tree_items.append({
            "item_id": item_id,
            "display_name": leaf,
            "relative_path": f"{root_label}/{key.lstrip('/')}",
            "size": size,
            "source_url": direct_url,
            "metadata": {
                "type": "file",
                "node": item_id,
                "parent_id": parent_id,
                "source_url": direct_url,
                "direct_url": direct_url,
            },
        })
        resolved.append(ResolvedItem(
            provider="opendir",
            source_url=source_url,
            display_name=leaf,
            direct_url=direct_url,
            size=size,
            relative_path=f"{root_label}/{rel_dir}".rstrip("/"),
            item_id=item_id,
            metadata={"extractor": "s3", "key": key},
        ))

    if not resolved:
        return None
    return {
        "kind": "s3",
        "source_url": source_url,
        "title": root_label,
        "count": len(resolved),
        "tree_items": tree_items,
        "resolved_items": resolved,
    }


class _AnchorParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.links: list[tuple[str, str]] = []
        self._href: str | None = None
        self._text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() == "a":
            for k, v in attrs:
                if k.lower() == "href" and v:
                    self._href = v.strip()
                    self._text = []
                    break

    def handle_data(self, data: str) -> None:
        if self._href is not None:
            self._text.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "a" and self._href is not None:
            self.links.append((self._href, "".join(self._text).strip()))
            self._href = None
            self._text = []


def parse_open_directory_html(html_bytes: bytes, source_url: str, *, max_items: int = 500) -> dict[str, Any] | None:
    """Parse an Apache / Nginx / Caddy / Python `Index of /` autoindex page."""
    if not is_open_directory_html(html_bytes):
        return None
    text = html_bytes.decode("utf-8", errors="replace")
    parser = _AnchorParser()
    parser.feed(text)

    title_match = _INDEX_TITLE_RE.search(html_bytes[:8192])
    dir_title = title_match.group(1).decode("utf-8", errors="replace").strip() if title_match else "/"
    host = urllib.parse.urlsplit(source_url).hostname or "directory"
    root_label = f"{host}{dir_title}" if dir_title.startswith("/") else f"{host}/{dir_title}"
    root_id = "opendir-root"

    tree_items: list[dict[str, Any]] = [{
        "item_id": root_id,
        "display_name": root_label,
        "relative_path": root_label,
        "size": None,
        "metadata": {"type": "folder", "node": root_id, "extractor": "opendir"},
    }]
    resolved: list[ResolvedItem] = []
    seen: set[str] = set()
    base = source_url if source_url.endswith("/") else source_url + "/"

    for href, label in parser.links:
        if not href or href.startswith(("?", "#", "mailto:", "javascript:")):
            continue
        if href in ("../", "./", "/") or label.lower() in {"parent directory", "..", "name", "last modified", "size", "description"}:
            continue
        full_url = urllib.parse.urljoin(base, href)
        if full_url in seen or full_url.rstrip("/") == source_url.rstrip("/"):
            continue
        # Skip sub-directory links in flat first-level listing (only downloadable files)
        if href.endswith("/"):
            continue
        seen.add(full_url)
        leaf = urllib.parse.unquote(urllib.parse.urlsplit(full_url).path.rsplit("/", 1)[-1] or label)
        if not leaf:
            continue
        idx = len(resolved) + 1
        if idx > max_items:
            break
        item_id = f"opendir-{idx}"
        tree_items.append({
            "item_id": item_id,
            "display_name": leaf,
            "relative_path": f"{root_label.strip('/')}/{leaf}",
            "size": None,
            "source_url": full_url,
            "metadata": {
                "type": "file",
                "node": item_id,
                "parent_id": root_id,
                "source_url": full_url,
                "direct_url": full_url,
            },
        })
        resolved.append(ResolvedItem(
            provider="opendir",
            source_url=source_url,
            display_name=leaf,
            direct_url=full_url,
            relative_path=host,
            item_id=item_id,
            metadata={"extractor": "opendir"},
        ))

    if not resolved:
        return None
    return {
        "kind": "opendir",
        "source_url": source_url,
        "title": root_label,
        "count": len(resolved),
        "tree_items": tree_items,
        "resolved_items": resolved,
    }
