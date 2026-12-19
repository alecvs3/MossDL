"""In-process pass-through HAR 1.2 flight recorder for all 5 plugin HTTP layers."""

from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from engine import http_client, route_http
from tests.canary.vcr.scrubber import scrub_headers, scrub_text, scrub_url

try:
    from curl_cffi import requests as _curl_requests
except ImportError:
    _curl_requests = None

MAX_BODY_SNIPPET_BYTES = 4096
TRACES_DIR = Path(__file__).resolve().parent / "traces"

_INSTALL_LOCK = threading.Lock()
_INSTALL_COUNT = 0
_ORIGINALS: dict[str, Any] = {}
_TLS = threading.local()


def _cap_utf8_bytes(text: str, limit: int = MAX_BODY_SNIPPET_BYTES) -> tuple[str, bool]:
    encoded = text.encode("utf-8", errors="replace")
    if len(encoded) <= limit:
        return text, False
    return encoded[:limit].decode("utf-8", errors="ignore"), True


def _extract_set_cookie_meta(headers: list[tuple[str, str]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for k, v in headers:
        if str(k).lower() != "set-cookie":
            continue
        parts = [p.strip() for p in str(v).split(";") if p.strip()]
        if parts and "=" in parts[0]:
            out.append({"name": parts[0].split("=", 1)[0].strip(), "attributes": [p for p in parts[1:] if p]})
    return out


def _headers_list(headers: Any) -> list[tuple[str, str]]:
    if not headers:
        return []
    if hasattr(headers, "multi_items"):
        return [(str(k), str(v)) for k, v in headers.multi_items()]
    return [(str(k), str(v)) for k, v in (headers.items() if hasattr(headers, "items") else headers)]


def _extract_snippet_from_resp(resp: Any, *, streaming: bool = False) -> tuple[str, int, bool]:
    content = getattr(resp, "_content", None)
    raw = bytes(content) if isinstance(content, (bytes, bytearray)) else (
        bytes(resp.content) if (not streaming and isinstance(getattr(resp, "content", None), (bytes, bytearray))) else b""
    )
    if not raw:
        return "", 0, False
    text = scrub_text(raw[: MAX_BODY_SNIPPET_BYTES * 2].decode("utf-8", errors="replace"))
    snippet, truncated = _cap_utf8_bytes(text, MAX_BODY_SNIPPET_BYTES)
    return snippet, len(raw), truncated or (len(raw) > MAX_BODY_SNIPPET_BYTES)


class _StreamSnippetProxy:
    """Transparent stream wrapper capturing up to 4 KiB into a HAR entry as read."""

    def __init__(self, inner: Any, entry: dict[str, Any]) -> None:
        self._inner, self._entry, self._buf, self._total = inner, entry, bytearray(), 0

    def _absorb(self, chunk: bytes) -> None:
        if not chunk:
            return
        self._total += len(chunk)
        if len(self._buf) < MAX_BODY_SNIPPET_BYTES * 2:
            self._buf.extend(chunk[: MAX_BODY_SNIPPET_BYTES * 2 - len(self._buf)])
        snippet, truncated = _cap_utf8_bytes(scrub_text(bytes(self._buf).decode("utf-8", errors="replace")))
        content = self._entry["response"]["content"]
        content["text"], content["size"] = snippet, self._total
        self._entry["response"]["bodySize"] = self._total
        self._entry["_mossdl"]["truncated_body"] = truncated or (self._total > MAX_BODY_SNIPPET_BYTES)

    def read(self, amt: int | None = None) -> bytes:
        data = self._inner.read(amt) if amt is not None else self._inner.read()
        if isinstance(data, (bytes, bytearray)):
            self._absorb(bytes(data))
        return data

    def iter_content(self, chunk_size: int = 65536) -> Iterator[bytes]:
        for chunk in self._inner.iter_content(chunk_size=chunk_size):
            if isinstance(chunk, (bytes, bytearray)):
                self._absorb(bytes(chunk))
            yield chunk

    def __enter__(self) -> "_StreamSnippetProxy":
        if hasattr(self._inner, "__enter__"):
            self._inner.__enter__()
        return self

    def __exit__(self, *args: Any) -> Any:
        if hasattr(self._inner, "__exit__"):
            return self._inner.__exit__(*args)
        return self._inner.close() if hasattr(self._inner, "close") else None

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


class HarRecorder:
    """Thread-local pass-through HAR 1.2 recorder across all 5 plugin HTTP layers."""

    def __init__(self, plugin_id: str, traces_dir: Path | None = None) -> None:
        self.plugin_id = plugin_id
        self.traces_dir = Path(traces_dir or TRACES_DIR)
        self.stage = "RESOLVE"
        self.entries: list[dict[str, Any]] = []
        self._lock = threading.Lock()

    @contextmanager
    def stage_scope(self, stage: str) -> Iterator[None]:
        prev = self.stage
        self.stage = stage
        try:
            yield
        finally:
            self.stage = prev

    def record_entry(
        self, *, method: str, url: str, req_headers: Any = None, status: int = 0,
        final_url: str = "", resp_headers: Any = None, duration_ms: float = 0.0,
        layer: str = "unknown", impersonate: str = "", redirect_hops: list[str] | None = None,
        body_snippet: str = "", body_size: int = 0, truncated_body: bool = False, error: str | None = None,
    ) -> dict[str, Any]:
        raw_resp_pairs = _headers_list(resp_headers)
        set_cookies = _extract_set_cookie_meta(raw_resp_pairs)
        clean_req = scrub_headers(_headers_list(req_headers))
        clean_resp = scrub_headers(raw_resp_pairs)
        clean_url, clean_final = scrub_url(url), scrub_url(final_url or url)
        hops = [scrub_url(h) for h in (redirect_hops or []) if h]
        if clean_final and clean_final != clean_url and clean_final not in hops:
            hops.append(clean_final)

        query_items = [{"name": k, "value": v} for k, v in urllib.parse.parse_qsl(urllib.parse.urlsplit(clean_url).query, keep_blank_values=True)]
        snippet_clean, snip_trunc = _cap_utf8_bytes(scrub_text(body_snippet), MAX_BODY_SNIPPET_BYTES)
        dur = round(float(duration_ms), 2)
        entry: dict[str, Any] = {
            "startedDateTime": datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
            "time": dur,
            "request": {
                "method": method.upper(), "url": clean_url, "httpVersion": "HTTP/1.1", "cookies": [],
                "headers": [{"name": k, "value": v} for k, v in sorted(clean_req.items())],
                "queryString": query_items, "headersSize": -1, "bodySize": -1,
            },
            "response": {
                "status": int(status), "statusText": str(status), "httpVersion": "HTTP/1.1",
                "cookies": [
                    {"name": c["name"], "httpOnly": any(a.lower() == "httponly" for a in c["attributes"]),
                     "secure": any(a.lower() == "secure" for a in c["attributes"])}
                    for c in set_cookies
                ],
                "headers": [{"name": k, "value": v} for k, v in sorted(clean_resp.items())],
                "content": {"size": int(body_size), "mimeType": clean_resp.get("content-type", "").split(";", 1)[0].strip(), "text": snippet_clean},
                "redirectURL": clean_final if clean_final != clean_url else "",
                "headersSize": -1, "bodySize": int(body_size),
            },
            "cache": {},
            "timings": {"blocked": -1, "dns": -1, "connect": -1, "send": 0, "wait": dur, "receive": 0},
            "_mossdl": {
                "plugin_id": self.plugin_id, "stage": self.stage, "layer": layer,
                "impersonate": impersonate or "urllib", "redirect_hops": hops,
                "csp": clean_resp.get("content-security-policy", ""), "set_cookies": set_cookies,
                "truncated_body": bool(truncated_body or snip_trunc), "error": scrub_text(error) if error else None,
            },
        }
        with self._lock:
            self.entries.append(entry)
        return entry

    def to_har_dict(self) -> dict[str, Any]:
        with self._lock:
            entries = list(self.entries)
        return {"log": {"version": "1.2", "creator": {"name": "mossdl-canary-har-recorder", "version": "1.0"}, "pages": [], "entries": entries}}

    def save(self, out_path: Path | None = None) -> Path:
        target = out_path or (self.traces_dir / f"{self.plugin_id}.har.json")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(self.to_har_dict(), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        return target

    def __enter__(self) -> "HarRecorder":
        _install_hooks()
        _TLS.recorders = getattr(_TLS, "recorders", [])
        _TLS.recorders.append(self)
        return self

    def __exit__(self, *args: Any) -> None:
        stack = getattr(_TLS, "recorders", None)
        if stack and stack[-1] is self:
            stack.pop()
        _uninstall_hooks()


def _wrap_call(layer: str, method: str, url: str, req_headers: Any, impersonate: str, fn: Any, *args: Any, **kwargs: Any) -> Any:
    stack = getattr(_TLS, "recorders", None)
    rec: HarRecorder | None = stack[-1] if stack else None
    depth = int(getattr(_TLS, "depth", 0))
    if rec is None or depth > 0:
        return fn(*args, **kwargs)
    _TLS.depth = depth + 1
    t0 = time.perf_counter()
    try:
        resp = fn(*args, **kwargs)
        dur = (time.perf_counter() - t0) * 1000.0
        status = int(getattr(resp, "status", None) or getattr(resp, "status_code", None) or 200)
        final_url = str((resp.geturl() if hasattr(resp, "geturl") else getattr(resp, "url", "")) or url)
        hops = [str(getattr(h, "url", "")) for h in (getattr(resp, "history", None) or []) if getattr(h, "url", None)]
        snippet, size, trunc = _extract_snippet_from_resp(resp, streaming=bool(kwargs.get("stream")))
        entry = rec.record_entry(
            method=method, url=url, req_headers=req_headers, status=status, final_url=final_url,
            resp_headers=getattr(resp, "headers", None), duration_ms=dur, layer=layer,
            impersonate=impersonate, redirect_hops=hops, body_snippet=snippet, body_size=size, truncated_body=trunc,
        )
        return _StreamSnippetProxy(resp, entry) if (hasattr(resp, "read") or hasattr(resp, "iter_content")) and size == 0 else resp
    except urllib.error.HTTPError as exc:
        raw = exc.read(MAX_BODY_SNIPPET_BYTES * 2) if hasattr(exc, "read") else b""
        snippet, trunc = _cap_utf8_bytes(scrub_text(raw.decode("utf-8", errors="replace")))
        rec.record_entry(
            method=method, url=url, req_headers=req_headers, status=int(getattr(exc, "code", 0) or 0),
            final_url=str((exc.geturl() if hasattr(exc, "geturl") else url) or url), resp_headers=getattr(exc, "headers", None),
            duration_ms=(time.perf_counter() - t0) * 1000.0, layer=layer, impersonate=impersonate,
            body_snippet=snippet, body_size=len(raw), truncated_body=trunc, error=f"{type(exc).__name__}: {exc}",
        )
        raise
    except Exception as exc:
        rec.record_entry(
            method=method, url=url, req_headers=req_headers, status=0, final_url=url,
            duration_ms=(time.perf_counter() - t0) * 1000.0, layer=layer, impersonate=impersonate,
            error=f"{type(exc).__name__}: {exc}",
        )
        raise
    finally:
        _TLS.depth = depth


def _req_meta(req_or_url: Any, method_fallback: str = "GET") -> tuple[str, str, Any]:
    if isinstance(req_or_url, urllib.request.Request):
        return str(req_or_url.get_method() or method_fallback), str(req_or_url.full_url), dict(req_or_url.header_items())
    return method_fallback, str(req_or_url), {}


def _install_hooks() -> None:
    global _INSTALL_COUNT
    with _INSTALL_LOCK:
        _INSTALL_COUNT += 1
        if _INSTALL_COUNT > 1:
            return
        o_hc, o_rh, o_ul, o_op = http_client.request, route_http.urlopen, urllib.request.urlopen, urllib.request.OpenerDirector.open
        _ORIGINALS.update({"hc_req": o_hc, "rh_open": o_rh, "ul_open": o_ul, "op_open": o_op})

        http_client.request = lambda m, u, *a, **kw: _wrap_call(
            "engine.http_client.request", m, u, kw.get("headers"), f"curl_cffi:{kw.get('impersonate') or http_client.DEFAULT_IMPERSONATE}", o_hc, m, u, *a, **kw
        )
        route_http.urlopen = lambda req, timeout, *a, **kw: _wrap_call(
            "engine.route_http.urlopen", *_req_meta(req), "urllib:route_http", o_rh, req, timeout, *a, **kw
        )
        urllib.request.urlopen = lambda url, *a, **kw: _wrap_call(
            "urllib.request.urlopen", *_req_meta(url, "POST" if (a or kw.get("data")) else "GET"), "urllib", o_ul, url, *a, **kw
        )
        urllib.request.OpenerDirector.open = lambda self_op, fullurl, *a, **kw: _wrap_call(
            "urllib.request.OpenerDirector.open", *_req_meta(fullurl), "urllib:opener", o_op, self_op, fullurl, *a, **kw
        )
        if _curl_requests is not None:
            o_cg, o_cp, o_cr = _curl_requests.get, _curl_requests.post, _curl_requests.request
            _ORIGINALS.update({"cg": o_cg, "cp": o_cp, "cr": o_cr})
            _curl_requests.request = lambda m, u, *a, **kw: _wrap_call("curl_cffi.requests.request", m, u, kw.get("headers"), f"curl_cffi:{kw.get('impersonate', 'default')}", o_cr, m, u, *a, **kw)
            _curl_requests.get = lambda u, *a, **kw: _wrap_call("curl_cffi.requests.get", "GET", u, kw.get("headers"), f"curl_cffi:{kw.get('impersonate', 'default')}", o_cg, u, *a, **kw)
            _curl_requests.post = lambda u, *a, **kw: _wrap_call("curl_cffi.requests.post", "POST", u, kw.get("headers"), f"curl_cffi:{kw.get('impersonate', 'default')}", o_cp, u, *a, **kw)


def _uninstall_hooks() -> None:
    global _INSTALL_COUNT
    with _INSTALL_LOCK:
        _INSTALL_COUNT = max(0, _INSTALL_COUNT - 1)
        if _INSTALL_COUNT > 0 or not _ORIGINALS:
            return
        http_client.request = _ORIGINALS["hc_req"]
        route_http.urlopen = _ORIGINALS["rh_open"]
        urllib.request.urlopen = _ORIGINALS["ul_open"]
        urllib.request.OpenerDirector.open = _ORIGINALS["op_open"]
        if _curl_requests is not None and "cr" in _ORIGINALS:
            _curl_requests.get, _curl_requests.post, _curl_requests.request = _ORIGINALS["cg"], _ORIGINALS["cp"], _ORIGINALS["cr"]
        _ORIGINALS.clear()
