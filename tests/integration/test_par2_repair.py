"""Damaged archive sets are repaired from their PAR2 files, through the real archive worker."""
from __future__ import annotations

import asyncio
import hashlib
import io
import shutil
import time
import unittest
import zipfile
from pathlib import Path
from tempfile import TemporaryDirectory

from engine.archive_backend import find_archive_worker
from engine.models import ArchiveJob, DownloadTask, ResolvedItem
from engine.service import EngineService

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "par2"


@unittest.skipUnless(find_archive_worker(), "archive-worker is not built")
class Par2RepairTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name) / "downloads"
        shutil.copytree(FIXTURES, self.folder)
        self.service = EngineService(Path(temp.name) / "data")
        self.addCleanup(self.service.close)
        self.reasons: list[str] = []
        emit = self.service._archive_event
        self.service._archive_event = lambda *a, **k: (self.reasons.append(str(k.get("reason"))), emit(*a, **k))[1]
        self.task = DownloadTask("https://example.com/pack.zip.001", str(self.folder), state="completed",
                                 display_name="pack.zip.001")
        self.service.store.save(self.task)

    def damage(self, name: str, length: int) -> None:
        path = self.folder / name
        data = bytearray(path.read_bytes())
        data[100:100 + length] = bytes(length)
        path.write_bytes(data)

    def run_job(self, operation: str, **extra) -> ArchiveJob:
        parts = sorted(self.folder.glob("pack.zip.0*"))
        manifest = [{"part_number": n, "path": str(p), "size": p.stat().st_size} for n, p in enumerate(parts, 1)]
        job = ArchiveJob("job-1", self.task.id, str(parts[0]), str(self.folder / "out"), operation=operation, package_key="pkg",
                         part_manifest=manifest, policy={"min_free_space": 0}, **extra)
        self.service.store.insert_or_get_archive_job(job)
        asyncio.run(self.service._run_archive_job("job-1"))
        return self.service.store.get_archive_job("job-1")

    def original(self) -> bytes:
        return b"".join(p.read_bytes() for p in sorted(FIXTURES.glob("pack.zip.0*")))

    def test_damaged_archive_is_repaired_and_unpacked(self) -> None:
        self.damage("pack.zip.002", 3000)
        job = self.run_job("extract")
        self.assertEqual((job.state, job.error), ("completed", None))
        self.assertIn("repairing", self.reasons)
        with zipfile.ZipFile(io.BytesIO(self.original())) as archive:
            self.assertEqual((self.folder / "out" / "payload.bin").read_bytes(), archive.read("payload.bin"))

    def test_intact_archive_is_not_checked(self) -> None:
        self.assertEqual(self.run_job("extract").state, "completed")
        self.assertNotIn("repairing", self.reasons)

    def test_too_much_damage_says_so_and_a_later_par2_file_retries(self) -> None:
        late = self.folder / "pack.vol4+4.par2"
        content = late.read_bytes()
        late.unlink()
        self.damage("pack.zip.002", 5500)
        job = self.run_job("extract")
        self.assertEqual(job.state, "failed")
        self.assertIn("6 blocks are damaged or missing and the PAR2 files can restore 4", job.error)

        late.write_bytes(content)
        par2 = DownloadTask("https://example.com/v", str(self.folder), state="completed", display_name=late.name)
        self.service.store.save(par2)
        asyncio.run(self.service._on_download_completed(par2))
        # The engine picks the job up again by itself.
        deadline = time.monotonic() + 30
        while self.service.store.get_archive_job("job-1").state != "completed" and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual(self.service.store.get_archive_job("job-1").state, "completed")

    def test_parts_are_repaired_before_joining(self) -> None:
        self.damage("pack.zip.001", 3000)
        self.assertEqual(self.run_job("join_verify", format="split_binary").state, "completed")
        self.assertEqual(hashlib.md5((self.folder / "pack.zip").read_bytes()).digest(), hashlib.md5(self.original()).digest())

    def test_a_volume_that_never_downloaded_is_rebuilt(self) -> None:
        # Both orders: the volume fails while PAR2 is here, or PAR2 arrives after the failure.
        for last in ("volume", "par2"):
            with self.subTest(last=last):
                folder = self.folder / last
                shutil.copytree(FIXTURES, folder)
                (folder / "pack.zip.002").unlink()
                tasks = {}
                for path in sorted(FIXTURES.iterdir()):
                    task = DownloadTask(f"https://example.com/{last}/{path.name}", str(folder), state="completed",
                                        display_name=path.name, integrity_state="size_verified")
                    task.resolved = [ResolvedItem("generic", task.source_url, path.name)]
                    tasks[path.name] = task
                volume, par2 = tasks["pack.zip.002"], tasks["pack.vol4+4.par2"]
                volume.state = "downloading" if last == "volume" else "failed"
                for task in tasks.values():
                    self.service.store.save(task)
                if last == "volume":
                    self.service._transition(volume, "failed", "TaskFailed", "HTTP:404")
                else:
                    asyncio.run_coroutine_threadsafe(self.service._on_download_completed(par2), self.service._loop)
                deadline = time.monotonic() + 30
                while not list(folder.rglob("payload.bin")) and time.monotonic() < deadline:
                    time.sleep(0.05)
                self.assertTrue(list(folder.rglob("payload.bin")), self.service.store.list_archive_jobs())
                self.assertEqual(self.service.store.get(volume.id).state, "completed")

    def test_unusable_par2_files_do_not_stop_a_join(self) -> None:
        for path in self.folder.glob("*.par2"):
            path.write_bytes(b"not par2")
        self.assertEqual(self.run_job("join_verify", format="split_binary").state, "completed")


if __name__ == "__main__":
    unittest.main()
