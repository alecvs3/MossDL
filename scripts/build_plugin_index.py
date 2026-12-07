#!/usr/bin/env python3
"""Build or verify the pre-compiled plugin catalog index (plugins/plugins_index.json)."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from engine.plugin_catalog import (  # noqa: E402
    PLUGIN_INDEX_FILENAME,
    build_plugin_index,
    serialize_plugin_index,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Build or validate plugins/plugins_index.json from plugins/*/manifest.jsonc."
    )
    parser.add_argument(
        "--plugins-dir",
        type=Path,
        default=REPO_ROOT / "plugins",
        help="Path to the plugins root directory (default: <repo>/plugins).",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help=f"Output index path (default: <plugins-dir>/{PLUGIN_INDEX_FILENAME}).",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Verify that the existing index is present and up to date; exit non-zero otherwise.",
    )
    args = parser.parse_args(argv)

    plugins_dir: Path = args.plugins_dir.resolve()
    output_path: Path = (args.output or (plugins_dir / PLUGIN_INDEX_FILENAME)).resolve()

    if not plugins_dir.is_dir():
        print(f"ERROR: plugins directory not found: {plugins_dir}", file=sys.stderr)
        return 1

    index_data = build_plugin_index(plugins_dir)
    expected_text = serialize_plugin_index(index_data)

    if args.check:
        if not output_path.is_file():
            print(f"ERROR: plugin index missing: {output_path}", file=sys.stderr)
            return 1
        actual_text = output_path.read_text(encoding="utf-8").replace("\r\n", "\n")
        if actual_text != expected_text:
            print(
                f"ERROR: plugin index out of date: {output_path} "
                f"(run `python scripts/build_plugin_index.py` to regenerate)",
                file=sys.stderr,
            )
            return 1
        print(
            f"OK: {output_path} is up to date "
            f"({index_data['plugin_count']} plugins, {len(expected_text.encode('utf-8')) / 1024:.1f} KB)"
        )
        return 0

    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", encoding="utf-8", newline="\n") as handle:
        handle.write(expected_text)
    size_kb = output_path.stat().st_size / 1024.0
    print(f"Wrote {output_path} ({index_data['plugin_count']} plugins, {size_kb:.1f} KB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
