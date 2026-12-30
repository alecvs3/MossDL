"""Deterministic local loopback HTTP server for Wave 7 Explore adversarial testing.

Zero external network access. Exercises:
- Direct binary + Range/HEAD probing (`/file/sample.zip`, `/file/trap.exe`)
- Multi-hop shortlink chains (base64 -> 302 -> hidden POST -> countdown -> file) and loops
- Button-follower flows: countdown unlock, agreement checkbox, popunder retry, adblock-locked,
  revealed multi-item collection
- Page Window flows: click-shift protection, ad-tab popup, POST-only binary (`own_browser_only`)
- Open-directory listing (`/opendir/`) and valid vs. HTML-spoofed favicons

Can be imported by Python tests (`with LoopbackExploreServer() as srv:`) or launched standalone
(`python tests/fixtures/explore_loopback/server.py`) by Rust integration tests (prints JSON
`{"base_url": "http://127.0.0.1:<port>"}` to stdout and serves until EOF/SIGTERM).
"""
from __future__ import annotations

import base64
import io
import json
import sys
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlsplit


def _make_sample_zip() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("README.txt", "MossDL Wave 7 loopback fixture payload\n")
        zf.writestr("data/payload.bin", b"MOSSDL-FIXTURE-BYTES-" * 256)
    return buf.getvalue()


SAMPLE_ZIP = _make_sample_zip()
TRAP_EXE = b"MZ" + (b"\x00" * 4094)
# Minimal valid 1x1 PNG (67 bytes)
VALID_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06"
    b"\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00\x01\x00\x00\x05\x00"
    b"\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
)


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:
        return

    @property
    def base_url(self) -> str:
        host, port = self.server.server_address[:2]
        return f"http://{host}:{port}"

    def _send(
        self,
        status: int,
        body: bytes,
        content_type: str = "text/html; charset=utf-8",
        headers: dict[str, str] | None = None,
        head_only: bool = False,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if not head_only and body:
            self.wfile.write(body)

    def _send_file(self, data: bytes, filename: str, mime: str, head_only: bool = False) -> None:
        rng = self.headers.get("Range")
        extra = {
            "Accept-Ranges": "bytes",
            "Content-Disposition": f'attachment; filename="{filename}"',
        }
        if rng and rng.startswith("bytes="):
            spec = rng[6:].split(",", 1)[0]
            start_s, _, end_s = spec.partition("-")
            start = int(start_s) if start_s else 0
            end = int(end_s) if end_s else len(data) - 1
            end = min(end, len(data) - 1)
            chunk = data[start : end + 1]
            extra["Content-Range"] = f"bytes {start}-{end}/{len(data)}"
            self._send(206, chunk, mime, extra, head_only=head_only)
            return
        self._send(200, data, mime, extra, head_only=head_only)

    def do_HEAD(self) -> None:
        self._dispatch(head_only=True)

    def do_GET(self) -> None:
        self._dispatch(head_only=False)

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length") or "0")
        raw = self.rfile.read(min(length, 65536)).decode("utf-8", errors="replace")
        form = parse_qs(raw)
        path = urlsplit(self.path).path

        if path == "/short/chain/2":
            token = (form.get("step_token") or [""])[0]
            if token == "valid-hop-2":
                self._send(302, b"", headers={"Location": f"{self.base_url}/short/chain/3"})
            else:
                self._send(400, b"missing step_token", "text/plain")
            return
        if path == "/file/post-only":
            self._send_file(SAMPLE_ZIP, "post-only-pack.zip", "application/zip")
            return
        self._send(404, b"not found", "text/plain")

    def _dispatch(self, head_only: bool) -> None:
        parsed = urlsplit(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)

        if path == "/file/sample.zip":
            self._send_file(SAMPLE_ZIP, "sample-pack.zip", "application/zip", head_only=head_only)
            return
        if path == "/file/trap.exe":
            self._send_file(TRAP_EXE, "FastDownloader.exe", "application/octet-stream", head_only=head_only)
            return
        if path == "/favicon.ico":
            self._send(200, VALID_PNG, "image/png", head_only=head_only)
            return
        if path == "/bad-favicon-html":
            self._send(200, b"<!doctype html><html><body>Login required</body></html>", "text/html", head_only=head_only)
            return

        # Shortlink chain: /short/chain/0 -> base64 param -> /1 (302) -> /2 (POST form) -> /3 (link) -> sample.zip
        if path == "/short/chain/0":
            nxt = base64.urlsafe_b64encode(f"{self.base_url}/short/chain/1".encode()).decode()
            self._send(302, b"", headers={"Location": f"{self.base_url}/short/chain/decode?u={nxt}"}, head_only=head_only)
            return
        if path == "/short/chain/decode":
            raw_u = (qs.get("u") or [""])[0]
            target = base64.urlsafe_b64decode(raw_u.encode()).decode()
            self._send(302, b"", headers={"Location": target}, head_only=head_only)
            return
        if path == "/short/chain/1":
            self._send(302, b"", headers={"Location": f"{self.base_url}/short/chain/2"}, head_only=head_only)
            return
        if path == "/short/chain/2":
            html = (
                "<!doctype html><html><head><title>Continue to Download</title></head><body>"
                "<form method='post' action='/short/chain/2'>"
                "<input type='hidden' name='step_token' value='valid-hop-2'>"
                "<button type='submit'>Continue</button></form></body></html>"
            )
            self._send(200, html.encode(), head_only=head_only)
            return
        if path == "/short/chain/3":
            html = (
                f"<!doctype html><html><head><title>Download Ready</title></head><body>"
                f"<a id='dl' href='{self.base_url}/file/sample.zip'>Download sample-pack.zip</a>"
                f"</body></html>"
            )
            self._send(200, html.encode(), head_only=head_only)
            return
        if path == "/short/loop/a":
            self._send(302, b"", headers={"Location": f"{self.base_url}/short/loop/b"}, head_only=head_only)
            return
        if path == "/short/loop/b":
            self._send(302, b"", headers={"Location": f"{self.base_url}/short/loop/a"}, head_only=head_only)
            return

        # Button-follower adversarial pages
        if path == "/follow/countdown":
            html = (
                "<!doctype html><html><head><title>Countdown Download</title></head><body>"
                "<main><h1>Sample Pack</h1>"
                "<p id='timer'>Please wait <span id='sec'>2</span> seconds...</p>"
                "<button id='dlBtn' disabled>Download File</button>"
                "<script>"
                "let s=2; const iv=setInterval(()=>{s--; document.getElementById('sec').textContent=s;"
                "if(s<=0){clearInterval(iv); const b=document.getElementById('dlBtn'); b.disabled=false;"
                "b.onclick=()=>location.href='/file/sample.zip';}}, 400);"
                "</script></main></body></html>"
            )
            self._send(200, html.encode(), head_only=head_only)
            return
        if path == "/follow/agree":
            html = (
                "<!doctype html><html><head><title>Agreement Gate</title></head><body>"
                "<main><label><input id='tos' type='checkbox'> I agree to the terms of service</label>"
                "<button id='go' disabled onclick=\"location.href='/file/sample.zip'\">Download Now</button>"
                "<script>document.getElementById('tos').onchange=(e)=>{"
                "document.getElementById('go').disabled=!e.target.checked;};</script>"
                "</main></body></html>"
            )
            self._send(200, html.encode(), head_only=head_only)
            return
        if path == "/follow/popunder":
            html = (
                "<!doctype html><html><head><title>Popunder Mirror</title></head><body>"
                "<main><button id='mirrorBtn'>Free Download</button>"
                "<script>let n=0; document.getElementById('mirrorBtn').onclick=()=>{"
                "n++; if(n===1){window.open('http://ads.example.invalid/offer','_blank');}"
                "else{location.href='/file/sample.zip';}};</script>"
                "</main></body></html>"
            )
            self._send(200, html.encode(), head_only=head_only)
            return
        if path == "/follow/adblock-locked":
            adblock_off = (qs.get("adblock") or [""])[0] == "off"
            btn = (
                "<button id='dl' onclick=\"location.href='/file/sample.zip'\">Download Pack</button>"
                if adblock_off
                else "<button id='dl' disabled>Disable your adblocker to download</button>"
            )
            html = f"<!doctype html><html><head><title>Adblock Check</title></head><body><main>{btn}</main></body></html>"
            self._send(200, html.encode(), head_only=head_only)
            return
        if path == "/follow/collection":
            items = "".join(
                f"<a href='/file/sample.zip?ep={i}'>Episode {i:02d} (1080p)</a><br>" for i in range(1, 9)
            )
            html = (
                "<!doctype html><html><head><title>Season Pack</title></head><body><main>"
                "<button id='reveal' onclick=\"document.getElementById('eps').style.display='block'\">Show Episodes</button>"
                f"<div id='eps' style='display:none'>{items}</div></main></body></html>"
            )
            self._send(200, html.encode(), head_only=head_only)
            return
        if path == "/follow/page-window":
            html = (
                "<!doctype html><html><head><title>Page Window Fixture</title></head><body><main>"
                "<a id='direct' href='/file/sample.zip'>Download Sample ZIP</a>"
                "<form method='post' action='/file/post-only'><button type='submit'>POST Download</button></form>"
                "</main></body></html>"
            )
            self._send(200, html.encode(), head_only=head_only)
            return
        if path in ("/opendir", "/opendir/"):
            html = (
                "<!doctype html><html><head><title>Index of /opendir/</title></head><body>"
                "<h1>Index of /opendir/</h1><pre>"
                "<a href='../'>../</a>\n"
                "<a href='/file/sample.zip'>sample-pack.zip</a>   2026-12-29 12:00   1.2K\n"
                "<a href='/file/trap.exe'>FastDownloader.exe</a>   2026-12-29 12:00   4.0K\n"
                "</pre></body></html>"
            )
            self._send(200, html.encode(), head_only=head_only)
            return

        self._send(404, b"not found", "text/plain", head_only=head_only)


class LoopbackExploreServer:
    def __init__(self, host: str = "127.0.0.1", port: int = 0) -> None:
        self._srv = ThreadingHTTPServer((host, port), _Handler)
        self._thread = threading.Thread(target=self._srv.serve_forever, daemon=True, name="explore-loopback")

    @property
    def base_url(self) -> str:
        host, port = self._srv.server_address[:2]
        return f"http://{host}:{port}"

    def start(self) -> str:
        self._thread.start()
        return self.base_url

    def close(self) -> None:
        self._srv.shutdown()
        self._srv.server_close()

    def __enter__(self) -> LoopbackExploreServer:
        self.start()
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()


def main() -> int:
    with LoopbackExploreServer() as srv:
        print(json.dumps({"base_url": srv.base_url}), flush=True)
        try:
            sys.stdin.read()
        except KeyboardInterrupt:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
