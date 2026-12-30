"""A captured video stream in three qualities: they are listed, and the chosen one is what downloads."""

import subprocess
import sys

from verify_gpui_ui import REPO_ROOT

from .background import capture
from .second_start import Extension
from .server import BODY, Files
from .session import Live

QUALITIES = {"low": (800_000, "640x360"), "middle": (2_000_000, "1280x720"), "high": (5_000_000, "1920x1080")}
MASTER = "#EXTM3U\n" + "".join(f"#EXT-X-STREAM-INF:BANDWIDTH={rate},RESOLUTION={size}\n{name}.m3u8\n" for name, (rate, size) in QUALITIES.items())


def clip() -> bytes:
    """Two seconds of a test picture, as the part of a stream."""
    sys.path.insert(0, str(REPO_ROOT))
    from engine.media_tools import find_ffmpeg

    ffmpeg = find_ffmpeg()
    assert ffmpeg, "this check needs FFmpeg"
    made = [ffmpeg, "-nostdin", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=duration=2:size=160x120:rate=15",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-f", "mpegts", "-"]
    return subprocess.run(made, check=True, capture_output=True, timeout=30).stdout


class Handler(Files):
    files = {"/film.m3u8": MASTER.encode(), "/poster.bin": BODY[:1000]} | {
        f"/{name}.m3u8": f"#EXTM3U\n#EXT-X-TARGETDURATION:4\n#EXTINF:2,\n{name}-1.ts\n#EXT-X-ENDLIST\n".encode() for name in QUALITIES
    }


def check(live: Live) -> None:
    wait, click = live.wait, live.click
    Handler.files = Handler.files | {f"/{name}-1.ts": clip() for name in QUALITIES}
    live.ready()
    extension = Extension(live)
    hello = extension.ask({"version": "browser-capture/1", "type": "hello", "request_id": "h", "session_ref": "s1", "capabilities": [],
                           "origin": {"extension_origin": "moz-extension://check", "page_origin": live.base}})
    assert hello["type"] == "hello_ack", hello
    capture(live, extension, "film", "film.m3u8", "poster.bin")
    live.go("explore")
    rows = lambda: [e for e in live.find("role:treeitem") if "film.m3u8" in (e["label"] or "")]
    wait("the stream is listed", rows, 40, settle=True)
    click(rows()[0]["path"][-1], "right")
    entry = next(e["path"][-1] for e in live.find("role:menuitem") if "media variant" in (e["label"] or ""))
    click(entry)
    wait("its qualities are listed", lambda: live.shown('id:"stream-2"'), 40)
    assert [live.label(f"stream-{n}") for n in range(3)] == ["1920x1080", "1280x720", "640x360"]
    live.shot("1_qualities")
    click("stream-2")
    click("stream-add")
    wait("the chosen quality goes to Downloads", lambda: "low.m3u8" in live.tasks(), 30)
    wait("the window closes", lambda: not live.shown('id:"stream-window"'))
    wait("it completes", live.state("low.m3u8", "completed"), 60, settle=True)
    assert live.tasks()["low.m3u8"]["display_name"] == "film.mp4", live.tasks()["low.m3u8"]["display_name"]
    live.go("downloads")
    live.shot("2_done")
