from __future__ import annotations

import asyncio
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from engine.custom_downloader import CustomAsyncBackend, RUST_CORE_UNAVAILABLE_MSG
from engine.models import DownloadTask, ResolvedItem
from engine.service import EngineService


class CustomDownloaderRetirementTests(unittest.TestCase):
    def test_custom_backend_stub_reports_unavailable(self) -> None:
        backend = CustomAsyncBackend()
        self.assertFalse(backend.available())
        caps = backend.capabilities()
        self.assertEqual(caps.name, "custom")
        self.assertFalse(caps.available)
        self.assertIn("[RUST_CORE_UNAVAILABLE]", caps.availability_reason or "")

    def test_custom_backend_download_raises_rust_core_unavailable(self) -> None:
        backend = CustomAsyncBackend()
        item = ResolvedItem(
            provider="generic",
            source_url="https://example.invalid/file.bin",
            display_name="file.bin",
            direct_url="https://example.invalid/file.bin",
        )
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(RuntimeError) as ctx:
                asyncio.run(backend.download(item, tmp))
        self.assertIn("[RUST_CORE_UNAVAILABLE]", str(ctx.exception))
        self.assertEqual(str(ctx.exception), RUST_CORE_UNAVAILABLE_MSG)

    def test_service_exposes_only_rust_backend(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            svc = EngineService(Path(tmp))
            try:
                self.assertEqual(list(svc._transfer_backends().keys()), ["rust"])
                self.assertFalse(svc.dispatch("engine_info", {})["custom_async"])
            finally:
                svc.close()

    def test_service_run_transport_rejects_retired_custom_backend(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            svc = EngineService(Path(tmp))
            try:
                task = DownloadTask(
                    source_url="https://example.invalid/file.bin",
                    destination=tmp,
                    display_name="file.bin",
                )
                item = ResolvedItem(
                    provider="generic",
                    source_url=task.source_url,
                    display_name="file.bin",
                    direct_url=task.source_url,
                )
                with self.assertRaises(RuntimeError) as ctx:
                    asyncio.run(svc._run_transport("custom", task, item, Path(tmp), None, None, None))
                self.assertIn("[RUST_CORE_UNAVAILABLE]", str(ctx.exception))
            finally:
                svc.close()

    def test_service_run_transport_errors_clearly_when_rust_core_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            svc = EngineService(Path(tmp))
            try:
                task = DownloadTask(
                    source_url="https://example.invalid/file.bin",
                    destination=tmp,
                    display_name="file.bin",
                )
                item = ResolvedItem(
                    provider="generic",
                    source_url=task.source_url,
                    display_name="file.bin",
                    direct_url=task.source_url,
                )
                with patch.object(svc.rust_backend, "available", return_value=False):
                    with self.assertRaises(RuntimeError) as ctx:
                        asyncio.run(svc._run_transport("rust", task, item, Path(tmp), None, None, None))
                self.assertIn("[RUST_CORE_UNAVAILABLE]", str(ctx.exception))
            finally:
                svc.close()


if __name__ == "__main__":
    unittest.main()
