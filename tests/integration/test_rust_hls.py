"""Integration tests for native Rust `hls_download` RPC in `transfer-core`."""

from __future__ import annotations

import hashlib
import json
import subprocess
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from Crypto.Cipher import AES
from Crypto.Util.Padding import pad

from engine.rust_session import find_transfer_core


def _rpc_call(core: Path, method: str, params: dict) -> list[dict]:
    req = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}) + "\n"
    proc = subprocess.run(
        [str(core)],
        input=req,
        text=True,
        capture_output=True,
        timeout=30,
        check=True,
    )
    return [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]


class _HlsServer:
    def __init__(self, routes: dict[str, tuple[bytes, str]]):
        self.routes = routes
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, _fmt, *_args):
                return

            def do_GET(self):
                item = outer.routes.get(self.path)
                if item is None:
                    self.send_response(404)
                    self.end_headers()
                    return
                body, ctype = item
                rng = self.headers.get("Range")
                if rng and rng.startswith("bytes="):
                    start_s, end_s = rng[6:].split("-", 1)
                    start = int(start_s)
                    end = int(end_s) if end_s else len(body) - 1
                    chunk = body[start : end + 1]
                    self.send_response(206)
                    self.send_header("Content-Type", ctype)
                    self.send_header("Content-Range", f"bytes {start}-{end}/{len(body)}")
                    self.send_header("Content-Length", str(len(chunk)))
                    self.end_headers()
                    self.wfile.write(chunk)
                    return
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self._httpd.server_address[1]
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, *_exc):
        self._httpd.shutdown()
        self._httpd.server_close()

    def url(self, path: str) -> str:
        return f"http://127.0.0.1:{self.port}{path}"


class TestRustHlsDownload(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        core = find_transfer_core()
        if core is None:
            raise unittest.SkipTest("transfer-core binary not built")
        cls.core = core

    def test_vod_master_playlist_concurrent_matches_sha256(self):
        segs = [f"SEG-{i:02d}-".encode() + bytes([i]) * 2048 for i in range(12)]
        expected = b"".join(segs)
        media = ["#EXTM3U", "#EXT-X-VERSION:3", "#EXT-X-TARGETDURATION:4"]
        routes: dict[str, tuple[bytes, str]] = {}
        for i, data in enumerate(segs):
            media.extend(["#EXTINF:4.0,", f"seg_{i}.ts"])
            routes[f"/v/seg_{i}.ts"] = (data, "video/mp2t")
        media.append("#EXT-X-ENDLIST")
        routes["/v/high.m3u8"] = ("\n".join(media).encode(), "application/vnd.apple.mpegurl")
        routes["/v/low.m3u8"] = (b"#EXTM3U\n#EXT-X-ENDLIST\n", "application/vnd.apple.mpegurl")
        master = (
            "#EXTM3U\n"
            "#EXT-X-STREAM-INF:BANDWIDTH=500000\nlow.m3u8\n"
            "#EXT-X-STREAM-INF:BANDWIDTH=2500000\nhigh.m3u8\n"
        )
        routes["/v/master.m3u8"] = (master.encode(), "application/vnd.apple.mpegurl")

        with _HlsServer(routes) as srv, tempfile.TemporaryDirectory() as tmp:
            msgs = _rpc_call(self.core, "hls_download", {
                "url": srv.url("/v/master.m3u8"),
                "root": tmp,
                "relative_path": "out.ts",
                "max_segments": 6,
                "transfer_id": "t-vod",
                "mark_of_the_web": False,
            })
            final = [m for m in msgs if m.get("id") == 1][0]
            self.assertIsNone(final.get("error"), final)
            res = final["result"]
            self.assertEqual(res["segments"], 12)
            self.assertEqual(res["container_hint"], "ts")
            actual = Path(res["path"]).read_bytes()
            self.assertEqual(actual, expected)
            self.assertEqual(res["sha256"], hashlib.sha256(expected).hexdigest())
            self.assertFalse(Path(tmp, "out.ts.hls.json").exists())

    def test_aes128_and_fmp4_map_byterange(self):
        key = b"\x11" * 16
        init = b"INIT_FTYP_MOOV"
        segs = [f"CHUNK-{i}-".encode() + (b"X" * 513) for i in range(4)]
        expected = init + b"".join(segs)
        blob = b"".join(segs)

        media = ["#EXTM3U", "#EXT-X-VERSION:7", "#EXT-X-MEDIA-SEQUENCE:10", '#EXT-X-MAP:URI="init.mp4"']
        routes: dict[str, tuple[bytes, str]] = {"/e/init.mp4": (init, "video/mp4"), "/e/key.bin": (key, "application/octet-stream")}
        for i, data in enumerate(segs):
            iv = (10 + i).to_bytes(16, "big")
            ct = AES.new(key, AES.MODE_CBC, iv).encrypt(pad(data, 16))
            routes[f"/e/s{i}.m4s"] = (ct, "video/iso.segment")
            media.extend(['#EXT-X-KEY:METHOD=AES-128,URI="key.bin"', "#EXTINF:2.0,", f"s{i}.m4s"])
        media.append("#EXT-X-ENDLIST")
        routes["/e/pl.m3u8"] = ("\n".join(media).encode(), "application/vnd.apple.mpegurl")

        # Also test non-encrypted fMP4 byterange playlist.
        br_media = ["#EXTM3U", "#EXT-X-VERSION:7", '#EXT-X-MAP:URI="init.mp4"']
        off = 0
        for data in segs:
            br_media.extend(["#EXTINF:2.0,", f"#EXT-X-BYTERANGE:{len(data)}@{off}", "all.m4s"])
            off += len(data)
        br_media.append("#EXT-X-ENDLIST")
        routes["/e/all.m4s"] = (blob, "video/iso.segment")
        routes["/e/br.m3u8"] = ("\n".join(br_media).encode(), "application/vnd.apple.mpegurl")

        with _HlsServer(routes) as srv, tempfile.TemporaryDirectory() as tmp:
            for pl, name in (("/e/pl.m3u8", "aes.mp4"), ("/e/br.m3u8", "br.mp4")):
                msgs = _rpc_call(self.core, "hls_download", {
                    "url": srv.url(pl),
                    "root": tmp,
                    "relative_path": name,
                    "max_segments": 4,
                    "mark_of_the_web": False,
                })
                final = [m for m in msgs if m.get("id") == 1][0]
                self.assertIsNone(final.get("error"), final)
                self.assertEqual(final["result"]["container_hint"], "fmp4")
                self.assertEqual(Path(final["result"]["path"]).read_bytes(), expected)

    def test_unsupported_playlists_fail_fast_without_output(self):
        routes = {
            "/live.m3u8": (b"#EXTM3U\n#EXTINF:2.0,\na.ts\n", "application/vnd.apple.mpegurl"),
            "/drm.m3u8": (b'#EXTM3U\n#EXT-X-KEY:METHOD=SAMPLE-AES,URI="k"\n#EXTINF:2.0,\na.ts\n#EXT-X-ENDLIST\n', "application/vnd.apple.mpegurl"),
        }
        with _HlsServer(routes) as srv, tempfile.TemporaryDirectory() as tmp:
            for path, name in (("/live.m3u8", "live.ts"), ("/drm.m3u8", "drm.ts")):
                msgs = _rpc_call(self.core, "hls_download", {
                    "url": srv.url(path),
                    "root": tmp,
                    "relative_path": name,
                    "mark_of_the_web": False,
                })
                final = [m for m in msgs if m.get("id") == 1][0]
                self.assertEqual(final["error"]["code"], "HLS_UNSUPPORTED", final)
                self.assertFalse(Path(tmp, name).exists())
                self.assertFalse(Path(tmp, f"{name}.part").exists())


if __name__ == "__main__":
    unittest.main()
