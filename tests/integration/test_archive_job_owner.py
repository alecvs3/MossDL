"""After a crash each side goes on with its own extractions (`archive_jobs`), never with the other's."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from engine.db import ARCHIVE_ACTIVE_STATES, TaskStore
from engine.models import ArchiveJob


class ArchiveJobOwnerTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db = TaskStore(Path(self._tmp.name) / "downloads.sqlite3")
        self.addCleanup(self.db.close)

    def _job(self, job_id: str, state: str, reason: str | None = None) -> None:
        self.db.save_archive_job(ArchiveJob(job_id, None, "a.zip", self._tmp.name, state="queued"))
        self.db.db.execute("UPDATE archive_jobs SET state=?, recovery_reason=? WHERE id=?", (state, reason, job_id))
        self.db.db.commit()

    def test_a_native_extraction_is_left_to_rust(self) -> None:
        for state in (*ARCHIVE_ACTIVE_STATES, "queued"):
            self._job(f"arc-{state}", state)
            self._job(f"py-{state}", state)
        self.db.recover_archive_jobs()
        boot = {job.id for job in self.db.list_archive_jobs_for_boot()}
        self.assertEqual(boot, {f"py-{state}" for state in (*ARCHIVE_ACTIVE_STATES, "queued")})
        self.assertEqual(self.db.get_archive_job("arc-extracting").state, "extracting")

    def test_a_job_the_rust_start_queued_again_is_scheduled(self) -> None:
        self._job("py-1", "queued", "application_restart")
        self.assertEqual(self.db.recover_archive_jobs(), [])
        self.assertEqual([job.id for job in self.db.list_archive_jobs_for_boot()], ["py-1"])


if __name__ == "__main__":
    unittest.main()
