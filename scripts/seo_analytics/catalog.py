"""Extract comparison pages, host guides, release metadata, and hoster demand."""

from __future__ import annotations

import json
from pathlib import Path
import re
from typing import Any

from . import WEBSITE_DIR


def _read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8") if path.exists() else ""


def parse_latest_release(website_dir: Path = WEBSITE_DIR) -> dict[str, Any]:
    """Read latest release tag and normalized version from release.json."""
    release_path = website_dir / "src" / "generated" / "release.json"
    if not release_path.exists():
        return {"tag": "", "version": "", "released_at": "", "asset_name": ""}
    try:
        raw = json.loads(release_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"tag": "", "version": "", "released_at": "", "asset_name": ""}
    tag = str(raw.get("tag", "") or "")
    version = tag.lstrip("v")
    asset = raw.get("asset") or {}
    return {
        "tag": tag,
        "version": version,
        "released_at": str(raw.get("releasedAt", "") or ""),
        "asset_name": str(asset.get("name", "") or ""),
    }


def parse_comparisons(website_dir: Path = WEBSITE_DIR) -> list[dict[str, Any]]:
    """Extract /compare/ hub plus all /*-alternative/ entries from comparisons.ts."""
    text = _read_text(website_dir / "src" / "data" / "comparisons.ts")
    pages: list[dict[str, Any]] = [
        {
            "slug": "compare",
            "id": "compare-hub",
            "name": "Compare Download Managers (Hub)",
            "short_name": "Compare Hub",
            "path": "/compare/",
            "page_group": "compare",
            "is_hub": True,
        }
    ]
    pattern = re.compile(
        r"slug:\s*'(?P<slug>[^']+)'\s*,\s*"
        r"id:\s*'(?P<id>[^']+)'\s*,\s*"
        r"name:\s*'(?P<name>[^']+)'\s*,\s*"
        r"shortName:\s*'(?P<short>[^']+)'",
        re.MULTILINE,
    )
    for match in pattern.finditer(text):
        slug = match.group("slug")
        pages.append(
            {
                "slug": slug,
                "id": match.group("id"),
                "name": match.group("name"),
                "short_name": match.group("short"),
                "path": f"/{slug}/",
                "page_group": "compare",
                "is_hub": False,
            }
        )
    return pages


def parse_hosts(website_dir: Path = WEBSITE_DIR) -> list[dict[str, Any]]:
    """Extract /guides/ hub plus all host guide entries from hosts.ts."""
    text = _read_text(website_dir / "src" / "data" / "hosts.ts")
    default_on_m = re.search(r"export\s+const\s+CHECKED_ON\s*=\s*'([^']+)'", text)
    default_ver_m = re.search(r"export\s+const\s+CHECKED_VERSION\s*=\s*'([^']+)'", text)
    default_on = default_on_m.group(1) if default_on_m else ""
    default_ver = default_ver_m.group(1) if default_ver_m else ""

    pages: list[dict[str, Any]] = [
        {
            "slug": "guides",
            "name": "Host Guides Index",
            "group": "Index",
            "path": "/guides/",
            "page_group": "guides_index",
            "checked_on": default_on,
            "checked_version": "",
            "is_hub": True,
        }
    ]

    entry_pattern = re.compile(
        r"slug:\s*'(?P<slug>[^']+)'\s*,\s*"
        r"name:\s*'(?P<name>[^']+)'\s*,\s*"
        r"group:\s*'(?P<group>[^']+)'",
        re.MULTILINE,
    )
    matches = list(entry_pattern.finditer(text))
    for idx, match in enumerate(matches):
        start = match.start()
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(text)
        block = text[start:end]
        on_m = re.search(r"checkedOn:\s*'([^']+)'", block)
        ver_m = re.search(r"checkedVersion:\s*'([^']+)'", block)
        slug = match.group("slug")
        pages.append(
            {
                "slug": slug,
                "name": match.group("name"),
                "group": match.group("group"),
                "path": f"/guides/{slug}/",
                "page_group": "host_guide",
                "checked_on": on_m.group(1) if on_m else default_on,
                "checked_version": ver_m.group(1) if ver_m else default_ver,
                "is_hub": False,
            }
        )
    return pages


def parse_missing_hoster_demand(website_dir: Path = WEBSITE_DIR) -> list[dict[str, Any]]:
    """Parse high-demand missing host guides from planning/SEO_HOSTER_DEMAND.md."""
    text = _read_text(website_dir / "planning" / "SEO_HOSTER_DEMAND.md")
    if not text:
        return []
    missing: list[dict[str, Any]] = []
    # Parse Section 3 roadmap table: | **P0** | **TeraBox** | **120.5** ... | status | terms | note |
    row_re = re.compile(
        r"^\|\s*\*\*(P\d+)\*\*\s*\|\s*\*\*([^|*]+)\*\*\s*\|\s*\*\*([0-9.]+)\*\*[^|]*\|\s*([^|]+)\|\s*([^|]+)\|\s*([^|]+)\|",
        re.MULTILINE,
    )
    for m in row_re.finditer(text):
        missing.append(
            {
                "priority": m.group(1).strip(),
                "name": m.group(2).strip(),
                "score": float(m.group(3)),
                "status": m.group(4).replace("**", "").strip(),
                "terms": m.group(5).replace("`", "").strip(),
                "note": m.group(6).replace("**", "").strip(),
            }
        )
    return missing


def load_catalog(website_dir: Path = WEBSITE_DIR) -> dict[str, Any]:
    """Load complete website page catalog and release metadata."""
    hosts = parse_hosts(website_dir)
    published = {
        re.sub(r"[^a-z0-9]+", "", str(h.get(field, "")).lower())
        for h in hosts
        for field in ("slug", "name")
        if h.get(field)
    }
    missing = [
        item
        for item in parse_missing_hoster_demand(website_dir)
        if re.sub(r"[^a-z0-9]+", "", item["name"].lower()) not in published
    ]
    return {
        "latest_release": parse_latest_release(website_dir),
        "comparisons": parse_comparisons(website_dir),
        "hosts": hosts,
        "missing_hosters": missing,
    }
