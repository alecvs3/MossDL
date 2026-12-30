"""Loaded by the checked engine's Python: only this computer may be reached. Everything else is refused and written down."""

import os
import socket

_LOG = os.environ.get("MOSSDL_LIVE_GUARD_LOG")


def _is_here(host: object) -> bool:
    text = host.decode() if isinstance(host, bytes) else str(host or "localhost")
    return text in ("localhost", "::1", "0.0.0.0", "::") or text.startswith("127.")


def _refuse(host: object) -> None:
    with open(_LOG, "a", encoding="utf-8") as log:
        log.write(f"{host}\n")
    raise OSError(f"live check: {host} is not this computer")


if _LOG:
    _lookup, _connect, _connect_ex = socket.getaddrinfo, socket.socket.connect, socket.socket.connect_ex

    def getaddrinfo(host, *args, **kwargs):
        return _lookup(host, *args, **kwargs) if _is_here(host) else _refuse(host)

    def connect(self, address):
        inet = self.family in (socket.AF_INET, socket.AF_INET6)
        return _refuse(address[0]) if inet and not _is_here(address[0]) else _connect(self, address)

    def connect_ex(self, address):
        inet = self.family in (socket.AF_INET, socket.AF_INET6)
        return _refuse(address[0]) if inet and not _is_here(address[0]) else _connect_ex(self, address)

    socket.getaddrinfo, socket.socket.connect, socket.socket.connect_ex = getaddrinfo, connect, connect_ex

if os.environ.get("MOSSDL_LIVE_VIDEO_SITE"):
    import video_site

    video_site.install(os.environ["MOSSDL_LIVE_VIDEO_SITE"])
