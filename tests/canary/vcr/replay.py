"""Offline VCR HTTP replay transport and strict plugin isolation utilities."""

from __future__ import annotations

import base64
import importlib
import json
import os
import socket
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request
from contextlib import ExitStack
from http.client import HTTPMessage
from io import BytesIO
from pathlib import Path
from typing import Any
from unittest.mock import patch

from engine import http_client, route_http
from engine.plugin_catalog import load_manifest

from .cassette import VCRCassette, VCRInteraction, VCRRequest, VCRResponse
from .scrubber import scrub_headers, scrub_text, scrub_url

REPO_ROOT = Path(__file__).resolve().parents[3]
PLUGINS_ROOT = REPO_ROOT / "plugins"
_EPHEMERAL_MODULE_NAMES = frozenset({"hooks", "provider", "http_session", "graph_api"})
_IMPORT_LOCK = threading.Lock()


class VCRMissError(RuntimeError):
    """Raised when an offline VCR session receives an unrecorded HTTP request or socket attempt."""


def _scheme_host_path(url: str) -> str:
    parsed = urllib.parse.urlsplit(url)
    return f"{parsed.scheme.lower()}://{(parsed.netloc or '').lower()}{parsed.path}"


def _build_http_message(headers: dict[str, str]) -> HTTPMessage:
    msg = HTTPMessage()
    for k, v in (headers or {}).items():
        msg[str(k)] = str(v)
    return msg


def _body_to_str(data: Any, json_data: Any = None) -> str:
    if json_data is not None:
        return json.dumps(json_data, separators=(",", ":"))
    if data is None:
        return ""
    if isinstance(data, bytes):
        return data.decode("utf-8", errors="replace")
    return urllib.parse.urlencode(data) if isinstance(data, dict) else str(data)


def _extract_urllib_req(req: urllib.request.Request | str, data: Any = None) -> tuple[str, str, str]:
    if isinstance(req, str):
        return ("POST" if data is not None else "GET"), req, _body_to_str(data)
    return req.get_method(), req.full_url, _body_to_str(req.data if req.data is not None else data)


def purge_plugin_modules(plugins_root: Path | None = None) -> list[Any]:
    """Purge sys.modules entries under plugins/ or ephemeral plugin names; return removed modules."""
    root = (plugins_root or PLUGINS_ROOT).resolve()
    root_prefix = os.path.normcase(str(root)) + os.sep
    removed: list[Any] = []
    for mod_name, mod in list(sys.modules.items()):
        mod_file = getattr(mod, "__file__", None)
        is_ephem = mod_name in _EPHEMERAL_MODULE_NAMES or mod_name.startswith(("mossdl_plugin_", "_mossdl_plugin_"))
        if is_ephem or (mod_file and os.path.normcase(mod_file if os.path.isabs(mod_file) else os.path.abspath(mod_file)).startswith(root_prefix)):
            if (popped := sys.modules.pop(mod_name, None)) is not None:
                removed.append(popped)
    return removed


def _reset_network_state() -> None:
    http_client.clearance_cache.clear()
    http_client.close_sessions()
    route_http.set_active_route("direct", None)
    route_http.bind_task_route(None)


def isolated_plugin_call(
    plugin_id: str,
    operation: str,
    params: dict[str, Any],
    *,
    clear_network_state: bool = True,
    plugins_root: Path | None = None,
) -> Any:
    """Execute ``plugins/<plugin_id>/hooks.py:<op>`` with thread-safe import and network isolation."""
    root = (plugins_root or PLUGINS_ROOT).resolve()
    plugin_dir = (root / plugin_id).resolve()
    if not plugin_dir.is_dir():
        raise FileNotFoundError(f"Plugin directory not found: {plugin_dir}")

    manifest = load_manifest(plugin_dir)
    hook_name = (manifest.get("hooks") or {}).get(operation) or operation
    if clear_network_state:
        _reset_network_state()

    dir_str = str(plugin_dir)
    keep_alive: list[Any] = []
    with _IMPORT_LOCK:
        purge_plugin_modules(root)
        sys.path.insert(0, dir_str)
        try:
            module = importlib.import_module("hooks")
            hook = getattr(module, hook_name, None)
            if not callable(hook):
                raise AttributeError(f"Plugin '{plugin_id}' hooks.py missing callable '{hook_name}'")
            keep_alive.append(module)
        finally:
            if dir_str in sys.path:
                sys.path.remove(dir_str)
            keep_alive.extend(purge_plugin_modules(root))

    try:
        return hook(dict(params))
    finally:
        keep_alive.clear()
        if clear_network_state:
            _reset_network_state()


class VCRMatcher:
    """Matches outbound HTTP requests against recorded interactions with sequential consumption."""

    def __init__(self, interactions: list[VCRInteraction]) -> None:
        self._interactions = list(interactions)
        self._consumed = [False] * len(self._interactions)

    def match(self, method: str, url: str, body_str: str = "") -> VCRResponse:
        norm_method = method.upper()
        for target_val, key_fn in ((url, lambda u: u), (scrub_url(url), scrub_url), (_scheme_host_path(url), _scheme_host_path)):
            for idx, inter in enumerate(self._interactions):
                if self._consumed[idx] or inter.request.method.upper() != norm_method:
                    continue
                if key_fn(inter.request.url) == target_val and (
                    not inter.request.body_contains or inter.request.body_contains in (body_str or "")
                ):
                    self._consumed[idx] = True
                    return inter.response
        raise VCRMissError(f"VCR miss: no unconsumed interaction for {norm_method} {url}")


class VCRUrllibResponse:
    """File-like urllib response adapter backed by a VCRResponse."""

    def __init__(self, response: VCRResponse) -> None:
        self._io = BytesIO(response.body_bytes())
        self.status = self.code = response.status
        self.reason = "OK" if response.status < 400 else "Error"
        self.url, self.headers = response.url, _build_http_message(response.headers)

    def read(self, amt: int | None = None) -> bytes: return self._io.read(amt)
    def readline(self, limit: int = -1) -> bytes: return self._io.readline(limit)
    def readlines(self, hint: int = -1) -> list[bytes]: return self._io.readlines(hint)
    def geturl(self) -> str: return self.url
    def getcode(self) -> int: return self.status
    def info(self) -> HTTPMessage: return self.headers
    def close(self) -> None: self._io.close()
    def __enter__(self) -> "VCRUrllibResponse": return self
    def __exit__(self, *_exc: Any) -> None: self.close()
    def __iter__(self) -> Any: return iter(self._io)


class VCRCurlResponse:
    """curl_cffi.requests.Response-compatible adapter backed by a VCRResponse."""

    def __init__(self, response: VCRResponse) -> None:
        self.content = response.body_bytes()
        self.text = self.content.decode("utf-8", errors="replace")
        self.status_code, self.url = response.status, response.url
        self.headers = _build_http_message(response.headers)

    def json(self) -> Any: return json.loads(self.text)
    def close(self) -> None: return None

    def iter_content(self, chunk_size: int = 65536) -> Any:
        step = max(1, chunk_size)
        for idx in range(0, len(self.content), step):
            yield self.content[idx : idx + step]


class VCRReplaySession:
    """Context manager patching all 5 plugin HTTP layers for offline VCR replay or pass-through recording."""

    def __init__(self, cassette: VCRCassette | None = None, *, record_passthrough: bool = False) -> None:
        if not record_passthrough and cassette is None:
            raise ValueError("VCRReplaySession requires a cassette when record_passthrough=False")
        self.cassette = cassette
        self.record_passthrough = record_passthrough
        self.matcher = VCRMatcher(cassette.interactions) if cassette is not None else None
        self.recorded_interactions: list[VCRInteraction] = []
        self._stack = ExitStack()

    def __enter__(self) -> "VCRReplaySession":
        self._stack.__enter__()
        self._install_passthrough_patches() if self.record_passthrough else self._install_offline_patches()
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self._stack.__exit__(exc_type, exc_val, exc_tb)

    def _install_offline_patches(self) -> None:
        assert self.matcher is not None
        matcher = self.matcher
        from engine.browser_solver import solver_daemon

        def fake_http_request(method: str, url: str, **kwargs: Any) -> Any:
            vcr_resp = matcher.match(method, url, _body_to_str(kwargs.get("data"), kwargs.get("json_data")))
            if kwargs.get("stream"):
                return http_client.HttpStreamAdapter(VCRCurlResponse(vcr_resp), vcr_resp.url or url)
            return http_client.HttpResponseAdapter(vcr_resp.body_bytes(), vcr_resp.status, vcr_resp.url or url, vcr_resp.headers)

        def dispatch_urllib(method: str, url: str, body_str: str) -> VCRUrllibResponse:
            vcr_resp = matcher.match(method, url, body_str)
            if vcr_resp.status >= 400:
                raise urllib.error.HTTPError(
                    vcr_resp.url or url, vcr_resp.status, f"HTTP {vcr_resp.status}",
                    _build_http_message(vcr_resp.headers), BytesIO(vcr_resp.body_bytes()),
                )
            return VCRUrllibResponse(vcr_resp)

        def fake_curl_request(method: str, url: str, **kwargs: Any) -> VCRCurlResponse:
            return VCRCurlResponse(matcher.match(method, url, _body_to_str(kwargs.get("data"), kwargs.get("json"))))

        def blocked_socket(address: Any, *_args: Any, **_kwargs: Any) -> Any:
            raise VCRMissError(f"Offline VCR blocked real socket connection to {address!r}")

        self._stack.enter_context(patch.object(http_client, "request", side_effect=fake_http_request))
        self._stack.enter_context(patch.object(route_http, "urlopen", side_effect=lambda req, **_kw: dispatch_urllib(*_extract_urllib_req(req))))
        self._stack.enter_context(patch.object(urllib.request, "urlopen", side_effect=lambda req, *_a, **_kw: dispatch_urllib(*_extract_urllib_req(req))))
        self._stack.enter_context(patch.object(urllib.request.OpenerDirector, "open", new=lambda _s, req, data=None, **_kw: dispatch_urllib(*_extract_urllib_req(req, data))))
        self._stack.enter_context(patch.object(socket, "create_connection", side_effect=blocked_socket))
        self._stack.enter_context(patch("time.sleep", side_effect=lambda *_a, **_kw: None))
        self._stack.enter_context(patch.object(solver_daemon, "solve_challenge_sync", return_value={
            "success": False, "error": "Offline VCR does not run browser solvers",
        }))
        try:
            from curl_cffi import requests as curl_requests
            self._stack.enter_context(patch.object(curl_requests, "request", side_effect=fake_curl_request))
            for verb in ("get", "post", "head"):
                self._stack.enter_context(patch.object(curl_requests, verb, side_effect=lambda url, _v=verb.upper(), **kw: fake_curl_request(_v, url, **kw)))
            self._stack.enter_context(patch.object(curl_requests.Session, "request", new=lambda _s, method, url, **kw: fake_curl_request(method, url, **kw)))
        except ImportError:
            pass

    def _install_passthrough_patches(self) -> None:
        orig_http_req, orig_route_open, orig_urllib_open = http_client.request, route_http.urlopen, urllib.request.urlopen
        orig_opener_open, guard = urllib.request.OpenerDirector.open, threading.local()

        def _record(method: str, url: str, status: int, final_url: str, headers: Any, body: bytes) -> VCRResponse:
            hdrs = scrub_headers(dict(headers.items()) if hasattr(headers, "items") else {})
            is_text = not body or any(t in hdrs.get("content-type", "") for t in ("text/", "json", "xml", "javascript", "html", "mpegurl"))
            resp = VCRResponse(
                status=int(status), url=scrub_url(final_url or url), headers=hdrs,
                body_text=scrub_text(body.decode("utf-8", errors="replace")) if is_text else None,
                body_b64=None if is_text else base64.b64encode(body).decode("ascii"),
            )
            self.recorded_interactions.append(VCRInteraction(VCRRequest(method.upper(), scrub_url(url)), resp))
            return resp

        def _wrap(orig_fn: Any, kind: str) -> Any:
            def wrapper(*args: Any, **kwargs: Any) -> Any:
                depth = getattr(guard, "depth", 0)
                guard.depth = depth + 1
                try:
                    resp = orig_fn(*args, **kwargs)
                    if depth > 0:
                        return resp
                    if kind == "http_client" and isinstance(resp, http_client.HttpResponseAdapter):
                        _record(args[0], args[1], resp.status, resp.geturl(), resp.headers, resp._content)
                    elif kind == "http_client" and isinstance(resp, http_client.HttpStreamAdapter):
                        _record(args[0], args[1], resp.status, resp.geturl(), resp.headers, b"")
                    elif kind in ("urllib", "opener"):
                        req = args[1] if kind == "opener" else args[0]
                        data = args[2] if (kind == "opener" and len(args) > 2) else kwargs.get("data")
                        m, u, _ = _extract_urllib_req(req, data)
                        return VCRUrllibResponse(_record(m, u, getattr(resp, "status", 200), resp.geturl(), resp.headers, resp.read()))
                    elif kind == "curl" and not kwargs.get("stream"):
                        _record(args[1], args[2], resp.status_code, str(resp.url or args[2]), resp.headers, resp.content or b"")
                    return resp
                finally:
                    guard.depth = depth
            return wrapper

        self._stack.enter_context(patch.object(http_client, "request", side_effect=_wrap(orig_http_req, "http_client")))
        self._stack.enter_context(patch.object(route_http, "urlopen", side_effect=_wrap(orig_route_open, "urllib")))
        self._stack.enter_context(patch.object(urllib.request, "urlopen", side_effect=_wrap(orig_urllib_open, "urllib")))
        self._stack.enter_context(patch.object(urllib.request.OpenerDirector, "open", new=_wrap(orig_opener_open, "opener")))
        try:
            from curl_cffi import requests as curl_requests
            self._stack.enter_context(patch.object(curl_requests.Session, "request", new=_wrap(curl_requests.Session.request, "curl")))
        except ImportError:
            pass
