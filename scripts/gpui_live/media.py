"""The video choices of the Add window. guard/video_site.py answers for the site; the playlist's files come from the local server."""

import json
import os

from .session import Live

VIDEO = "https://www.youtube.com/watch?v=aqz-KE-bpKQ"
PLAYLIST = "https://www.youtube.com/playlist?list=PL1"


def look(live: Live, url: str) -> None:
    live.copy(url)
    live.send("key ctrl-n")
    live.send("frame 2")
    live.wait(f"looked at {url}", lambda: live.shown('label:"Up to 1080p"') or live.shown('id:"add-media-options"'))
    live.send("wait 1500")


def pick(live: Live, choice: str, value: str) -> None:
    live.click(f"add-{choice}")
    live.click(f"opt-{value}")


def small_and_light(live: Live) -> None:
    live.send('click id:"menu-view"')
    live.send('click id:"mi-view-toggle-theme"')
    live.send("resize 900 600")
    look(live, VIDEO)
    live.click("add-media-options")
    live.shot("7_light_small")
    live.send("key escape")


def check(live: Live) -> None:
    os.environ["MOSSDL_LIVE_VIDEO_SITE"] = live.base
    live.restart()
    live.ready()

    look(live, VIDEO)
    live.shot("1_video")
    live.click("add-media-options")
    live.click("add-mediaMaxResolution")
    live.click("opt-2160")
    assert live.shown('id:"opt-720"'), "a size the video lacks cannot be picked"
    live.shot("2_sizes")
    live.click("opt-720")
    live.click("add-mode-audio_only")
    live.shot("3_audio")
    live.send("key escape")
    live.send("frame 2")
    assert not live.tasks(), "closing the window adds nothing"

    look(live, PLAYLIST)
    live.shot("4_playlist")
    # Two films of the twelve; the button first unticks them all.
    live.click("add-tick-all")
    live.click("add-file-1")
    live.click("add-file-3")
    live.send('scroll id:"add-clear" 0 -900')
    live.send("frame 2")
    live.click("add-media-options")
    live.send("frame 2")
    live.send('scroll id:"add-media-options" 0 -900')
    live.send("frame 2")
    live.shot("5_playlist_options")
    live.click("add-media-tags")
    live.click("add-media-save")
    live.click("add-url-submit")
    live.wait("two films were added", lambda: len(live.tasks()) == 2)
    for name in ("film1.mp4", "film3.mp4"):
        task = live.wait(f"{name} completed", live.state(name, "completed"), 40)
        context = json.loads(task["browser_context_json"])
        assert (context["package_name"], context["package_kind"]) == ("Open films", "collection"), context
        assert context["media_options"]["mediaEmbedMetadata"] is False, context
    live.wait("the choice became the default", lambda: (live.setting("ui_settings") or {}).get("media", {}).get("mediaEmbedMetadata") is False)
    live.send("wait 1700")
    live.shot("6_added")
    small_and_light(live)
