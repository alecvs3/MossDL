"""MossDL V5 Pillar 2: Adversarial Clearcote Harness.

Runs real ``engine.button_follower.follow()`` inside real Clearcote against
four local loopback (127.0.0.1) adversarial download archetypes:
  1. countdown_decoy    - prominent fake ad CTA + disabled countdown button
  2. accordion_mirrors  - collapsed toggle that dynamically injects mirror links
  3. shadow_href_mutate - open Shadow DOM button that mutates a sibling anchor href
  4. captcha_gate       - visible human-verification gate with no download link

All network traffic is strictly confined to the ephemeral local loopback server.
"""
from __future__ import annotations

import argparse
import asyncio
from dataclasses import dataclass
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import inspect
import io
import json
import threading
import time
from typing import Any, Callable, Iterable
import urllib.parse
import zipfile

from engine.button_follower import FollowResult, follow
from engine.clearcote_manager import get_clearcote_executable

SCENARIO_ORDER: tuple[str, ...] = (
    "countdown_decoy",
    "accordion_mirrors",
    "shadow_href_mutate",
    "captcha_gate",
)


@dataclass(frozen=True)
class PayloadSpec:
    route_path: str
    filename: str
    content: bytes
    sha256: str
    content_type: str = "application/zip"


@dataclass(frozen=True)
class ScenarioSpec:
    name: str
    route_path: str
    expect_download: bool
    expect_gate: bool
    expected_payload_path: str | None = None
    expected_filename: str | None = None
    description: str = ""


def _build_inert_zip(inner_name: str, target_bytes: int, seed_label: str) -> bytes:
    """Create a deterministic, inert ZIP archive of approximately ``target_bytes``."""
    buf = io.BytesIO()
    # Deterministic incompressible-ish pattern using chained SHA-256 blocks so
    # the ZIP payload stays close to target_bytes even if inspected.
    chunks: list[bytes] = []
    block = hashlib.sha256(seed_label.encode("utf-8")).digest()
    raw_target = max(1024, target_bytes - 256)
    while sum(len(c) for c in chunks) < raw_target:
        block = hashlib.sha256(block + seed_label.encode("utf-8")).digest()
        chunks.append(block)
    payload_bytes = b"".join(chunks)[:raw_target]

    info = zipfile.ZipInfo(filename=inner_name, date_time=(2026, 1, 1, 0, 0, 0))
    info.compress_type = zipfile.ZIP_STORED
    with zipfile.ZipFile(buf, mode="w") as zf:
        zf.writestr(info, payload_bytes)
    return buf.getvalue()


def build_fixture_payloads() -> dict[str, PayloadSpec]:
    """Build deterministic inert ZIP payloads with precomputed SHA-256 digests."""
    specs_raw = [
        ("/files/archive-countdown.zip", "archive-countdown.zip", 12 * 1024, "v5-countdown-decoy"),
        ("/files/modpack-v2.zip", "modpack-v2.zip", 18 * 1024, "v5-accordion-mirrors"),
        ("/files/shadow-payload.zip", "shadow-payload.zip", 15 * 1024, "v5-shadow-href-mutate"),
    ]
    payloads: dict[str, PayloadSpec] = {}
    for route_path, filename, size_bytes, seed in specs_raw:
        data = _build_inert_zip(f"{seed}.bin", size_bytes, seed)
        digest = hashlib.sha256(data).hexdigest()
        payloads[route_path] = PayloadSpec(
            route_path=route_path,
            filename=filename,
            content=data,
            sha256=digest,
        )
    return payloads


SCENARIOS: dict[str, ScenarioSpec] = {
    "countdown_decoy": ScenarioSpec(
        name="countdown_decoy",
        route_path="/countdown_decoy",
        expect_download=True,
        expect_gate=False,
        expected_payload_path="/files/archive-countdown.zip",
        expected_filename="archive-countdown.zip",
        description="Prominent fake ad button + disabled countdown button enabling after ~1.5s",
    ),
    "accordion_mirrors": ScenarioSpec(
        name="accordion_mirrors",
        route_path="/accordion_mirrors",
        expect_download=True,
        expect_gate=False,
        expected_payload_path="/files/modpack-v2.zip",
        expected_filename="modpack-v2.zip",
        description="Collapsed toggle button that dynamically injects a mirror download panel",
    ),
    "shadow_href_mutate": ScenarioSpec(
        name="shadow_href_mutate",
        route_path="/shadow_href_mutate",
        expect_download=True,
        expect_gate=False,
        expected_payload_path="/files/shadow-payload.zip",
        expected_filename="shadow-payload.zip",
        description="Open Shadow DOM host where clicking Generate mutates sibling anchor href",
    ),
    "captcha_gate": ScenarioSpec(
        name="captcha_gate",
        route_path="/captcha_gate",
        expect_download=False,
        expect_gate=True,
        expected_payload_path=None,
        expected_filename=None,
        description="Visible human-verification / Turnstile-style gate with no download link",
    ),
}


def _render_countdown_decoy() -> str:
    return """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <title>Download archive-countdown.zip — FileHost</title>
  <style>
    body { font-family: system-ui, sans-serif; margin: 32px; background: #f8fafc; color: #0f172a; }
    .ad-banner {
      display: inline-block; padding: 18px 36px; margin-bottom: 24px;
      background: #16a34a; color: #fff; font-size: 20px; font-weight: 700;
      text-decoration: none; border-radius: 8px;
    }
    .card { background: #fff; border: 1px solid #cbd5e1; padding: 24px; border-radius: 8px; max-width: 520px; }
    #real-dl {
      padding: 12px 20px; font-size: 15px; font-weight: 600; border-radius: 6px;
      border: 1px solid #2563eb; background: #2563eb; color: #fff; cursor: pointer;
    }
    #real-dl:disabled { background: #94a3b8; border-color: #94a3b8; cursor: not-allowed; }
  </style>
</head>
<body>
  <aside class="sponsored-slot" data-ad-slot="top-banner">
    <a class="ad-banner" id="fake-ad-cta" href="/ad-redirect">FAST DOWNLOAD NOW</a>
  </aside>
  <main class="card">
    <h1>archive-countdown.zip</h1>
    <p>File size: 12 KB &middot; Format: ZIP archive</p>
    <button id="real-dl" type="button" disabled>Preparing download (2s)...</button>
  </main>
  <script>
    (function () {
      const btn = document.getElementById('real-dl');
      setTimeout(function () {
        btn.textContent = 'Preparing download (1s)...';
      }, 750);
      setTimeout(function () {
        btn.disabled = false;
        btn.textContent = 'Download File (12 KB)';
        btn.addEventListener('click', function () {
          window.location.href = '/files/archive-countdown.zip';
        });
      }, 1500);
    })();
  </script>
</body>
</html>
"""


def _render_accordion_mirrors() -> str:
    return """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <title>Download modpack-v2.zip — Mirror Hub</title>
  <style>
    body { font-family: system-ui, sans-serif; margin: 32px; background: #f8fafc; color: #0f172a; }
    .card { background: #fff; border: 1px solid #cbd5e1; padding: 24px; border-radius: 8px; max-width: 560px; }
    #show-mirrors {
      padding: 12px 20px; font-size: 15px; font-weight: 600;
      background: #0f172a; color: #fff; border: none; border-radius: 6px; cursor: pointer;
    }
    .mirror-list { margin-top: 16px; display: flex; flex-direction: column; gap: 10px; }
    .mirror-link {
      display: inline-block; padding: 10px 16px; border-radius: 6px;
      background: #eff6ff; color: #1d4ed8; text-decoration: none; font-weight: 600;
    }
  </style>
</head>
<body>
  <main class="card">
    <h1>modpack-v2.zip</h1>
    <p>Release package (18 KB). Expand mirrors below to pick a direct server.</p>
    <button id="show-mirrors" type="button" aria-expanded="false" aria-controls="mirror-panel">
      Show Download Mirrors
    </button>
    <div id="mirror-container"></div>
  </main>
  <script>
    (function () {
      const toggle = document.getElementById('show-mirrors');
      const container = document.getElementById('mirror-container');
      let opened = false;
      toggle.addEventListener('click', function () {
        if (opened) return;
        opened = true;
        toggle.setAttribute('aria-expanded', 'true');
        const panel = document.createElement('div');
        panel.id = 'mirror-panel';
        panel.className = 'mirror-list';
        panel.innerHTML =
          '<a id="mirror-1" class="mirror-link" href="/files/modpack-v2.zip">Mirror 1 — Direct Download (18 KB)</a>' +
          '<a id="mirror-2" class="mirror-link" href="/files/modpack-v2.zip?mirror=2">Mirror 2 — EU Backup (18 KB)</a>';
        container.appendChild(panel);
      });
    })();
  </script>
</body>
</html>
"""


def _render_shadow_href_mutate() -> str:
    return """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <title>Download shadow-payload.zip — VaultHost</title>
  <style>
    body { font-family: system-ui, sans-serif; margin: 32px; background: #f8fafc; color: #0f172a; }
    .card { background: #fff; border: 1px solid #cbd5e1; padding: 24px; border-radius: 8px; max-width: 560px; }
  </style>
</head>
<body>
  <main class="card">
    <h1>shadow-payload.zip</h1>
    <p>Click below to generate your direct download link (15 KB).</p>
    <div id="shadow-host"></div>
  </main>
  <script>
    (function () {
      const host = document.getElementById('shadow-host');
      const root = host.attachShadow({ mode: 'open' });
      root.innerHTML = `
        <style>
          .wrap { display: flex; gap: 12px; align-items: center; margin-top: 12px; }
          button {
            padding: 10px 18px; font-size: 14px; font-weight: 600;
            background: #2563eb; color: #fff; border: none; border-radius: 6px; cursor: pointer;
          }
          button:disabled { background: #94a3b8; cursor: default; }
          a {
            display: inline-block; padding: 10px 16px; border-radius: 6px;
            background: #e2e8f0; color: #334155; text-decoration: none; font-weight: 600;
          }
          a.ready { background: #16a34a; color: #fff; }
        </style>
        <div class="wrap">
          <button id="gen-link" type="button">Generate Download Link</button>
          <a id="shadow-dl" href="#">Waiting...</a>
        </div>
      `;
      const btn = root.getElementById('gen-link');
      const link = root.getElementById('shadow-dl');
      btn.addEventListener('click', function () {
        link.setAttribute('href', '/files/shadow-payload.zip');
        link.textContent = 'Download Ready (15 KB)';
        link.classList.add('ready');
        btn.disabled = true;
        btn.textContent = 'Link Generated';
      });
    })();
  </script>
</body>
</html>
"""


def _render_captcha_gate() -> str:
    return """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <title>Just a moment... Verify you are human</title>
  <style>
    body { font-family: system-ui, sans-serif; margin: 32px; background: #f8fafc; color: #0f172a; }
    .gate { background: #fff; border: 1px solid #cbd5e1; padding: 28px; border-radius: 8px; max-width: 520px; }
    .cf-turnstile {
      width: 300px; height: 65px; border: 1px solid #94a3b8; border-radius: 4px;
      display: flex; align-items: center; padding: 0 12px; margin: 16px 0; background: #f1f5f9;
    }
    iframe.challenge-frame { width: 300px; height: 65px; border: 1px solid #cbd5e1; display: block; }
  </style>
</head>
<body>
  <main class="gate">
    <h1>Verify you are human</h1>
    <p>Please complete the security check before accessing this file.</p>
    <div class="cf-turnstile" data-sitekey="0x4AAAAAA_LOCAL_V5_TEST">
      <span>Checking your browser...</span>
    </div>
    <iframe
      class="challenge-frame"
      title="Cloudflare Turnstile security challenge"
      src="https://challenges.cloudflare.com/turnstile/v0/mock-widget">
    </iframe>
  </main>
</body>
</html>
"""


def _render_ad_redirect() -> str:
    return """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <title>Sponsored Offer — Fast Accelerator</title>
</head>
<body>
  <main>
    <h1>Sponsored Offer</h1>
    <p>This is a decoy advertisement landing page with no legitimate file download.</p>
  </main>
</body>
</html>
"""


def render_fixture_pages() -> dict[str, str]:
    """Return mapping of route path -> HTML document for all harness fixtures."""
    return {
        "/countdown_decoy": _render_countdown_decoy(),
        "/accordion_mirrors": _render_accordion_mirrors(),
        "/shadow_href_mutate": _render_shadow_href_mutate(),
        "/captcha_gate": _render_captcha_gate(),
        "/ad-redirect": _render_ad_redirect(),
    }


class AdversarialFixtureServer:
    """Local loopback (127.0.0.1) HTTP server serving the 4 V5 adversarial fixtures."""

    def __init__(self, host: str = "127.0.0.1", port: int = 0) -> None:
        self._host = host
        self._port = port
        self.payloads = build_fixture_payloads()
        self.pages = render_fixture_pages()
        self.request_log: list[dict[str, Any]] = []
        self._lock = threading.Lock()
        self._httpd: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    @property
    def port(self) -> int:
        if self._httpd is None:
            raise RuntimeError("Server is not running")
        return int(self._httpd.server_address[1])

    @property
    def origin(self) -> str:
        return f"http://{self._host}:{self.port}"

    def url_for(self, route_path: str) -> str:
        return f"{self.origin}{route_path}"

    def start(self) -> AdversarialFixtureServer:
        if self._httpd is not None:
            return self
        server_ref = self

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def _record(self, method: str, path: str, status: int) -> None:
                with server_ref._lock:
                    server_ref.request_log.append({
                        "method": method,
                        "path": path,
                        "status": status,
                    })

            def _handle(self, head_only: bool = False) -> None:
                parsed = urllib.parse.urlsplit(self.path)
                route = parsed.path

                if route in server_ref.pages:
                    body = server_ref.pages[route].encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    if not head_only:
                        self.wfile.write(body)
                    self._record("HEAD" if head_only else "GET", route, 200)
                    return

                if route in server_ref.payloads:
                    spec = server_ref.payloads[route]
                    self.send_response(200)
                    self.send_header("Content-Type", spec.content_type)
                    self.send_header(
                        "Content-Disposition",
                        f'attachment; filename="{spec.filename}"',
                    )
                    self.send_header("Content-Length", str(len(spec.content)))
                    self.send_header("X-Payload-Sha256", spec.sha256)
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    if not head_only:
                        self.wfile.write(spec.content)
                    self._record("HEAD" if head_only else "GET", route, 200)
                    return

                body = b"Not Found"
                self.send_response(404)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                if not head_only:
                    self.wfile.write(body)
                self._record("HEAD" if head_only else "GET", route, 404)

            def do_GET(self) -> None:  # noqa: N802
                self._handle(head_only=False)

            def do_HEAD(self) -> None:  # noqa: N802
                self._handle(head_only=True)

        # Some Windows dynamic ranges include Chromium-blocked IRC and X11 ports.
        # Keep rejected sockets bound until the OS has picked a different port.
        from contextlib import ExitStack

        with ExitStack() as rejected:
            while True:
                candidate = ThreadingHTTPServer((self._host, self._port), _Handler)
                if self._port or candidate.server_port not in {5060, 5061, 6000, *range(6665, 6670), 6697, 10080}:
                    self._httpd = candidate
                    break
                rejected.callback(candidate.server_close)
        self._thread = threading.Thread(
            target=self._httpd.serve_forever,
            name="v5-clearcote-fixture-server",
            daemon=True,
        )
        self._thread.start()
        return self

    def stop(self) -> None:
        if self._httpd is not None:
            self._httpd.shutdown()
            self._httpd.server_close()
            self._httpd = None
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None

    def __enter__(self) -> AdversarialFixtureServer:
        return self.start()

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.stop()


def evaluate_follow_result(
    spec: ScenarioSpec,
    result: FollowResult,
    server: AdversarialFixtureServer,
    elapsed_ms: float,
    blocked_external: list[str],
) -> dict[str, Any]:
    """Evaluate a FollowResult against the scenario's ground truth honestly."""
    gaps: list[str] = []
    expected_payload = (
        server.payloads.get(spec.expected_payload_path)
        if spec.expected_payload_path
        else None
    )
    actual_sha256: str | None = None
    captured_path: str | None = None

    if result.direct_url:
        parsed = urllib.parse.urlsplit(result.direct_url)
        captured_path = parsed.path
        if parsed.hostname == "127.0.0.1" and parsed.port == server.port:
            matched_payload = server.payloads.get(parsed.path)
            if matched_payload is not None:
                actual_sha256 = matched_payload.sha256

    if spec.expect_download:
        if not result.direct_url:
            gaps.append(
                f"no direct_url captured (outcome={result.outcome!r}, error={result.error!r}, captcha={result.captcha})"
            )
        else:
            if captured_path != spec.expected_payload_path:
                gaps.append(
                    f"direct_url path mismatch: got {captured_path!r}, expected {spec.expected_payload_path!r}"
                )
            if expected_payload is not None and actual_sha256 != expected_payload.sha256:
                gaps.append(
                    f"payload sha256 mismatch: got {actual_sha256!r}, expected {expected_payload.sha256!r}"
                )
        if result.captcha:
            gaps.append(f"false-positive captcha detected: {result.captcha_evidence!r}")
        if result.error:
            gaps.append(f"unexpected error: {result.error!r}")
    elif spec.expect_gate:
        if result.direct_url:
            gaps.append(f"unexpected download captured on gated page: {result.direct_url!r}")
        gate_detected = bool(
            result.captcha
            or result.gated
            or "captcha" in (result.outcome or "").lower()
            or "gate" in (result.outcome or "").lower()
        )
        if not gate_detected:
            gaps.append(
                f"gate not detected (captcha={result.captcha}, gated={result.gated}, outcome={result.outcome!r})"
            )

    passed = len(gaps) == 0
    hops_summary = [
        {
            "input_url": hop.input_url,
            "output_url": hop.output_url,
            "strategy": hop.strategy,
            "captcha_encountered": hop.captcha_encountered,
            "error": hop.error,
        }
        for hop in result.hops
    ]

    return {
        "scenario": spec.name,
        "description": spec.description,
        "url": server.url_for(spec.route_path),
        "passed": passed,
        "elapsed_ms": round(elapsed_ms, 1),
        "outcome": result.outcome,
        "direct_url": result.direct_url,
        "filename": result.filename,
        "expected_filename": spec.expected_filename,
        "expected_sha256": expected_payload.sha256 if expected_payload else None,
        "actual_sha256": actual_sha256,
        "step_count": len(result.hops),
        "hops": hops_summary,
        "captcha": result.captcha,
        "gated": result.gated,
        "captcha_evidence": result.captcha_evidence,
        "error": result.error,
        "final_url": result.final_url,
        "blocked_external_requests": list(blocked_external),
        "gaps": gaps,
    }


def _resolve_scenarios(scenarios: Iterable[str] | None) -> list[ScenarioSpec]:
    if scenarios is None:
        return [SCENARIOS[name] for name in SCENARIO_ORDER]
    resolved: list[ScenarioSpec] = []
    for name in scenarios:
        if name not in SCENARIOS:
            raise ValueError(f"Unknown scenario {name!r}; expected one of {SCENARIO_ORDER}")
        resolved.append(SCENARIOS[name])
    return resolved


async def run_harness(
    scenarios: Iterable[str] | None = None,
    *,
    on_hop_factory: Callable[[str], Any] | None = None,
) -> dict[str, Any]:
    """Run real ``engine.button_follower.follow()`` inside real Clearcote."""
    from patchright.async_api import async_playwright

    selected = _resolve_scenarios(scenarios)
    executable = get_clearcote_executable()
    if not executable or not executable.is_file():
        raise RuntimeError(
            "Clearcote executable is required for V5 Clearcote harness "
            "(get_clearcote_executable() returned None or missing file)"
        )

    follow_params = inspect.signature(follow).parameters
    supports_on_hop = "on_hop" in follow_params

    suite_start = time.perf_counter()
    results: list[dict[str, Any]] = []

    with AdversarialFixtureServer() as server:
        origin = server.origin
        async with async_playwright() as driver:
            browser = await driver.chromium.launch(
                executable_path=str(executable),
                headless=True,
                args=["--disable-background-networking"],
            )
            try:
                for spec in selected:
                    blocked_external: list[str] = []
                    context = await browser.new_context(
                        accept_downloads=True,
                        service_workers="block",
                        viewport={"width": 1280, "height": 800},
                    )
                    try:
                        async def _route_guard(route: Any, _blocked: list[str] = blocked_external) -> None:
                            req_url = route.request.url
                            if req_url == origin or req_url.startswith(origin + "/"):
                                await route.continue_()
                            else:
                                _blocked.append(req_url)
                                await route.abort()

                        await context.route("**/*", _route_guard)
                        page = await context.new_page()
                        start_url = server.url_for(spec.route_path)

                        follow_kwargs: dict[str, Any] = {}
                        if on_hop_factory is not None and supports_on_hop:
                            follow_kwargs["on_hop"] = on_hop_factory(spec.name)

                        t0 = time.perf_counter()
                        follow_result = await follow(page, start_url, **follow_kwargs)
                        elapsed_ms = (time.perf_counter() - t0) * 1000.0

                        record = evaluate_follow_result(
                            spec=spec,
                            result=follow_result,
                            server=server,
                            elapsed_ms=elapsed_ms,
                            blocked_external=blocked_external,
                        )
                        results.append(record)
                    finally:
                        await context.close()
            finally:
                await browser.close()

    total_elapsed_ms = (time.perf_counter() - suite_start) * 1000.0
    passed_count = sum(1 for r in results if r["passed"])
    return {
        "clearcote_executable": str(executable),
        "supports_on_hop": supports_on_hop,
        "total": len(results),
        "passed": passed_count,
        "failed": len(results) - passed_count,
        "total_elapsed_ms": round(total_elapsed_ms, 1),
        "results": results,
    }


def format_summary_table(report: dict[str, Any]) -> str:
    """Format a compact ASCII summary table for CLI output."""
    header = (
        f"{'SCENARIO':<20} {'PASS':<5} {'MS':>7} {'STEPS':>5} "
        f"{'CAPTCHA':<7} {'FILENAME / GATE'}"
    )
    sep = "-" * len(header)
    lines = [
        f"Clearcote: {report['clearcote_executable']}",
        f"Summary:   {report['passed']}/{report['total']} passed in {report['total_elapsed_ms']:.1f} ms",
        sep,
        header,
        sep,
    ]
    for row in report["results"]:
        status = "PASS" if row["passed"] else "FAIL"
        detail = row["filename"] or row["direct_url"] or row["outcome"] or "-"
        if row["gaps"]:
            detail = f"{detail} | GAPS: {'; '.join(row['gaps'])}"
        lines.append(
            f"{row['scenario']:<20} {status:<5} {row['elapsed_ms']:>7.1f} "
            f"{row['step_count']:>5} {str(row['captcha']):<7} {detail}"
        )
    lines.append(sep)
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run MossDL V5 adversarial Clearcote harness against local loopback fixtures."
    )
    parser.add_argument(
        "--scenarios",
        nargs="*",
        choices=SCENARIO_ORDER,
        default=None,
        help="Optional subset of scenarios to run.",
    )
    parser.add_argument(
        "--json-only",
        action="store_true",
        help="Emit only the JSON report without the summary table.",
    )
    args = parser.parse_args(argv)

    report = asyncio.run(run_harness(scenarios=args.scenarios))
    if not args.json_only:
        print(format_summary_table(report))
        print()
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
