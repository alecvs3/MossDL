import http.server
import os
import re
import shutil
import struct
import subprocess
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path

from engine import archive_headers as ah
from engine import archive_preview, remote_extract, route_http
from engine.archive_backend import find_archive_worker
from engine.models import DownloadTask
from engine.service import EngineService

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "archives"
SEVEN = shutil.which("7z") or next((p for p in (r"C:\Program Files\7-Zip\7z.exe",) if Path(p).is_file()), None)
RAR = shutil.which("rar") or next((p for p in (r"C:\Program Files\WinRAR\Rar.exe",) if Path(p).is_file()), None)


class Handler(http.server.BaseHTTPRequestHandler):
    seen: list[tuple[str, dict]] = []

    def log_message(self, *_args):
        pass

    def do_GET(self):
        name = self.path.lstrip("/")
        Handler.seen.append((name, dict(self.headers)))
        if name.startswith("moved/"):
            self.send_response(302)
            self.send_header("Location", f"http://localhost:{self.server.server_port}/{name[6:]}")
            self.end_headers()
            return
        data = (self.server.root / name).read_bytes() if name != "page" else b"<html></html>"
        span = re.match(r"bytes=(\d+)-(\d+)", self.headers.get("Range", ""))
        if name == "page" or name.startswith("whole") or not span:
            self.send_response(200)
            self.send_header("Content-Type", "text/html" if name == "page" else "application/zip")
            self.end_headers()
            return
        start, end = int(span[1]), min(int(span[2]), len(data) - 1)
        self.send_response(206)
        self.send_header("Content-Range", f"bytes {start}-{end}/{len(data)}")
        self.send_header("Content-Length", str(end - start + 1))
        self.end_headers()
        self.wfile.write(data[start:end + 1])


class PreviewTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name) / "www"
        self.root.mkdir()
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.root = self.root
        Handler.seen = []
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.service = EngineService(Path(self.temp.name) / "data")

    def tearDown(self):
        self.service.close()
        self.server.shutdown()
        self.server.server_close()
        self.temp.cleanup()

    def ask(self, *names, **extra):
        links = [{"url": f"http://127.0.0.1:{self.server.server_port}/{name}", **extra} for name in names]
        return self.service.dispatch("archive_preview", {"links": links})

    def files(self, count=3, size=700_000):
        folder = Path(self.temp.name) / "src"
        folder.mkdir(exist_ok=True)
        for i in range(count):
            (folder / f"file{i}.bin").write_bytes(os.urandom(size))
        return folder

    def pack(self, *command, folder):
        subprocess.run([*command], cwd=folder, check=True, stdout=subprocess.DEVNULL)

    def split(self, name, size):
        data = (self.root / name).read_bytes()
        parts = []
        for i in range(0, len(data), size):
            parts.append(f"{name}.{i // size + 1:03d}")
            (self.root / parts[-1]).write_bytes(data[i:i + size])
        return parts

    def test_zip_whole_and_split(self):
        with zipfile.ZipFile(self.root / "a.zip", "w") as archive:
            for i in range(3):
                archive.writestr(f"dir/{i}.bin", os.urandom(900_000))
        got = self.ask("a.zip")
        self.assertEqual((got["format"], got["files"], got["unpacked_size"], got["complete"]), ("zip", 3, 2_700_000, True))
        self.assertLess(got["read_bytes"], 700_000)
        parts = self.split("a.zip", 1_000_000)
        Handler.seen = []
        self.assertEqual([e["path"] for e in self.ask(*parts)["entries"]], ["dir/0.bin", "dir/1.bin", "dir/2.bin"])
        self.assertEqual({name for name, _ in Handler.seen}, {parts[0], parts[-1]})  # the middle parts are never asked for

    @unittest.skipUnless(SEVEN and find_archive_worker(), "needs 7-Zip and the archive worker")
    def test_7z_whole_split_and_locked(self):
        folder = self.files()
        self.pack(SEVEN, "a", str(self.root / "b.7z"), ".", folder=folder)
        self.pack(SEVEN, "a", "-psecret", "-mhe=on", str(self.root / "locked.7z"), ".", folder=folder)
        got = self.ask("b.7z")
        self.assertEqual((got.get("error"), got["format"], got["files"], got["unpacked_size"]), (None, "7z", 3, 2_100_000))
        self.assertLess(got["read_bytes"], 700_000)
        self.assertEqual(self.ask(*self.split("b.7z", 800_000))["files"], 3)
        self.assertEqual(self.ask("locked.7z")["error"], "names_locked")

    @unittest.skipUnless(RAR, "needs WinRAR")
    def test_rar_whole_volumes_and_locked(self):
        folder = self.files()
        self.pack(RAR, "a", "-m0", "-idq", str(self.root / "c.rar"), ".", folder=folder)
        self.pack(RAR, "a", "-m0", "-idq", "-v800k", str(self.root / "v.rar"), ".", folder=folder)
        self.pack(RAR, "a", "-m0", "-idq", "-psecret", str(self.root / "pw.rar"), ".", folder=folder)
        self.pack(RAR, "a", "-m0", "-idq", "-hpsecret", str(self.root / "hidden.rar"), ".", folder=folder)
        got = self.ask("c.rar")
        self.assertEqual((got["files"], got["unpacked_size"], got["complete"], got["encrypted"]), (3, 2_100_000, True, False))
        self.assertLess(got["read_bytes"], 400_000)
        volumes = sorted(p.name for p in self.root.glob("v.part*.rar"))
        self.assertGreater(len(volumes), 2)
        self.assertEqual(self.ask(*volumes)["files"], 3)  # a file spread over parts is listed once
        self.assertTrue(self.ask("pw.rar")["encrypted"])
        self.assertEqual(self.ask("hidden.rar")["error"], "names_locked")

    @unittest.skipUnless(find_archive_worker(), "needs the archive worker")
    def test_same_names_as_the_archive_worker_on_older_rar_files(self):
        for name in ("unicode.rar", "solid.rar"):
            with self.subTest(name):
                shutil.copy(FIXTURES / name, self.root / name)
                expected = [(e["path"], e["size"]) for e in self.service.archive_backend.list(FIXTURES / name, None)["entries"] if not e["directory"]]
                self.assertEqual([(e["path"], e["size"]) for e in self.ask(name)["entries"]], expected)

    def test_rar_4_files(self):
        def block(kind, flags, rest=b""):
            return struct.pack("<HBHH", 0, kind, flags, 7 + len(rest)) + rest

        def file(name, size, flags=0):
            return block(0x74, 0x8000 | flags, struct.pack("<IIBIIBBHI", size, size, 2, 0, 0, 29, 0x30, len(name), 32) + name) + b"x" * size
        # "s\u00e9t.txt": the plain name, then the packed differences (a new second letter, the rest copied).
        accented = b"s_t.txt\0" + bytes([0x00, 0b00_00_11_00, ord("s"), 0xE9, 3])
        data = ah.RAR4 + block(0x73, 0, b"\0" * 6) + file(b"dir\\big.bin", 200_000) + file(accented, 5, 0x204) + block(0x7B, 0)
        (self.root / "old.rar").write_bytes(data)
        got = self.ask("old.rar")
        self.assertEqual([(e["path"], e["size"]) for e in got["entries"]], [("dir/big.bin", 200_000), ("s\u00e9t.txt", 5)])
        self.assertEqual((got["encrypted"], got["complete"]), (True, True))
        (self.root / "hidden4.rar").write_bytes(ah.RAR4 + block(0x73, 0x80, b"\0" * 6) + b"x" * 50)
        self.assertEqual(self.ask("hidden4.rar")["error"], "names_locked")

    def test_reasons(self):
        (self.root / "text.zip").write_bytes(b"hello" * 100)
        (self.root / "whole.zip").write_bytes(b"PK")
        self.assertEqual(self.ask("text.zip")["error"], "not_archive")
        self.assertEqual(self.ask("whole.zip")["error"], "no_partial")
        self.assertEqual(self.ask("page")["error"], "page")
        self.assertEqual(self.service.dispatch("archive_preview", {"links": [{"url": "file:///c:/x.zip"}]})["error"], "unreachable")

    def test_a_long_archive_stops_at_the_limit_and_says_so(self):
        def block(name, size):
            body = bytes([2, 2]) + b"\x80\x80\x04"  # file header; 64 KB of data follows
            body += b"\x00" + b"\x80\x80\x04" + b"\x00\x00\x00" + bytes([len(name)]) + name
            return struct.pack("<I", 0) + bytes([len(body)]) + body + b"\0" * size
        (self.root / "long.rar").write_bytes(ah.RAR5 + b"".join(block(b"f%03d" % i, 65536) for i in range(200)))
        got = self.ask("long.rar")
        self.assertFalse(got["complete"])
        self.assertGreater(got["files"], 50)

    def test_a_sign_in_does_not_follow_a_redirect(self):
        with zipfile.ZipFile(self.root / "a.zip", "w") as archive:
            archive.writestr("x", b"x")
        self.service.get_browser_login_cookies = lambda _url: ({"sid": "private"}, None)
        self.assertEqual(self.ask("moved/a.zip")["files"], 1)
        self.assertEqual([(n, "Cookie" in h) for n, h in Handler.seen], [("moved/a.zip", True), ("a.zip", False)])

    def test_single_files_come_over_the_downloads_own_route(self):
        self.service.store.save(DownloadTask("http://a.test/a.zip", str(self.root), id="t", display_name="a.zip", state="paused"))
        used = []
        real = remote_extract.extract_selected_remote_zip
        remote_extract.extract_selected_remote_zip = lambda *a: used.append((route_http._task_route.get(), a[2])) or {"extracted": 1}
        try:
            for known in ({"task_id": "t"}, {}):
                self.service.dispatch("archive_extract_remote_zip",
                                      {"url": "http://a.test/a.zip", "target_dir": str(self.root), "selected_paths": ["x"], **known})
        finally:
            remote_extract.extract_selected_remote_zip = real
        # Without a download the connection in use applies, as before.
        self.assertEqual((used, route_http._task_route.get()), ([((None,), ["x"]), (None, ["x"])], None))

    def test_downloads_read_the_disk_when_finished_and_use_their_own_route(self):
        with zipfile.ZipFile(self.root / "a.zip", "w") as archive:
            archive.writestr("x", b"x")
        url = f"http://127.0.0.1:{self.server.server_port}/a.zip"
        # Paused, so that the scheduler does not start the download and ask the server as well.
        self.service.store.save(DownloadTask(url, str(self.root), id="t", display_name="a.zip", state="paused"))
        used = []
        real = archive_preview._open
        archive_preview._open = lambda *a: (used.append(route_http._task_route.get()), real(*a))[1]
        try:
            self.assertEqual(self.service.dispatch("archive_preview", {"task_ids": ["t"]})["files"], 1)
        finally:
            archive_preview._open = real
        self.assertEqual((used, route_http._task_route.get()), ([(None,)], None))
        if find_archive_worker():
            self.service.store.save(DownloadTask(url, str(self.root), id="d", display_name="a.zip", state="completed"))
            Handler.seen = []
            self.assertEqual(self.service.dispatch("archive_preview", {"task_ids": ["d"]})["files"], 1)
            self.assertEqual(Handler.seen, [])


if __name__ == "__main__":
    unittest.main()
