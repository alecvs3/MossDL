"""Use one page of the native app on the real engine, with a local server and a throwaway folder.

    python scripts/verify_gpui_live.py [page] [--no-build]

A page is a module in scripts/gpui_live with a `check` function; without one, Downloads is checked.

Every step is a real click or key in an off-screen window. Results are read from the engine's
database and the disk, never from the window alone. Nothing leaves this computer.
"""

import importlib
import sys
from pathlib import Path

from gpui_live.server import Files
from gpui_live.session import run

PAGES = sorted(path.stem for path in (Path(__file__).parent / "gpui_live").glob("*.py") if path.stem not in ("__init__", "server", "session"))


def main() -> None:
    page = next((arg for arg in sys.argv[1:] if not arg.startswith("-")), "downloads")
    if page not in PAGES:
        sys.exit(f"unknown page {page!r}; choose one of {', '.join(PAGES)}")
    module = importlib.import_module(f"gpui_live.{page}")
    # Downloads also goes through the first-run window; the other pages start after it.
    run(page, module.check, getattr(module, "Handler", Files), onboarded=page not in ("downloads", "first_start"))


if __name__ == "__main__":
    main()
