"""Build a slim, pre-stripped Camoufox archive for MossDL's secondary Explore tier.

Uses ``engine.camoufox_manager.is_stripped_member`` as the single source of truth
for excluded paths (cross-OS ``fonts/``, bundled ``addons/``, local ML DLLs, and
unused desktop helpers), cutting a ~2.48 GB upstream Camoufox install down to
~380 MB unpacked (~171 MB deflated ZIP).

Usage:
    python scripts/build_slim_camoufox.py --source <dir-or-zip> --output dist/camoufox-slim-win-x64.zip
    python scripts/build_slim_camoufox.py --output dist/camoufox-slim-win-x64.zip   # auto-detects local Camoufox
"""

from __future__ import annotations

import argparse
import hashlib
import sys
import zipfile
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from engine.camoufox_manager import get_camoufox_executable, is_stripped_member  # noqa: E402


def build_slim_archive(source: Path, output: Path, compress_level: int = 6) -> dict[str, object]:
    output.parent.mkdir(parents=True, exist_ok=True)
    kept_files = 0
    skipped_files = 0
    raw_bytes = 0
    kept_bytes = 0

    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=compress_level) as out_zf:
        if source.is_file() and source.suffix.lower() == ".zip":
            with zipfile.ZipFile(source, "r") as in_zf:
                for info in in_zf.infolist():
                    if info.is_dir():
                        continue
                    raw_bytes += info.file_size
                    if is_stripped_member(info.filename):
                        skipped_files += 1
                        continue
                    data = in_zf.read(info.filename)
                    out_zf.writestr(info.filename, data)
                    kept_files += 1
                    kept_bytes += info.file_size
        elif source.is_dir():
            for path in sorted(source.rglob("*")):
                if not path.is_file():
                    continue
                rel = path.relative_to(source).as_posix()
                sz = path.stat().st_size
                raw_bytes += sz
                if is_stripped_member(rel):
                    skipped_files += 1
                    continue
                out_zf.write(path, rel)
                kept_files += 1
                kept_bytes += sz
        else:
            raise FileNotFoundError(f"Camoufox source not found: {source}")

    sha256 = hashlib.sha256()
    with open(output, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            sha256.update(chunk)

    return {
        "output": str(output),
        "kept_files": kept_files,
        "skipped_files": skipped_files,
        "raw_mb": round(raw_bytes / (1024 * 1024), 2),
        "kept_unpacked_mb": round(kept_bytes / (1024 * 1024), 2),
        "zip_mb": round(output.stat().st_size / (1024 * 1024), 2),
        "sha256": sha256.hexdigest(),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build a slim stripped Camoufox ZIP archive.")
    parser.add_argument("--source", type=Path, default=None, help="Path to Camoufox directory or upstream ZIP")
    parser.add_argument("--output", type=Path, required=True, help="Output slim ZIP path")
    parser.add_argument("--compress-level", type=int, default=6, help="Deflate compression level (1-9)")
    args = parser.parse_args(argv)

    source = args.source
    if source is None:
        exe = get_camoufox_executable()
        if not exe:
            print("ERROR: No local Camoufox installation found. Pass --source <dir-or-zip>.", file=sys.stderr)
            return 2
        source = exe.parent

    report = build_slim_archive(source, args.output, compress_level=args.compress_level)
    print(
        f"Built {report['output']}: {report['kept_unpacked_mb']} MB unpacked "
        f"(down from {report['raw_mb']} MB), {report['zip_mb']} MB ZIP "
        f"[{report['kept_files']} kept, {report['skipped_files']} stripped] "
        f"sha256={report['sha256']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
