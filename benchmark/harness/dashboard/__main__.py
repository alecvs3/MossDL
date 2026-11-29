"""MossDL Benchmark Suite: serve the dashboard on 127.0.0.1 and open it in the browser."""

from __future__ import annotations

import argparse
import logging
import sys
import threading
import webbrowser

from .server import make_server


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m harness.dashboard", description=__doc__)
    parser.add_argument("--port", type=int, default=8770)
    parser.add_argument("--no-browser", action="store_true", help="do not open the default browser")
    parser.add_argument("--allow-concurrent", action="store_true",
                        help="development only: let Start launch a run while another one is active "
                             "(concurrent runs disturb each other's measurements)")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        server = make_server(args.port, allow_concurrent=args.allow_concurrent)
    except OSError as exc:
        print(f"cannot listen on 127.0.0.1:{args.port} ({exc}). Is the dashboard already open there? "
              "Use --port to pick another port.", file=sys.stderr)
        return 1
    url = f"http://127.0.0.1:{server.server_port}/"
    print(f"MossDL Benchmark Suite: {url}  (Ctrl+C closes the dashboard; runs keep going)", flush=True)
    if not args.no_browser:
        threading.Thread(target=webbrowser.open, args=[url], daemon=True).start()  # the socket already listens
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("dashboard closed; any benchmark in progress continues", flush=True)
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
