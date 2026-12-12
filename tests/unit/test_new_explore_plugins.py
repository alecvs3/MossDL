"""Offline unit tests for Phase 6 live_convoluted corpus and new mod-locker plugins."""
from __future__ import annotations

import importlib.util
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from benchmark.explore_corpus.eval_corpus import DEFAULT_LIVE_CONVOLUTED_PATH, run_evaluation
from benchmark.explore_corpus.loader import load_corpus, validate_corpus
from benchmark.explore_corpus.plugin_gap import DEFAULT_PLUGINS_INDEX, PluginGapAnalyzer, PluginIndexMatcher
from engine.errors import NeedsCaptcha, NeedsUser, ProviderMappedError, ProviderUnavailable
from engine.plugins import PluginRegistry
from engine.providers.mod_lockers import ModsfireProvider, ShareModsProvider, SimFileShareProvider

REPO_ROOT = Path(__file__).resolve().parents[2]


class _FakeResponse:
    """Minimal streaming HTTP response double for engine.http_client.request."""

    def __init__(
        self,
        body: bytes,
        *,
        status: int = 200,
        url: str = "https://example.invalid/file",
        headers: dict[str, str] | None = None,
    ) -> None:
        self._buf = io.BytesIO(body)
        self.status = status
        self._url = url
        self.headers = headers or {}

    def read(self, n: int = -1) -> bytes:
        return self._buf.read(n)

    def geturl(self) -> str:
        return self._url

    def __enter__(self) -> "_FakeResponse":
        return self

    def __exit__(self, *args: object) -> bool:
        return False


def _load_plugin_hooks(plugin_id: str):
    hooks_path = REPO_ROOT / "plugins" / plugin_id / "hooks.py"
    spec = importlib.util.spec_from_file_location(f"test_hooks_{plugin_id}", hooks_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class TestLiveConvolutedCorpus(unittest.TestCase):
    def test_schema_real_urls_and_zero_split_overlap(self) -> None:
        self.assertTrue(DEFAULT_LIVE_CONVOLUTED_PATH.is_file())
        report = validate_corpus(
            DEFAULT_LIVE_CONVOLUTED_PATH,
            min_domains=30,
            check_ratios=False,
            raise_on_error=True,
        )
        self.assertTrue(report.ok)
        self.assertGreaterEqual(report.total_entries, 30)
        self.assertEqual(report.unique_domains, report.total_entries)
        self.assertEqual(set(report.split_counts.keys()), {"train", "val", "frozen_holdout"})

        entries = load_corpus(DEFAULT_LIVE_CONVOLUTED_PATH, validate=False)
        by_split: dict[str, set[str]] = {"train": set(), "val": set(), "frozen_holdout": set()}
        for e in entries:
            by_split[e.split].add(e.domain)
            self.assertNotIn("example.com", e.domain)
            self.assertFalse(e.domain.endswith(".test"))
            self.assertNotIn("localhost", e.domain)
            self.assertIn(e.tier, {"hard_chain", "normal"})

        self.assertEqual(len(by_split["train"] & by_split["val"]), 0)
        self.assertEqual(len(by_split["train"] & by_split["frozen_holdout"]), 0)
        self.assertEqual(len(by_split["val"] & by_split["frozen_holdout"]), 0)

    def test_gap_analyzer_pre_and_post_new_plugins(self) -> None:
        raw = json.loads(DEFAULT_LIVE_CONVOLUTED_PATH.read_text(encoding="utf-8"))
        sites = raw["sites"]

        # Simulate pre-Phase-6 index without the 3 new plugins to verify empirical top-3 ranking
        idx_data = json.loads(DEFAULT_PLUGINS_INDEX.read_text(encoding="utf-8"))
        filtered_plugins = [
            p for p in idx_data["plugins"]
            if (p.get("manifest") or {}).get("id") not in {"modsfire", "simfileshare", "sharemods"}
        ]
        with tempfile.TemporaryDirectory() as tmp:
            pre_idx = Path(tmp) / "pre_plugins_index.json"
            pre_idx.write_text(json.dumps({"plugins": filtered_plugins}), encoding="utf-8")
            pre_report = PluginGapAnalyzer(index_path=pre_idx).analyze(sites)
            top3_missing = [m["host"] for m in pre_report["missing_hosts"][:3]]
            self.assertEqual(top3_missing, ["modsfire.com", "simfileshare.net", "sharemods.com"])
            self.assertEqual(pre_report["missing_hosts"][0]["suggested_priority"], "P0")
            self.assertEqual(pre_report["missing_hosts"][1]["suggested_priority"], "P0")

        # Verify post-Phase-6 index covers all 3 top hosts
        post_report = PluginGapAnalyzer(index_path=DEFAULT_PLUGINS_INDEX).analyze(sites)
        post_missing_hosts = {m["host"] for m in post_report["missing_hosts"]}
        self.assertNotIn("modsfire.com", post_missing_hosts)
        self.assertNotIn("simfileshare.net", post_missing_hosts)
        self.assertNotIn("sharemods.com", post_missing_hosts)
        self.assertGreater(post_report["summary"]["supported_hits"], pre_report["summary"]["supported_hits"])

    def test_eval_corpus_convoluted_live_flag_offline(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            report = run_evaluation(
                split="val",
                mode="offline",
                snapshots_dir=Path(tmp),
                convoluted_live=True,
            )
            self.assertEqual(report["split"], "val")
            self.assertGreaterEqual(report["summary"]["overall"]["total"], 5)


class TestModsfireProvider(unittest.TestCase):
    def test_match(self) -> None:
        self.assertTrue(ModsfireProvider.match("https://modsfire.com/AbCd1234"))
        self.assertTrue(ModsfireProvider.match("https://www.modsfire.com/d/AbCd1234"))
        self.assertFalse(ModsfireProvider.match("https://example.org/AbCd1234"))

    def test_resolve_two_step_direct_extraction(self) -> None:
        landing_html = (
            b"<html><head><title>Audi_R8_v1.2.scs - ModsFire</title></head><body>"
            b"<h1 class='name-file'>Audi_R8_v1.2.scs</h1>"
            b"<a class='download-button' href='/d/AbCd1234'>Download Link</a>"
            b"</body></html>"
        )
        responses = [
            _FakeResponse(landing_html, url="https://modsfire.com/AbCd1234", headers={"Content-Type": "text/html"}),
            _FakeResponse(
                b"PK\x03\x04binaryzipbytes",
                status=206,
                url="https://cdn2.modsfire.com/files/Audi_R8_v1.2.scs?token=xyz",
                headers={
                    "Content-Type": "application/octet-stream",
                    "Content-Disposition": 'attachment; filename="Audi_R8_v1.2.scs"',
                    "Content-Range": "bytes 0-15/1048576",
                },
            ),
        ]
        with mock.patch("engine.http_client.request", side_effect=responses):
            items = ModsfireProvider.resolve("https://modsfire.com/AbCd1234")
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].provider, "modsfire")
        self.assertEqual(items[0].display_name, "Audi_R8_v1.2.scs")
        self.assertEqual(items[0].size, 1048576)
        self.assertIn("cdn2.modsfire.com", items[0].direct_url or "")

    def test_resolve_captcha_raises_needs_captcha(self) -> None:
        captcha_html = b"<html><body><div class='cf-turnstile' data-sitekey='abc'></div></body></html>"
        with mock.patch("engine.http_client.request", return_value=_FakeResponse(captcha_html, url="https://modsfire.com/AbCd1234")):
            with self.assertRaises(NeedsCaptcha):
                ModsfireProvider.resolve("https://modsfire.com/AbCd1234")

    def test_resolve_countdown_raises_needs_user(self) -> None:
        countdown_html = b"<html><body><p>Please wait 5 seconds remaining before download.</p></body></html>"
        with mock.patch("engine.http_client.request", return_value=_FakeResponse(countdown_html, url="https://modsfire.com/AbCd1234")):
            with self.assertRaises(NeedsUser) as ctx:
                ModsfireProvider.resolve("https://modsfire.com/AbCd1234")
            self.assertEqual(ctx.exception.action, "browser_handoff")

    def test_resolve_html_prefix_on_download_rejected(self) -> None:
        landing_html = b"<html><body><a href='/d/AbCd1234'>Download</a></body></html>"
        fake_binary_is_html = b"<!DOCTYPE html><html><body>Rate limited</body></html>"
        responses = [
            _FakeResponse(landing_html, url="https://modsfire.com/AbCd1234"),
            _FakeResponse(fake_binary_is_html, url="https://modsfire.com/d/AbCd1234", headers={"Content-Type": "application/octet-stream"}),
        ]
        with mock.patch("engine.http_client.request", side_effect=responses):
            with self.assertRaises(NeedsUser):
                ModsfireProvider.resolve("https://modsfire.com/AbCd1234")

    def test_resolve_404_raises_not_found(self) -> None:
        with mock.patch("engine.http_client.request", return_value=_FakeResponse(b"Not Found", status=404)):
            with self.assertRaises(ProviderMappedError) as ctx:
                ModsfireProvider.resolve("https://modsfire.com/missing")
            self.assertEqual(ctx.exception.category, "not_found")


class TestSimFileShareProvider(unittest.TestCase):
    def test_match(self) -> None:
        self.assertTrue(SimFileShareProvider.match("https://simfileshare.net/download/3141592/"))
        self.assertTrue(SimFileShareProvider.match("https://www.simfileshare.net/filedetails/3141592/"))
        self.assertTrue(SimFileShareProvider.match("https://simfil.es/3141592"))
        self.assertFalse(SimFileShareProvider.match("https://mediafire.com/file/abc"))

    def test_resolve_shortlink_direct_fastpath(self) -> None:
        resp = _FakeResponse(
            b"DBPF\x02\x00\x00\x00packagebytes",
            status=206,
            url="https://cdn.simfileshare.net/download/3141592/KiaraZurk_ChainSkirt.package",
            headers={
                "Content-Type": "application/octet-stream",
                "Content-Disposition": 'attachment; filename="KiaraZurk_ChainSkirt.package"',
                "Content-Range": "bytes 0-19/524288",
            },
        )
        with mock.patch("engine.http_client.request", return_value=resp):
            items = SimFileShareProvider.resolve("https://simfil.es/3141592")
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].provider, "simfileshare")
        self.assertEqual(items[0].display_name, "KiaraZurk_ChainSkirt.package")
        self.assertEqual(items[0].size, 524288)

    def test_resolve_filedetails_html_extraction(self) -> None:
        details_html = (
            b"<html><head><title>NarmaGarden.zip - SimFileShare</title></head><body>"
            b"<h1>NarmaGarden.zip</h1>"
            b"<a href='/download/998877/'>Download File</a>"
            b"</body></html>"
        )
        responses = [
            _FakeResponse(details_html, url="https://simfileshare.net/filedetails/998877/", headers={"Content-Type": "text/html"}),
            _FakeResponse(
                b"PK\x03\x04zippayload",
                status=200,
                url="https://cdn.simfileshare.net/download/998877/NarmaGarden.zip",
                headers={"Content-Type": "application/zip", "Content-Length": "4096"},
            ),
        ]
        with mock.patch("engine.http_client.request", side_effect=responses):
            items = SimFileShareProvider.resolve("https://simfileshare.net/filedetails/998877/")
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].display_name, "NarmaGarden.zip")
        self.assertEqual(items[0].size, 4096)

    def test_resolve_cloudflare_raises_needs_captcha(self) -> None:
        cf_html = b"<html><title>Just a moment...</title><body>challenge-platform</body></html>"
        with mock.patch("engine.http_client.request", return_value=_FakeResponse(cf_html, status=403)):
            with self.assertRaises(NeedsCaptcha):
                SimFileShareProvider.resolve("https://simfileshare.net/filedetails/998877/")


class TestShareModsProvider(unittest.TestCase):
    def test_match(self) -> None:
        self.assertTrue(ShareModsProvider.match("https://sharemods.com/abc123def456/Sud_de_France.scs.html"))
        self.assertTrue(ShareModsProvider.match("https://www.sharemods.com/abc123def456"))
        self.assertFalse(ShareModsProvider.match("https://modsbase.com/abc123"))

    def test_resolve_two_stage_post_form_flow(self) -> None:
        stage1_html = (
            b"<html><head><title>Download Sud_de_France.scs</title></head><body>"
            b"<form method='POST' action=''>"
            b"<input type='hidden' name='op' value='download1'>"
            b"<input type='hidden' name='id' value='abc123def456'>"
            b"<input type='hidden' name='rand' value='r1'>"
            b"<input type='submit' name='method_free' value='Free Download'>"
            b"</form></body></html>"
        )
        stage2_html = (
            b"<html><body>"
            b"<form method='POST' action=''>"
            b"<input type='hidden' name='op' value='download2'>"
            b"<input type='hidden' name='id' value='abc123def456'>"
            b"<input type='hidden' name='rand' value='r2'>"
            b"</form></body></html>"
        )
        stage3_html = (
            b"<html><body>"
            b"<a id='downloadbtn' href='https://s14.sharemods.com/d/token999/Sud_de_France.scs'>Download Ready</a>"
            b"</body></html>"
        )
        file_resp = _FakeResponse(
            b"SCS#\x01\x00\x00\x00maparchive",
            status=206,
            url="https://s14.sharemods.com/d/token999/Sud_de_France.scs",
            headers={
                "Content-Type": "application/octet-stream",
                "Content-Range": "bytes 0-17/209715200",
            },
        )
        responses = [
            _FakeResponse(stage1_html, url="https://sharemods.com/abc123def456/Sud_de_France.scs.html"),
            _FakeResponse(stage2_html, url="https://sharemods.com/abc123def456/Sud_de_France.scs.html"),
            _FakeResponse(stage3_html, url="https://sharemods.com/abc123def456/Sud_de_France.scs.html"),
            file_resp,
        ]
        with mock.patch("engine.http_client.request", side_effect=responses) as req_mock:
            items = ShareModsProvider.resolve("https://sharemods.com/abc123def456/Sud_de_France.scs.html")

        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].provider, "sharemods")
        self.assertEqual(items[0].display_name, "Sud_de_France.scs")
        self.assertEqual(items[0].size, 209715200)
        self.assertIn("s14.sharemods.com/d/token999", items[0].direct_url or "")
        # Confirm both POST stages fired with form-encoded payloads
        self.assertEqual(req_mock.call_args_list[1].args[0], "POST")
        self.assertIn(b"op=download1", req_mock.call_args_list[1].kwargs["data"])
        self.assertEqual(req_mock.call_args_list[2].args[0], "POST")
        self.assertIn(b"op=download2", req_mock.call_args_list[2].kwargs["data"])

    def test_resolve_recaptcha_on_stage2_raises_needs_captcha(self) -> None:
        stage1_html = (
            b"<html><body><form method='POST'>"
            b"<input type='hidden' name='op' value='download1'>"
            b"<input type='hidden' name='id' value='abc123'>"
            b"</form></body></html>"
        )
        stage2_captcha = b"<html><body><div class='g-recaptcha' data-sitekey='key'></div></body></html>"
        responses = [
            _FakeResponse(stage1_html, url="https://sharemods.com/abc123/mod.scs.html"),
            _FakeResponse(stage2_captcha, url="https://sharemods.com/abc123/mod.scs.html"),
        ]
        with mock.patch("engine.http_client.request", side_effect=responses):
            with self.assertRaises(NeedsCaptcha):
                ShareModsProvider.resolve("https://sharemods.com/abc123/mod.scs.html")

    def test_resolve_missing_form_raises_unavailable(self) -> None:
        with mock.patch("engine.http_client.request", return_value=_FakeResponse(b"<html><body>Empty</body></html>")):
            with self.assertRaises(ProviderUnavailable):
                ShareModsProvider.resolve("https://sharemods.com/abc123/mod.scs.html")


class TestPluginIndexAndHooksIntegration(unittest.TestCase):
    def test_plugins_index_and_registry_match_all_three(self) -> None:
        matcher = PluginIndexMatcher(index_path=DEFAULT_PLUGINS_INDEX)
        self.assertEqual(matcher.match("https://modsfire.com/abc123"), (True, "modsfire"))
        self.assertEqual(matcher.match("https://simfileshare.net/download/12345/"), (True, "simfileshare"))
        self.assertEqual(matcher.match("https://simfil.es/12345"), (True, "simfileshare"))
        self.assertEqual(matcher.match("https://sharemods.com/xyz/pack.scs.html"), (True, "sharemods"))

        registry = PluginRegistry()
        self.assertEqual(registry.provider_for("https://modsfire.com/abc123"), "modsfire")
        self.assertEqual(registry.provider_for("https://simfileshare.net/download/12345/"), "simfileshare")
        self.assertEqual(registry.provider_for("https://simfil.es/12345"), "simfileshare")
        self.assertEqual(registry.provider_for("https://sharemods.com/xyz/pack.scs.html"), "sharemods")

    def test_hooks_resolve_and_refresh_contract(self) -> None:
        for pid, url, provider_cls in (
            ("modsfire", "https://modsfire.com/abc123", ModsfireProvider),
            ("simfileshare", "https://simfil.es/12345", SimFileShareProvider),
            ("sharemods", "https://sharemods.com/xyz/pack.scs.html", ShareModsProvider),
        ):
            hooks = _load_plugin_hooks(pid)
            fake_item = mock.Mock()
            fake_item.to_dict.return_value = {"provider_id": pid, "source_url": url, "name": "pack.zip"}
            with mock.patch.object(provider_cls, "resolve", return_value=[fake_item]) as res_mock:
                out = hooks.resolve({"url": url})
                self.assertEqual(out, [{"provider_id": pid, "source_url": url, "name": "pack.zip"}])
                refreshed = hooks.refresh({"item": {"source_url": url}})
                self.assertEqual(refreshed, out)
                self.assertEqual(res_mock.call_count, 2)


if __name__ == "__main__":
    unittest.main()
