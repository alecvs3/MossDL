from __future__ import annotations

import asyncio
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from engine.browser_bridge import PROTOCOL_VERSION, NativeProtocolSession
from engine.explore_auth import resolve_effective_auth
from engine.models import ResolvedItem
from engine.secrets import InMemorySecretBackend, SecretManager
from engine.service import EngineService


class TestBrowserSessionAndSignedCapture(unittest.TestCase):
    def test_secret_manager_provider_secrets_roundtrip(self) -> None:
        mgr = SecretManager(InMemorySecretBackend())
        mgr.set_provider_secrets("explore:example.com", {"cookies": "sid=abc", "user_agent": "TestUA/1"})
        self.assertEqual(
            mgr.get_provider_secrets("explore:example.com"),
            {"cookies": "sid=abc", "user_agent": "TestUA/1"},
        )
        mgr.delete_provider_secrets("explore:example.com")
        self.assertEqual(mgr.get_provider_secrets("explore:example.com"), {})

    def test_session_sync_stores_login_cookies_in_keyring_with_scoping_and_clear(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp)
            svc = EngineService(data_dir)
            svc.secrets = SecretManager(InMemorySecretBackend())
            try:
                protocol = NativeProtocolSession(svc.dispatch)
                protocol.handle({
                    "version": PROTOCOL_VERSION,
                    "type": "hello",
                    "request_id": "req-hello",
                    "origin": {"extension_origin": "chrome-extension://dknlgnaknfaoflbmobdknjfjdagieccm"},
                    "capabilities": ["session-sync"],
                })
                ack = protocol.handle({
                    "version": PROTOCOL_VERSION,
                    "type": "session_sync",
                    "request_id": "req-sync",
                    "origin": {
                        "extension_origin": "chrome-extension://dknlgnaknfaoflbmobdknjfjdagieccm",
                        "page_origin": "https://app.example.com",
                    },
                    "session": {
                        "domain": "app.example.com",
                        "page_url": "https://app.example.com/downloads",
                        "user_agent": "Mozilla/5.0 TestBrowser",
                        "cookies": [
                            {"name": "session_id", "value": "super-secret-session-cookie", "domain": "app.example.com", "path": "/", "secure": True},
                            {"name": "auth_sub", "value": "sub-cookie-val", "domain": ".example.com", "path": "/files", "secure": False},
                            {"name": "cf_clearance", "value": "cf-clear-xyz", "domain": ".example.com", "path": "/", "secure": True},
                            {"name": "evil_other", "value": "must-be-dropped", "domain": "unrelated.org", "path": "/", "secure": True},
                        ],
                    },
                })
                self.assertEqual(ack["type"], "session_sync_ack")
                self.assertEqual(ack["result"]["cookie_count"], 3)

                # Secrets must never be stored in SQLite or pending events.
                conn = sqlite3.connect(data_dir / "downloads.sqlite3")
                try:
                    settings_blob = json.dumps(conn.execute("SELECT key, value_json FROM settings").fetchall())
                finally:
                    conn.close()
                events_blob = json.dumps(svc.events.pending())
                self.assertNotIn("super-secret-session-cookie", settings_blob + events_blob)
                self.assertNotIn("sub-cookie-val", settings_blob + events_blob)
                self.assertNotIn("must-be-dropped", settings_blob + events_blob)

                # Clearance cookie also populates host session.
                host_sess = svc.get_host_session("app.example.com")
                self.assertEqual(host_sess.get("cf_clearance"), "cf-clear-xyz")

                # Scoping checks: HTTPS matching host + path vs HTTP + sibling subdomain.
                cookies_https, ua = svc.get_browser_login_cookies("https://app.example.com/files/archive.zip")
                self.assertEqual(ua, "Mozilla/5.0 TestBrowser")
                self.assertEqual(cookies_https.get("session_id"), "super-secret-session-cookie")
                self.assertEqual(cookies_https.get("auth_sub"), "sub-cookie-val")
                self.assertNotIn("evil_other", cookies_https)

                # Secure cookie must NOT go over plain HTTP; host-only cookie must NOT go to sibling host.
                cookies_http_dl, _ = svc.get_browser_login_cookies("http://dl.example.com/files/archive.zip")
                self.assertNotIn("session_id", cookies_http_dl)
                self.assertNotIn("cf_clearance", cookies_http_dl)
                self.assertEqual(cookies_http_dl.get("auth_sub"), "sub-cookie-val")

                # Explore auth helper picks up shared cookies automatically.
                eff_auth = resolve_effective_auth("https://app.example.com/files", None, svc.secrets)
                self.assertEqual(eff_auth.merged_cookies("https://app.example.com/files").get("session_id"), "super-secret-session-cookie")

                # Metadata list and clear RPCs.
                listed = svc.dispatch("browser_sessions_list", {})
                self.assertEqual([s["domain"] for s in listed["sessions"]], ["app.example.com"])
                cleared = svc.dispatch("browser_session_clear", {"domain": "app.example.com"})
                self.assertTrue(cleared["cleared"])
                self.assertEqual(svc.get_browser_login_cookies("https://app.example.com/files")[0], {})
                self.assertEqual(svc.dispatch("browser_sessions_list", {})["sessions"], [])
            finally:
                svc.close()

    def test_signed_url_is_redacted_in_storage_but_preserved_for_ephemeral_transport(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp)
            svc = EngineService(data_dir)
            svc.secrets = SecretManager(InMemorySecretBackend())
            try:
                svc.dispatch("session_register", {"reference": "sess-1", "provider_id": "generic", "expires_at": 4102444800})
                signed = "https://cdn.example.test/file.bin?signature=top-secret-sig&expires=999&keep=1"
                batch_res = svc.dispatch("browser_capture_batch", {
                    "version": PROTOCOL_VERSION,
                    "type": "candidate_batch",
                    "batch_id": "b-signed-1",
                    "request_id": "r-signed-1",
                    "origin": {"extension_origin": "chrome-extension://dknlgnaknfaoflbmobdknjfjdagieccm", "page_origin": "https://example.test"},
                    "page": {"url": "https://example.test/download"},
                    "session_ref": "sess-1",
                    "candidates": [{"url": signed, "filename": "file.bin"}],
                })
                cand = batch_res["batch"]["candidates"][0]
                self.assertNotIn("top-secret-sig", json.dumps(batch_res))
                self.assertEqual(svc._live_capture_urls[("b-signed-1", cand["candidate_id"])], signed)

                # Import via add_task with capture_batch_id (AddUrlWindow path) preserves signed URL ephemerally.
                task_dict = svc.dispatch("add_task", {
                    "url": cand["url"],
                    "destination": str(data_dir / "downloads"),
                    "capture_batch_id": "b-signed-1",
                })
                self.assertNotIn("top-secret-sig", json.dumps(task_dict))
                self.assertEqual(svc._live_task_urls[task_dict["id"]], signed)

                # Also share a login cookie for cdn.example.test and verify _run_transport sees both.
                svc.save_browser_login_session("cdn.example.test", [
                    {"name": "dl_auth", "value": "secret-dl-cookie", "domain": "cdn.example.test", "path": "/", "secure": True},
                ], user_agent="MossTestUA")

                task_obj = svc.store.get(task_dict["id"])
                assert task_obj is not None
                item = ResolvedItem("generic", task_obj.source_url, "file.bin", direct_url=task_obj.source_url)
                captured_items: list[ResolvedItem] = []

                async def fake_download(it, *_args, **_kwargs):
                    captured_items.append(it)
                    return Path(data_dir / "downloads" / "file.bin")

                with patch.object(svc.custom_backend, "download", side_effect=fake_download):
                    asyncio.run(svc._run_transport("custom", task_obj, item, data_dir / "downloads", None, None, None))

                self.assertEqual(len(captured_items), 1)
                self.assertEqual(captured_items[0].direct_url, signed)
                self.assertEqual(captured_items[0].cookies.get("dl_auth"), "secret-dl-cookie")
                self.assertEqual(captured_items[0].headers.get("User-Agent"), "MossTestUA")
                # Persisted task remains cleanly redacted.
                self.assertNotIn("top-secret-sig", json.dumps(svc.store.get(task_dict["id"]).to_dict()))

                # Deleting task and dismissing batch cleans ephemeral live maps.
                svc.dispatch("delete_task", {"id": task_dict["id"]})
                self.assertNotIn(task_dict["id"], svc._live_task_urls)
                svc.dispatch("capture_dismiss", {"batch_ids": ["b-signed-1"]})
                self.assertFalse(any(k[0] == "b-signed-1" for k in svc._live_capture_urls))
            finally:
                svc.close()


if __name__ == "__main__":
    unittest.main()
