"""Start and Retry must not fail because the scheduler started the task first."""
import tempfile
import unittest

from engine.models import DownloadTask
from engine.service import EngineService


class StartRaceTests(unittest.TestCase):
    def test_a_task_started_between_the_two_reads_is_returned(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as root:
            service = EngineService(root)
            try:
                task = DownloadTask("https://fixture.example/file", root, id="race", state="paused")
                service.store.save(task)
                original = service._check_task_revision

                def scheduler_wins(task_id, expected_revision=None):
                    current = service.store.get(task_id)
                    current.state = "resolving"
                    service.store.save(current)
                    return original(task_id, expected_revision)

                service._check_task_revision = scheduler_wins
                self.assertEqual(service.dispatch("download_task", {"id": "race"})["state"], "resolving")
            finally:
                service._check_task_revision = original
                service.close()


if __name__ == "__main__":
    unittest.main()
