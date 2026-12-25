"""Record every answer a site gives during one journey, and play it back without a network.

The seams that cover the engine and its provider workers: curl_cffi, urllib, the browser (opening a page, clicking
through to a file) and Explore's verification solve. A browser click-through is kept as its result, so replay proves
what the engine does with it, not the clicking itself; `prove.py live` covers that. In replay nothing else may leave this process: an unrecorded request is refused and written
down as a miss, so a changed path reads as "re-record this", never as a pass. The same goes for a request that names
another referring page than the recorded one did, since a site may answer it differently.
"""
from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import socket
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from email.message import Message
from pathlib import Path
from typing import Any

STREAM_KEEP = 256 * 1024
# Housekeeping, never part of a journey. Refused while recording too, so both runs see the same thing.
SIDE_TRAFFIC = {"favicons", "adblock", "routes", "clearcote_manager", "camoufox_manager", "media_components",
                "component_download", "benchmarking"}
LOCAL = {"127.0.0.1", "::1", "localhost", "0.0.0.0", ""}
_real_time = time.time


class TapeMiss(OSError):
    """The journey asked for something that was never recorded."""


def _pack(value: Any) -> Any:
    if isinstance(value, (bytes, bytearray)):
        return {"__bytes__": base64.b64encode(bytes(value)).decode()}
    if isinstance(value, dict):
        return {str(key): _pack(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_pack(item) for item in value]
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    raise TypeError(f"cannot record a {type(value).__name__}")


def _unpack(value: Any) -> Any:
    if isinstance(value, dict):
        if set(value) == {"__bytes__"}:
            return base64.b64decode(value["__bytes__"])
        return {key: _unpack(item) for key, item in value.items()}
    return [_unpack(item) for item in value] if isinstance(value, list) else value


def _caller() -> str:
    """The engine or provider module that started the request."""
    frame = sys._getframe(1)
    while frame:
        path = Path(frame.f_code.co_filename)
        if path.stem not in {"http_client", "route_http", "stream_executor"} and ({"engine", "plugins"} & set(path.parts[-4:-1])):
            return path.stem if path.parent.name == "engine" else f"{path.parent.name}/{path.stem}"
        frame = frame.f_back
    return "?"


class Tape:
    def __init__(self, folder: Path, mode: str, cursor: Path):
        self.folder, self.mode, self.cursor = folder, mode, cursor
        self.lock, self.inside = threading.Lock(), threading.local()
        cursor.mkdir(parents=True, exist_ok=True)
        if mode == "record":
            (folder / "blobs").mkdir(parents=True, exist_ok=True)
        self.entries: dict[str, list[dict[str, Any]]] = {}
        if mode == "replay":
            for file in sorted(folder.glob("tape-*.jsonl")):
                for line in file.read_text(encoding="utf-8").splitlines():
                    entry = json.loads(line)
                    self.entries.setdefault(entry["key"], []).append(entry)
            for found in self.entries.values():
                found.sort(key=lambda entry: entry["at"])

    @staticmethod
    def key(kind: str, method: str, url: str, body: Any = None) -> str:
        if isinstance(body, dict):
            body = urllib.parse.urlencode(sorted((str(k), str(v)) for k, v in body.items()))
        if isinstance(body, str):
            body = body.encode()
        digest = hashlib.sha256(bytes(body)).hexdigest()[:12] if isinstance(body, (bytes, bytearray)) and body else "-"
        return f"{kind} {method.upper()} {urllib.parse.urldefrag(url)[0]} {digest}"

    def note(self, what: str, **detail: Any) -> None:
        """Evidence shared by every process of this run."""
        with self.lock, open(self.cursor / f"notes-{os.getpid()}.jsonl", "a", encoding="utf-8") as out:
            out.write(json.dumps({"what": what, "by": _caller(), **detail}) + "\n")

    def save(self, key: str, value: Any = None, error: BaseException | None = None, referer: str | None = None) -> None:
        entry: dict[str, Any] = {"key": key, "at": time.time_ns(), **({} if referer is None else {"referer": referer})}
        if error is not None:
            entry["error"] = f"{type(error).__name__}: {error}"[:500]
        else:
            data = json.dumps(_pack(value), ensure_ascii=False).encode("utf-8")
            entry["blob"] = hashlib.sha256(data).hexdigest()[:32]
            (self.folder / "blobs" / entry["blob"]).write_bytes(data)
        with self.lock, open(self.folder / f"tape-{os.getpid()}.jsonl", "a", encoding="utf-8") as out:
            out.write(json.dumps(entry, ensure_ascii=False) + "\n")

    def play(self, key: str, referer: str | None = None) -> Any:
        recorded = self.entries.get(key, [])
        # Recordings from before 2026-12-24 do not say which page was named, so they fit any.
        found = [entry for entry in recorded if referer is None or entry.get("referer", referer) == referer]
        if not found:
            asked = f"{key} with referrer {referer or 'none'}" if recorded else key
            self.note("miss", key=asked)
            raise TapeMiss(f"not recorded: {asked}")
        # Exclusive file creation gives each answer to exactly one request, across all processes of the run.
        own = f"{key}\n{referer}" if "referer" in found[0] else key
        slot, name = 0, hashlib.sha256(own.encode()).hexdigest()[:24]
        while slot < len(found) - 1:
            try:
                os.close(os.open(self.cursor / f"{name}.{slot}", os.O_CREAT | os.O_EXCL))
                break
            except FileExistsError:
                slot += 1
        entry = found[slot]
        if "error" in entry:
            raise OSError(entry["error"])
        return _unpack(json.loads((self.folder / "blobs" / entry["blob"]).read_text(encoding="utf-8")))

    def refuse_side_traffic(self) -> None:
        caller = _caller()
        if caller in SIDE_TRAFFIC:
            raise OSError(f"{caller} is switched off during a journey")


class _CurlAnswer:
    """The parts of a curl_cffi response the engine reads."""

    def __init__(self, saved: dict[str, Any]):
        from curl_cffi.requests import Headers
        self.status_code, self.url, self.content = saved["status"], saved["url"], saved["body"]
        self.headers, self.reason, self.cookies = Headers([tuple(pair) for pair in saved["headers"]]), "", {}
        self.ok, self.encoding = self.status_code < 400, "utf-8"

    @property
    def text(self) -> str:
        return self.content.decode("utf-8", "replace")

    def json(self, **kwargs: Any) -> Any:
        return json.loads(self.content, **kwargs)

    def raise_for_status(self) -> None:
        if not self.ok:
            raise OSError(f"HTTP Error {self.status_code}")

    def iter_content(self, chunk_size: int | None = None, **_: Any):
        for start in range(0, len(self.content), chunk_size or 65536):
            yield self.content[start:start + (chunk_size or 65536)]

    def close(self) -> None:
        return None


def _read_some(chunks: Any) -> tuple[bytes, list[bytes]]:
    held: list[bytes] = []
    for chunk in chunks:
        held.append(chunk)
        if sum(map(len, held)) >= STREAM_KEEP:
            break
    return b"".join(held)[:STREAM_KEEP], held


def _tap_curl(tape: Tape) -> None:
    try:
        from curl_cffi.requests import Session
    except ImportError:
        return
    real = Session.request

    def request(self: Any, method: str, url: str, *args: Any, **kwargs: Any) -> Any:
        tape.refuse_side_traffic()
        body = kwargs.get("data") or (json.dumps(kwargs["json"], sort_keys=True) if kwargs.get("json") is not None else None)
        flag = "" if kwargs.get("allow_redirects", True) else "-noredirect"
        key = tape.key(f"curl{flag}", method, url, body)
        referer = next((str(value) for name, value in dict(kwargs.get("headers") or {}).items() if str(name).lower() == "referer"), "")
        if tape.mode == "replay":
            return _CurlAnswer(tape.play(key, referer))
        try:
            answer = real(self, method, url, *args, **kwargs)
        except Exception as exc:
            tape.save(key, error=exc, referer=referer)
            raise
        content = answer.content
        if kwargs.get("stream"):
            chunks = answer.iter_content()
            content, held = _read_some(chunks)

            def rest(*_: Any, **__: Any):
                yield from held
                yield from chunks
            answer.iter_content = rest
        tape.save(key, {"status": answer.status_code, "url": str(answer.url or url), "body": content,
                        "headers": [list(pair) for pair in answer.headers.multi_items()]}, referer=referer)
        return answer

    Session.request = request


def _urllib_answer(saved: dict[str, Any], url: str) -> Any:
    headers = Message()
    for name, value in saved["headers"]:
        headers[name] = value
    if saved["raised"]:
        raise urllib.error.HTTPError(saved["url"] or url, saved["status"], saved["reason"], headers, io.BytesIO(saved["body"]))
    answer = urllib.response.addinfourl(io.BytesIO(saved["body"]), headers, saved["url"] or url, saved["status"])
    answer.msg = answer.reason = saved["reason"]
    return answer


def _tap_urllib(tape: Tape) -> None:
    real = urllib.request.OpenerDirector.open

    def open_(self: Any, fullurl: Any, data: Any = None, timeout: Any = socket._GLOBAL_DEFAULT_TIMEOUT) -> Any:
        request = fullurl if isinstance(fullurl, urllib.request.Request) else urllib.request.Request(fullurl, data)
        host = urllib.parse.urlsplit(request.full_url).hostname or ""
        # Redirect handlers open again from inside; helper programs on this PC are not part of the site.
        if getattr(tape.inside, "urllib", False) or host in LOCAL and not os.environ.get("MOSSDL_PROOF_TAPE_LOCAL"):
            return real(self, fullurl, data, timeout)
        tape.refuse_side_traffic()
        ranged = request.get_header("Range") or ""
        key = tape.key("urllib" + (f"[{ranged}]" if ranged else ""), request.get_method(), request.full_url, data or request.data)
        referer = request.get_header("Referer") or ""
        if tape.mode == "replay":
            return _urllib_answer(tape.play(key, referer), request.full_url)
        tape.inside.urllib = True
        try:
            answer, raised = real(self, fullurl, data, timeout), False
        except urllib.error.HTTPError as exc:
            answer, raised = exc, True
        except Exception as exc:
            tape.save(key, error=exc, referer=referer)
            raise
        finally:
            tape.inside.urllib = False
        with answer:
            body = answer.read(8 * 1024 * 1024)
        saved = {"status": answer.status, "url": answer.geturl(), "reason": str(answer.reason or ""), "raised": raised,
                 "headers": [list(pair) for pair in answer.headers.items()], "body": body}
        tape.save(key, saved, referer=referer)
        return _urllib_answer(saved, request.full_url)

    urllib.request.OpenerDirector.open = open_


def tap_browser(tape: Tape) -> None:
    """The main engine process only: provider workers have no browser."""
    from engine import browser_solver, explore_captcha
    solver = type(browser_solver.solver_daemon)
    render, click, solve = solver.render_page_sync, solver.follow_download_sync, explore_captcha._solve

    def follow_download_sync(self: Any, url: str, *args: Any, **kwargs: Any) -> Any:
        key = tape.key("click", "GET", url, json.dumps(kwargs.get("button_hint"), sort_keys=True))
        referer = kwargs.get("referer") or ""
        if tape.mode == "replay":
            return tape.play(key, referer)
        try:
            result = click(self, url, *args, **kwargs)
        except Exception as exc:
            tape.save(key, error=exc, referer=referer)
            raise
        tape.save(key, result, referer=referer)
        return result

    def render_page_sync(self: Any, url: str, *args: Any, **kwargs: Any) -> Any:
        visit = kwargs.get("visit")
        if visit is not None and not hasattr(visit, "recorded"):
            raise RuntimeError("this page is driven step by step in the browser, which cannot be recorded")
        key = tape.key(f"render-{kwargs.get('engine', 'auto')}" if visit is None else f"visit-{type(visit).__name__}", "GET", url)
        referer = kwargs.get("referer") or ""
        if tape.mode == "replay":
            page = tape.play(key, referer)
            if visit is not None:
                visit.recorded.update(page["visit"])
            return page
        try:
            page = render(self, url, *args, **kwargs)
        except Exception as exc:
            tape.save(key, error=exc, referer=referer)
            raise
        # A visit that keeps all it learned in `recorded` is played back with its page.
        tape.save(key, page if visit is None else {**page, "visit": visit.recorded}, referer=referer)
        return page

    async def _solve(manager: Any, challenge: Any) -> bool:
        key = tape.key("solve", "GET", str(challenge.params.get("page_url") or challenge.provider_id))
        if tape.mode == "replay":
            return bool(tape.play(key))
        solved = await solve(manager, challenge)
        tape.save(key, bool(solved))
        return solved

    solver.render_page_sync, solver.follow_download_sync, explore_captcha._solve = render_page_sync, follow_download_sync, _solve
    answer = solver.solve_challenge_sync

    def solve_challenge_sync(self: Any, url: str, *args: Any, **kwargs: Any) -> dict[str, Any]:
        key = tape.key("answer", "GET", url)
        if tape.mode == "replay":
            return tape.play(key)
        result = answer(self, url, *args, **kwargs)
        tape.save(key, result)
        return result

    solver.solve_challenge_sync = solve_challenge_sync
    if tape.mode == "replay":
        def no_browser(self: Any, *_: Any, **__: Any) -> None:
            tape.note("miss", key="browser started")
            raise TapeMiss("a browser was started, which was not recorded")
        solver._ensure_actor_started = no_browser


def _close_the_network(tape: Tape) -> None:
    lookup, connect = socket.getaddrinfo, socket.socket.connect

    def refuse(host: Any) -> None:
        if isinstance(host, bytes):
            host = host.decode("ascii", "replace")
        if str(host or "") not in LOCAL:
            if _caller() not in SIDE_TRAFFIC:
                tape.note("miss", key=f"connection {host}")
            raise TapeMiss(f"no network during replay: {host}")

    def getaddrinfo(host: Any, *args: Any, **kwargs: Any) -> Any:
        refuse(host)
        return lookup(host, *args, **kwargs)

    def connect_(self: Any, address: Any) -> Any:
        if isinstance(address, tuple):
            refuse(address[0])
        return connect(self, address)

    socket.getaddrinfo, socket.socket.connect = getaddrinfo, connect_


def install_from_env() -> Tape:
    """Tap this process. Provider workers get the same settings through the environment."""
    folder = Path(os.environ["MOSSDL_PROOF_TAPE"])
    tape = Tape(folder, os.environ["MOSSDL_PROOF_MODE"], Path(os.environ["MOSSDL_PROOF_CURSOR"]))
    _tap_curl(tape)
    _tap_urllib(tape)
    if tape.mode == "replay":
        _close_the_network(tape)
        # Signed links and "2 days ago" must read the same whenever the tape is played.
        shift = float(os.environ["MOSSDL_PROOF_CLOCK"]) - _real_time()
        time.time = lambda: _real_time() + shift
        # A host's countdown was sat through while recording; the recorded answers do not need it again.
        from engine.timer_scheduler import timer_scheduler
        type(timer_scheduler).wait_for_sync = lambda self, *_, **__: True
    return tape
