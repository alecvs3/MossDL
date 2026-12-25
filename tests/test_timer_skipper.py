"""Unit tests for engine.timer_skipper (policy, cache, scripts, async flow)."""

from __future__ import annotations

import asyncio
import shutil
import subprocess
import tempfile
import unittest

from engine.timer_skipper import (
    HostTimerCache,
    TimerSkipper,
    build_fastforward_script,
    build_keepalive_script,
    build_mutation_wait_script,
    extract_static_redirect,
    is_server_rejection,
)


class _FakePage:
    def __init__(self, url: str = "https://example.org/wait", *, unlock: bool = True) -> None:
        self.url = url
        self.unlock = unlock
        self.calls: list[str] = []

    async def evaluate(self, script: str):
        self.calls.append(script)
        if "MutationObserver" in script:
            return {"unlocked": self.unlock, "reason": "locked_control_enabled" if self.unlock else "timeout"}
        return True


class TestHostTimerCache(unittest.TestCase):
    def test_normalizes_host_and_protects_server_enforced(self) -> None:
        cache = HostTimerCache()
        cache.record_success("https://www.Example.COM/file/1")
        self.assertEqual(cache.get_mode("example.com"), "client_skippable")

        cache.record_rejection("https://example.com/file/2", reason="json_reload")
        self.assertEqual(cache.get_mode("https://www.example.com/other"), "server_enforced")

        # Single success must not downgrade an active server_enforced entry.
        cache.record_success("https://example.com/file/3")
        self.assertEqual(cache.get_mode("example.com"), "server_enforced")

    def test_ttl_expiration(self) -> None:
        cache = HostTimerCache(skippable_ttl_s=0.0, enforced_ttl_s=0.0)
        cache.record_success("https://fast.example")
        self.assertIsNone(cache.get_mode("fast.example"))


class TestStaticAndRejectionHelpers(unittest.TestCase):
    def test_extract_static_redirect_meta_and_data_attrs(self) -> None:
        html_meta = '<meta http-equiv="refresh" content="5; url=/dl/real.zip">'
        self.assertEqual(
            extract_static_redirect(html_meta, "https://host.test/page"),
            "https://host.test/dl/real.zip",
        )
        html_data = '<a href="#" data-href="https://cdn.test/file.rar">Download</a>'
        self.assertEqual(extract_static_redirect(html_data), "https://cdn.test/file.rar")
        html_bad = '<a href="#" data-href="javascript:alert(1)">Bad</a>'
        self.assertIsNone(extract_static_redirect(html_bad))

    def test_is_server_rejection_patterns(self) -> None:
        self.assertEqual(is_server_rejection("", 429), (True, "http_429"))
        self.assertEqual(is_server_rejection('{"error":"nope","reload":1}', 200), (True, "json_reload"))
        self.assertTrue(is_server_rejection("Error: link has expired", 200)[0])
        self.assertEqual(is_server_rejection('{"url":"https://cdn/ok"}', 200), (False, ""))


class TestTimerSkipper(unittest.TestCase):
    def test_datanodes_decision_never_fast_forwards(self) -> None:
        skipper = TimerSkipper()
        html = (
            '<download-countdown :countdown="5" dl-token="1797904778.5.abcdef0123456789abcdef">'
            '</download-countdown><div class="cf-turnstile"></div>'
        )
        decision = skipper.decide(url="https://datanodes.to/abc/file.rar", html=html)
        self.assertFalse(decision.should_attempt)
        self.assertEqual(decision.strategy, "wait_only")
        self.assertEqual(decision.reason, "anti_bot:cf_turnstile")

    def test_cached_server_enforced_skips_fast_forward(self) -> None:
        skipper = TimerSkipper()
        skipper.record_outcome("https://strict.example/x", succeeded=False, body='{"reload":1}', status=200)
        html = '<div id="countdown">5</div><button disabled>Download</button>'
        decision = skipper.decide(url="https://strict.example/y", html=html)
        self.assertFalse(decision.should_attempt)
        self.assertEqual(decision.strategy, "keepalive_wait")
        self.assertEqual(decision.reason, "host_cache:server_enforced")

    def test_static_redirect_beats_clock_spoofing(self) -> None:
        skipper = TimerSkipper()
        html = '<meta http-equiv="refresh" content="8;url=https://mirror.example/archive.7z">'
        decision = skipper.decide(url="https://hop.example/1", html=html)
        self.assertTrue(decision.should_attempt)
        self.assertEqual(decision.strategy, "static_redirect")
        self.assertEqual(decision.static_url, "https://mirror.example/archive.7z")

    def test_async_fast_forward_installs_and_restores(self) -> None:
        skipper = TimerSkipper()
        html = '<div id="countdown">5</div><button disabled>Download</button>'
        decision = skipper.decide(url="https://client.example/dl", html=html)
        self.assertEqual(decision.strategy, "fast_forward")

        page = _FakePage("https://client.example/dl", unlock=True)
        outcome = asyncio.run(skipper.attempt_browser_skip(page, decision))
        self.assertTrue(outcome.unlocked)
        self.assertFalse(outcome.fallback_required)
        self.assertTrue(any("__mossdlKeepAliveInstalled" in c for c in page.calls))
        self.assertTrue(any("__mossdlTimerRestore" in c for c in page.calls))

    def test_async_fast_forward_timeout_requests_fallback(self) -> None:
        skipper = TimerSkipper()
        html = '<div id="countdown">5</div><button disabled>Download</button>'
        decision = skipper.decide(url="https://slow.example/dl", html=html)
        page = _FakePage("https://slow.example/dl", unlock=False)
        outcome = asyncio.run(skipper.attempt_browser_skip(page, decision))
        self.assertFalse(outcome.unlocked)
        self.assertTrue(outcome.fallback_required)

    def test_generated_js_scripts_parse_cleanly_with_node(self) -> None:
        node = shutil.which("node")
        if not node:
            self.skipTest("node not installed")
        scripts = {
            "keepalive.js": f"const fn = {build_keepalive_script()};\n",
            "fastforward.js": f"const fn = {build_fastforward_script()};\n",
            "mutation.js": f"const fn = {build_mutation_wait_script()};\n",
        }
        with tempfile.TemporaryDirectory() as tmp:
            for name, src in scripts.items():
                path = f"{tmp}/{name}"
                with open(path, "w", encoding="utf-8") as f:
                    f.write(src)
                proc = subprocess.run([node, "--check", path], capture_output=True, text=True)
                self.assertEqual(proc.returncode, 0, f"{name} syntax error: {proc.stderr}")


if __name__ == "__main__":
    unittest.main()
