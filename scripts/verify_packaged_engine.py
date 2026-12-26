"""Smoke the frozen engine from outside the source tree using a fresh data folder.

Beyond a fresh snapshot this covers what an installed app needs to download:
provider workers launched through the frozen worker mode (and relaunched),
every shipped provider hook importing inside the frozen archive, and a direct
localhost transfer through the real ``generic`` provider with matching bytes.

Usage: verify_packaged_engine.py [RESOURCES_DIR] [--plugins DIR] [--source]
``--source`` drives ``engine_entrypoint.py`` with this interpreter instead of
the frozen executable, to check the smoke itself without a PyInstaller build.
"""
from __future__ import annotations

import argparse
import functools
import hashlib
import json
import os
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
# Run as `python scripts/verify_packaged_engine.py`: make `engine` importable.
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
WORKER_FLAG = "--plugin-worker"  # engine.plugin_worker.FROZEN_WORKER_FLAG; the frozen exe is a black box here
PAYLOAD_BYTES = 3 * 1024 * 1024 + 517
PROBE_MANIFEST = {
    "schema_version": 1, "id": "import_probe", "version": "1.0.0", "display_name": "Import probe",
    "category": "any-site", "roles": ["resolver"], "hosts": ["import-probe.invalid"],
    "match": {"schemes": ["https"]}, "capabilities": {"http": True}, "limits": {"max_concurrent_items": 1},
    "hooks": {"health": "health"},
}
PROBE_HOOK = '''import importlib.util, os, ssl, sys
def health(params):
    import certifi
    from engine.tls import ca_bundle_path, default_ssl_context
    ca_path = ca_bundle_path()
    ctx = default_ssl_context()
    ca_count = int(ctx.cert_store_stats().get("x509_ca", 0))
    tls_info = {
        "ssl_cert_file": os.environ.get("SSL_CERT_FILE"),
        "certifi_where": certifi.where(),
        "ca_bundle_path": ca_path,
        "ca_exists": bool(ca_path and os.path.isfile(ca_path)),
        "x509_ca_count": ca_count,
    }
    failures = []
    for index, path in enumerate(params["hook_files"]):
        folder = os.path.dirname(path)
        sys.path.insert(0, folder)
        sys.modules.pop("provider", None)
        try:
            spec = importlib.util.spec_from_file_location(f"_shipped_hook_{index}", path)
            spec.loader.exec_module(importlib.util.module_from_spec(spec))
        except Exception as exc:
            failures.append({"hook": path, "error": f"{type(exc).__name__}: {exc}"})
        finally:
            sys.path.remove(folder)
    return {"checked": len(params["hook_files"]), "failures": failures, "tls": tls_info}
'''


_EXE = ".exe" if sys.platform == "win32" else ""


def verify_browser_transport(engine: Path) -> None:
    onedir_driver = engine.parent / "_internal/patchright/driver"
    if onedir_driver.is_dir():
        cli_js = onedir_driver / "package/cli.js"
        if not cli_js.is_file():
            raise RuntimeError(f"Missing Patchright JS driver entrypoint: {cli_js}")
        pw_cli_js = engine.parent / "_internal/playwright/driver/package/cli.js"
        if not pw_cli_js.is_file():
            raise RuntimeError(f"Missing Playwright JS driver entrypoint: {pw_cli_js}")
        for driver_name in ("patchright", "playwright"):
            bloat_node = engine.parent / f"_internal/{driver_name}/driver/node{_EXE}"
            if bloat_node.exists():
                raise RuntimeError(f"Unexpected bundled Node binary in slim package: {bloat_node}")
        for trimmed in ("types", "lib/vite/traceViewer", "lib/vite/htmlReport", "lib/vite/recorder", "lib/vite/dashboard"):
            if (onedir_driver / "package" / trimmed).exists():
                raise RuntimeError(f"Unexpected untrimmed Patchright dev asset in bundle: {trimmed}")
        from engine.node_driver_manager import find_compatible_node
        node_bin, node_ver, node_src = find_compatible_node()
        if node_bin:
            subprocess.run([str(node_bin), str(cli_js), "--version"], check=True, capture_output=True, timeout=15)
            print(f"Bundled browser JS transport (--onedir) verified with {node_src} Node {node_ver}")
        else:
            print("Bundled browser JS transport (--onedir) verified (on-demand Node driver mode)")
        return

    from PyInstaller.archive.readers import CArchiveReader

    archive = CArchiveReader(str(engine))
    with tempfile.TemporaryDirectory(prefix="mossdl-browser-driver-") as directory:
        root = Path(directory)
        for name in archive.toc:
            relative = Path(name.replace("\\", "/"))
            if relative.parts[:2] != ("patchright", "driver"):
                continue
            if ".." in relative.parts or relative.is_absolute():
                raise ValueError("Unsafe browser transport archive path")
            target = root / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(archive.extract(name))
        driver = root / "patchright/driver"
        subprocess.run([str(driver / f"node{_EXE}"), str(driver / "package/cli.js"), "--version"],
                       check=True, capture_output=True, timeout=15)
    print("Bundled browser transport starts successfully")


class LineRpc:
    """One JSON request per line in, one JSON response per line out."""

    def __init__(self, command: list[str], env: dict[str, str], cwd: Path, label: str) -> None:
        self.label = label
        self.stderr_path = cwd / f"{label}.stderr.log"
        self._stderr = self.stderr_path.open("w", encoding="utf-8")
        self.process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=self._stderr, text=True, encoding="utf-8", cwd=cwd, env=env)
        self._lines: queue.Queue[str] = queue.Queue()
        threading.Thread(target=self._read, daemon=True).start()
        self._id = 0

    def _read(self) -> None:
        for line in self.process.stdout:
            self._lines.put(line)
        self._lines.put("")

    def call(self, method: str, params: dict[str, Any] | None = None, timeout: float = 60.0) -> Any:
        self._id += 1
        self.process.stdin.write(json.dumps({"jsonrpc": "2.0", "id": self._id, "method": method,
                                             "params": params or {}}) + "\n")
        self.process.stdin.flush()
        try:
            line = self._lines.get(timeout=timeout)
        except queue.Empty:
            raise RuntimeError(f"{self.label}: no reply to {method} within {timeout}s\n{self.stderr()}") from None
        if not line:
            raise RuntimeError(f"{self.label} exited ({self.process.poll()}) during {method}\n{self.stderr()}")
        reply = json.loads(line)
        if reply.get("id") != self._id or "error" in reply:
            raise RuntimeError(f"{self.label}: {method} failed: {reply}\n{self.stderr()}")
        return reply["result"]

    def stderr(self) -> str:
        self._stderr.flush()
        return self.stderr_path.read_text(encoding="utf-8", errors="replace")[-4000:]

    def close(self) -> None:
        self.process.stdin.close()
        try:
            self.process.wait(timeout=15)
        except subprocess.TimeoutExpired:
            print(f"{self.label} did not exit after stdin closed; killing it")
            self.process.kill()
            self.process.wait(timeout=15)
        self._stderr.close()


def serve_fixture(directory: Path) -> tuple[ThreadingHTTPServer, str, str]:
    payload = os.urandom(PAYLOAD_BYTES)
    (directory / "fixture.bin").write_bytes(payload)
    (directory / "explore.html").write_text(
        '<title>Explore fixture</title><a href="fixture.bin">Download fixture.bin</a>',
        encoding="utf-8",
    )
    (directory / "render.html").write_text(
        "<title>Browser fixture</title><div id='app'></div><script>"
        "const link = document.createElement('a'); link.href = 'fixture.bin';"
        "link.textContent = 'Download fixture.bin'; document.body.append(link);</script>",
        encoding="utf-8",
    )
    handler = functools.partial(SimpleHTTPRequestHandler, directory=str(directory))
    handler.log_message = lambda *args: None  # type: ignore[assignment]
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_address[1]}/fixture.bin"
    return server, url, hashlib.sha256(payload).hexdigest()


def verify_worker(engine_cmd: list[str], plugins: Path, env: dict[str, str], work: Path, url: str) -> None:
    """Launch the real generic worker, run its hook, then relaunch it as a restart would."""
    command = [*engine_cmd, WORKER_FLAG, "--plugin-dir", str(plugins / "generic")]
    for attempt in ("launch", "restart"):
        worker = LineRpc(command, env, work, f"worker-{attempt}")
        try:
            if worker.call("match", {"url": url}) is not True:
                raise RuntimeError(f"generic worker did not match {url}")
            items = worker.call("resolve", {"url": url})
            if not items or items[0].get("provider") != "generic":
                raise RuntimeError(f"generic worker resolve returned {items}")
        finally:
            worker.close()
        print(f"Frozen provider worker {attempt}: match + resolve through generic hook passed")


def verify_hook_imports(engine_cmd: list[str], plugins: Path, env: dict[str, str], work: Path) -> None:
    hooks = sorted(str(path) for path in plugins.glob("*/hooks.py"))
    probe = work / "probe-plugins" / "import_probe"
    probe.mkdir(parents=True)
    (probe / "manifest.jsonc").write_text(json.dumps(PROBE_MANIFEST), encoding="utf-8")
    (probe / "hooks.py").write_text(PROBE_HOOK, encoding="utf-8")
    worker = LineRpc([*engine_cmd, WORKER_FLAG, "--plugin-dir", str(probe)], env, work, "worker-imports")
    try:
        report = worker.call("health", {"hook_files": hooks}, timeout=120)
    finally:
        worker.close()
    if report["checked"] != len(hooks) or report["failures"]:
        raise RuntimeError(f"Shipped provider hooks failed to import: {json.dumps(report['failures'], indent=2)}")
    tls_info = report.get("tls") or {}
    if not tls_info.get("ca_exists") or int(tls_info.get("x509_ca_count") or 0) < 50:
        raise RuntimeError(f"Packaged engine TLS CA store check failed: {json.dumps(tls_info, indent=2)}")
    print(
        f"All {len(hooks)} shipped provider hooks import inside the packaged engine "
        f"(TLS CA bundle verified: {tls_info['x509_ca_count']} roots)"
    )


def verify_transfer(engine: LineRpc, url: str, digest: str, destination: Path) -> None:
    items = engine.call("resolve", {"url": url})
    if [item.get("provider") for item in items] != ["generic"]:
        raise RuntimeError(f"Engine resolved {url} through {items}")
    task = engine.call("add_task", {"url": url, "destination": str(destination)})
    deadline = time.monotonic() + 90
    state = task.get("state")
    while time.monotonic() < deadline:
        status = engine.call("task_status", {"id": task["id"]})
        state = status.get("state")
        if state in {"completed", "failed", "canceled", "needs_user"}:
            break
        time.sleep(0.25)
    if state != "completed":
        raise RuntimeError(f"Fixture transfer ended in {state!r}: {status.get('error')}\n{engine.stderr()}")
    written = destination / "fixture.bin"
    actual = hashlib.sha256(written.read_bytes()).hexdigest() if written.is_file() else "missing"
    if actual != digest:
        raise RuntimeError(f"Fixture transfer bytes mismatch: expected {digest}, got {actual}")
    print(f"Localhost fixture transfer completed with matching SHA-256 ({PAYLOAD_BYTES} bytes)")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("resources", nargs="?", type=Path, default=ROOT / "src-tauri/resources")
    parser.add_argument("--plugins", type=Path, help="provider folder (default: bundled _up_/plugins, else checkout)")
    parser.add_argument("--source", action="store_true", help="run engine_entrypoint.py instead of the frozen exe")
    parser.add_argument("--verify-clearcote", action="store_true",
                        help="also exercise automatic Explore rendering with the locally installed Clearcote")
    args = parser.parse_args()
    resources: Path = args.resources.resolve()
    bundled = resources.parent / "_up_" / "plugins"
    plugins = (args.plugins or (bundled if bundled.is_dir() else ROOT / "plugins")).resolve()
    if not (plugins / "generic" / "manifest.jsonc").is_file():
        raise RuntimeError(f"No bundled generic provider under {plugins}")
    engine_exe = resources / f"transfer-engine/transfer-engine{_EXE}"
    engine_cmd = [sys.executable, str(ROOT / "engine_entrypoint.py")] if args.source else [str(engine_exe)]
    if not args.source:
        verify_browser_transport(engine_exe)
    environment = {key: value for key, value in os.environ.items() if not key.startswith("PYTHON")}
    environment["TRANSFER_CORE_PATH"] = str(resources / f"transfer-core/transfer-core{_EXE}")
    archive_candidates = [
        resources / f"archive-worker/archive-worker{_EXE}",
        resources.parent / f"archive-worker{_EXE}",
    ]
    archive_worker = next((p for p in archive_candidates if p.is_file()), archive_candidates[0])
    environment["ARCHIVE_WORKER_PATH"] = str(archive_worker)
    environment["TRANSFER_PLUGIN_DIRS"] = str(plugins)
    print(f"Providers: {plugins} ({len(list(plugins.glob('*/manifest.jsonc')))} manifests)")
    work = Path(tempfile.mkdtemp(prefix="mossdl-packaged-"))
    served = work / "served"
    served.mkdir()
    server, url, digest = serve_fixture(served)
    try:
        verify_worker(engine_cmd, plugins, environment, work, url)
        data = work / "data"
        start = time.monotonic()
        engine = LineRpc([*engine_cmd, str(data)], environment, work, "engine")
        try:
            snapshot = engine.call("ui_snapshot", timeout=30)
            if snapshot.get("tasks") != []:
                raise RuntimeError(f"Unexpected fresh-engine response: {snapshot}")
            print(f"Packaged engine fresh snapshot in {time.monotonic() - start:.2f}s")
            explore_url = url.rsplit("/", 1)[0] + "/explore.html"
            page = engine.call("crawl_page_matrix", {"url": explore_url})
            if (page.get("tier_used") != "static" or page.get("terminal") is not False
                    or not any(el.get("target_url") == url for el in page.get("elements", []))):
                raise RuntimeError(f"Packaged Explore failed its static page check: {page}")
            if args.verify_clearcote:
                render_url = url.rsplit("/", 1)[0] + "/render.html"
                rendered = engine.call("crawl_page_matrix", {"url": render_url})
                if (rendered.get("tier_used") != "clearcote:clearcote" or not rendered.get("used_headless")
                        or not any(el.get("target_url") == url for el in rendered.get("elements", []))):
                    raise RuntimeError(f"Automatic Clearcote rendering failed: {rendered}")
                print("Explore automatically rendered the fixture with Clearcote and found its file link")
            verify_transfer(engine, url, digest, work / "downloads")
        finally:
            engine.close()
        verify_hook_imports(engine_cmd, plugins, environment, work)
    finally:
        server.shutdown()
        try:
            shutil.rmtree(work)
        except OSError as exc:
            print(f"Could not remove smoke folder {work}: {exc}")
    print("Packaged engine smoke passed")


if __name__ == "__main__":
    main()
