from __future__ import annotations
import sys
from pathlib import Path
_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import asyncio
import base64
import codecs
import json
import unittest
import urllib.parse
from pathlib import Path
from unittest.mock import MagicMock, patch

from engine.bypass_vip import BypassVipClient
from engine.shortlink_resolver import RecursiveShortlinkResolver, HopResult
from engine.shortlink_rules import DeepParamDecoder, SpecializedRuleRegistry
from engine.service import EngineService


class ShortlinkBypasserSuiteTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = Path("test_scratch_shortlink_suite")
        self.temp_dir.mkdir(exist_ok=True)
        self.param_decoder = DeepParamDecoder()
        self.rules = SpecializedRuleRegistry()

    def tearDown(self) -> None:
        import shutil
        if self.temp_dir.exists():
            shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_deep_param_decoder_base64_and_variations(self) -> None:
        target = "https://mega.nz/file/sample123#key456"

        # 1. Standard base64 in 'u'
        b64_val = base64.b64encode(target.encode("utf-8")).decode("utf-8")
        url_b64 = f"https://network-loop.com/.safe/redirect.html?u={b64_val}"
        self.assertEqual(self.param_decoder.decode(url_b64), target)

        # 2. Base64 in 'v' (Anchoreth style)
        url_v = f"https://anchoreth.com/r-adsh?t=i&v={b64_val}&s=Title"
        self.assertEqual(self.param_decoder.decode(url_v), target)

        # 3. Reversed Base64 (BASD style)
        rev_b64 = b64_val[::-1]
        url_rev = f"https://faucet-shortener.test/link?dest={rev_b64}"
        self.assertEqual(self.param_decoder.decode(url_rev), target)

        # 4. Hex-encoded ASCII
        hex_val = target.encode("utf-8").hex()
        url_hex = f"https://redirector.test/jump?link={hex_val}"
        self.assertEqual(self.param_decoder.decode(url_hex), target)

        # 5. ROT13
        rot13_val = codecs.encode(target, "rot_13")
        quoted_rot13 = urllib.parse.quote(rot13_val)
        url_rot13 = f"https://cpm-redirect.test/out?url={quoted_rot13}"
        self.assertEqual(self.param_decoder.decode(url_rot13), target)

        # 6. URL in path
        url_in_path = f"https://shortener.test/go/{target}"
        self.assertEqual(self.param_decoder.decode(url_in_path), target)

    def test_ouo_rule_transformation(self) -> None:
        ouo_url = "https://ouo.io/AbCdEf"
        transformed = self.rules.match_and_bypass(ouo_url)
        self.assertEqual(transformed, "https://ouo.io/xreallcygo/AbCdEf")

        ouo_press = "https://ouo.press/123456"
        transformed_press = self.rules.match_and_bypass(ouo_press)
        self.assertEqual(transformed_press, "https://ouo.io/xreallcygo/123456")

        # shrink-service.it de-loop
        shrink_url = "https://www.shrink-service.it/btn/gmFFCC"
        transformed_shrink = self.rules.match_and_bypass(shrink_url)
        self.assertEqual(transformed_shrink, "https://adshnk.com/gmFFCC")

    def test_rekonise_json_scraper(self) -> None:
        html_content = '''
        <!DOCTYPE html>
        <html>
        <head>
            <script>
                window.__INITIAL_STATE__ = {
                    "campaign": {
                        "id": "12345",
                        "target_url": "https://mediafire.com/file/my_archive.zip/file"
                    }
                };
            </script>
        </head>
        <body></body>
        </html>
        '''
        extracted = self.rules.parse_rekonise_campaign(html_content, "https://rekonise.com/sample-campaign")
        self.assertEqual(extracted, "https://mediafire.com/file/my_archive.zip/file")

    def test_bypass_vip_client_mock_and_offline_fallback(self) -> None:
        client = BypassVipClient()

        # Mock successful API response
        mock_response = json.dumps({"status": "success", "result": "https://gofile.io/d/resolved123"}).encode("utf-8")
        mock_http_resp = MagicMock()
        mock_http_resp.status = 200
        mock_http_resp.read.return_value = mock_response
        mock_http_resp.__enter__.return_value = mock_http_resp

        with patch("engine.route_http.urlopen", return_value=mock_http_resp):
            resolved = client.resolve("https://linkvertise.com/123/example")
            self.assertEqual(resolved, "https://gofile.io/d/resolved123")

        # Mock rate limit or server error response
        mock_err_resp = json.dumps({"status": "error", "message": "Rate limited"}).encode("utf-8")
        mock_http_err = MagicMock()
        mock_http_err.status = 200
        mock_http_err.read.return_value = mock_err_resp
        mock_http_err.__enter__.return_value = mock_http_err

        with patch("engine.route_http.urlopen", return_value=mock_http_err):
            resolved_err = client.resolve("https://linkvertise.com/123/example")
            self.assertIsNone(resolved_err)

        # Disabled client returns None immediately
        client.configure(enabled=False)
        self.assertIsNone(client.resolve("https://linkvertise.com/123/example"))

    def test_wrapper_with_release_title_reaches_the_file_host(self) -> None:
        target = "https://vikingfile.com/f/fixture"
        token = urllib.parse.quote(base64.b64encode(target.encode()).decode())
        url = f"https://anchoreth.com/r-adsh?t=i&v={token}&s=[Site]+RY-1.rar"
        resolver = RecursiveShortlinkResolver()
        final_url, hops = asyncio.run(resolver.resolve_chain(url))
        self.assertEqual((final_url, [h.strategy for h in hops]), (target, ["param_extract"]))

        # The way Explore reaches it: a mirror form that answers with the wrapper.
        async def fetch(*_args, **_kwargs):
            return 302, "text/html", {"Location": url}, "", url
        with patch.object(resolver, "_fetch", side_effect=fetch):
            final_url, _ = asyncio.run(resolver.resolve_chain(
                "https://blog.example/processing/", method="POST", form_data={"link_key": "1"}))
        self.assertEqual(final_url, target)

    def test_downloads_carrying_other_addresses_are_not_unwrapped(self) -> None:
        resolver = RecursiveShortlinkResolver()
        home = base64.b64encode(b"https://anchoreth.com/home").decode()
        other = base64.b64encode(b"https://elsewhere.example/page").decode()
        for url in (
            "https://h.example/get?file=a.rar",
            "https://h.example/dl.php?name=a.zip&r=https://h.example/home",
            "https://h.example/download?filename=a.zip&redirect=https://h.example/login",
            "https://h.example/proxy?url=https://files.example/a.zip&sig=abc",
            "https://h.example/dl?file=a.zip&u=https://h.example/user/1",
            "https://debrid.example/dl?file=a.zip&link=https://vikingfile.com/f/x",
            f"https://anchoreth.com/r-adsh?v={home}&s=a.rar",
            f"https://anchoreth.com/r-adsh?v={other}&s=a.rar",
        ):
            with self.subTest(url=url):
                self.assertEqual(asyncio.run(resolver.resolve_chain(url)), (url, []))

    def test_network_loop_adshrink_anchoreth_chain(self) -> None:
        resolver = RecursiveShortlinkResolver(max_hops=10)
        start_url = "https://network-loop.com/.safe/redirect.html?u=aHR0cHM6Ly93d3cuc2hyaW5rLXNlcnZpY2UuaXQvYnRuL2dtRkZDQw=="

        async def run_res():
            return await resolver.resolve_chain(start_url)

        # Keep this regression test deterministic and offline. The resolver's
        # first two hops are real parsing/rule behavior; the third-party API is
        # represented by the same safe terminal URL it would return.
        with patch.object(resolver.rules, "query_adshrink_api",
                          return_value="https://mega.nz/file/fixture#key"):
            final_url, hops = asyncio.run(run_res())
        self.assertTrue(final_url.startswith("https://mega.nz/file/"))
        self.assertGreaterEqual(len(hops), 3)
        strategies = [h.strategy for h in hops]
        self.assertIn("param_extract", strategies)
        self.assertIn("rule_rewrite", strategies)
        self.assertIn("adshrink_api_resolve", strategies)

    def test_service_shortlink_rpcs(self) -> None:
        service = EngineService(self.temp_dir / "service_data")
        try:
            # Test supported hosts listing
            hosts_info = service.dispatch("shortlink_list_supported_hosts", {})
            self.assertIn("catalog_hosts_count", hosts_info)
            self.assertGreater(hosts_info["catalog_hosts_count"], 100)
            self.assertIn("tier0_strategies", hosts_info)
            self.assertIn("tier1_specialized_rules", hosts_info)

            # Test bypass.vip configuration
            cfg = service.dispatch("shortlink_bypass_vip_config", {
                "base_url": "https://custom.bypass.test/api",
                "enabled": True,
                "api_key": "secret_token_123",
            })
            self.assertTrue(cfg["configured"])
            self.assertEqual(cfg["base_url"], "https://custom.bypass.test/api")
        finally:
            service.close()


    def test_bluemediafiles_obfuscated_token_and_lowercase_ct_resolution(self):
        # Construct an authentic half-split stride token whose decoded output is "SECRET_OK_1234"
        # Forward half indices (len//2 - 5 down by 2 -> 0) and second half (len//2 + 4 up by 2 -> len)
        raw_secret = "abcdef123456"
        chars = ["X"] * 84
        # half = 42; range(37, -1, -2) has 19 slots, range(46, 84, 2) has 19 slots.
        # Put raw_secret[:6] in reverse-stride slots and raw_secret[6:] in forward-stride slots.
        token_list = ["Z"] * 84
        half = len(token_list) // 2
        slots = list(range(half - 5, -1, -2)) + list(range(half + 4, len(token_list), 2))
        expected_decoded = "".join(["A"] * len(slots))
        for idx, ch in zip(slots, expected_decoded):
            token_list[idx] = ch
        token = "".join(token_list)
        bmf_html = (
            "<html><script>"
            f"function _0x205a(){{return ['{token}','/get-url.php?url='];}}"
            "</script></html>"
        )
        expected_gate = f"https://bluemediafiles.com/get-url.php?url={expected_decoded}"
        final_megaup = "https://megaup.net/abc123/Attack.on.Titan.3-RUNE.part1.rar"

        resolver = RecursiveShortlinkResolver()
        def mock_fetch(u):
            if "url-generator.php" in u:
                # Empty content-type (HTTP/2 / stripped header) must still inspect HTML
                return (200, "", {}, bmf_html, u)
            if u == expected_gate:
                return (302, "text/html", {"location": final_megaup}, "", u)
            return (404, "text/plain", {}, "", u)

        resolver.http_fetcher = mock_fetch
        start_url = "https://bluemediafiles.com/url-generator.php?url=RAW"
        resolved_url, hops = asyncio.run(resolver.resolve_chain(start_url))
        self.assertEqual(resolved_url, final_megaup)
        self.assertEqual([h.strategy for h in hops], ["bluemediafiles_token_decode", "http_redirect"])


if __name__ == "__main__":
    unittest.main()
