"""The archive worker supervisor: no fixed deadline for extraction, a stall watchdog instead.

Observed live (Cyberpunk 2077, 23 parts, 2026-12-02): the package sat on
"Extracting" for 3.5 hours. The worker had in fact refused in 0.6 s because the
output (47 GB) could not fit the drive, and nothing said so. Separately, every
extraction was killed after a fixed 3600 s, which a large archive on a hard
drive can legitimately exceed.
"""

from __future__ import annotations

import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from engine import archive_backend
from engine.archive_backend import ArchiveBackend, ArchiveNoSpace, ArchiveStalled, staging_directory_path


class _Pipe:
    """A worker pipe: lines appear when the fake worker writes them; '' is EOF."""

    def __init__(self) -> None:
        self.lines: list[str] = []
        self.closed = False
        self.eof = threading.Event()
        self._ready = threading.Condition()

    def push(self, line: str) -> None:
        with self._ready:
            self.lines.append(line)
            self._ready.notify_all()

    def finish(self) -> None:
        with self._ready:
            self.eof.set()
            self._ready.notify_all()

    def readline(self) -> str:
        with self._ready:
            while not self.lines and not self.eof.is_set():
                self._ready.wait(0.05)
            return self.lines.pop(0) if self.lines else ""

    def write(self, _text: str) -> None:
        pass

    def flush(self) -> None:
        pass

    def close(self) -> None:
        self.closed = True


class _FakeWorker:
    def __init__(self) -> None:
        self.stdin, self.stdout, self.stderr = _Pipe(), _Pipe(), _Pipe()
        self.returncode: int | None = None
        self.pid = 4242

    def poll(self) -> int | None:
        return self.returncode

    def wait(self, timeout: float | None = None) -> int:
        deadline = time.monotonic() + (timeout or 5)
        while self.returncode is None and time.monotonic() < deadline:
            time.sleep(0.01)
        return self.returncode if self.returncode is not None else 0

    def exit(self, code: int, response: dict | None = None, stderr: str = "") -> None:
        if response is not None:
            self.stdout.push(json.dumps(response) + "\n")
        if stderr:
            self.stderr.push(stderr)
        self.returncode = code
        self.stdout.finish()
        self.stderr.finish()


class WatchdogTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.output = Path(self.tmp.name) / "Game"
        self.worker = _FakeWorker()
        self.backend = ArchiveBackend()
        self.backend.stall_timeout = 0.4
        self.backend.progress_interval = 0.05
        for patch in (
            mock.patch.object(archive_backend, "find_archive_worker", return_value=Path("archive-worker")),
            mock.patch.object(archive_backend.subprocess, "Popen", return_value=self.worker),
            mock.patch.object(ArchiveBackend, "_terminate_process_tree",
                              side_effect=lambda process: self.worker.exit(-1)),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def _extract(self, **kwargs):
        return self.backend.extract(Path(self.tmp.name) / "Game.part01.rar", self.output, job_id="job-1", **kwargs)

    def test_a_worker_that_stops_writing_is_stopped_as_stalled(self) -> None:
        staging = staging_directory_path(self.output.resolve(), "job-1")
        staging.mkdir(parents=True)
        (staging / "data.bin").write_bytes(b"x" * 2048)
        started = time.monotonic()
        with self.assertRaises(ArchiveStalled) as caught:
            self._extract()
        self.assertLess(time.monotonic() - started, 5, "the stall was not noticed")
        self.assertIn("nothing new written", str(caught.exception))
        self.assertEqual(self.worker.returncode, -1, "the stalled worker was left running")

    def test_a_long_extraction_that_keeps_writing_is_not_cut_off_and_reports_progress(self) -> None:
        self.backend.call_timeout = 0.2  # the old fixed limit; extraction must outlive it
        staging = staging_directory_path(self.output.resolve(), "job-1")
        seen: list[int] = []

        def work() -> None:
            staging.mkdir(parents=True)
            for index in range(8):
                (staging / f"part{index}.bin").write_bytes(b"x" * 1024)
                time.sleep(0.1)
            self.worker.exit(0, {"jsonrpc": "2.0", "id": 1, "result": {"bytes": 8192, "files": 8}})

        threading.Thread(target=work, daemon=True).start()
        result = self._extract(progress=seen.append)
        self.assertEqual(result["files"], 8)
        self.assertTrue(seen, "no progress was reported")
        self.assertEqual(seen, sorted(seen), "progress went backwards")

    def test_a_full_disk_is_its_own_error(self) -> None:
        message = "not enough free space to extract: the archive unpacks to 43.9 GB, which needs 54.9 GB free"
        self.worker.exit(0, {"jsonrpc": "2.0", "id": 1, "error": {"code": "ARCHIVE_NO_SPACE", "message": message}})
        with self.assertRaises(ArchiveNoSpace) as caught:
            self._extract()
        self.assertEqual(str(caught.exception), message)

    def test_a_silent_crash_reports_its_exit_code(self) -> None:
        self.worker.exit(3221225477)  # STATUS_ACCESS_VIOLATION, with nothing on stderr
        with self.assertRaises(RuntimeError) as caught:
            self._extract()
        self.assertIn("0xC0000005", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
