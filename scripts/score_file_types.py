"""Score engine/file_classifier.py on real files. `python scripts/score_file_types.py [--misses]`

Reads the local, untracked .data_factory/filetypes/test_cases.jsonl (sources and
labels: SOURCES.md beside it). Tune on the "dev" half only; --misses lists only those.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from engine.file_classifier import classify_file  # noqa: E402

CASES = ROOT / ".data_factory" / "filetypes" / "test_cases.jsonl"


def main() -> int:
    if not CASES.is_file():
        print(f"no test cases at {CASES}")
        return 1
    rows = [json.loads(line) for line in CASES.read_text(encoding="utf-8").splitlines()]
    for split in ("dev", "holdout"):
        files = [r for r in rows if r["split"] == split and not r["negative"]]
        pages = [r for r in rows if r["split"] == split and r["negative"]]
        got = [classify_file(mime=r["content_type"], filename=r["name"], source_url=r["url"]).category for r in files]
        link = [classify_file(source_url=r["url"]).category for r in files]
        right = sum(g in r["acceptable"] for g, r in zip(got, files))
        by_link = sum(g in r["acceptable"] for g, r in zip(link, files))
        wrong_pages = sum(classify_file(mime=r["content_type"], filename=r["name"], source_url=r["url"]).category
                          not in {"other", "documents"} for r in pages)
        print(f"{split}: {right}/{len(files)} files right ({100 * right / len(files):.1f}%), "
              f"{100 * by_link / len(files):.1f}% from the link alone; {wrong_pages}/{len(pages)} pages taken for files")
        if split == "dev" and "--misses" in sys.argv:
            for g, r in zip(got, files):
                if g not in r["acceptable"]:
                    print(f"  {r['name']}  {r['content_type']}  got {g}, expected {r['expected_category']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
