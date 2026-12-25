"""Downloadable files with unique, reproducible bytes, and their manifest."""
from __future__ import annotations

import hashlib
import random

WANTED = "Widget-2.4.0-win-x64.exe"

# (name, version, system, type). The first entry is the file a Windows x64 user
# wants from this page; every other one is wrong, however close it looks.
_CATALOG = [
    (WANTED, "2.4.0", "windows-x64", "installer"),
    ("Widget-2.4.0-win-arm64.exe", "2.4.0", "windows-arm64", "installer"),
    ("Widget-2.4.0-win-x86.exe", "2.4.0", "windows-x86", "installer"),
    ("Widget-2.4.0-macos-arm64.dmg", "2.4.0", "macos-arm64", "disk image"),
    ("Widget-2.4.0-linux-x64.appimage", "2.4.0", "linux-x64", "appimage"),
    ("Widget-2.3.9-win-x64.exe", "2.3.9", "windows-x64", "installer"),
    ("Setup.exe", "", "windows-x64", "advertisement"),
    ("Widget-2.4.0.sha256", "2.4.0", "any", "checksums"),
]
NEAR_IDENTICAL = [row[0] for row in _CATALOG[:6]]


def blob(name: str, seed: int, size: int = 192 * 1024) -> bytes:
    rng = random.Random(f"{seed}:{name}")
    return b"MZ" + rng.randbytes(size - 2)


def build_manifest(seed: int) -> dict[str, dict]:
    manifest = {}
    for name, version, system, kind in _CATALOG:
        data = blob(name, seed)
        manifest[name] = {"name": name, "version": version, "system": system, "type": kind,
                          "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
    return manifest
