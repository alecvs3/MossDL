"""Reads the file list out of an archive's own headers, given only small pieces of the archive.

`Source` is anything with a `size` and a `read_at(offset, length)`; a remote one
costs one web request per read, so each reader asks for as little as it can.
"""

from __future__ import annotations

import io
import struct
import tempfile
import zipfile
from pathlib import Path
from typing import Any, Callable, Protocol

RAR4 = b"Rar!\x1a\x07\x00"
RAR5 = b"Rar!\x1a\x07\x01\x00"
SEVEN_ZIP = b"7z\xbc\xaf\x27\x1c"
WINDOW = 64 * 1024
TAILS_7Z = (256 * 1024, 8 * 1024 * 1024)  # the packed file list sits just before the end; long lists need the second try


class NamesLocked(ValueError):
    """The file names themselves are encrypted."""


class NotListable(ValueError):
    """Not an archive whose contents can be listed from a few small reads."""


class LimitReached(RuntimeError):
    """The reads allowed for one preview are used up."""


class Source(Protocol):
    size: int

    def read_at(self, offset: int, length: int) -> bytes: ...


def _entry(path: str, size: int, encrypted: bool, directory: bool) -> dict[str, Any]:
    return {"path": path.replace("\\", "/"), "size": size, "encrypted": encrypted, "directory": directory}


class _Tail(io.RawIOBase):
    """The last volume as a seekable file. A ZIP keeps its whole list at the end of it."""

    def __init__(self, source: Source) -> None:
        self.source, self.pos = source, 0
        self.start = max(0, source.size - 512 * 1024)
        self.data = source.read_at(self.start, source.size - self.start)

    def seekable(self) -> bool:
        return True

    def readable(self) -> bool:
        return True

    def tell(self) -> int:
        return self.pos

    def seek(self, offset: int, whence: int = io.SEEK_SET) -> int:
        self.pos = max(0, offset + {io.SEEK_SET: 0, io.SEEK_CUR: self.pos, io.SEEK_END: self.source.size}[whence])
        return self.pos

    def read(self, size: int = -1) -> bytes:
        end = self.source.size if size is None or size < 0 else min(self.source.size, self.pos + size)
        if self.pos >= end:
            return b""
        data = self.data[self.pos - self.start:end - self.start] if self.pos >= self.start else self.source.read_at(self.pos, end - self.pos)
        self.pos += len(data)
        return data


def list_zip(last: Source) -> list[dict[str, Any]]:
    try:
        with zipfile.ZipFile(_Tail(last)) as archive:
            return [_entry(i.filename, i.file_size, bool(i.flag_bits & 1), i.is_dir()) for i in archive.infolist()]
    except zipfile.BadZipFile as exc:
        raise NotListable(f"zip list not readable: {exc}") from exc


def _vint(data: bytes, pos: int) -> tuple[int, int]:
    value = shift = 0
    while True:
        byte = data[pos]
        pos += 1
        value |= (byte & 127) << shift
        shift += 7
        if not byte & 128:
            return value, pos
        if shift > 63:
            raise NotListable("damaged rar header")


def _rar5_block(data: bytes) -> tuple[int, int, dict[str, Any] | None]:
    """(header length, data length, entry). Type 5 ends the volume and is returned as length 0."""
    size, pos = _vint(data, 4)
    end = pos + size
    if end > len(data):
        raise IndexError
    kind, pos = _vint(data, pos)
    flags, pos = _vint(data, pos)
    extra, pos = _vint(data, pos) if flags & 1 else (0, pos)
    packed, pos = _vint(data, pos) if flags & 2 else (0, pos)
    if kind == 4:
        raise NamesLocked
    if kind == 5:
        return 0, 0, None
    if kind != 2 or flags & 8:  # flag 8: the rest of a file that began in the volume before
        return end, packed, None
    file_flags, pos = _vint(data, pos)
    unpacked, pos = _vint(data, pos)
    _, pos = _vint(data, pos)
    pos += 4 * bool(file_flags & 2) + 4 * bool(file_flags & 4)
    _, pos = _vint(data, pos)
    _, pos = _vint(data, pos)
    length, pos = _vint(data, pos)
    name = data[pos:pos + length].decode("utf-8", "replace")
    encrypted, pos = False, end - extra
    while pos < end:
        size, pos = _vint(data, pos)
        encrypted |= _vint(data, pos)[0] == 1
        pos += size
    return end, packed, _entry(name, 0 if file_flags & 8 else unpacked, encrypted, bool(file_flags & 1))


def _rar4_name(raw: bytes) -> str:
    """Old RAR stores a plain name, then the differences that make it Unicode."""
    plain, _, packed = raw.partition(b"\0")
    if not packed:
        return raw.rstrip(b"\0").decode("utf-8", "replace")
    out: list[int] = []
    high, pos, flags, bits = packed[0] << 8, 1, 0, 0
    try:
        while pos < len(packed):
            if not bits:
                flags, bits, pos = packed[pos], 8, pos + 1
            bits -= 2
            mode = flags >> bits & 3
            if mode == 3:
                count, pos = packed[pos], pos + 1
                shift = packed[pos] if count & 128 else 0
                pos += bool(count & 128)
                for _ in range((count & 127) + 2):
                    out.append((plain[len(out)] + shift & 255) | high if count & 128 else plain[len(out)])
            else:
                out.append(packed[pos] | (high if mode == 1 else packed[pos + 1] << 8 if mode == 2 else 0))
                pos += 1 + (mode == 2)
    except IndexError:
        return plain.decode("utf-8", "replace")
    return "".join(map(chr, out))


def _rar4_block(data: bytes) -> tuple[int, int, dict[str, Any] | None]:
    _, kind, flags, end = struct.unpack_from("<HBHH", data)
    if end < 7:
        raise NotListable("damaged rar header")
    if end > len(data):
        raise IndexError
    if kind == 0x73 and flags & 0x80:
        raise NamesLocked
    if kind == 0x7B:
        return 0, 0, None
    packed = struct.unpack_from("<I", data, 7)[0] if flags & 0x8000 or kind == 0x74 else 0
    if kind != 0x74:
        return end, packed, None
    unpacked, length = struct.unpack_from("<I", data, 11)[0], struct.unpack_from("<H", data, 26)[0]
    pos = 32
    if flags & 0x100:
        high_packed, high_unpacked = struct.unpack_from("<II", data, 32)
        packed, unpacked, pos = packed | high_packed << 32, unpacked | high_unpacked << 32, 40
    if flags & 1:
        return end, packed, None
    return end, packed, _entry(_rar4_name(data[pos:pos + length]), unpacked, bool(flags & 4), flags & 0xE0 == 0xE0)


def list_rar(volumes: list[Source]) -> tuple[list[dict[str, Any]], bool]:
    """Hop from header to header, skipping the packed data between. Returns (entries, complete)."""
    entries: list[dict[str, Any]] = []
    try:
        for source in volumes:
            window, base = source.read_at(0, WINDOW), 0
            five = window.startswith(RAR5)
            if not five and not window.startswith(RAR4):
                raise NotListable("a part is not a rar file")
            block, pos = (_rar5_block, 8) if five else (_rar4_block, 7)
            while pos < source.size:
                try:
                    length, packed, entry = block(window[pos - base:]) if base <= pos < base + len(window) else (-1, 0, None)
                except (IndexError, struct.error):
                    length, packed, entry = -1, 0, None
                if length < 0:  # the header is outside what has been read
                    if base == pos:
                        raise NotListable("damaged rar header")
                    window, base = source.read_at(pos, WINDOW), pos
                    continue
                if length == 0:
                    break
                if entry:
                    entries.append(entry)
                pos += length + packed
    except LimitReached:
        if not entries:
            raise
        return entries, False
    return entries, True


def _set_sparse(handle: Any) -> None:
    """Windows only: other systems already leave unwritten space unallocated."""
    import ctypes
    import msvcrt
    done = ctypes.c_ulong()
    if not ctypes.windll.kernel32.DeviceIoControl(ctypes.c_void_p(msvcrt.get_osfhandle(handle.fileno())), 0x900C4,
                                                  None, 0, None, 0, ctypes.byref(done), None):
        raise OSError("this drive cannot hold a sparse file")


def list_7z(first: Source, last: Source, lister: Callable[[Path], dict[str, Any]]) -> list[dict[str, Any]]:
    """Put the start and end into an otherwise empty file of the full size, and let the archive worker list that."""
    import sys
    head = first.read_at(0, 32)
    offset, length = struct.unpack("<QQ", head[12:28])
    total = 32 + offset + length
    last_start = 0 if last is first else total - last.size
    error: Exception | None = None
    for tail in TAILS_7Z:
        start = max(32, last_start, total - length - tail)
        if total - start > 32 * 1024 * 1024 or start >= total or total - last_start > last.size:
            raise NotListable("7z list is not where it should be")
        data = last.read_at(start - last_start, total - start)
        with tempfile.TemporaryDirectory(prefix="mossdl-preview-") as folder:
            path = Path(folder) / "list.7z"
            with open(path, "wb") as handle:
                if sys.platform == "win32":
                    _set_sparse(handle)
                handle.truncate(total)
                handle.write(head)
                handle.seek(start)
                handle.write(data)
            try:
                return [_entry(e["path"], e["size"], e["encrypted"], e["directory"]) for e in lister(path)["entries"]]
            except Exception as exc:
                if "password" in str(exc).lower():
                    raise NamesLocked from exc
                error = exc
        if start in (32, last_start):
            break
    raise NotListable(f"7z list not readable: {error}")
