import asyncio
import hashlib
import json
import os
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from types import SimpleNamespace

from benchmark.explore_corpus.v5_agent_harness import _require_clearcote, step_click_clearcote, export_adversarial_dataset
from benchmark.explore_corpus.v5_dataset import extract_context_features, verified_mirror_labels
from benchmark.explore_corpus.v5_evidence import ClickEvidence, validate_network, context_vector


class Request:
    resource_type = "fetch"
    redirected_from = None


class EvidenceTests(unittest.TestCase):
    def test_json_attachment_does_not_mask_named_binary(self):
        tap = ClickEvidence(SimpleNamespace(on=lambda *_: None))
        tap.begin()
        req = Request()
        tap.request(req)
        res = SimpleNamespace(request=req, status=200, url="https://ads.test/api",
                              headers={"content-type": "application/json; charset=utf-8",
                                       "content-disposition": "attachment; filename=f.txt"})
        tap.response(res)
        self.assertFalse(tap.done.is_set())
        res.url = "https://ads.test/fire.js"
        res.headers = {"content-type": "application/octet-stream"}
        tap.response(res)
        self.assertFalse(tap.done.is_set())
        res.url = "https://video.test/master.m3u8"
        res.headers = {"content-type": "application/octet-stream"}
        tap.response(res)
        self.assertFalse(tap.done.is_set())
        res.url = "https://video.test/file_2_002.ts"
        for mime in ("application/octet-stream", "video/mp2t"):
            res.headers = {"content-type": mime}
            tap.response(res)
            self.assertFalse(tap.done.is_set())
        req = Request()
        req.resource_type = "document"
        tap.request(req)
        res.request = req
        res.headers = {"content-type": "application/zip"}
        res.url = "https://cdn.test/game%201.zip?token=secret"
        tap.response(res)
        self.assertEqual(tap.file["filename"], "game 1.zip")
        self.assertEqual([e["kind"] for e in tap.finish()], ["json", "other", "other", "other", "other", "file"])

    def test_response_name_excludes_ambiguous_paths_and_respects_header(self):
        for path, header, expected in [
            ("download?name=game.zip", "", None), ("game.zip/", "", None),
            ("game%2Ffile.zip", "", None), ("game.zip", "attachment; filename=actual.zip", "actual.zip"),
        ]:
            tap = ClickEvidence(SimpleNamespace(on=lambda *_: None))
            tap.begin()
            req = Request()
            req.resource_type = "document"
            tap.request(req)
            tap.response(SimpleNamespace(request=req, status=200, url="https://cdn.test/" + path,
                                         headers={"content-type": "application/zip", "content-disposition": header}))
            self.assertEqual(tap.file["filename"], expected)

    def test_binary_verification_traffic_does_not_end_click(self):
        tap = ClickEvidence(SimpleNamespace(on=lambda *_: None))
        tap.begin()
        req = Request()
        tap.request(req)
        res = SimpleNamespace(request=req, headers={"content-type": "application/octet-stream"}, status=200)
        for url in ("https://api.hcaptcha.com/check", "https://www.google.com/recaptcha/api2",
                    "https://example.test/cdn-cgi/challenge-platform/api"):
            res.url = url
            tap.response(res)
            tap.observe_download(SimpleNamespace(url=url, suggested_filename="challenge"))
            self.assertFalse(tap.done.is_set())
        res.url = "https://files.test/release?from=api.hcaptcha.com"
        tap.response(res)
        self.assertEqual(tap.file["url"], res.url)
        self.assertEqual([e["kind"] for e in tap.finish()], ["other"] * 3 + ["file"])

    def test_click_boundary(self):
        tap = ClickEvidence(SimpleNamespace(on=lambda *_: None))
        req = Request()
        res = SimpleNamespace(request=req, headers={"content-type": "application/zip"},
                              status=200, url="https://example.test/?secret")
        tap.request(req)
        tap.begin()
        tap.response(res)
        self.assertFalse(tap.done.is_set())
        tap.request(req)
        tap.finish()
        tap.begin()
        tap.response(res)
        self.assertFalse(tap.done.is_set())
        res.status = 403
        tap.request(req)
        for _ in range(50):
            tap.response(res)
        self.assertFalse(tap.done.is_set())
        res.status = 200
        tap.response(res)
        self.assertTrue(tap.done.is_set())
        events = tap.finish()
        validate_network(events)
        self.assertEqual(len(events), 32)
        self.assertNotIn("secret", json.dumps(events))
        with self.assertRaises(ValueError):
            validate_network([dict(events[0], url=res.url)])
        with self.assertRaises(ValueError):
            context_vector({"html": "secret"})

    @unittest.skipUnless(os.getenv("MOSSDL_TEST_CLEARCOTE_V5") == "1", "opt-in local Clearcote")
    def test_automatic_route_probe(self):
        records = asyncio.run(export_adversarial_dataset())
        self.assertEqual({r["split"] for r in records}, {"development"})
        downloads = [r for r in records if r["terminal"]["status"] == "verified_download"]
        self.assertEqual(len(downloads), 3)
        for record in downloads:
            hop = record["hops"][-1]
            self.assertTrue(any(e["kind"] == "probe_file" for e in hop["network_v1"]))
            self.assertTrue(all("context_v1" in c for c in hop["candidates"]))

    @unittest.skipUnless(os.getenv("MOSSDL_TEST_CLEARCOTE_V5") == "1", "opt-in local Clearcote")
    def test_independent_mirrors(self):
        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                asyncio.run(self.replay(f"http://127.0.0.1:{server.server_port}"))
            finally:
                server.shutdown()
                thread.join()

    async def replay(self, origin):
        from patchright.async_api import async_playwright
        digest = hashlib.sha256(PAYLOAD).hexdigest()

        def verify(result):
            return {"verified": result.direct_url in {origin + "/a", origin + "/b", origin + "/c"},
                    "sha256": digest}

        async with async_playwright() as driver:
            browser = await driver.chromium.launch(executable_path=str(_require_clearcote()))
            try:
                records = [await step_click_clearcote(origin, [i], browser=browser, settle_ms=500,
                                                      payload_verifier=verify if i < 3 else None)
                           for i in range(5)]
            finally:
                await browser.close()
        self.assertEqual(records[3]["terminal"]["status"], "observed_download")
        self.assertEqual(records[4]["terminal"]["status"], "dead_or_empty")
        labels = verified_mirror_labels(records, expected_sha256=digest)
        self.assertEqual(labels["valid_indices"], [0, 1, 2])
        self.assertEqual(labels["unknown_indices"], [3, 4, 5])
        self.assertEqual(labels["candidate_ranks"], {"0": 1, "1": 1, "2": 1})
        hop = records[0]["hops"][0]
        self.assertEqual([e["kind"] for e in hop["network_v1"]], ["json", "redirect", "file"])
        self.assertNotIn("SECRET", json.dumps(records))
        self.assertEqual(hop["candidates"][0]["context_v1"]["mirror"], 1)
        self.assertEqual(hop["candidates"][5]["context_v1"]["advert"], 1)
        rows = extract_context_features(hop)
        self.assertEqual(rows, extract_context_features(records[4]["hops"][0]))
        self.assertEqual(len(rows[0]), 50)


PAYLOAD = b"fixture bytes"


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        return

    def do_GET(self):
        if self.path == "/":
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(b"""<script>fetch('/background')</script>
                <h2>Mirrors</h2><div>Linux 12 MB SECRET
                <button onclick="fetch('/meta?SECRET').then(()=>fetch('/redirect'))">A</button>
                <button onclick="fetch('/b')">B</button><button onclick="fetch('/c')">C</button>
                <button onclick="fetch('/d')">D</button><button>Idle</button></div>
                <section>Sponsored<button>Go</button></section>""")
        elif self.path == "/redirect":
            self.send_response(302)
            self.send_header("Location", "/a")
            self.end_headers()
        else:
            meta = self.path.startswith("/meta")
            self.send_response(200)
            self.send_header("Content-Type", "application/json" if meta else "application/zip")
            self.end_headers()
            self.wfile.write(b'{"token":"SECRET"}' if meta else PAYLOAD)
