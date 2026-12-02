#!/usr/bin/env python3
"""Launch `tauri dev` as a brand-new installation in an isolated temp sandbox.

Creates a fresh temporary directory for:
  - SQLite DB, settings, and app data (MOSSDL_DEV_DATA_DIR / TRANSFER_DATA_DIR)
  - Stealth solver downloads: Node.js driver, Clearcote, Camoufox (MOSSDL_FRESH_SANDBOX_DIR)

Pretends zero prerequisites are installed (ignoring host Node, Clearcote,
Camoufox, caches, and user settings). Downloaded solver binaries are deleted
immediately after verification inside the engine, and the entire temp sandbox
is wiped on exit.
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _resolve_npx() -> str:
    candidates = ("npx.cmd", "npx") if sys.platform == "win32" else ("npx",)
    for name in candidates:
        found = shutil.which(name)
        if found:
            return found
    return candidates[0]


def main() -> int:
    parser = argparse.ArgumentParser(description="Run MossDL dev build in a clean fresh-install sandbox.")
    parser.add_argument("--dry-run", action="store_true", help="Print sandbox env and clean up without launching Tauri.")
    args, extra = parser.parse_known_args()

    sandbox_root = Path(tempfile.mkdtemp(prefix="mossdl-fresh-dev-"))
    data_dir = sandbox_root / "data"
    solvers_dir = sandbox_root / "solvers"
    data_dir.mkdir(parents=True, exist_ok=True)
    solvers_dir.mkdir(parents=True, exist_ok=True)

    env = os.environ.copy()
    for var in ("PLAYWRIGHT_NODEJS_PATH", "CLEARCOTE_DIR", "CAMOUFOX_DIR"):
        env.pop(var, None)
    env["MOSSDL_DEV_DATA_DIR"] = str(data_dir)
    env["TRANSFER_DATA_DIR"] = str(data_dir)
    env["MOSSDL_FRESH_SANDBOX_DIR"] = str(solvers_dir)

    print(f"[fresh-wizard] Sandbox root:  {sandbox_root}")
    print(f"[fresh-wizard] Temp data dir: {data_dir}")
    print(f"[fresh-wizard] Temp solvers:  {solvers_dir}")
    print("[fresh-wizard] Ignoring host Node.js, Clearcote, Camoufox, and existing user settings.")
    print("[fresh-wizard] Temp solver files delete immediately after verification; entire sandbox deletes on exit.")

    cmd = [_resolve_npx(), "tauri", "dev", *extra]
    try:
        if args.dry_run:
            print(f"[fresh-wizard] Dry run command: {' '.join(cmd)}")
            return 0
        proc = subprocess.run(cmd, cwd=str(ROOT), env=env)
        return int(proc.returncode)
    except KeyboardInterrupt:
        return 130
    finally:
        shutil.rmtree(sandbox_root, ignore_errors=True)
        still_exists = sandbox_root.exists()
        status = "removed" if not still_exists else "cleanup pending (files locked)"
        print(f"[fresh-wizard] Sandbox cleanup: {status} ({sandbox_root})")


if __name__ == "__main__":
    raise SystemExit(main())
