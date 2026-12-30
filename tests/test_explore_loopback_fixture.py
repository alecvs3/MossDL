"""Smoke tests for the deterministic Wave 7 Explore loopback adversarial fixture server."""
from __future__ import annotations

import unittest
import urllib.request

from tests.fixtures.explore_loopback.server import LoopbackExploreServer, SAMPLE_ZIP, VALID_PNG


class ExploreLoopbackFixtureTests(unittest.TestCase):
    def test_file_range_probe_and_favicons(self) -> None:
        with LoopbackExploreServer() as srv:
            req = urllib.request.Request(f"{srv.base_url}/file/sample.zip", headers={"Range": "bytes=0-3"})
            with urllib.request.urlopen(req, timeout=5) as resp:
                self.assertEqual(resp.status, 206)
                self.assertEqual(resp.read(), b"PK\x03\x04")
                self.assertIn("sample-pack.zip", resp.headers.get("Content-Disposition", ""))
                self.assertEqual(resp.headers.get("Content-Range"), f"bytes 0-3/{len(SAMPLE_ZIP)}")

            with urllib.request.urlopen(f"{srv.base_url}/favicon.ico", timeout=5) as resp:
                self.assertEqual(resp.read(), VALID_PNG)

    def test_shortlink_chain_and_adversarial_pages_served(self) -> None:
        with LoopbackExploreServer() as srv:
            with urllib.request.urlopen(f"{srv.base_url}/short/chain/0", timeout=5) as resp:
                html = resp.read().decode("utf-8")
                self.assertIn("step_token", html)
                self.assertTrue(resp.geturl().endswith("/short/chain/2"))

            post = urllib.request.Request(
                f"{srv.base_url}/short/chain/2",
                data=b"step_token=valid-hop-2",
                method="POST",
            )
            with urllib.request.urlopen(post, timeout=5) as resp:
                html = resp.read().decode("utf-8")
                self.assertIn("/file/sample.zip", html)

            for path in (
                "/follow/countdown",
                "/follow/agree",
                "/follow/popunder",
                "/follow/adblock-locked",
                "/follow/collection",
                "/follow/page-window",
                "/opendir/",
            ):
                with urllib.request.urlopen(f"{srv.base_url}{path}", timeout=5) as resp:
                    self.assertEqual(resp.status, 200, path)


if __name__ == "__main__":
    unittest.main()
