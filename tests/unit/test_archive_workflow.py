from __future__ import annotations

import hashlib
import inspect
import io
import tempfile
import threading
import unittest
import zlib
import zipfile
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from engine.archive_policy import direct_unpack_decision, resolve_extract_output_dir
from engine.direct_unpack import DirectUnpackState
from engine.integrity_check import verify_sidecar
from engine.multipart_check import check_multipart_links
from engine.remote_extract import extract_selected_remote_zip


def test_resolve_extract_output_dir_uses_separate_root(tmp_path: Path) -> None:
    source = tmp_path / "downloads"
    extract = tmp_path / "extracted"
    out = resolve_extract_output_dir(
        source,
        "Game",
        extract_root=str(extract),
        subfolder_enabled=True,
        already_in_folder=lambda _d, _b: True,
        folder_name_fn=lambda b: f"{b}-pkg",
    )
    assert out == (extract / "Game-pkg").resolve(strict=False)


def test_direct_unpack_decision_policies(tmp_path: Path) -> None:
    src = tmp_path / "in"
    dst = tmp_path / "out"
    assert direct_unpack_decision("never", src, dst) == (False, "disabled_by_setting")
    assert direct_unpack_decision("always", src, dst, is_hdd=True) == (True, "forced_by_setting")
    assert direct_unpack_decision("auto", r"\\server\share\in", dst) == (False, "network_share")
    assert direct_unpack_decision("auto", src, dst, is_hdd=True) == (False, "same_hdd")
    assert direct_unpack_decision("auto", src, dst, is_hdd=False) == (True, "same_ssd")


def test_check_multipart_links_flags_missing_and_lazy_par2() -> None:
    report = check_multipart_links(
        [
            "https://example.com/game.part01.rar",
            "https://example.com/game.part02.rar",
            "https://example.com/game.part04.rar",
            "https://example.com/game.part02.rar",
            "https://example.com/game.par2",
            "https://example.com/game.vol00+02.par2",
            "https://example.com/game.sfv",
        ]
    )
    assert report["has_missing_parts"] is True
    pkg = report["packages"][0]
    assert pkg["missing_parts"] == [3]
    assert pkg["duplicate_parts"] == [2]
    assert pkg["complete"] is False
    assert report["par2_index"] == ["https://example.com/game.par2"]
    assert report["par2_recovery"] == ["https://example.com/game.vol00+02.par2"]
    assert report["checksums"] == ["https://example.com/game.sfv"]


def test_direct_unpack_state_releases_strictly_contiguous_volumes(tmp_path: Path) -> None:
    state = DirectUnpackState.create("auto", tmp_path, tmp_path, is_hdd=False)
    assert state.mark_volume_flushed(2, tmp_path / "p2.rar") == []
    ready = state.mark_volume_flushed(1, tmp_path / "p1.rar")
    assert [n for n, _ in ready] == [1, 2]
    state.abort("crc_mismatch")
    assert state.mark_volume_flushed(3, tmp_path / "p3.rar") == []
    assert state.aborted is True


def test_verify_sidecar_sfv_and_sha256(tmp_path: Path) -> None:
    good = tmp_path / "ok.bin"
    bad = tmp_path / "bad.bin"
    good.write_bytes(b"hello mossdl")
    bad.write_bytes(b"corrupted")

    sfv = tmp_path / "check.sfv"
    good_crc = f"{zlib.crc32(b'hello mossdl') & 0xFFFFFFFF:08x}"
    bad_crc = "00000000"
    sfv.write_text(f"; comment\nok.bin {good_crc}\nbad.bin {bad_crc}\nmissing.bin 12345678\n", encoding="utf-8")
    res = verify_sidecar(sfv)
    assert res["ok"] is False
    assert res["passed"] == ["ok.bin"]
    assert [f["file"] for f in res["failed"]] == ["bad.bin"]
    assert res["missing"] == ["missing.bin"]
    assert res["needs_repair"] is True

    sha = tmp_path / "check.sha256"
    sha.write_text(f"{hashlib.sha256(b'hello mossdl').hexdigest()}  ok.bin\n", encoding="utf-8")
    sha_res = verify_sidecar(sha)
    assert sha_res["ok"] is True
    assert sha_res["needs_repair"] is False


class _RangeHandler(SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args) -> None:  # noqa: A002
        return

    def do_HEAD(self) -> None:
        path = Path(self.translate_path(self.path))
        size = path.stat().st_size
        self.send_response(200)
        self.send_header("Content-Length", str(size))
        self.send_header("Accept-Ranges", "bytes")
        self.end_headers()

    def do_GET(self) -> None:
        path = Path(self.translate_path(self.path))
        data = path.read_bytes()
        rng = self.headers.get("Range")
        if rng and rng.startswith("bytes="):
            start_s, end_s = rng.removeprefix("bytes=").split("-", 1)
            start = int(start_s)
            end = int(end_s) if end_s else len(data) - 1
            end = min(end, len(data) - 1)
            slice_data = data[start : end + 1]
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{end}/{len(data)}")
            self.send_header("Content-Length", str(len(slice_data)))
            self.send_header("Accept-Ranges", "bytes")
            self.end_headers()
            self.wfile.write(slice_data)
            return
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def test_extract_selected_remote_zip_fetches_only_requested_member(tmp_path: Path) -> None:
    archive_path = tmp_path / "bundle.zip"
    big_bytes = b"X" * (2 * 1024 * 1024)
    small_bytes = b"only this file matters"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr("big.bin", big_bytes)
        zf.writestr("docs/readme.txt", small_bytes)
    archive_path.write_bytes(buf.getvalue())

    handler = partial(_RangeHandler, directory=str(tmp_path))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        port = server.server_address[1]
        out_dir = tmp_path / "out"
        summary = extract_selected_remote_zip(
            f"http://127.0.0.1:{port}/bundle.zip",
            out_dir,
            ["docs/readme.txt"],
        )
        assert summary["extracted"] == 1
        assert summary["skipped"] == 1
        assert summary["bytes_fetched"] < len(big_bytes) // 2
        assert (out_dir / "docs" / "readme.txt").read_bytes() == small_bytes
        assert not (out_dir / "big.bin").exists()
    finally:
        server.shutdown()
        server.server_close()


def load_tests(_loader, _tests, _pattern) -> unittest.TestSuite:
    """Run the functions above with unittest, the project's test runner."""
    def case(function):
        def run() -> None:
            if "tmp_path" not in inspect.signature(function).parameters:
                return function()
            with tempfile.TemporaryDirectory() as folder:
                function(Path(folder))
        return unittest.FunctionTestCase(run, description=function.__name__)

    return unittest.TestSuite(case(f) for name, f in list(globals().items()) if name.startswith("test_"))


if __name__ == "__main__":
    unittest.main()
