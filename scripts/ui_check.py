"""Build the native app and its tests once, then run what you ask for.

    python scripts/ui_check.py                        unit and UI tests
    python scripts/ui_check.py --only packages        UI tests whose name contains "packages"
    python scripts/ui_check.py --live downloads add   the tests, then these pages on the real engine

Everything uses mossdl-ui/target. A second target folder or RUSTC_WRAPPER="" compiles all libraries again.
"""

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
APP = ROOT / "rust_migration" / "mossdl-ui"
BUILD = ["cargo", "test", "--no-run", "--features", "driver", "--lib", "--bins", "--test", "ui", "--message-format=json-render-diagnostics"]


def build() -> dict[str, str]:
    """Compiles once and returns the test programs by name. The app itself is built along with them."""
    env = {name: value for name, value in os.environ.items() if name not in ("RUSTC_WRAPPER", "CARGO_TARGET_DIR")}
    started = time.monotonic()
    done = subprocess.run(BUILD, cwd=APP, env=env, stdout=subprocess.PIPE, text=True, encoding="utf-8")
    if done.returncode:
        sys.exit(done.returncode)
    made = [json.loads(line) for line in done.stdout.splitlines() if line.startswith("{")]
    made = [item for item in made if item["reason"] == "compiler-artifact"]
    compiled = [item["target"]["name"] for item in made if not item["fresh"]]
    print(f"built in {time.monotonic() - started:.0f} s; compiled {len(compiled)} of {len(made)}: {', '.join(compiled[:8]) or 'nothing'}", flush=True)
    return {item["target"]["kind"][0]: item["executable"] for item in made if item["executable"] and item["profile"]["test"]}


def timed(name: str, command: list[str], cwd: Path) -> bool:
    started = time.monotonic()
    done = subprocess.run(command, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    ok = done.returncode == 0
    lines = (done.stdout + done.stderr).strip().splitlines()
    print(f"{'ok  ' if ok else 'FAIL'} {name} ({time.monotonic() - started:.0f} s)", flush=True)
    print("\n".join(line for line in lines if line.startswith("test result")) if ok else "\n".join(lines[-60:]), flush=True)
    return ok


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--only", default="", help="part of a UI test's name")
    parser.add_argument("--live", nargs="*", default=[], metavar="PAGE", help="pages in scripts/gpui_live")
    args = parser.parse_args()
    tests = build()
    only = [args.only] if args.only else []
    ok = [timed("UI tests", [tests["test"], *only], APP)]
    if not only:
        ok.append(timed("unit tests", [tests["lib"]], APP))
    for page in args.live:
        ok.append(timed(f"live {page}", [sys.executable, str(ROOT / "scripts" / "verify_gpui_live.py"), page, "--no-build"], ROOT))
    sys.exit(0 if all(ok) else 1)


if __name__ == "__main__":
    main()
