"""Cross-process Rust + Python coexistence guardrails tests (Step 2: ORCH-G1 & ORCH-G7).

Verifies that before any Rust scheduler pump activates:
1. Python `_save_task_unlocked` rejects writes to rows carrying a `rust:*` lease (`LeaseOwnershipError`).
2. `save_progress`, `heartbeat_task`, `recover_stale_tasks`, and `release_all_active_leases` leave `rust:*` leases intact.
3. Python boot recovery preserves any task carrying a `rust:*` lease (across queued/resolving/downloading/retrying).
4. Python start choke points (`download_task`, `resume_task`, `retry_task`, `_enqueue_task`, `server_down.hand_over`)
   refuse to start or overwrite Rust-leased tasks and refuse unhanded starts when `MOSSDL_SCHEDULER_OWNER=rust`.
5. `host_concurrency_profiles` round-trips 429 cooldowns cleanly across SQLite (schema v8 unchanged).
"""
from __future__ import annotations

import asyncio
import os
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path

from engine import server_down
from engine.db import CURRENT_SCHEMA_VERSION, TaskStore
from engine.errors import LeaseOwnershipError
from engine.models import DownloadTask, TransferLease
from engine.service import EngineService
from engine.service_common import _TaskControl
from engine.settings_schema import load_settings_schema


def _make_task(task_id: str, state: str = "downloading", lease_id: str | None = None, backend: str = "rust-direct") -> DownloadTask:
    return DownloadTask(
        id=task_id,
        source_url=f"https://example.com/{task_id}.bin",
        destination=str(Path(tempfile.gettempdir()) / f"{task_id}.bin"),
        display_name=f"{task_id}.bin",
        provider="generic",
        state=state,
        backend=backend,
        lease_id=lease_id,
    )


class RustPythonCoexistenceTests(unittest.TestCase):
    def test_orchestrator_mode_in_canonical_schema(self) -> None:
        schema = load_settings_schema()
        spec = schema["general"]["orchestratorMode"]
        self.assertEqual(spec["default"], "rust_direct")
        self.assertEqual(spec["enum"], ["legacy", "shadow", "rust_direct", "rust_authoritative"])

    def test_db_lease_guards_reject_python_clobber_and_preserve_rust_leases(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "downloads.sqlite3"
            store = TaskStore(db_path)
            try:
                # Seed a task first, then simulate Rust taking a fenced lease directly in SQLite.
                task = _make_task("rust-leased-1", state="queued", lease_id=None)
                store.save(task)
                store.db.execute(
                    "UPDATE tasks SET state='downloading', lease_id='rust:10:1', completed_bytes=1024, heartbeat_at=1.0 WHERE id=?",
                    (task.id,),
                )
                store.db.commit()

                # 1. Full save / save_with_event / save_if_revision must fail with LeaseOwnershipError.
                loaded = store.get(task.id)
                assert loaded is not None
                loaded.state = "paused"
                loaded.completed_bytes = 0
                with self.assertRaises(LeaseOwnershipError):
                    store.save(loaded)
                with self.assertRaises(LeaseOwnershipError):
                    store.save_with_event(loaded, "TaskPaused", {"reason": "test"})

                # 2. save_progress, heartbeat_task, and recover_stale_tasks must leave the Rust row untouched.
                loaded.completed_bytes = 9999
                store.save_progress(loaded)
                self.assertFalse(store.heartbeat_task(task.id, "py-lease"))
                recovered = store.recover_stale_tasks(stale_after=1.0)
                self.assertNotIn(task.id, recovered)

                after = store.get(task.id)
                assert after is not None
                self.assertEqual(after.state, "downloading")
                self.assertEqual(after.lease_id, "rust:10:1")
                self.assertEqual(after.completed_bytes, 1024)

                # 3. release_all_active_leases must preserve rust:* transfer_leases while clearing Python ones.
                other_task = _make_task("other", state="paused", lease_id=None, backend="rust")
                store.save(other_task)
                now = time.time()
                store.create_lease(TransferLease("rust:10:1", task.id, "example.com", "generic", None, 4, now + 300))
                store.create_lease(TransferLease("py-orphan-1", other_task.id, "example.com", "generic", None, 4, now + 300))
                released = store.release_all_active_leases()
                self.assertEqual(released, 1)
                active = {l["lease_id"] for l in store.list_leases(active_only=True)}
                self.assertIn("rust:10:1", active)
                self.assertNotIn("py-orphan-1", active)
            finally:
                store.close()

    def test_python_boot_preserves_rust_leased_tasks_and_blocks_start_bypasses(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "downloads.sqlite3"
            seed = TaskStore(db_path)
            rust_dl = _make_task("rust-dl", state="downloading", lease_id=None, backend="rust-direct")
            rust_q = _make_task("rust-queued", state="queued", lease_id=None, backend="rust")
            rust_needs = _make_task("rust-needs", state="needs_user", lease_id=None, backend="rust")
            py_dl = _make_task("py-dl", state="downloading", lease_id="py-1", backend="rust")
            for t in (rust_dl, rust_q, rust_needs, py_dl):
                seed.save(t)
            seed.db.execute("UPDATE tasks SET lease_id='rust:1:1', state='downloading' WHERE id='rust-dl'")
            seed.db.execute("UPDATE tasks SET lease_id='rust:1:2', state='queued' WHERE id='rust-queued'")
            seed.db.execute("UPDATE tasks SET lease_id='rust:1:3', state='needs_user' WHERE id='rust-needs'")
            seed.db.commit()
            seed.close()

            prev_managed = os.environ.get("TRANSFER_MANAGED_BY_RUST_CONTROL_PLANE")
            prev_owner = os.environ.get("MOSSDL_SCHEDULER_OWNER")
            os.environ["TRANSFER_MANAGED_BY_RUST_CONTROL_PLANE"] = "1"
            os.environ["MOSSDL_SCHEDULER_OWNER"] = "hybrid"
            svc = EngineService(tmp)
            try:
                # Boot recovery preserved all Rust-leased tasks and paused only the orphaned Python task.
                self.assertEqual(svc.store.get("rust-dl").state, "downloading")
                self.assertEqual(svc.store.get("rust-dl").lease_id, "rust:1:1")
                self.assertEqual(svc.store.get("rust-queued").state, "queued")
                self.assertEqual(svc.store.get("rust-queued").lease_id, "rust:1:2")
                self.assertEqual(svc.store.get("py-dl").state, "paused")

                # Start choke points must refuse to overwrite or enqueue Rust-leased tasks.
                svc.dispatch("download_task", {"id": "rust-queued"})
                svc.dispatch("resume_task", {"id": "rust-queued"})
                svc.dispatch("retry_task", {"id": "rust-queued"})
                self.assertNotIn("rust-queued", svc._futures)
                self.assertEqual(svc.store.get("rust-queued").lease_id, "rust:1:2")

                # Direct _enqueue_task bypass (CAPTCHA/retry path) must also refuse.
                fut = asyncio.run_coroutine_threadsafe(
                    svc._enqueue_task("rust-queued", {}, _TaskControl(), "rust", "example.com"),
                    svc._loop,
                )
                fut.result(timeout=5)
                self.assertFalse(svc._scheduler.has_job("task:rust-queued"))

                # server_down.hand_over must refuse to mutate or resume Rust-leased needs_user tasks.
                server_down.hand_over(svc, "rust-needs", 521)
                self.assertEqual(svc.store.get("rust-needs").state, "needs_user")
                self.assertEqual(svc.store.get("rust-needs").lease_id, "rust:1:3")
            finally:
                svc.close()
                if prev_managed is None:
                    os.environ.pop("TRANSFER_MANAGED_BY_RUST_CONTROL_PLANE", None)
                else:
                    os.environ["TRANSFER_MANAGED_BY_RUST_CONTROL_PLANE"] = prev_managed
                if prev_owner is None:
                    os.environ.pop("MOSSDL_SCHEDULER_OWNER", None)
                else:
                    os.environ["MOSSDL_SCHEDULER_OWNER"] = prev_owner

    def test_authoritative_owner_env_blocks_unhanded_python_starts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            prev_managed = os.environ.get("TRANSFER_MANAGED_BY_RUST_CONTROL_PLANE")
            prev_owner = os.environ.get("MOSSDL_SCHEDULER_OWNER")
            os.environ["TRANSFER_MANAGED_BY_RUST_CONTROL_PLANE"] = "1"
            os.environ["MOSSDL_SCHEDULER_OWNER"] = "rust"
            svc = EngineService(tmp)
            try:
                task = _make_task("unleased-1", state="paused", lease_id=None, backend="rust")
                svc.store.save(task)
                svc.dispatch("download_task", {"id": task.id})
                svc.dispatch("resume_task", {"id": task.id})
                svc.dispatch("retry_task", {"id": task.id})
                self.assertNotIn(task.id, svc._futures)
                self.assertEqual(svc.store.get(task.id).state, "paused")
            finally:
                svc.close()
                if prev_managed is None:
                    os.environ.pop("TRANSFER_MANAGED_BY_RUST_CONTROL_PLANE", None)
                else:
                    os.environ["TRANSFER_MANAGED_BY_RUST_CONTROL_PLANE"] = prev_managed
                if prev_owner is None:
                    os.environ.pop("MOSSDL_SCHEDULER_OWNER", None)
                else:
                    os.environ["MOSSDL_SCHEDULER_OWNER"] = prev_owner

    def test_shared_host_concurrency_profiles_stays_schema_v8(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "downloads.sqlite3"
            store = TaskStore(db_path)
            try:
                self.assertEqual(store.migration_status()["version"], CURRENT_SCHEMA_VERSION)
                self.assertEqual(CURRENT_SCHEMA_VERSION, 8)
                until = time.time() + 120.0
                store.save_host_concurrency_profile(
                    host="cdn.example.net",
                    verified_ceiling=3,
                    denied_at_ceiling=4,
                    cooldown_until=until,
                    last_probe_at=time.time(),
                    rejection_reasons=["http_429"],
                )
                # Confirm raw SQLite layout matches what Rust host_profiles.rs reads.
                conn = sqlite3.connect(db_path)
                row = conn.execute(
                    "SELECT host, verified_ceiling, denied_at_ceiling, cooldown_until, rejection_reasons_json "
                    "FROM host_concurrency_profiles WHERE host='cdn.example.net'"
                ).fetchone()
                conn.close()
                self.assertIsNotNone(row)
                self.assertEqual(row[0], "cdn.example.net")
                self.assertEqual(row[1], 3)
                self.assertEqual(row[2], 4)
                self.assertAlmostEqual(float(row[3]), until, places=3)
                self.assertIn("http_429", row[4])
            finally:
                store.close()

    def test_step6b_resolve_task_for_rust_returns_ephemeral_link_without_persisting_secrets(self) -> None:
        from engine.models import ResolvedItem

        with tempfile.TemporaryDirectory() as tmp:
            svc = EngineService(tmp)
            try:
                task = _make_task("handback-1", state="resolving", lease_id=None, backend="rust")
                svc.store.save(task)
                svc.store.db.execute(
                    "UPDATE tasks SET lease_id='rust:9:1', state='resolving' WHERE id='handback-1'"
                )
                svc.store.db.commit()

                def fake_resolve_chain(url, secrets, max_hops, on_hop, **kwargs):
                    return [
                        ResolvedItem(
                            provider="demo_locker",
                            source_url=url,
                            display_name="secret.bin",
                            relative_path="secret.bin",
                            direct_url="https://cdn.example.com/secret.bin?sig=TOPSECRET_SIG",
                            size=4096,
                            headers={"Referer": "https://demo.example/page"},
                            cookies={"session": "COOKIE_SECRET_99"},
                            metadata={"accept_ranges": True},
                        )
                    ]

                svc.plugins.resolve_chain = fake_resolve_chain
                reply = svc.dispatch("resolve_task_for_rust", {"id": "handback-1"})
                self.assertEqual(reply["outcome"], "resolved")
                self.assertFalse(reply["hand_back_to_python"])
                item = reply["items"][0]
                self.assertEqual(item["direct_url"], "https://cdn.example.com/secret.bin?sig=TOPSECRET_SIG")
                self.assertEqual(item["cookies"]["session"], "COOKIE_SECRET_99")
                self.assertEqual(item["headers"]["Referer"], "https://demo.example/page")

                # ORCH-G1 & ORCH-G2: Must NOT enqueue in Python, must preserve Rust lease,
                # and must NEVER persist cookies or signed URLs to SQLite!
                self.assertNotIn("handback-1", svc._futures)
                row = svc.store.db.execute(
                    "SELECT state, lease_id, resolved_json, request_headers_json FROM tasks WHERE id='handback-1'"
                ).fetchone()
                self.assertEqual(row["state"], "resolving")
                self.assertEqual(row["lease_id"], "rust:9:1")
                raw_db = f"{row['resolved_json']} {row['request_headers_json']}"
                self.assertNotIn("TOPSECRET_SIG", raw_db)
                self.assertNotIn("COOKIE_SECRET_99", raw_db)
            finally:
                svc.close()


if __name__ == "__main__":
    unittest.main()
