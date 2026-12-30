"""Route safety at the Rust -> Python boundary.

`resolve_task_for_rust` must look links up on the download's own route with its own account,
and a download the Rust orchestrator hands over must actually be taken. Nothing here touches
a real VPN, proxy or site: resolvers, adapters and the runner are replaced.
"""
from __future__ import annotations

import os
import tempfile
import threading
import unittest
from contextlib import contextmanager
from pathlib import Path

from engine import route_http
from engine.models import DownloadTask, ResolvedItem
from engine.service import EngineService

URL = "https://locker.example/f/abc"


@contextmanager
def _engine(owner: str | None = None):
    previous = os.environ.get("MOSSDL_SCHEDULER_OWNER")
    if owner:
        os.environ["MOSSDL_SCHEDULER_OWNER"] = owner
    with tempfile.TemporaryDirectory() as tmp:
        svc = EngineService(tmp)
        try:
            yield svc
        finally:
            svc.close()
            if previous is None:
                os.environ.pop("MOSSDL_SCHEDULER_OWNER", None)
            else:
                os.environ["MOSSDL_SCHEDULER_OWNER"] = previous


def _task(svc: EngineService, task_id: str, **fields) -> DownloadTask:
    fields.setdefault("state", "resolving")
    task = DownloadTask(id=task_id, source_url=URL, destination=str(Path(tempfile.gettempdir()) / task_id),
                        display_name="f.bin", provider="demo_locker", backend="rust", **fields)
    svc.store.save(task)
    return task


def _item() -> ResolvedItem:
    return ResolvedItem(provider="demo_locker", source_url=URL, display_name="f.bin", relative_path="f.bin",
                        direct_url="https://cdn.example/f.bin", size=1, metadata={"accept_ranges": True})


class HandBackRouteTests(unittest.TestCase):
    def test_lookup_uses_the_task_route_and_does_not_leave_it_bound(self) -> None:
        with _engine() as svc:
            svc.routes.save({"id": "px", "kind": "http_proxy", "endpoint": "http://127.0.0.1:9", "enabled": True})
            _task(svc, "r1", route_profile_id="px")
            seen = []
            svc.plugins.resolve_chain = lambda *a, **k: seen.append(route_http.active_proxy()) or [_item()]
            # Same thread for both calls: the service's RPC threads are pooled.
            reply = svc.dispatch("resolve_task_for_rust", {"id": "r1"})
            self.assertEqual(reply["outcome"], "resolved", reply)
            self.assertEqual(seen, ["http://127.0.0.1:9"])
            self.assertIsNone(route_http.active_proxy(), "the task's route leaked to later work")

    def test_the_route_rust_uses_wins_over_an_empty_task_route(self) -> None:
        with _engine() as svc:
            svc.routes.save({"id": "px", "kind": "http_proxy", "endpoint": "http://127.0.0.1:9", "enabled": True})
            _task(svc, "r2")
            seen = []
            svc.plugins.resolve_chain = lambda *a, **k: seen.append(route_http.active_proxy()) or [_item()]
            svc.dispatch("resolve_task_for_rust", {"id": "r2", "route_profile_id": "px"})
            self.assertEqual(seen, ["http://127.0.0.1:9"])

    def test_a_held_vpn_route_looks_nothing_up(self) -> None:
        with _engine() as svc:
            svc.routes.save({"id": "sys-nosuchvpn", "kind": "system_vpn", "enabled": True,
                             "region": "NoSuchVPN"})
            svc.routes.lost_system_vpns = lambda ids: set(ids)
            svc.vpn_guard.holding = lambda: True
            _task(svc, "r3", route_profile_id="sys-nosuchvpn")
            seen = []
            svc.plugins.resolve_chain = lambda *a, **k: seen.append(1) or [_item()]
            reply = svc.dispatch("resolve_task_for_rust", {"id": "r3"})
            self.assertEqual(seen, [], "looked up with the VPN off")
            self.assertEqual(reply["outcome"], "held", reply)
            self.assertIn("NoSuchVPN is off", reply["message"])

    def test_lookup_uses_the_account_and_never_stores_it(self) -> None:
        with _engine() as svc:
            _task(svc, "r4", account_ref="keychain:test/acc")
            svc.secrets.resolve_operation = lambda ref: "ACCOUNT_TOKEN_XYZ" if ref == "keychain:test/acc" else None
            seen = []
            svc.plugins.resolve_chain = lambda url, secrets, *a, **k: seen.append(dict(secrets)) or [_item()]
            reply = svc.dispatch("resolve_task_for_rust", {"id": "r4"})
            self.assertEqual(seen[0].get("api_token"), "ACCOUNT_TOKEN_XYZ")
            self.assertNotIn("ACCOUNT_TOKEN_XYZ", str(reply))
            rows = "".join(svc.store.db.iterdump())
            self.assertNotIn("ACCOUNT_TOKEN_XYZ", rows)

    def test_a_handed_over_download_is_taken_when_rust_owns_scheduling(self) -> None:
        with _engine("rust") as svc:
            _task(svc, "r5", state="paused")
            ran = threading.Event()

            async def fake_run(*_args):
                ran.set()

            svc._run_task_async = fake_run
            svc.dispatch("download_task", {"id": "r5", "_rust_handed_off": True, "route_profile_id": "direct"})
            self.assertTrue(ran.wait(5), "the enqueue guard dropped the handed-over download")
            self.assertEqual(svc.store.get("r5").route_profile_id, "direct")


if __name__ == "__main__":
    unittest.main()
