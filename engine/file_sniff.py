"""What a finished file is, from its bytes, for files whose name does not say."""
from __future__ import annotations

import bz2
import lzma
import re
import zipfile
import zlib
from pathlib import Path

from . import file_types

# (offset, signature, suffix). Formats that share a signature (old Office
# files, MSI) are left out: a wrong suffix is worse than none.
_SIGNATURES: tuple[tuple[int, bytes, str], ...] = (
    (0, b"Rar!\x1a\x07", "rar"), (0, b"7z\xbc\xaf\x27\x1c", "7z"), (0, b"MSCF\x00\x00\x00\x00", "cab"),
    (0, b"\x28\xb5\x2f\xfd", "zst"), (0, b"\x04\x22\x4d\x18", "lz4"), (0, b"LZIP\x01", "lz"),
    (257, b"ustar", "tar"), (0, b"!<arch>\ndebian", "deb"), (0, b"\xed\xab\xee\xdb", "rpm"),
    (0, b"%PDF-", "pdf"), (0, b"%!PS-Adobe", "ps"), (0, b"{\\rtf", "rtf"), (0, b"ITSF\x03", "chm"),
    (60, b"BOOKMOBI", "mobi"), (0, b"AT&TFORM", "djvu"),
    (0, b"\x89PNG\r\n\x1a\n", "png"), (0, b"\xff\xd8\xff", "jpg"), (0, b"GIF87a", "gif"), (0, b"GIF89a", "gif"),
    (0, b"8BPS\x00", "psd"), (0, b"\x00\x00\x00\x0cJXL \r\n\x87\n", "jxl"), (0, b"\x00\x00\x00\x0cjP  \r\n\x87\n", "jp2"),
    (0, b"fLaC", "flac"), (0, b"ID3", "mp3"), (0, b"MThd\x00\x00\x00\x06", "mid"), (0, b"FLV\x01", "flv"),
    (0, b".RMF\x00", "rm"), (0, b"\x00\x00\x01\xba", "mpg"), (0, b"#EXTM3U", "m3u8"),
    (0, b"wOFF", "woff"), (0, b"wOF2", "woff2"), (0, b"OTTO\x00", "otf"), (0, b"ttcf\x00", "ttc"),
    (0, b"glTF", "glb"), (0, b"SQLite format 3\x00", "sqlite"), (0, b"\x89HDF\r\n\x1a\n", "h5"), (0, b"GGUF", "gguf"),
    (0, b"WEBVTT", "vtt"), (0, b"PAR2\x00PKT", "par2"), (0, b"d8:announce", "torrent"),
    (32769, b"CD001", "iso"),
)
_BRANDS = {b"avif": "avif", b"avis": "avif", b"heic": "heic", b"heix": "heic", b"hevc": "heic", b"mif1": "heif",
           b"qt  ": "mov", b"M4A ": "m4a", b"M4B ": "m4b", b"M4V ": "m4v", b"crx ": "cr3"}
_ZIP_MIMETYPE = re.compile(rb"^PK\x03\x04.{26}mimetype(application/[\w.+-]+?)(?=PK)", re.S)


def suffix_from_head(head: bytes) -> str:
    """The suffix the first bytes point to, without its dot, or ""."""
    for offset, signature, suffix in _SIGNATURES:
        if head.startswith(signature, offset):
            return suffix
    if head[4:8] == b"ftyp":
        brand = head[8:12]
        return _BRANDS.get(brand) or ("3gp" if brand.startswith(b"3g") else "mp4")
    if head[:4] == b"RIFF":
        return {b"WAVE": "wav", b"AVI ": "avi", b"WEBP": "webp"}.get(head[8:12], "")
    if head[:4] == b"FORM" and head[8:12] in {b"AIFF", b"AIFC"}:
        return "aiff"
    if head[:4] == b"OggS":
        return "opus" if b"OpusHead" in head[:64] else "ogv" if b"theora" in head[:64] else "ogg"
    if head[:4] == b"\x1aE\xdf\xa3":
        return "webm" if b"webm" in head[:64] else "mkv" if b"matroska" in head[:64] else ""
    if head[:2] == b"\xff\xfb" and len(head) > 2 and head[2] >> 4 not in {0, 15}:
        return "mp3"
    if len(head) > 376 and head[0] == head[188] == head[376] == 0x47:
        return "ts"
    if head[:4] == b"PK\x03\x04":
        kind = _ZIP_MIMETYPE.match(head)
        return file_types.extension_for_mime(kind[1].decode("ascii")).lstrip(".") if kind else "zip"
    return _compressed(head)


def _compressed(head: bytes) -> str:
    """gz, xz or bz2, and whether a TAR is inside."""
    for signature, suffix, reader in (
        (b"\x1f\x8b\x08", "gz", lambda: zlib.decompressobj(31)),
        (b"\xfd7zXZ\x00", "xz", lzma.LZMADecompressor),
        (b"BZh", "bz2", bz2.BZ2Decompressor),
    ):
        if head.startswith(signature):
            try:
                start = reader().decompress(head, 512)
            except (OSError, EOFError, zlib.error, lzma.LZMAError):
                start = b""  # too little data to look inside; the outer type still holds
            return f"tar.{suffix}" if start[257:262] == b"ustar" else suffix
    return ""


def _zip_suffix(path: Path) -> str:
    try:
        with zipfile.ZipFile(path) as archive:
            names = {info.filename for info in archive.infolist()[:5000]}
    except (OSError, ValueError, NotImplementedError, zipfile.BadZipFile):
        return "zip"
    if "AndroidManifest.xml" in names:
        return "apk"
    if "[Content_Types].xml" in names:
        for folder, suffix in (("word/", "docx"), ("xl/", "xlsx"), ("ppt/", "pptx"), ("3D/", "3mf")):
            if any(name.startswith(folder) for name in names):
                return suffix
        return ""
    # A Java program: like .exe, not a suffix to hand out.
    return "" if "META-INF/MANIFEST.MF" in names else "zip"


def missing_suffix(path: Path) -> str:
    """The suffix (".zip") to add to a finished file, or "" to leave it as it is."""
    if file_types.name_category(path.name) or file_types.is_uncategorized(path.name):
        return ""
    try:
        with path.open("rb") as source:
            head = source.read(33 * 1024)
    except OSError:
        return ""
    suffix = suffix_from_head(head)
    if suffix == "zip":
        suffix = _zip_suffix(path)
    return f".{suffix}" if suffix else ""


def named_by_content(path: Path) -> Path:
    """Rename a finished file whose name lacks its type; returns where it is now."""
    suffix = missing_suffix(path)
    if not suffix:
        return path
    stem = path.stem if path.suffix.lower().lstrip(".") in file_types.WEB_PAGE_EXTENSIONS else path.name
    target = path.with_name(f"{stem}{suffix}")
    if target.exists():
        return path
    try:
        path.rename(target)
    except OSError:
        return path  # in use or not allowed: the download itself is fine
    return target
