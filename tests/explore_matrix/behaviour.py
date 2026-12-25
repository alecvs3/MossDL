"""App behaviour of the request search: cancel, concurrency, a plugin failing partway.

`python -m tests.explore_matrix.behaviour [name ...] [--repeat N]`. Each check runs
in its own process with an isolated data folder, loopback only, no browser.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from tests.explore_matrix import case_env  # noqa: E402

FILES = ["Widget-2.4.0-win-x64.exe", "Widget-2.4.0-macos-arm64.dmg", "Widget-2.4.0-linux-x64.appimage"]
CLEAR = {name: request for name, request in zip(FILES, (
    "Widget installer for Windows x64", "Widget disk image for macOS arm64", "Widget AppImage for Linux x64"))}
CASE = {"autosolve": "off", "model": "simple"}


class _Deep(BaseHTTPRequestHandler):
    """A start page with several slow sections; only the last one leads to files."""

    def log_message(self, *_args):
        pass

    def do_GET(self):  # noqa: N802
        server = self.server
        server.log.append((time.monotonic(), self.path))
        if self.path == "/flat":
            body = "".join(f'<a href="/dl/{n}">{n}</a> ' for n in FILES)
        elif self.path == "/start":
            body = "".join(f'<a href="/widget/download-{i}">Widget downloads part {i}</a> ' for i in range(1, 7))
        elif self.path.startswith("/widget/"):
            time.sleep(server.delay)
            body = "<p>Nothing on this page.</p><a href='/about'>About</a>"
        else:
            body = "<p>Nothing.</p>"
        data = f"<html><title>Widget</title><body><main><h1>Widget</h1>{body}</main></body></html>".encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def _deep_site(delay: float):
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Deep)
    server.daemon_threads, server.delay, server.log = True, delay, []
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_port}"


def _search(service, url: str, request: str, search_id: str = "") -> dict:
    params = {"url": url, "request": request}
    if search_id:
        params["explore_progress_id"] = search_id
    return service.dispatch("crawl_page_matrix", params)


def _summary(response: dict) -> dict:
    pick = response.get("pick") or {}
    rated = [e for e in response.get("elements") or [] if "chance" in e]
    return {"request": pick.get("request"), "stopped": pick.get("stopped"), "pages": len(pick.get("pages") or []),
            "top": (rated[0].get("target_url") or "").rsplit("/", 1)[-1] if rated else None,
            "chance": rated[0]["chance"] if rated else None, "unavailable": response.get("pick_unavailable")}


def cancel_midway(service, tmp) -> tuple[bool, dict]:
    server, origin = _deep_site(delay=1.5)
    box: dict = {}
    worker = threading.Thread(target=lambda: box.update(r=_search(service, origin + "/start", "Widget", "s1")))
    worker.start()
    deadline = time.monotonic() + 20
    while not any(p.startswith("/widget/") for _, p in server.log) and time.monotonic() < deadline:
        time.sleep(0.05)
    pressed = time.monotonic()
    answer = service.dispatch("explore_search_cancel", {"explore_progress_id": "s1"})
    worker.join(30)
    after = [p for t, p in server.log if t > pressed + 0.2]
    detail = {"cancel": answer, **_summary(box.get("r") or {}), "returned_in": round(time.monotonic() - pressed, 2),
              "pages_fetched_after_cancel": after}
    again = service.dispatch("explore_search_cancel", {"explore_progress_id": "s1"})
    detail["second_cancel"] = again
    server.shutdown()
    ok = answer.get("cancelled") and detail["stopped"] == "cancelled" and not after and not again.get("cancelled")
    return bool(ok), detail


def _parallel(service, origin: str, names: list[str]) -> tuple[bool, dict]:
    results: dict = {}

    def run(name: str, index: int) -> None:
        try:
            results[name] = _summary(_search(service, origin + "/flat", CLEAR[name], f"p{index}"))
        except Exception as exc:
            results[name] = {"error": f"{type(exc).__name__}: {exc}"}

    workers = [threading.Thread(target=run, args=(n, i)) for i, n in enumerate(names)]
    for w in workers:
        w.start()
    for w in workers:
        w.join(60)
    ok = all(results.get(n, {}).get("request") == CLEAR[n] and results[n].get("top") == n for n in names)
    return ok, results


def two_requests_one_page(service, tmp):
    server, origin = _deep_site(delay=0)
    result = _parallel(service, origin, FILES[:2])
    server.shutdown()
    return result


def three_searches(service, tmp):
    server, origin = _deep_site(delay=0)
    result = _parallel(service, origin, FILES)
    server.shutdown()
    return result


def _plugin_route(mode: str, page: str):
    def check(service, tmp):
        from tests.explore_matrix import judge, user
        from tests.explore_matrix.site import Site

        site = Site(page, "none", 1)
        case = {"model": "simple", "request": "clear"}
        record = {"tiers": [], "top": [], "stage_errors": {}}
        destination = tmp / "downloads"
        destination.mkdir()
        task, stop = None, ""
        try:
            link = user.explore_to_link(service, site.entry, case, record, None)
            task = user.download(service, link, str(destination), record)
        except user.Stop as exc:
            stop = f"{exc.kind}: {exc.detail}"
        files = judge.saved_files(destination, site.manifest)
        detail = {"pick": record.get("pick"), "stop": stop, "task": record.get("task"), "files": files,
                  "plugin_api_hits": site.api_hits}
        site.close()
        right = bool(task and any(f["matches"] == FILES[0] for f in files))
        # A plugin dying after Explore may fail the download, but must say so and save nothing else.
        clean_failure = bool(mode == "fails_later" and task and task["state"] == "failed"
                             and task.get("error") and not files)
        return (right or clean_failure) and site.api_hits > 0, detail

    check.plugin = mode
    return check


CHECKS = {
    "cancel_midway": cancel_midway,
    "two_requests_one_page": two_requests_one_page,
    "three_searches": three_searches,
    "plugin_fails_midway": _plugin_route("fails_midway", "two_click"),
    "plugin_fails_after_explore": _plugin_route("fails_later", "single"),
}


def _child(name: str, tmp: Path) -> None:
    case_env.prepare_environment(tmp)
    check = CHECKS[name]
    if getattr(check, "plugin", None):
        from tests.explore_matrix.plugin_stub import write_plugin

        os.environ["TRANSFER_PLUGIN_DIRS"] = str(write_plugin(tmp / "plugins", check.plugin))
    case_env.block_internet()
    case_env.select_browser("none")
    service = case_env.make_service(tmp, CASE)
    try:
        ok, detail = check(service, tmp)
    except Exception as exc:
        ok, detail = False, {"error": f"{type(exc).__name__}: {exc}"}
    print("RESULT " + json.dumps({"name": name, "passed": ok, "detail": detail}, default=str), flush=True)
    service.close()
    os._exit(0)


def run_check(name: str) -> dict:
    with tempfile.TemporaryDirectory(prefix="explore-behaviour-", ignore_cleanup_errors=True) as tmp:
        try:
            done = subprocess.run([sys.executable, str(Path(__file__)), "--child", name, tmp], capture_output=True,
                                  text=True, timeout=120, cwd=tmp)
        except subprocess.TimeoutExpired:
            return {"name": name, "passed": False, "detail": "no result after 120s"}
    lines = [x for x in done.stdout.splitlines() if x.startswith("RESULT ")]
    if lines:
        return json.loads(lines[-1][7:])
    return {"name": name, "passed": False, "detail": (done.stdout + done.stderr)[-1500:]}


def main() -> int:
    if sys.argv[1:2] == ["--child"]:
        _child(sys.argv[2], Path(sys.argv[3]))
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("names", nargs="*", help=", ".join(CHECKS))
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--out")
    args = parser.parse_args()
    results = [run_check(n) for n in (args.names or CHECKS) for _ in range(args.repeat)]
    for r in results:
        print("PASS" if r["passed"] else "FAIL", r["name"], json.dumps(r["detail"], default=str))
    if args.out:
        Path(args.out).write_text(json.dumps(results, indent=1), encoding="utf-8")
    return 0 if all(r["passed"] for r in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
