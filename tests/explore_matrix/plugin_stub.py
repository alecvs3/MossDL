"""Writes a test-only site plugin into the case's temporary directory."""
from __future__ import annotations

import json
from pathlib import Path

_HOOKS = '''
import json
from urllib.parse import quote, urlsplit
from engine import route_http

MODE = "{mode}"

def resolve(params):
    url = params.get("url") or params["item"]["source_url"]
    parts = urlsplit(url)
    api = f"http://{{parts.netloc}}/api/plugin?mode={{MODE}}&path={{quote(parts.path)}}"
    with route_http.urlopen(api, timeout=8) as response:
        found = json.load(response)
    return [{{"provider": "matrixsite", "source_url": url, "display_name": found["name"],
             "size": found["size"], "direct_url": found["url"]}}]

def refresh(params):
    return resolve(params)
'''


def write_plugin(root: Path, mode: str) -> Path:
    """`mode`: works, fails, takeover (claims only the intermediate /m/ page),
    fails_midway (claims it and fails) or fails_later (works once, then fails)."""
    directory = root / "matrixsite"
    directory.mkdir(parents=True)
    manifest = {
        "schema_version": 2, "id": "matrixsite", "version": "1.0.0", "implementation": "python",
        "display_name": "Matrix test site", "roles": ["resolver"], "hosts": ["127.0.0.1"],
        "match": {"schemes": ["http"], "path_regex": "^/m/" if mode in ("takeover", "fails_midway") else "^/(p|m)/"},
        "capabilities": {"http": True, "ranges": True, "refresh": True},
        "limits": {"max_concurrent_items": 1, "requests_per_second": 8},
        "permissions": {"hosts": ["127.0.0.1"], "secrets": []},
        "hooks": {"resolve": "resolve", "refresh": "refresh"},
    }
    (directory / "manifest.jsonc").write_text(json.dumps(manifest), encoding="utf-8")
    (directory / "hooks.py").write_text(_HOOKS.format(mode=mode), encoding="utf-8")
    return root
