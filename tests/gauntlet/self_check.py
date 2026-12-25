"""Csmith-style Generator Self-Check for blind-authored gauntlet worlds.

Proves every world's `entry_url` is alive and `direct_download` is genuinely fetchable
with a dumb stdlib client and produces exact `expected_files` SHA-256s before MossDL runs.
"""

from __future__ import annotations

import argparse
import importlib.util
import io
import json
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from typing import Any

from tests.gauntlet.contract import WorldManifest, sha256_file, verify_expected_tree


def load_world_module(world_path: Path) -> Any:
    script = world_path / "world.py" if world_path.is_dir() else world_path
    spec = importlib.util.spec_from_file_location(f"blind_world_{script.parent.name}", script)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Cannot load world module from {script}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _fetch_with_naive_retry(url: str, headers: dict[str, str], cookies: dict[str, str], timeout: float = 15.0) -> bytes:
    req_hdrs = {"User-Agent": "MossDL-SelfCheck/1.0", **headers}
    if cookies:
        cookie_str = "; ".join(f"{k}={v}" for k, v in cookies.items())
        req_hdrs["Cookie"] = f"{req_hdrs['Cookie']}; {cookie_str}" if "Cookie" in req_hdrs else cookie_str
    last_err: Exception | None = None
    for attempt in range(1, 6):
        req = urllib.request.Request(url, headers=req_hdrs, method="GET")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = resp.read()
                cl = resp.headers.get("Content-Length")
                if cl and cl.isdigit() and len(data) < int(cl):
                    raise IOError(f"truncated body {len(data)} < {cl}")
                return data
        except urllib.error.HTTPError as exc:
            last_err = exc
            if exc.code in (429, 502, 503, 504):
                ra = exc.headers.get("Retry-After")
                time.sleep(min(3.0, float(ra) if ra and ra.replace(".", "", 1).isdigit() else 0.5 * attempt))
                continue
            raise
        except Exception as exc:
            last_err = exc
            time.sleep(0.3 * attempt)
    raise RuntimeError(f"Reference client failed fetching {url}: {last_err}")


def self_check_world(world_path: Path, *, seed: int = 1) -> dict[str, Any]:
    mod = load_world_module(world_path)
    t0 = time.monotonic()
    handle = mod.create_world(seed=seed)
    issues: list[str] = []
    manifest_dict: dict[str, Any] = {}
    try:
        manifest = WorldManifest.from_dict(handle.manifest)
        manifest_dict = handle.manifest
        # 1. Verify entry_url responds 200.
        try:
            with urllib.request.urlopen(urllib.request.Request(manifest.entry_url, headers={"User-Agent": "MossDL-SelfCheck/1.0"}), timeout=10.0) as r:
                body = r.read()
                if r.status >= 400 or not body:
                    issues.append(f"entry_url bad status={r.status} len={len(body)}")
        except Exception as exc:
            issues.append(f"entry_url unreachable: {exc}")

        # 2. If expected_outcome == complete, prove direct_download yields exact expected_files.
        if manifest.expected_outcome == "complete":
            dd = manifest.direct_download
            urls = list(dd.get("urls") or [])
            if not urls and dd.get("url"):
                urls = [str(dd["url"])]
            headers = dict(dd.get("headers") or {})
            cookies = dict(dd.get("cookies") or {})
            if not urls:
                issues.append("direct_download missing url/urls")
            else:
                with tempfile.TemporaryDirectory(prefix="mossdl_selfcheck_") as td:
                    out_dir = Path(td)
                    raw_blobs: list[bytes] = []
                    for idx, u in enumerate(urls):
                        blob = _fetch_with_naive_retry(u, headers, cookies)
                        raw_blobs.append(blob)
                        if not manifest.auto_extract:
                            fname = dd.get("filename") or (list(manifest.expected_files.keys())[idx] if idx < len(manifest.expected_files) else f"file_{idx}.bin")
                            target = out_dir / fname
                            target.parent.mkdir(parents=True, exist_ok=True)
                            target.write_bytes(blob)
                    if manifest.auto_extract:
                        combined = b"".join(raw_blobs)
                        try:
                            with zipfile.ZipFile(io.BytesIO(combined)) as zf:
                                zf.extractall(out_dir)
                        except zipfile.BadZipFile as exc:
                            issues.append(f"auto_extract archive invalid zip: {exc}")
                    if not issues:
                        issues.extend(verify_expected_tree(out_dir, manifest.expected_files, auto_extract=manifest.auto_extract))
    finally:
        handle.close()

    return {
        "world_id": manifest_dict.get("world_id", world_path.name),
        "path": str(world_path),
        "ok": not issues,
        "elapsed_s": round(time.monotonic() - t0, 2),
        "issues": issues,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Verify blind-authored gauntlet worlds against reference client.")
    parser.add_argument("paths", nargs="+", help="World directories or parent folder containing world.py modules.")
    parser.add_argument("--seed", type=int, default=1)
    args = parser.parse_args(argv)

    targets: list[Path] = []
    for raw in args.paths:
        p = Path(raw)
        if (p / "world.py").is_file() or p.name == "world.py":
            targets.append(p)
        elif p.is_dir():
            targets.extend(sorted(w.parent for w in p.rglob("world.py")))

    failed = 0
    for t in targets:
        res = self_check_world(t, seed=args.seed)
        status = "PASS" if res["ok"] else "FAIL"
        print(f"[{status}] {res['world_id']} ({res['elapsed_s']}s)" + (f" -> {res['issues']}" if res["issues"] else ""))
        if not res["ok"]:
            failed += 1
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
