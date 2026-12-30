"""Answers in place of a video site, which a live check may not ask. The rest of the engine is the real one."""

import base64
import importlib.abc
import importlib.util
import struct
import sys
import zlib

TITLE = "Big Buck Bunny 60fps 4K - Official Blender Foundation Short Film"
HEIGHTS = [1080, 720, 480, 360]


def _picture(width: int = 320, height: int = 180) -> str:
    rows = b"".join(b"\0" + b"".join(bytes((40 + x * 180 // width, 90 + y * 120 // height, 150)) for x in range(width)) for y in range(height))

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    head = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", head) + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b"")
    return "data:image/png;base64," + base64.b64encode(png).decode()


def _preview(url: str, *_args: object, **_kwargs: object) -> dict:
    return {
        "url": url, "title": TITLE, "author": "Blender", "provider_name": "YouTube", "duration": 635,
        "description": "Three rodents amuse themselves by harassing creatures of the forest.", "thumbnail_data_url": _picture(),
    }


def _inspect(base: str):
    def inspect_media(_self: object, url: str, **_kwargs: object) -> dict:
        found = {"title": TITLE, "uploader": "Blender", "duration": 635, "available_heights": HEIGHTS, "is_playlist": False, "playlist_count": 0}
        if "list=" in url:
            from engine.media_hydrator import entries_to_tree_items

            entries = [{"id": f"v{n}", "title": f"Open film {n}", "url": f"{base}/film{n}.mp4", "duration": 100 + 37 * n} for n in range(1, 13)]
            found |= {"title": "Open films", "duration": None, "is_playlist": True, "playlist_count": 12}
            found["tree_items"] = entries_to_tree_items("Open films", entries)
        return found

    return inspect_media


def install(base: str) -> None:
    """Replaces the two functions that ask the site, right after their modules load."""
    changes = {
        "engine.media_preview": lambda module: setattr(module, "fetch_media_preview", _preview),
        "engine.media_extractor": lambda module: setattr(module.MediaExtractor, "inspect_media", _inspect(base)),
    }

    class Finder(importlib.abc.MetaPathFinder):
        def find_spec(self, name, path, target=None):
            if name not in changes:
                return None
            change = changes.pop(name)
            spec = importlib.util.find_spec(name)
            load = spec.loader.exec_module

            def exec_module(module):
                load(module)
                change(module)

            spec.loader.exec_module = exec_module
            return spec

    sys.meta_path.insert(0, Finder())
