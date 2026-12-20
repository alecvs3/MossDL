"""Layer 1 Deterministic VCR Plugin Cassette Suite (100% of plugins_index.json)."""

from __future__ import annotations

import json
import socket
import sys
import time
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from engine.errors import NeedsUser, ProviderMappedError
from engine.plugin_catalog import load_manifest
from engine.plugins import PluginProcess, _matches_manifest
from engine.provider_sdk import declared_operations, validate_operation_envelope

from tests.canary.vcr.cassette import CASSETTES_DIR, VCRCassette, VCRInteraction, VCRRequest, VCRResponse, load_cassette
from tests.canary.vcr.replay import PLUGINS_ROOT, VCRMissError, VCRReplaySession, isolated_plugin_call, purge_plugin_modules
from tests.canary.vcr.scrubber import REDACTED, scrub_headers, scrub_text, scrub_url

INDEX_PATH = PLUGINS_ROOT / "plugins_index.json"
VCR_BUDGET_SECONDS = 5.0


def _load_index_entries() -> list[dict]:
    data = json.loads(INDEX_PATH.read_text(encoding="utf-8"))
    return list(data["plugins"])


class VCRPluginCassetteSuiteTest(unittest.TestCase):
    """Offline deterministic replay verification across all indexed plugins."""

    def test_index_and_cassette_coverage_100_percent(self) -> None:
        entries = _load_index_entries()
        self.assertGreaterEqual(len(entries), 86, "Expected at least 86 plugins in plugins_index.json")
        index_ids = {entry["manifest"]["id"] for entry in entries}
        cassette_ids = {p.name[:-len(".vcr.json")] for p in CASSETTES_DIR.glob("*.vcr.json")}
        self.assertEqual(
            cassette_ids,
            index_ids,
            f"Cassette coverage mismatch; missing={sorted(index_ids - cassette_ids)}, extra={sorted(cassette_ids - index_ids)}",
        )

    def test_all_plugins_replay_offline(self) -> None:
        entries = _load_index_entries()
        self.assertGreaterEqual(len(entries), 86)
        total = len(entries)
        passed = 0
        failures: list[str] = []
        t0 = time.perf_counter()

        for entry in entries:
            pid = entry["manifest"]["id"]
            try:
                cassette = load_cassette(pid)
                manifest = load_manifest(PLUGINS_ROOT / pid)
                for match_url in cassette.match_urls:
                    self.assertTrue(
                        _matches_manifest(manifest, match_url),
                        f"{pid}: manifest did not match {match_url!r}",
                    )
                params = dict(cassette.params or {"url": cassette.input_url})
                outcome = cassette.expected.get("outcome", "items")
                with VCRReplaySession(cassette):
                    if outcome in {"needs_user", "provider_mapped_error"}:
                        exc_cls = NeedsUser if outcome == "needs_user" else ProviderMappedError
                        with self.assertRaises(exc_cls):
                            isolated_plugin_call(pid, cassette.operation, params)
                    else:
                        result = isolated_plugin_call(pid, cassette.operation, params)
                        validate_operation_envelope(
                            pid,
                            cassette.operation,
                            result,
                            declared=declared_operations(manifest),
                        )
                        if outcome == "items":
                            min_items = int(cassette.expected.get("min_items", 1))
                            self.assertIsInstance(result, list)
                            self.assertGreaterEqual(len(result), min_items, f"{pid}: returned {len(result)} items")
                            checks = cassette.expected.get("item_checks") or {}
                            expected_provider = checks.get("provider", pid)
                            for item in result:
                                self.assertEqual(item.get("provider"), expected_provider)
                                if checks.get("require_direct_url_or_meta", True):
                                    self.assertTrue(item.get("direct_url") or item.get("metadata"))
                        elif outcome == "metadata":
                            self.assertIsInstance(result, dict)
                            self.assertTrue(result)
                passed += 1
            except Exception as exc:
                failures.append(f"{pid}: {type(exc).__name__}: {exc}")

        elapsed = time.perf_counter() - t0
        budget_note = "OK" if elapsed <= VCR_BUDGET_SECONDS else "OVER_BUDGET_WARN"
        print(
            f"[VCR_BUDGET:{budget_note}] VCR_BENCHMARK: {passed}/{total} passed in {elapsed:.2f}s "
            f"(budget: {VCR_BUDGET_SECONDS:.2f}s)",
            flush=True,
        )
        self.assertEqual(failures, [], "VCR replay failures:\n" + "\n".join(failures))

    def test_scrubber_redacts_secrets_and_preserves_versions(self) -> None:
        hdrs = scrub_headers({
            "Authorization": "Bearer secret-jwt-token",
            "Cookie": "cf_clearance=abc; ndus=xyz",
            "Set-Cookie": "sessionid=123",
            "X-API-Key": "secret-key",
            "X-Forwarded-For": "203.0.113.42",
            "Content-Type": "application/json",
        })
        for k in ("authorization", "cookie", "set-cookie", "x-api-key", "x-forwarded-for"):
            self.assertEqual(hdrs[k], REDACTED)
        self.assertEqual(hdrs["content-type"], "application/json")

        cleaned_url = scrub_url("https://cdn.example.com/file?token=abc&sig=123&x-amz-signature=fff&page=2")
        self.assertIn("page=2", cleaned_url)
        self.assertNotIn("abc", cleaned_url)
        self.assertNotIn("123", cleaned_url)
        self.assertNotIn("fff", cleaned_url)

        fake_gkey = "AIza" + "0" * 35
        fake_skey = "pk_live_" + "x" * 24
        raw_text = (
            "JWT eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.abcDEF12345 "
            "Bearer my_secret_token_999 cf_clearance=tok123 ndus=ndus999 "
            f"gkey={fake_gkey} skey={fake_skey} "
            "peer=198.51.100.7 local=127.0.0.1 ua=Chrome/131.0.0.0"
        )
        scrubbed = scrub_text(raw_text)
        self.assertNotIn("my_secret_token_999", scrubbed)
        self.assertNotIn("tok123", scrubbed)
        self.assertNotIn("ndus999", scrubbed)
        self.assertNotIn(fake_gkey, scrubbed)
        self.assertNotIn(fake_skey, scrubbed)
        self.assertNotIn("198.51.100.7", scrubbed)
        self.assertIn("127.0.0.1", scrubbed)
        self.assertIn("Chrome/131.0.0.0", scrubbed)

    def test_offline_socket_blocked_and_sequential_cursor(self) -> None:
        cassette = VCRCassette(
            schema_version=1,
            plugin_id="generic",
            operation="resolve",
            input_url="https://example.com/step",
            match_urls=["https://example.com/step"],
            source="contract_fixture",
            recorded_at="2026-12-19T00:00:00Z",
            interactions=[
                VCRInteraction(
                    VCRRequest("POST", "https://example.com/step"),
                    VCRResponse(200, "https://example.com/step", {"content-type": "application/json"}, '{"step":1}'),
                ),
                VCRInteraction(
                    VCRRequest("POST", "https://example.com/step"),
                    VCRResponse(200, "https://example.com/step", {"content-type": "application/json"}, '{"step":2}'),
                ),
            ],
            expected={"outcome": "items"},
        )
        from engine import http_client
        with VCRReplaySession(cassette):
            with self.assertRaises(VCRMissError):
                socket.create_connection(("example.com", 443), timeout=1)
            with self.assertRaises(VCRMissError):
                http_client.get("https://unrecorded.example.com/nope")
            r1 = json.loads(http_client.post("https://example.com/step").read().decode())
            r2 = json.loads(http_client.post("https://example.com/step").read().decode())
            self.assertEqual(r1["step"], 1)
            self.assertEqual(r2["step"], 2)
            with self.assertRaises(VCRMissError):
                http_client.post("https://example.com/step")

    def test_module_isolation_and_passthrough_recording(self) -> None:
        from http.server import BaseHTTPRequestHandler, HTTPServer
        import threading
        import urllib.request

        for pid in ("datanodes", "huggingface", "onedrive", "terabox"):
            c = load_cassette(pid)
            with VCRReplaySession(c):
                if c.expected.get("outcome") == "needs_user":
                    with self.assertRaises(NeedsUser):
                        isolated_plugin_call(pid, c.operation, dict(c.params or {"url": c.input_url}))
                else:
                    isolated_plugin_call(pid, c.operation, dict(c.params or {"url": c.input_url}))
            self.assertNotIn("provider", sys.modules)
            self.assertNotIn("hooks", sys.modules)
        purge_plugin_modules()

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Set-Cookie", "cf_clearance=secret_cookie_val")
                self.end_headers()
                self.wfile.write(b'{"peer":"203.0.113.99","ok":true}')
            def log_message(self, *_args: object) -> None:
                pass

        srv = HTTPServer(("127.0.0.1", 0), Handler)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            url = f"http://127.0.0.1:{srv.server_port}/test?token=secret123&ok=1"
            with VCRReplaySession(record_passthrough=True) as rec:
                with urllib.request.urlopen(url, timeout=5) as resp:
                    _ = resp.read()
            self.assertEqual(len(rec.recorded_interactions), 1)
            inter = rec.recorded_interactions[0]
            self.assertIn(f"token={REDACTED}", inter.request.url)
            self.assertEqual(inter.response.headers.get("set-cookie"), REDACTED)
            self.assertNotIn("203.0.113.99", inter.response.body_text or "")
        finally:
            srv.shutdown()
            srv.server_close()

    def test_plugin_process_subprocess_smoke(self) -> None:
        proc = PluginProcess(PLUGINS_ROOT / "generic", timeout=20.0)
        try:
            self.assertTrue(proc.call("match", {"url": "https://cdn.example.com/files/sample.zip"}))
            items = proc.call(
                "resolve",
                {"url": "https://cdn.example.com/files/sample.zip", "secrets": {"allow_direct_fast_path": True}},
            )
            self.assertEqual(len(items), 1)
            self.assertEqual(items[0]["provider"], "generic")
            self.assertEqual(items[0]["display_name"], "sample.zip")
        finally:
            proc.close()


if __name__ == "__main__":
    unittest.main()
