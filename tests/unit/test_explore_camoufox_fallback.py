"""Unit tests for Explore's Clearcote -> Camoufox -> Manual escalation cascade."""

from __future__ import annotations

import io
import sys
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import MagicMock, patch

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from engine.explore_orchestrator import orchestrate_explore  # noqa: E402
from engine.host_capability import host_capability_cache  # noqa: E402

_GATED_HTML = (
    "<html><head><title>Just a moment...</title></head>"
    "<body><div class='cf-turnstile'>Verify you are human</div></body></html>"
)
_CLEAN_HTML = (
    "<html><head><title>Downloads</title></head>"
    "<body><a href='https://files.example.org/release-v1.zip'>Download release-v1.zip</a></body></html>"
)


def _mock_403_static(*args, **kwargs):
    raise urllib.error.HTTPError(
        url="https://files.example.org/page",
        code=403,
        msg="Forbidden",
        hdrs={"cf-mitigated": "challenge"},
        fp=io.BytesIO(_GATED_HTML.encode("utf-8")),
    )


class _StubSolverDaemon:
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


class ExploreCamoufoxFallbackTests(unittest.TestCase):
    def setUp(self) -> None:
        host_capability_cache.clear()

    def _run_explore(self, solver: _StubSolverDaemon) -> dict:
        with patch("engine.explore_orchestrator.route_http.urlopen", side_effect=_mock_403_static):
            return orchestrate_explore(
                "https://files.example.org/page",
                solver_daemon=solver,
                flaresolverr=None,
            )

    def test_clearcote_success_skips_camoufox(self) -> None:
        solver = _StubSolverDaemon({
            "auto": {
                "html": _CLEAN_HTML,
                "status": 200,
                "final_url": "https://files.example.org/page",
                "title": "Downloads",
                "engine": "clearcote",
            },
        })
        result = self._run_explore(solver)
        self.assertEqual(solver.calls, ["auto"])
        self.assertFalse(result.get("gated", False))
        self.assertEqual(result["tier_used"], "clearcote:clearcote")
        self.assertGreaterEqual(result["total_elements"], 1)

    def test_clearcote_gated_escalates_to_camoufox_and_succeeds(self) -> None:
        solver = _StubSolverDaemon({
            "auto": {
                "html": _GATED_HTML,
                "status": 403,
                "final_url": "https://files.example.org/page",
                "title": "Just a moment...",
                "engine": "clearcote",
            },
            "camoufox": {
                "html": _CLEAN_HTML,
                "status": 200,
                "final_url": "https://files.example.org/page",
                "title": "Downloads",
                "engine": "camoufox",
            },
        })
        result = self._run_explore(solver)
        self.assertEqual(solver.calls, ["auto", "camoufox"])
        self.assertFalse(result.get("gated", False))
        self.assertEqual(result["tier_used"], "camoufox:gecko")
        self.assertGreaterEqual(result["total_elements"], 1)

    def test_clearcote_error_escalates_to_camoufox_and_succeeds(self) -> None:
        solver = _StubSolverDaemon({
            "auto": RuntimeError("Clearcote launch failed"),
            "camoufox": {
                "html": _CLEAN_HTML,
                "status": 200,
                "final_url": "https://files.example.org/page",
                "title": "Downloads",
                "engine": "camoufox",
            },
        })
        result = self._run_explore(solver)
        self.assertEqual(solver.calls, ["auto", "camoufox"])
        self.assertFalse(result.get("gated", False))
        self.assertEqual(result["tier_used"], "camoufox:gecko")
        self.assertGreaterEqual(result["total_elements"], 1)

    def test_both_clearcote_and_camoufox_gated_falls_back_to_manual(self) -> None:
        solver = _StubSolverDaemon({
            "auto": {
                "html": _GATED_HTML,
                "status": 403,
                "final_url": "https://files.example.org/page",
                "title": "Just a moment...",
                "engine": "clearcote",
            },
            "camoufox": {
                "html": _GATED_HTML,
                "status": 403,
                "final_url": "https://files.example.org/page",
                "title": "Just a moment...",
                "engine": "camoufox",
            },
        })
        result = self._run_explore(solver)
        self.assertEqual(solver.calls, ["auto", "camoufox"])
        self.assertTrue(result["gated"])
        self.assertTrue(result["terminal"])
        self.assertIn("Clearcote -> Camoufox", result["terminal_reason"])

    def test_clearcote_gated_and_camoufox_unavailable_falls_back_to_manual(self) -> None:
        solver = _StubSolverDaemon({
            "auto": {
                "html": _GATED_HTML,
                "status": 403,
                "final_url": "https://files.example.org/page",
                "title": "Just a moment...",
                "engine": "clearcote",
            },
            "camoufox": RuntimeError("Camoufox executable is not installed"),
        })
        result = self._run_explore(solver)
        self.assertEqual(solver.calls, ["auto", "camoufox"])
        self.assertTrue(result["gated"])
        self.assertTrue(result["terminal"])
        self.assertEqual(result["gate_type"], "captcha_gate")

    def test_camoufox_media_tags_with_classes_do_not_crash_dom_cleaner(self) -> None:
        media_html = (
            "<html><head><title>Post with media</title></head><body>"
            "<img class='preview-img hero' src='https://i.redd.it/sample123.jpg' alt='Screenshot' width='800' height='600' />"
            "<video class='player-vid' src='https://v.redd.it/clip/DASH_720.mp4'></video>"
            "</body></html>"
        )
        solver = _StubSolverDaemon({
            "auto": {
                "html": _GATED_HTML,
                "status": 403,
                "final_url": "https://files.example.org/page",
                "title": "Just a moment...",
                "engine": "clearcote",
            },
            "camoufox": {
                "html": media_html,
                "status": 200,
                "final_url": "https://files.example.org/page",
                "title": "Post with media",
                "engine": "camoufox",
            },
        })
        result = self._run_explore(solver)
        self.assertEqual(solver.calls, ["auto", "camoufox"])
        self.assertFalse(result.get("gated", False))
        self.assertEqual(result["tier_used"], "camoufox:gecko")
        self.assertGreaterEqual(result["total_elements"], 2)

    def test_solver_cookies_without_html_retries_http_and_caches_clearance(self) -> None:
        from engine.http_client import clearance_cache

        seen_headers: list[dict[str, str]] = []

        def fake_urlopen(req, timeout=12.0):
            hdrs = {k.lower(): v for k, v in req.header_items()}
            seen_headers.append(hdrs)
            if "cf_clearance=ok-tok" in hdrs.get("cookie", ""):
                resp = MagicMock()
                resp.status = 200
                resp.headers = MagicMock(items=lambda: [("Content-Type", "text/html")], get_all=lambda _k: [])
                resp.geturl.return_value = "https://files.example.org/page"
                resp.read.return_value = _CLEAN_HTML.encode("utf-8")
                resp.__enter__.return_value = resp
                resp.__exit__.return_value = False
                return resp
            return _mock_403_static()

        class _CookieOnlySolver(_StubSolverDaemon):
            def solve_challenge_sync(self, url: str, **kwargs) -> dict:
                self.calls.append("solve")
                return {
                    "success": True,
                    "engine": "clearcote",
                    "url": url,
                    "cookies": {"cf_clearance": "ok-tok"},
                    "user_agent": "SolverUA/1.0",
                }

        solver = _CookieOnlySolver({
            "auto": {
                "html": _GATED_HTML,
                "status": 403,
                "final_url": "https://files.example.org/page",
                "title": "Just a moment...",
                "engine": "clearcote",
            },
        })
        clearance_cache.clear()
        with patch("engine.explore_orchestrator.route_http.urlopen", side_effect=fake_urlopen):
            result = orchestrate_explore(
                "https://files.example.org/page",
                solver_daemon=solver,
                flaresolverr=None,
                pass_check=True,
            )
        self.assertEqual(solver.calls, ["auto", "solve"])
        self.assertFalse(result.get("gated", False))
        self.assertEqual(result["tier_used"], "clearcote:clearcote")
        self.assertTrue(any("cf_clearance=ok-tok" in h.get("cookie", "") for h in seen_headers))
        self.assertTrue(any(h.get("user-agent") == "SolverUA/1.0" for h in seen_headers))
        cached = clearance_cache.get_clearance("https://files.example.org/page")
        self.assertIsNotNone(cached)
        self.assertEqual(cached.cookies.get("cf_clearance"), "ok-tok")
        clearance_cache.clear()

    def test_solver_cookies_still_gated_does_not_cache_bad_clearance(self) -> None:
        from engine.http_client import clearance_cache

        class _BadCookieSolver(_StubSolverDaemon):
            def solve_challenge_sync(self, url: str, **kwargs) -> dict:
                self.calls.append("solve")
                return {
                    "success": True,
                    "engine": "clearcote",
                    "url": url,
                    "cookies": {"cf_clearance": "bad-tok"},
                    "user_agent": "SolverUA/1.0",
                }

        solver = _BadCookieSolver({
            "auto": {
                "html": _GATED_HTML,
                "status": 403,
                "final_url": "https://files.example.org/page",
                "title": "Just a moment...",
                "engine": "clearcote",
            },
            "camoufox": RuntimeError("Camoufox executable is not installed"),
        })
        clearance_cache.clear()
        with patch("engine.explore_orchestrator.route_http.urlopen", side_effect=_mock_403_static):
            result = orchestrate_explore(
                "https://files.example.org/page",
                solver_daemon=solver,
                flaresolverr=None,
                pass_check=True,
            )
        self.assertEqual(solver.calls, ["auto", "solve", "camoufox"])
        self.assertTrue(result.get("gated", False))
        self.assertIsNone(clearance_cache.get_clearance("https://files.example.org/page"))


if __name__ == "__main__":
    unittest.main()
