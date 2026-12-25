"""A CAPTCHA or login must be reported beside the links already found, not instead of them."""
import unittest
from unittest.mock import MagicMock, patch

from engine.explore_orchestrator import orchestrate_explore
from engine.host_capability import host_capability_cache

CHALLENGE = "<div class='cf-turnstile' data-sitekey='1x00000000000000000000AA'></div>"


def _explore(html: str, title: str, status: int = 200) -> dict:
    url = "https://files.example.org/app"
    host_capability_cache.clear()
    solver = MagicMock()
    solver.render_page_sync.return_value = {
        "html": html, "status": status, "headers": {"Content-Type": "text/html"},
        "final_url": url, "title": title, "engine": "clearcote",
    }
    with patch("engine.explore_orchestrator.route_http.urlopen", side_effect=ConnectionError("closed")):
        return orchestrate_explore(url, solver_daemon=solver)


class GateKeepsResultsTests(unittest.TestCase):
    def test_captcha_page_keeps_the_links_it_already_shows(self) -> None:
        html = (f"<html><title>Security check</title><body><main>{CHALLENGE}"
                "<a href='/app/mirror-two'>Download mirror 2</a>"
                "<a href='/privacy'>Privacy policy</a></main></body></html>")
        res = _explore(html, "Security check")
        self.assertTrue(res["gated"])
        self.assertEqual(res["gate_type"], "captcha_gate")
        self.assertTrue(res["terminal_reason"])
        self.assertEqual([e["target_url"] for e in res["elements"]], ["https://files.example.org/app/mirror-two"])
        self.assertEqual(res["total_elements"], 1)
        self.assertFalse(res["terminal"])

    def test_bare_challenge_page_still_has_nothing_to_offer(self) -> None:
        html = f"<html><title>Security check</title><body>{CHALLENGE}<a href='/privacy'>Privacy policy</a></body></html>"
        res = _explore(html, "Security check")
        self.assertTrue(res["gated"])
        self.assertTrue(res["terminal"])
        self.assertEqual(res["elements"], [])


if __name__ == "__main__":
    unittest.main()
