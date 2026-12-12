"""HTTP Range partial-ZIP extractor.

Reads a remote ZIP's Central Directory via a single tail ``Range`` request,
filters out unwanted entries (such as cross-OS font packs or non-English
locales) *before* downloading their bytes, coalesces the remaining byte ranges,
and extracts kept files with full stdlib ``zipfile`` decompression and CRC-32
verification.

Raises ``RangeNotSupportedError`` if the origin does not honor HTTP ``Range``
requests so callers can fall back to a full download cleanly.
"""

from __future__ import annotations

import io
import os
import re
import stat
import threading
import urllib.request
import zipfile
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from pathlib import Path
from typing import Callable, Iterator, Optional

from . import route_http

_CONTENT_RANGE_RE = re.compile(r"^bytes\s+(\d+)-(\d+)/(\d+)$", re.I)
_TAIL_PREFETCH_BYTES = 512 * 1024
_COALESCE_GAP_BYTES = 128 * 1024
_MAX_SPAN_BYTES = 8 * 1024 * 1024
_READ_CHUNK_BYTES = 256 * 1024
_LOCAL_HEADER_PAD = 4096
_RANGE_WORKERS = 3
_RANGE_BYTES = 24 * 1024 * 1024


_Span = tuple[int, int, list[zipfile.ZipInfo]]


class RangeNotSupportedError(RuntimeError):
    """Raised when the remote server does not support HTTP byte-range requests."""


class _RemoteRangeFile(io.RawIOBase):
    """Seekable read-only file backed by HTTP Range requests with a small window cache."""

    def __init__(self, url: str, total_size: int, timeout: float = 30.0) -> None:
        self._url = url
        self._size = total_size
        self._timeout = timeout
        self._pos = 0
        self._win_start = 0
        self._win_data = b""
        self.bytes_fetched = 0
        self.request_count = 0

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._pos

    def seek(self, offset: int, whence: int = io.SEEK_SET) -> int:
        if whence == io.SEEK_SET:
            target = offset
        elif whence == io.SEEK_CUR:
            target = self._pos + offset
        elif whence == io.SEEK_END:
            target = self._size + offset
        else:
            raise ValueError(f"Unsupported whence: {whence}")
        if target < 0:
            raise ValueError("Negative seek position")
        self._pos = min(target, self._size)
        return self._pos

    def prefetch(self, start: int, end: int, on_chunk: Optional[Callable[[int], None]] = None) -> None:
        """Fetch inclusive byte range [start, end] in bounded chunks."""
        start = max(0, start)
        end = min(self._size - 1, end)
        if start > end:
            return
        if self._win_start <= start and (self._win_start + len(self._win_data) - 1) >= end:
            return
        self._win_data = self._fetch(start, end, on_chunk)
        self._win_start = start
        self.bytes_fetched += len(self._win_data)
        self.request_count += 1

    def _fetch(self, start: int, end: int, on_chunk: Optional[Callable[[int], None]]) -> bytes:
        req = urllib.request.Request(
            self._url,
            headers={
                "User-Agent": "Mozilla/5.0",
                "Range": f"bytes={start}-{end}",
                "Connection": "keep-alive",
            },
        )
        data = io.BytesIO()
        with route_http.urlopen(req, timeout=self._timeout) as resp:
            status = getattr(resp, "status", 200)
            if status != 206:
                raise RangeNotSupportedError(f"Expected HTTP 206 for Range request, got {status}")
            match = _CONTENT_RANGE_RE.fullmatch(resp.headers.get("Content-Range", "").strip())
            if not match or tuple(map(int, match.groups())) != (start, end, self._size):
                raise OSError(f"Unexpected ZIP range response for bytes {start}-{end}")
            remaining = end - start + 1
            while remaining:
                part = resp.read(min(remaining, _READ_CHUNK_BYTES))
                if not part:
                    raise OSError(f"Truncated ZIP range {start}-{end}: missing {remaining} bytes")
                data.write(part)
                remaining -= len(part)
                if on_chunk:
                    on_chunk(len(part))
        return data.getvalue()

    def load_spans(self, spans: list[_Span], on_chunk: Callable[[int], None]) -> Iterator[list[zipfile.ZipInfo]]:
        """Overlap routed reads, retaining only one member group plus bounded lookahead."""
        tail_start, tail = self._win_start, self._win_data

        def fetch(start: int, end: int) -> tuple[bytes, bool]:
            if tail_start <= start and end < tail_start + len(tail):
                on_chunk(end - start + 1)
                return tail[start - tail_start:end - tail_start + 1], False
            return self._fetch(start, end, on_chunk), True

        pieces = (
            (pos, min(end, pos + _RANGE_BYTES - 1))
            for start, end, _ in spans
            for pos in range(start, end + 1, _RANGE_BYTES)
        )
        with ThreadPoolExecutor(max_workers=_RANGE_WORKERS, thread_name_prefix="zip-range") as pool:
            pending = deque()

            def fill() -> None:
                while len(pending) < _RANGE_WORKERS:
                    piece = next(pieces, None)
                    if piece is None:
                        break
                    pending.append(pool.submit(copy_context().run, fetch, *piece))

            fill()
            for start, end, group in spans:
                self._win_data = b""
                window = io.BytesIO() if end - start + 1 > _RANGE_BYTES else None
                for _ in range(start, end + 1, _RANGE_BYTES):
                    data, downloaded = pending.popleft().result()
                    fill()
                    if downloaded:
                        self.bytes_fetched += len(data)
                        self.request_count += 1
                    if window is None:
                        self._win_data = data
                    else:
                        window.write(data)
                    del data
                self._win_start = start
                if window is not None:
                    self._win_data = window.getvalue()
                    window.close()
                yield group

    def read(self, size: int = -1) -> bytes:
        if self._pos >= self._size:
            return b""
        if size is None or size < 0:
            size = self._size - self._pos
        end = min(self._size - 1, self._pos + size - 1)
        if not (self._win_start <= self._pos and (self._win_start + len(self._win_data) - 1) >= end):
            # If reading near the tail (Central Directory discovery), prefetch a generous tail window.
            if self._pos >= max(0, self._size - _TAIL_PREFETCH_BYTES):
                self.prefetch(max(0, self._size - _TAIL_PREFETCH_BYTES), self._size - 1)
            else:
                self.prefetch(self._pos, end)
        rel_start = self._pos - self._win_start
        chunk = self._win_data[rel_start : rel_start + (end - self._pos + 1)]
        self._pos += len(chunk)
        return chunk


def _probe_remote_range(url: str, timeout: float = 30.0) -> tuple[str, int]:
    """Return (resolved_url, total_size) or raise RangeNotSupportedError."""
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "Mozilla/5.0", "Range": "bytes=0-0"},
    )
    with route_http.urlopen(req, timeout=timeout) as resp:
        status = getattr(resp, "status", 200)
        if status != 206:
            raise RangeNotSupportedError(f"Server returned HTTP {status} instead of 206 Partial Content")
        cr = resp.headers.get("Content-Range", "")
        match = _CONTENT_RANGE_RE.match(cr.strip())
        if not match:
            raise RangeNotSupportedError(f"Missing or invalid Content-Range header: {cr!r}")
        resolved_url = resp.geturl() or url
        total_size = int(match.group(3))
        return resolved_url, total_size


def _safe_extract_path(target_dir: Path, member_name: str) -> Path:
    dest = (target_dir / member_name).resolve()
    root = target_dir.resolve()
    if dest != root and root not in dest.parents:
        raise ValueError(f"Unsafe archive member path: {member_name}")
    return dest


def write_zip_member(dest: Path, info: zipfile.ZipInfo, payload: bytes) -> None:
    """Write a ZIP member to disk, preserving POSIX symlinks and executable bits."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    unix_mode = (info.external_attr >> 16) & 0xFFFF
    if os.name != "nt" and unix_mode and stat.S_ISLNK(unix_mode):
        target = payload.decode("utf-8", errors="replace")
        if dest.is_symlink() or dest.exists():
            dest.unlink()
        os.symlink(target, dest)
        return
    dest.write_bytes(payload)
    if os.name != "nt" and unix_mode:
        perm = unix_mode & 0o777
        if perm:
            try:
                os.chmod(dest, perm)
            except OSError:
                pass


def extract_remote_zip_filtered(
    url: str,
    target_dir: Path,
    should_skip: Callable[[str], bool],
    *,
    progress_callback: Optional[Callable[[int, str], None]] = None,
    timeout: float = 45.0,
    rename_member: Optional[Callable[[str], str]] = None,
) -> dict[str, int]:
    """Download only non-skipped members from a remote ZIP using HTTP Range requests.

    Returns a summary dict with ``extracted``, ``skipped``, ``bytes_fetched``,
    ``total_archive_bytes``, and ``requests``.
    """
    resolved_url, total_size = _probe_remote_range(url, timeout=timeout)
    remote = _RemoteRangeFile(resolved_url, total_size, timeout=timeout)
    # Prefetch the ZIP tail so Central Directory parsing takes a single HTTP request.
    remote.prefetch(max(0, total_size - _TAIL_PREFETCH_BYTES), total_size - 1)

    target_dir.mkdir(parents=True, exist_ok=True)
    extracted = 0
    skipped = 0

    with zipfile.ZipFile(remote, "r") as zf:
        kept: list[zipfile.ZipInfo] = []
        for info in zf.infolist():
            if info.is_dir():
                continue
            if should_skip(info.filename):
                skipped += 1
                continue
            kept.append(info)

        kept.sort(key=lambda i: i.header_offset)

        # Estimate upper bound for each kept entry's byte span (local header + compressed payload).
        # Next entry's header_offset gives an exact bound when available.
        all_offsets = sorted(i.header_offset for i in zf.infolist())
        offset_next: dict[int, int] = {}
        for idx, off in enumerate(all_offsets):
            offset_next[off] = all_offsets[idx + 1] if idx + 1 < len(all_offsets) else total_size

        spans: list[_Span] = []
        for info in kept:
            start = info.header_offset
            exact_next = offset_next.get(start, total_size)
            max_member_end = start + info.compress_size + len(info.filename.encode("utf-8", errors="ignore")) + _LOCAL_HEADER_PAD
            est_end = min(total_size - 1, exact_next - 1, max_member_end)
            if est_end < start:
                est_end = min(total_size - 1, max_member_end)
            if spans:
                prev_start, prev_end, prev_items = spans[-1]
                if start - prev_end <= _COALESCE_GAP_BYTES and (est_end - prev_start) <= _MAX_SPAN_BYTES:
                    spans[-1] = (prev_start, max(prev_end, est_end), prev_items + [info])
                    continue
            spans.append((start, est_end, [info]))

        planned_bytes = max(1, sum((end - start + 1) for start, end, _ in spans))
        fetched_live_bytes = 0
        last_report_bytes = 0

        progress_lock = threading.Lock()

        def _on_chunk(delta: int) -> None:
            nonlocal fetched_live_bytes, last_report_bytes
            with progress_lock:
                fetched_live_bytes += delta
                if progress_callback and (delta == 0 or fetched_live_bytes - last_report_bytes >= 1024 * 1024):
                    last_report_bytes = fetched_live_bytes
                    pct = 15 + int((fetched_live_bytes / planned_bytes) * 75)
                    progress_callback(
                        pct,
                        f"Downloading slim files: {fetched_live_bytes / (1024 * 1024):.1f} / {planned_bytes / (1024 * 1024):.1f} MB "
                        f"({extracted} kept, {skipped} skipped)",
                    )

        for group in remote.load_spans(spans, _on_chunk):
            for info in group:
                rel_name = rename_member(info.filename) if rename_member else info.filename
                dest = _safe_extract_path(target_dir, rel_name)
                # zf.read() decompresses AND verifies the member's CRC-32 checksum.
                payload = zf.read(info)
                write_zip_member(dest, info, payload)
                extracted += 1
                del payload
            _on_chunk(0)

    return {
        "extracted": extracted,
        "skipped": skipped,
        "bytes_fetched": remote.bytes_fetched,
        "total_archive_bytes": total_size,
        "requests": remote.request_count,
    }
