"""Tests for domain-agnostic structural monetized ad-gate classification and false-positive vetoes."""
from __future__ import annotations

import unittest

from engine.page_state_detector import classify_monetized_gate


class MonetizedGateClassifierTests(unittest.TestCase):
    def test_catches_unseen_monetized_shortlinker_without_domain_hardcoding(self) -> None:
        html = """
        <html><body>
          <nav><a href="/payout-rates">Payment Rates</a><a href="/register">Earn Money</a></nav>
          <h4>Continue with Ads</h4>
          <p>Watch ads and complete captcha</p>
          <form id="free-submit-form" method="POST">
            <button type="submit" id="submit-button" data-wait-for="ladder" aria-disabled="true">
              <span>Loading</span><span>Please wait</span>
            </button>
          </form>
        </body></html>
        """
        cands = [
            {"tag": "a", "text": "Payment Rates", "href": "https://brandnew-shortener.xyz/payout-rates", "visible": True, "disabled": False},
            {"tag": "a", "text": "Earn Money", "href": "https://brandnew-shortener.xyz/register", "visible": True, "disabled": False},
            {"tag": "button", "text": "Loading", "href": "", "visible": True, "disabled": True},
        ]
        res = classify_monetized_gate("https://brandnew-shortener.xyz/jaZo", html, candidates=cands, blocked_ads=8)
        self.assertTrue(res["is_monetized_gate"], res)
        self.assertIsNone(res["vetoed_by"])
        self.assertGreaterEqual(res["families"], 2)
        self.assertGreaterEqual(res["score"], 4)

    def test_vetoes_real_filehoster_with_premium_upsell_and_free_download(self) -> None:
        html = """
        <html><body>
          <h1>Buffalo.66.part01.rar</h1>
          <p>File size: 2.0 GB</p>
          <a href="/premium">Become a Premium Member</a>
          <p>Free access with ads or upgrade to Premium</p>
          <button id="dl-free">Free Download</button>
        </body></html>
        """
        cands = [
            {"tag": "a", "text": "Become a Premium Member", "href": "https://somehoster.test/premium", "visible": True, "disabled": False},
            {"tag": "button", "text": "Free Download", "href": "", "visible": True, "disabled": False},
        ]
        res = classify_monetized_gate("https://somehoster.test/abc12345", html, candidates=cands, blocked_ads=12)
        self.assertFalse(res["is_monetized_gate"], res)
        self.assertIn(res["vetoed_by"], {"enabled_download_cta", "file_metadata_present"})

    def test_vetoes_dedicated_plugin_direct_file_and_trusted_host(self) -> None:
        monetized_html = "<nav>Payment Rates Earn Money</nav><p>Continue with Ads</p>"
        self.assertFalse(
            classify_monetized_gate("https://unknown.test/abc", monetized_html, plugin_matched=True)["is_monetized_gate"]
        )
        self.assertFalse(
            classify_monetized_gate(
                "https://unknown.test/abc",
                monetized_html,
                candidates=[{"tag": "a", "text": "Download", "href": "https://cdn.test/game.part01.rar", "visible": True, "disabled": False}],
            )["is_monetized_gate"]
        )
        self.assertFalse(
            classify_monetized_gate("https://github.com/org/repo/releases", monetized_html)["is_monetized_gate"]
        )

    def test_does_not_false_positive_on_single_family_blog_or_plain_countdown(self) -> None:
        blog_html = "<html><body><aside><a href='/earn'>Earn Money</a><a href='/rates'>Payment Rates</a></aside><article>Blog post</article></body></html>"
        blog = classify_monetized_gate("https://myblog.example/post/hello", blog_html)
        self.assertFalse(blog["is_monetized_gate"], blog)
        self.assertEqual(blog["families"], 1)

        countdown_html = """
        <html><body>
          <form method="POST">
            <button type="submit" disabled>Please wait 5 seconds</button>
          </form>
        </body></html>
        """
        cd = classify_monetized_gate("https://mirror-host.example/xY92kL", countdown_html, blocked_ads=10, popups_blocked=3)
        self.assertFalse(cd["is_monetized_gate"], cd)
        self.assertEqual(cd["families"], 1)


if __name__ == "__main__":
    unittest.main()
