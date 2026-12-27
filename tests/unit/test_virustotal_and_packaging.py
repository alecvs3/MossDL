"""Unit tests for pre-release VirusTotal scanning and Windows installer AV-hardening."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from scripts import build_engine, virustotal_scan as vt

ROOT = Path(__file__).resolve().parents[2]


class PackagingAVHardeningTests(unittest.TestCase):
    def test_nsis_uses_zlib_and_stock_stub_without_custom_hooks(self) -> None:
        conf = json.loads((ROOT / "src-tauri" / "tauri.conf.json").read_text(encoding="utf-8"))
        nsis = conf["bundle"]["windows"]["nsis"]
        self.assertEqual(nsis.get("compression"), "zlib")
        # Custom NSIS installerHooks (RMDir /r + Sleep loops) trigger Defender Wacatac.!ml
        # on unsigned stubs; upgrade straggler cleanup is handled by Rust bundle_prune.rs.
        self.assertIsNone(nsis.get("installerHooks"))

    def test_write_bundle_manifest_records_sorted_relative_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "_internal" / "pkg").mkdir(parents=True)
            (root / "transfer-engine.exe").write_bytes(b"exe")
            (root / "_internal" / "pkg" / "mod.pyd").write_bytes(b"pyd")
            (root / ".gitkeep").write_bytes(b"")
            manifest = build_engine.write_bundle_manifest(root, "transfer-engine", "0.5.1")
            data = json.loads(manifest.read_text(encoding="utf-8"))
            self.assertEqual(data["schema"], 1)
            self.assertEqual(data["component"], "transfer-engine")
            self.assertEqual(data["app_version"], "0.5.1")
            self.assertEqual(data["files"], ["_internal/pkg/mod.pyd", "transfer-engine.exe"])

    def test_build_engine_passes_noupx_version_file_and_icon(self) -> None:
        src = (ROOT / "scripts" / "build_engine.py").read_text(encoding="utf-8")
        self.assertIn('"--noupx"', src)
        self.assertIn('"--version-file"', src)
        self.assertIn('"--icon"', src)
        self.assertIn('"lxml"', src)
        self.assertIn("Pruned ", src)

    def test_tauri_resources_do_not_duplicate_engine_sources(self) -> None:
        conf = json.loads((ROOT / "src-tauri" / "tauri.conf.json").read_text(encoding="utf-8"))
        self.assertNotIn("../engine", conf["bundle"]["resources"])
        self.assertIn("../plugins", conf["bundle"]["resources"])

    def test_windows_version_file_is_valid_pyinstaller_vsversioninfo(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            vfile = build_engine._write_windows_version_file(Path(tmp) / "ver.txt", "0.5.1")
            text = vfile.read_text(encoding="utf-8")
            self.assertIn('StringStruct("ProductName", "MossDL")', text)
            self.assertIn("StringStruct(\"ProductVersion\", '0.5.1')", text)
            self.assertIn('StringStruct("CompanyName", "MossDL")', text)
            self.assertIn('StringStruct("OriginalFilename", "transfer-engine.exe")', text)
            if sys.platform == "win32":
                try:
                    from PyInstaller.utils.win32.versioninfo import load_version_info_from_text_file
                except ImportError:
                    return
                parsed = load_version_info_from_text_file(str(vfile))
                self.assertEqual(parsed.ffi.fileVersionMS, (0 << 16) | 5)
                self.assertEqual(parsed.ffi.fileVersionLS, (1 << 16) | 0)

    def test_signpath_binaries_xml_includes_transfer_engine_optionally(self) -> None:
        xml = (ROOT / ".signpath" / "binaries.xml").read_text(encoding="utf-8")
        self.assertIn('path="transfer-engine.exe" min-matches="0" max-matches="1"', xml)


class _FakeVTClient(vt.VTClient):
    def __init__(self, responses: list[tuple[int, dict | None]]) -> None:
        super().__init__("dummy-key", spacing_s=0.0)
        self._responses = list(responses)
        self.calls: list[tuple[str, bool]] = []

    def call(self, url, data=None, headers=None):
        self.calls.append((url, data is not None))
        return self._responses.pop(0)


class VirusTotalScanTests(unittest.TestCase):
    def test_scan_uploads_polls_and_formats_flagged_and_clean_verdicts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            exe = folder / "MossDL_0.5.1_x64-setup.exe"
            msi = folder / "MossDL_0.5.1_x64_en-US.msi"
            ignored = folder / "SHA256SUMS.txt"
            exe.write_bytes(b"fake-setup")
            msi.write_bytes(b"fake-msi")
            ignored.write_text("checksums", encoding="utf-8")

            discovered = vt.discover_installers(folder)
            self.assertEqual([p.name for p in discovered], [exe.name, msi.name])

            client = _FakeVTClient([
                # 1. exe lookup -> 404 (not seen yet)
                (404, None),
                # 2. exe upload -> 200 with analysis id
                (200, {"data": {"id": "analysis-exe-1"}}),
                # 3. msi lookup -> 200 already clean
                (200, {
                    "data": {
                        "attributes": {
                            "last_analysis_stats": {"malicious": 0, "suspicious": 0, "undetected": 61, "harmless": 0},
                            "last_analysis_results": {},
                        }
                    }
                }),
                # 4. poll exe analysis -> queued
                (200, {"data": {"attributes": {"status": "queued"}}}),
                # 5. poll exe analysis -> completed with Microsoft ML flag
                (200, {
                    "data": {
                        "attributes": {
                            "status": "completed",
                            "stats": {"malicious": 1, "suspicious": 0, "undetected": 60, "harmless": 0},
                            "results": {
                                "Microsoft": {
                                    "category": "malicious",
                                    "engine_name": "Microsoft",
                                    "result": "Trojan:Win32/Wacatac.B!ml",
                                },
                                "Kaspersky": {
                                    "category": "undetected",
                                    "engine_name": "Kaspersky",
                                    "result": None,
                                },
                            },
                        }
                    }
                }),
            ])

            reports = vt.scan_files(discovered, client, wait_seconds=10)
            self.assertEqual(reports[0].status, "flagged")
            self.assertEqual(reports[0].malicious, 1)
            self.assertEqual(reports[0].flagged_vendors, [("Microsoft", "Trojan:Win32/Wacatac.B!ml")])
            self.assertIn(f"/gui/file/{reports[0].sha256}/detection", reports[0].url)

            self.assertEqual(reports[1].status, "clean")
            self.assertEqual(reports[1].total_engines, 61)

            summary = vt.format_summary_markdown(reports, tag="v0.5.1")
            self.assertIn("FLAGGED", summary)
            self.assertIn("`Microsoft: Trojan:Win32/Wacatac.B!ml`", summary)
            self.assertIn("CLEAN", summary)
            self.assertIn("`0/61`", summary)

            notes = vt.format_release_notes_section(reports)
            self.assertIn("<!-- virustotal -->", notes)
            self.assertIn(reports[0].url, notes)

    def test_main_fail_on_detection_blocks_with_exit_code_2_after_writing_outputs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            exe = folder / "MossDL_0.5.1_x64-setup.exe"
            exe.write_bytes(b"fake-setup")
            gh_out = folder / "gh_out.txt"
            summary_out = folder / "summary.md"
            notes_out = folder / "notes.md"

            fake_client = _FakeVTClient([
                (200, {
                    "data": {
                        "attributes": {
                            "last_analysis_stats": {"malicious": 1, "suspicious": 0, "undetected": 60, "harmless": 0},
                            "last_analysis_results": {
                                "Microsoft": {
                                    "category": "malicious",
                                    "engine_name": "Microsoft",
                                    "result": "Trojan:Win32/Wacatac.B!ml",
                                }
                            },
                        }
                    }
                }),
            ])

            with mock.patch.dict(os.environ, {"VT_API_KEY": "\ufefftestkey123\n"}), \
                 mock.patch.object(vt, "VTClient", return_value=fake_client):
                rc = vt.main([
                    "--dir", str(folder),
                    "--tag", "v0.5.1",
                    "--wait-seconds", "5",
                    "--github-output", str(gh_out),
                    "--summary-file", str(summary_out),
                    "--notes-section-out", str(notes_out),
                    "--fail-on-detection",
                ])

            self.assertEqual(rc, 2)
            self.assertIn("flagged_count=1", gh_out.read_text(encoding="utf-8"))
            self.assertIn("FLAGGED", summary_out.read_text(encoding="utf-8"))
            self.assertIn("<!-- virustotal -->", notes_out.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
