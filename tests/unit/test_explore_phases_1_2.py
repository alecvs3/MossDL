"""Unit tests for Explore Phase 1 (stage isolation, direct-file, gate accuracy)
and Phase 2 (HostCapabilityCache, ExploreAuth cookie scope).
"""

from __future__ import annotations

import io
import sys
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from engine.explore_auth import ExploreAuth  # noqa: E402
from engine.explore_orchestrator import detect_access_gate, orchestrate_explore  # noqa: E402
from engine.host_capability import host_capability_cache  # noqa: E402
from engine.http_client import clearance_cache  # noqa: E402

_GATED_HTML = (
    "<html><head><title>Just a moment...</title></head>"
    "<body><div class='cf-turnstile'>Verify you are human</div></body></html>"
)
_CLEAN_HTML = (
    "<html><head><title>Releases</title></head>"
    "<body>"
    "<a href='https://cdn.example.org/app-v1.zip'>app-v1.zip</a>"
    "<a href='https://cdn.example.org/app-v2.zip'>app-v2.zip</a>"
    "<a href='https://cdn.example.org/app-v3.zip'>app-v3.zip</a>"
    "</body></html>"
)


class _FakeBinaryResponse:
    def __init__(self, url: str, headers: dict[str, str], payload: bytes = b"PK\x03\x04binary-zip-bytes") -> None:
        self._url = url
        self.status = 200
        self.headers = headers
        self.payload = payload
        self.read_called = False
        self.read_sizes: list[int] = []

    def geturl(self) -> str:
        return self._url

    def read(self, n: int = -1) -> bytes:
        self.read_called = True
        self.read_sizes.append(n)
        return self.payload if n < 0 else self.payload[:n]

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class _StubSolver:
    def __init__(self, responses: dict[str, object]) -> None:
        self.responses = responses
        self.calls: list[str] = []

    def render_page_sync(self, url: str, **kwargs) -> dict:
        engine = kwargs.get("engine", "auto")
        self.calls.append(engine)
        outcome = self.responses[engine]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome  # type: ignore[return-value]


def _http_403(*args, **kwargs):
    raise urllib.error.HTTPError(
        url="https://gated.example.org/post/1",
        code=403,
        msg="Forbidden",
        hdrs={"cf-mitigated": "challenge"},
        fp=io.BytesIO(_GATED_HTML.encode("utf-8")),
    )


class ExplorePhase1And2Tests(unittest.TestCase):
    def setUp(self) -> None:
        host_capability_cache.clear()
        clearance_cache._cache.clear()  # type: ignore[attr-defined]

    def test_direct_file_short_circuits_before_reading_body_or_browser(self) -> None:
        resp = _FakeBinaryResponse(
            "https://dl.example.org/files/archive.zip",
            {
                "Content-Type": "application/zip",
                "Content-Disposition": 'attachment; filename="release-2.0.zip"',
                "Content-Length": "10485760",
            },
        )
        solver = _StubSolver({})
        with patch("engine.explore_orchestrator.route_http.urlopen", return_value=resp):
            result = orchestrate_explore("https://dl.example.org/get/123", solver_daemon=solver)

        self.assertTrue(all(0 < n <= 512 for n in resp.read_sizes), f"Should only read a bounded <=512B probe, got {resp.read_sizes}")
        self.assertEqual(solver.calls, [], "Should never launch browser for direct files")
        self.assertEqual(result["outcome"], "direct_file")
        self.assertEqual(result["tier_used"], "static_direct")
        self.assertEqual(result["total_elements"], 1)
        self.assertEqual(result["elements"][0]["filename_hint"], "release-2.0.zip")

    def test_content_aware_gate_does_not_wipe_valid_page_with_footer_captcha(self) -> None:
        html_with_footer_widget = (
            "<html><head><title>Open Source Releases</title></head><body>"
            "<a href='/a.zip'>a.zip</a><a href='/b.zip'>b.zip</a><a href='/c.zip'>c.zip</a>"
            "<footer><div class='cf-turnstile'></div><span>Sign in to continue</span></footer>"
            "</body></html>"
        )
        gate_type, _ = detect_access_gate("Open Source Releases", html_with_footer_widget, element_count=3)
        self.assertIsNone(gate_type)

        # Gate title is still caught even if elements exist
        gate_type2, _ = detect_access_gate("Just a moment...", html_with_footer_widget, element_count=5)
        self.assertEqual(gate_type2, "captcha_gate")

    def test_host_capability_memory_skips_clearcote_on_second_link(self) -> None:
        solver1 = _StubSolver({
            "auto": {
                "html": _GATED_HTML,
                "status": 403,
                "headers": {"cf-mitigated": "challenge"},
                "final_url": "https://gated.example.org/post/1",
                "title": "Just a moment...",
                "engine": "clearcote",
                "cookies": {"bad_cookie": "should_not_cache"},
            },
            "camoufox": {
                "html": _CLEAN_HTML,
                "status": 200,
                "headers": {},
                "final_url": "https://gated.example.org/post/1",
                "title": "Releases",
                "engine": "camoufox",
                "cookies": {"cf_clearance": "good_token"},
                "user_agent": "Mozilla/5.0 Firefox/159.0",
            },
        })
        with patch("engine.explore_orchestrator.route_http.urlopen", side_effect=_http_403):
            res1 = orchestrate_explore("https://gated.example.org/post/1", solver_daemon=solver1)

        self.assertEqual(solver1.calls, ["auto", "camoufox"])
        self.assertEqual(res1["outcome"], "ok")
        self.assertEqual(res1["tier_used"], "camoufox:gecko")
        # Clearance cache must hold Camoufox's ungated cookie, NOT Clearcote's gated cookie
        cached_cl = clearance_cache.get_clearance("https://gated.example.org/post/1")
        self.assertIsNotNone(cached_cl)
        self.assertEqual(cached_cl.cookies, {"cf_clearance": "good_token"})

        # Second link on same host should jump straight to Camoufox!
        solver2 = _StubSolver({
            "camoufox": {
                "html": _CLEAN_HTML,
                "status": 200,
                "headers": {},
                "final_url": "https://gated.example.org/post/2",
                "title": "Releases",
                "engine": "camoufox",
                "cookies": {},
            },
        })
        with patch("engine.explore_orchestrator.route_http.urlopen", side_effect=AssertionError("Static should be skipped")):
            res2 = orchestrate_explore("https://gated.example.org/post/2", solver_daemon=solver2)

        self.assertEqual(solver2.calls, ["camoufox"])
        self.assertEqual(res2["outcome"], "ok")
        self.assertEqual(res2["tier_used"], "camoufox:gecko")

    def test_explore_auth_preserves_netscape_domain_path_and_subdomain_scope(self) -> None:
        netscape = (
            "# Netscape HTTP Cookie File\n"
            ".reddit.com\tTRUE\t/\tTRUE\t1999999999\treddit_session\tabc123\n"
            "www.reddit.com\tFALSE\t/r/\tFALSE\t1999999999\ttoken_v2\txyz789\n"
        )
        auth = ExploreAuth(cookies=netscape)
        pw_cookies = {c["name"]: c for c in auth.playwright_cookies("https://www.reddit.com/r/foss/")}
        self.assertEqual(pw_cookies["reddit_session"]["domain"], ".reddit.com")
        self.assertTrue(pw_cookies["reddit_session"]["secure"])
        self.assertEqual(pw_cookies["token_v2"]["path"], "/r/")

        # Raw Cookie header on www. subdomain defaults to parent domain for subdomain coverage
        raw_auth = ExploreAuth(cookies="session=hello; theme=dark")
        raw_pw = {c["name"]: c for c in raw_auth.playwright_cookies("https://www.example.org/gallery")}
        self.assertEqual(raw_pw["session"]["domain"], ".example.org")


if __name__ == "__main__":
    unittest.main()
