"""Unit & mock-Playwright tests for Phase 5 Explore v2 Button Follower upgrades."""

from __future__ import annotations

import asyncio
import time
import unittest
from typing import Any
from unittest.mock import AsyncMock, patch

from engine import button_follower
from engine.button_follower import (
    MAX_STEPS,
    FollowResult,
    _CANDIDATES,
    _CAPTCHA_FRAMES,
    _extract_signed_url_from_json,
    _has_captcha,
    _wait_countdown,
    _wait_dom_settle,
    follow,
    pick,
)


def _cand(
    index: int,
    text: str,
    href: str = "",
    *,
    tag: str = "a",
    id_: str = "",
    classes: list[str] | None = None,
    disabled: bool = False,
    visible: bool = True,
    area: float = 4000.0,
    frame_index: int = -1,
    in_shadow: bool = False,
) -> dict[str, Any]:
    return {
        "index": index,
        "tag": tag,
        "text": text,
        "href": href,
        "id": id_,
        "classes": classes or ["btn"],
        "link_key": "",
        "disabled": disabled,
        "visible": visible,
        "area": area,
        "frame_index": frame_index,
        "in_shadow": in_shadow,
        "bbox_top": 100.0,
        "bbox_width": 200.0,
        "bbox_height": 20.0,
    }


class TestStepSelection(unittest.TestCase):
    def test_local_edition_beats_noise_and_preserves_frame(self):
        candidates = [
            _cand(0, "Download now", "https://docs.github.com/download"),
            _cand(1, "Download", "https://cdn.test/preview.jpg"),
            _cand(2, "Cinnamon edition", "https://www.site.test/edition.php?id=2", frame_index=1),
            dict(_cand(3, "Download", "https://site.test/old.zip"), dom_region="footer"),
            _cand(4, "Download", "https://ads.test/go"),
        ]
        best, rejected = pick(candidates, "https://site.test/start", set(), set())
        self.assertIs(best, candidates[2])
        self.assertEqual(best["frame_index"], 1)
        self.assertEqual(len(rejected), 4)

    def test_external_file_and_duplicate_click_identity(self):
        url = "https://cdn.test/package.zip"
        items = [_cand(0, "Download", url), _cand(1, "Download", url, area=5000)]
        best, rejected = pick(items, "https://site.test/start", set(), set())
        self.assertIs(best, items[1])
        self.assertEqual(len(rejected), 1)


class _MockDownload:
    def __init__(self, url: str, suggested_filename: str = "") -> None:
        self.url = url
        self.suggested_filename = suggested_filename
        self.cancelled = False

    async def cancel(self) -> None:
        self.cancelled = True


class _MockResponse:
    def __init__(
        self,
        url: str,
        *,
        status: int = 200,
        headers: dict[str, str] | None = None,
        json_body: Any = None,
        resource_type: str = "fetch",
    ) -> None:
        self.url = url
        self.status = status
        self.headers = headers or {}
        self._json_body = json_body

        class _Req:
            def __init__(self, rt: str) -> None:
                self.resource_type = rt

        self.request = _Req(resource_type)

    async def json(self) -> Any:
        if self._json_body is None:
            raise ValueError("not json")
        return self._json_body


class _MockFrame:
    def __init__(self, url: str, *, box: dict[str, float] | None = None, on_click: Any = None) -> None:
        self.url = url
        self._box = box
        self._on_click = on_click
        self.clicked_selectors: list[str] = []

    async def frame_element(self) -> Any:
        box = self._box

        class _El:
            async def bounding_box(self) -> dict[str, float] | None:
                return box

        return _El()

    def locator(self, selector: str) -> Any:
        frame = self

        class _Loc:
            async def evaluate(self, _fn: str) -> None:
                return None

            async def click(self, timeout: int = 5000, no_wait_after: bool = True) -> None:
                frame.clicked_selectors.append(selector)
                if frame._on_click:
                    await frame._on_click(selector)

        return _Loc()


class _MockContext:
    def __init__(self, cookies: list[dict[str, Any]] | None = None) -> None:
        self._listeners: dict[str, list[Any]] = {}
        self._cookies = cookies or []

    def on(self, event: str, fn: Any) -> None:
        self._listeners.setdefault(event, []).append(fn)

    def remove_listener(self, event: str, fn: Any) -> None:
        if event in self._listeners and fn in self._listeners[event]:
            self._listeners[event].remove(fn)

    def emit(self, event: str, payload: Any) -> None:
        for fn in list(self._listeners.get(event, [])):
            fn(payload)

    async def cookies(self, _url: str = "") -> list[dict[str, Any]]:
        return list(self._cookies)


class _MockPage:
    """Rich async Playwright-like Page double supporting events, popups, frames, shadow JS, and routing."""

    def __init__(
        self,
        url: str = "about:blank",
        *,
        context: _MockContext | None = None,
        pages_map: dict[str, list[dict[str, Any]]] | None = None,
        click_handler: Any = None,
        body_text: str = "Ready",
        shadow_captcha: bool = False,
        fail_shadow_locator: bool = False,
    ) -> None:
        self.url = url
        self.context = context or _MockContext()
        self.main_frame = _MockFrame(url)
        self.frames: list[Any] = [self.main_frame]
        self._pages_map = pages_map or {}
        self._click_handler = click_handler
        self._body_text = body_text
        self._shadow_captcha = shadow_captcha
        self._fail_shadow_locator = fail_shadow_locator
        self._listeners: dict[str, list[Any]] = {}
        self.closed = False
        self.routes_attached = 0
        self.js_clicked_indices: list[int] = []
        self.locator_clicked_selectors: list[str] = []
        self._load_event = asyncio.Event()

    def on(self, event: str, fn: Any) -> None:
        self._listeners.setdefault(event, []).append(fn)

    def remove_listener(self, event: str, fn: Any) -> None:
        if event in self._listeners and fn in self._listeners[event]:
            self._listeners[event].remove(fn)

    def emit(self, event: str, payload: Any) -> None:
        for fn in list(self._listeners.get(event, [])):
            fn(payload)

    async def route(self, _pattern: str, _handler: Any) -> None:
        self.routes_attached += 1

    async def goto(self, url: str, wait_until: str = "domcontentloaded") -> None:
        self.url = url
        self.main_frame.url = url

    async def wait_for_load_state(self, _state: str = "domcontentloaded", timeout: int = 2000) -> None:
        return None

    async def close(self) -> None:
        self.closed = True

    async def wait_for_event(self, event: str, timeout: int = 10_000) -> None:
        if event == "load":
            await asyncio.wait_for(self._load_event.wait(), timeout=timeout / 1000.0)
            self._load_event.clear()

    def trigger_load(self) -> None:
        self._load_event.set()

    async def evaluate(self, script: str, arg: Any = None) -> Any:
        if "data-tm-candidate" in script and "el.click()" in script:
            self.js_clicked_indices.append(int(arg))
            if self._click_handler:
                await self._click_handler(self, int(arg))
            return True
        if "CAPTCHA_HOSTS" in script:
            return self._shadow_captcha
        if "document.querySelectorAll" in script:
            cands = self._pages_map.get(self.url, [])
            return [dict(c) for c in cands]
        if "realHrefs" in script:
            cands = self._pages_map.get(self.url, [])
            return f"{len(cands)}|{sum(1 for c in cands if not c.get('disabled'))}"
        return self._body_text

    def locator(self, selector: str) -> Any:
        page = self

        class _Loc:
            async def evaluate(self, _fn: str) -> None:
                return None

            async def click(self, timeout: int = 5000, no_wait_after: bool = True) -> None:
                if page._fail_shadow_locator:
                    raise RuntimeError("Locator could not pierce shadow root")
                page.locator_clicked_selectors.append(selector)
                idx = int(selector.split('"')[1])
                if page._click_handler:
                    await page._click_handler(page, idx)

        return _Loc()


class _FakeBlocker:
    def __init__(self, blocked: set[str]) -> None:
        self._blocked = blocked

    def blocked_urls(self, urls: list[str]) -> set[str]:
        return {u for u in urls if u in self._blocked}


class TestShadowAndIframeCandidates(unittest.TestCase):
    def test_candidates_js_walks_shadow_and_iframe_and_tracks_metadata(self) -> None:
        self.assertIn("shadowRoot", _CANDIDATES)
        self.assertIn("contentDocument", _CANDIDATES)
        self.assertIn("frame_index", _CANDIDATES)
        self.assertIn("in_shadow", _CANDIDATES)
        self.assertIn("bbox_top", _CANDIDATES)
        self.assertIn("bbox_width", _CANDIDATES)
        self.assertIn("bbox_height", _CANDIDATES)
        self.assertIn("document.querySelectorAll", _CANDIDATES)

    def test_pick_and_click_shadow_dom_fallback_to_js(self) -> None:
        shadow_btn = _cand(0, "Free Download", "https://host.test/step2", in_shadow=True, area=5000.0)
        dl = _MockDownload("https://cdn.host.test/pack.zip", "pack.zip")

        async def on_click(p: _MockPage, idx: int) -> None:
            self.assertEqual(idx, 0)
            p.emit("download", dl)

        page = _MockPage(
            "https://host.test/step1",
            pages_map={"https://host.test/step1": [shadow_btn]},
            click_handler=on_click,
            fail_shadow_locator=True,
        )
        with patch("engine.browser_solver.list_verdicts", return_value=AsyncMock(return_value=False)):
            res = asyncio.run(follow(page, "https://host.test/step1"))

        self.assertEqual(res.direct_url, "https://cdn.host.test/pack.zip")
        self.assertEqual(res.filename, "pack.zip")
        self.assertEqual(page.js_clicked_indices, [0])
        self.assertTrue(dl.cancelled)

    def test_iframe_candidate_clicks_via_child_frame_locator(self) -> None:
        iframe_btn = _cand(0, "Start Download", "https://host.test/go", frame_index=0, area=6000.0)
        dl = _MockDownload("https://cdn.host.test/game.7z", "game.7z")

        page = _MockPage(
            "https://host.test/embed",
            pages_map={"https://host.test/embed": [iframe_btn]},
        )

        async def frame_click(_sel: str) -> None:
            page.emit("download", dl)

        child_frame = _MockFrame("https://host.test/inner-frame", on_click=frame_click)
        page.frames.append(child_frame)

        with patch("engine.browser_solver.list_verdicts", return_value=AsyncMock(return_value=False)):
            res = asyncio.run(follow(page, "https://host.test/embed"))

        self.assertEqual(res.direct_url, "https://cdn.host.test/game.7z")
        self.assertEqual(res.filename, "game.7z")
        self.assertEqual(child_frame.clicked_selectors, ['[data-tm-candidate="0"]'])
        self.assertTrue(dl.cancelled)


class TestFourChannelCapture(unittest.TestCase):
    def test_download_event_channel_captures_and_cancels_browser_save(self) -> None:
        dl = _MockDownload("https://files.example/archive.rar?sig=1", "archive.rar")

        async def on_click(p: _MockPage, _idx: int) -> None:
            p.emit("download", dl)

        page = _MockPage(
            "https://host.example/dl",
            pages_map={"https://host.example/dl": [_cand(0, "Download Now", "https://host.example/trigger")]},
            click_handler=on_click,
        )
        with patch("engine.browser_solver.list_verdicts", return_value=AsyncMock(return_value=False)):
            res = asyncio.run(follow(page, "https://host.example/dl"))

        self.assertEqual(res.direct_url, "https://files.example/archive.rar?sig=1")
        self.assertEqual(res.filename, "archive.rar")
        self.assertTrue(dl.cancelled)
        self.assertIsNone(res.error)

    def test_popup_ad_closed_while_legitimate_popup_followed(self) -> None:
        ctx = _MockContext()
        blocker = _FakeBlocker({"https://ads.evil.test/pop?id=1"})
        dl = _MockDownload("https://cdn.mirror.test/release.zip", "release.zip")

        ad_popup = _MockPage("https://ads.evil.test/pop?id=1", context=ctx)
        good_popup = _MockPage(
            "https://mirror.test/final",
            context=ctx,
            pages_map={"https://mirror.test/final": [_cand(0, "Direct Download", "https://cdn.mirror.test/release.zip")]},
        )

        async def good_click(p: _MockPage, _idx: int) -> None:
            p.emit("download", dl)

        good_popup._click_handler = good_click

        async def main_click(_p: _MockPage, _idx: int) -> None:
            # First an ad popup fires, then the legitimate mirror popup fires.
            ctx.emit("page", ad_popup)
            await asyncio.sleep(0.02)
            ctx.emit("page", good_popup)

        main_page = _MockPage(
            "https://post.test/item",
            context=ctx,
            pages_map={"https://post.test/item": [_cand(0, "Download from Mirror 1", "https://mirror.test/final")]},
            click_handler=main_click,
        )

        with patch("engine.browser_solver.list_verdicts", return_value=AsyncMock(return_value=False)), \
             patch("engine.browser_solver.hide_ads", new=AsyncMock()):
            res = asyncio.run(follow(main_page, "https://post.test/item", blocker=blocker))

        self.assertTrue(ad_popup.closed)
        self.assertFalse(good_popup.closed)
        self.assertGreaterEqual(good_popup.routes_attached, 1)
        self.assertEqual(res.direct_url, "https://cdn.mirror.test/release.zip")
        self.assertEqual(res.filename, "release.zip")
        self.assertTrue(dl.cancelled)

    def test_xhr_json_signed_url_and_binary_capture(self) -> None:
        # Direct unit check of JSON extractor helper
        self.assertEqual(
            _extract_signed_url_from_json({
                "ok": True,
                "data": {
                    "download_url": "https://bucket.s3.amazonaws.com/builds/mod_v2.zip?X-Amz-Signature=abc",
                    "filename": "mod_v2.zip",
                },
            }),
            ("https://bucket.s3.amazonaws.com/builds/mod_v2.zip?X-Amz-Signature=abc", "mod_v2.zip"),
        )
        self.assertIsNone(_extract_signed_url_from_json({"status": "pending", "next_url": "https://site.test/page2"}))

        # Full follow() capture via page.on("response") with JSON signed URL
        resp = _MockResponse(
            "https://api.host.test/v1/generate",
            status=200,
            headers={"content-type": "application/json; charset=utf-8", "content-length": "140"},
            json_body={"direct_url": "https://r2.cloudflarestorage.com/obj/installer.exe?token=xyz"},
        )

        async def on_click(p: _MockPage, _idx: int) -> None:
            p.emit("response", resp)

        page = _MockPage(
            "https://host.test/spa",
            pages_map={"https://host.test/spa": [_cand(0, "Generate Download Link", "", tag="button")]},
            click_handler=on_click,
        )
        with patch("engine.browser_solver.list_verdicts", return_value=AsyncMock(return_value=False)):
            res = asyncio.run(follow(page, "https://host.test/spa"))

        self.assertEqual(res.direct_url, "https://r2.cloudflarestorage.com/obj/installer.exe?token=xyz")
        self.assertEqual(res.filename, "installer.exe")
        self.assertIsNone(res.error)

    def test_xhr_binary_response_capture(self) -> None:
        resp = _MockResponse(
            "https://cdn.host.test/blob/123",
            status=200,
            headers={
                "content-type": "application/zip",
                "content-disposition": 'attachment; filename="payload.zip"',
            },
        )

        async def on_click(p: _MockPage, _idx: int) -> None:
            for url, kind in [("https://cdn.test/widget", "script"),
                              ("https://metrics.test/getconfig?session=1", "fetch"),
                              ("https://pagead2.googlesyndication.com/pagead/ad.js", "fetch")]:
                p.emit("response", _MockResponse(url, resource_type=kind,
                                                 headers={"content-type": "application/octet-stream"}))
            p.emit("response", resp)

        page = _MockPage(
            "https://host.test/xhr-bin",
            pages_map={"https://host.test/xhr-bin": [_cand(0, "Start Download", "", tag="button")]},
            click_handler=on_click,
        )
        with patch("engine.browser_solver.list_verdicts", return_value=AsyncMock(return_value=False)):
            res = asyncio.run(follow(page, "https://host.test/xhr-bin"))

        self.assertEqual(res.direct_url, "https://cdn.host.test/blob/123")
        self.assertEqual(res.filename, "payload.zip")


class TestSmartUnlockAndDomSettling(unittest.TestCase):
    def test_wait_countdown_exits_early_when_button_unlocks_despite_static_text(self) -> None:
        calls = {"n": 0}
        page = _MockPage("https://host.test/wait", body_text="Please wait 5 seconds before downloading")

        async def dynamic_eval(script: str, _arg: Any = None) -> Any:
            if "document.querySelectorAll" in script:
                calls["n"] += 1
                if calls["n"] <= 1:
                    return [_cand(0, "Download File", "#", tag="a", disabled=True)]
                return [_cand(0, "Download File", "https://cdn.host.test/final.zip", tag="a", disabled=False)]
            # Static countdown copy never goes away!
            return "Please wait 5 seconds before downloading"

        page.evaluate = dynamic_eval  # type: ignore[method-assign]
        t0 = time.monotonic()
        asyncio.run(_wait_countdown(page, poll_interval=0.05, max_wait=5.0))
        elapsed = time.monotonic() - t0
        self.assertLess(elapsed, 1.0, f"Should unlock early without waiting full max_wait, took {elapsed:.2f}s")

    def test_dom_settle_resolves_early_on_spa_mutation(self) -> None:
        page = _MockPage("https://spa.test/step1", pages_map={"https://spa.test/step1": [_cand(0, "Step 1", "")]})

        async def run() -> tuple[bool, float]:
            t0 = time.monotonic()
            # Mutate DOM right after settle begins
            async def mutate() -> None:
                await asyncio.sleep(0.05)
                page._pages_map["https://spa.test/step1"] = [
                    _cand(0, "Step 1", "", disabled=True),
                    _cand(1, "Download Ready", "https://cdn.spa.test/a.zip"),
                ]

            asyncio.ensure_future(mutate())
            settled = await _wait_dom_settle(
                page,
                "https://spa.test/step1",
                "1|1",
                poll_interval=0.05,
                stable_required=0.1,
                timeout=3.0,
            )
            return settled, time.monotonic() - t0

        settled, elapsed = asyncio.run(run())
        self.assertTrue(settled)
        self.assertLess(elapsed, 1.0)


class TestBacktrackingLoopDetectionAndCaptchaResume(unittest.TestCase):
    def test_max_steps_upgraded_to_8(self) -> None:
        self.assertEqual(MAX_STEPS, 8)

    def test_multi_branch_backtracking_recovers_from_two_decoys(self) -> None:
        dl = _MockDownload("https://cdn.example/real.zip", "real.zip")
        pages_map = {
            "https://hub.example/start": [
                _cand(0, "Fast Download", "https://hub.example/decoy1", area=9000.0),
                _cand(1, "Direct Download", "https://hub.example/decoy2", area=7000.0),
                _cand(2, "Free Download", "https://hub.example/real", area=5000.0),
            ],
            "https://hub.example/decoy1": [],
            "https://hub.example/decoy2": [],
            "https://hub.example/real": [
                _cand(0, "Start Download", "https://cdn.example/real.zip", area=5000.0),
            ],
        }

        async def on_click(p: _MockPage, idx: int) -> None:
            cand = pages_map[p.url][idx]
            target = cand["href"]
            if target.endswith("real.zip"):
                p.emit("download", dl)
                return
            p.url = target
            p.trigger_load()

        page = _MockPage("https://hub.example/start", pages_map=pages_map, click_handler=on_click)
        with patch("engine.browser_solver.list_verdicts", return_value=AsyncMock(return_value=False)):
            res = asyncio.run(follow(page, "https://hub.example/start"))

        self.assertEqual(res.direct_url, "https://cdn.example/real.zip")
        self.assertEqual(res.filename, "real.zip")
        self.assertIsNone(res.error)
        self.assertGreaterEqual(sum(1 for h in res.hops if "return to remaining candidates" in h.strategy), 2)

    def test_loop_detection_backtracks_when_decoy_loops_back_to_start(self) -> None:
        dl = _MockDownload("https://cdn.example/ok.zip", "ok.zip")
        pages_map = {
            "https://loop.example/a": [
                _cand(0, "Fast Download", "https://loop.example/b", area=9000.0),
                _cand(1, "Free Download", "https://loop.example/ok", area=4000.0),
            ],
            "https://loop.example/b": [
                # Points back to /a without changing /a's DOM
                _cand(0, "Continue to Download", "https://loop.example/a", area=5000.0),
            ],
            "https://loop.example/ok": [
                _cand(0, "Download Now", "https://cdn.example/ok.zip", area=5000.0),
            ],
        }

        async def on_click(p: _MockPage, idx: int) -> None:
            target = pages_map[p.url][idx]["href"]
            if target.endswith("ok.zip"):
                p.emit("download", dl)
                return
            p.url = target
            p.trigger_load()

        page = _MockPage("https://loop.example/a", pages_map=pages_map, click_handler=on_click)
        with patch("engine.browser_solver.list_verdicts", return_value=AsyncMock(return_value=False)):
            res = asyncio.run(follow(page, "https://loop.example/a"))

        self.assertEqual(res.direct_url, "https://cdn.example/ok.zip")
        self.assertIsNone(res.error)

    def test_mid_crawl_captcha_populates_resume_state_and_expanded_hosts(self) -> None:
        for expected_host in (
            "challenges.cloudflare.com",
            "google.com/recaptcha",
            "recaptcha.net",
            "hcaptcha.com",
            "geo.captcha-delivery.com",
            "arkoselabs.com",
            "funcaptcha.com",
        ):
            self.assertIn(expected_host, _CAPTCHA_FRAMES)

        ctx = _MockContext(cookies=[{"name": "session_id", "value": "abc123", "domain": "gate.example"}])
        pages_map = {
            "https://gate.example/step0": [
                _cand(0, "Continue to Download", "https://gate.example/step1"),
            ],
            "https://gate.example/step1": [
                _cand(0, "Download Now", "https://cdn.gate.example/file.zip"),
            ],
        }

        async def on_click(p: _MockPage, _idx: int) -> None:
            p.url = "https://gate.example/step1"
            p.frames.append(_MockFrame("https://geo.captcha-delivery.com/captcha/?initialCid=xyz", box={"width": 300, "height": 150}))
            p.trigger_load()

        page = _MockPage("https://gate.example/step0", context=ctx, pages_map=pages_map, click_handler=on_click)
        with patch("engine.browser_solver.list_verdicts", return_value=AsyncMock(return_value=False)):
            res = asyncio.run(follow(page, "https://gate.example/step0"))

        self.assertTrue(res.captcha)
        self.assertEqual(res.to_dict()["captcha_evidence"], "frame_with_area")
        self.assertIsNotNone(res.resume_state)
        assert res.resume_state is not None
        self.assertEqual(res.resume_state["url"], "https://gate.example/step1")
        self.assertEqual(res.resume_state["hop_index"], 1)
        self.assertEqual(res.resume_state["cookies"][0]["name"], "session_id")
        self.assertIn("resume_state", res.to_dict())

    def test_shadow_dom_turnstile_detected_by_has_captcha(self) -> None:
        page = _MockPage("https://cf.example/challenge", shadow_captcha=True)
        self.assertTrue(asyncio.run(_has_captcha(page)))

    def test_wait_kind_matches_second_s_autostart_and_short_browser_wait(self) -> None:
        self.assertEqual(button_follower._match_wait_kind("You can download the file via 20 second(s)"), "countdown")
        self.assertEqual(button_follower._match_wait_kind("Your download will start shortly..."), "autostart")
        self.assertEqual(button_follower._match_wait_kind("Just a moment..."), "browser_wait")
        self.assertIsNone(button_follower._match_wait_kind("Just a moment " + ("article text " * 200)))

    def test_header_download_input_button_allowed_while_header_links_rejected(self) -> None:
        cands = [
            dict(_cand(0, "Home", "https://site.test/", tag="a"), dom_region="header"),
            dict(
                _cand(1, "Download", "", tag="input", classes=["btn", "btn-fill", "download-link-button"]),
                dom_region="header",
            ),
        ]
        best, rejected = pick(cands, "https://site.test/getmod-1", set(), set())
        self.assertIs(best, cands[1])
        self.assertEqual(len(rejected), 1)
        self.assertEqual(rejected[0]["reason"], "page navigation")

    def test_wait_dom_settle_ignores_mid_navigation_none_signature(self) -> None:
        class _NavPage:
            def __init__(self) -> None:
                self.url = "https://site.test/step1"
                self.calls = 0

            async def evaluate(self, _js: str) -> Any:
                self.calls += 1
                if self.calls <= 3:
                    raise RuntimeError("Execution context was destroyed")
                return "3|2|1|A:1:/dl:Download"

        page = _NavPage()
        settled = asyncio.run(
            _wait_dom_settle(
                page,
                "https://site.test/start",
                "5|5|3|A:1:/step1:Next",
                poll_interval=0.01,
                stable_required=0.02,
                timeout=0.5,
            )
        )
        self.assertTrue(settled)
        self.assertGreaterEqual(page.calls, 5)

    def test_iframe_binary_response_rejected(self) -> None:
        ad_iframe = object()

        class _Req:
            resource_type = "document"
            frame = ad_iframe

        class _IframeResp(_MockResponse):
            def __init__(self) -> None:
                super().__init__(
                    "https://net.geo.opera.com/opera_gx/stable/windows",
                    headers={
                        "content-type": "application/octet-stream",
                        "content-disposition": "attachment; filename=OperaGXSetup.exe",
                    },
                )
                self.request = _Req()

        page = _MockPage("https://loot.example/go", pages_map={"https://loot.example/go": []})

        orig_eval = page.evaluate

        async def eval_and_emit(script: str, *args: Any) -> Any:
            if script == _CANDIDATES:
                page.emit("response", _IframeResp())
                await asyncio.sleep(0.02)
            return await orig_eval(script, *args)

        page.evaluate = eval_and_emit  # type: ignore[method-assign]
        with patch("engine.browser_solver.list_verdicts", return_value=AsyncMock(return_value=False)):
            res = asyncio.run(follow(page, "https://loot.example/go"))
        self.assertIsNone(res.direct_url)

    def test_countdown_skipped_for_enabled_hinted_button(self) -> None:
        hint = {"tag": "button", "text": "Download · 205 MB First press is an ad!"}
        btn = _cand(0, hint["text"], tag="button")

        class _ProsePage(_MockPage):
            async def evaluate(self, script: str, *args: Any) -> Any:
                if script == _CANDIDATES:
                    return [btn]
                return "Fast action game where matches last 10 seconds or more."

        page = _ProsePage("https://kryo.example/game", pages_map={"https://kryo.example/game": [btn]})
        started = time.monotonic()
        asyncio.run(_wait_countdown(page, poll_interval=0.05, max_wait=2.0, button_hint=hint))
        self.assertLess(time.monotonic() - started, 0.5)


class TestHardenedFollowerFlows(unittest.TestCase):
    def test_candidates_and_dom_signature_track_expansion_and_mirror_attrs(self) -> None:
        for token in (
            "aria_expanded",
            "aria_selected",
            "controls_open",
            "open_attr",
            "data_host",
            "data_sealed_link",
            "[role=menuitem]",
            "[role=tab]",
            "[data-host]",
            "[data-sealed-link]",
        ):
            self.assertIn(token, _CANDIDATES)
        for token in ("visibleCount", "expandedCount", "openPanelCount", "realHrefs", "total <= 300"):
            self.assertIn(token, button_follower._DOM_SIGNATURE_JS)

    def test_delayed_accordion_expansion_picks_revealed_mirror_instead_of_looping(self) -> None:
        trigger = dict(
            _cand(0, "Download", "", tag="button", classes=["download-accordion-trigger"]),
            aria_expanded="false",
            controls_open=False,
        )
        trigger_expanded = dict(trigger, aria_expanded="true", controls_open=True)
        mirror = dict(
            _cand(1, "Download", "", tag="button", classes=["mirror-btn"]),
            data_host="gofile",
            data_sealed_link=True,
        )
        dl = _MockDownload("https://cdn.gofile.test/silksong.zip", "silksong.zip")
        clicked_texts: list[tuple[int, str]] = []
        url = "https://gog-rev.example/games/silksong/"
        pages_map = {url: [trigger]}

        async def on_click(p: _MockPage, idx: int) -> None:
            cand = pages_map[url][idx]
            clicked_texts.append((idx, str(cand.get("data_host") or "trigger")))
            if idx == 0:
                # Simulate initial page's own `load` event finishing BEFORE the accordion expands.
                p.trigger_load()

                async def expand_later() -> None:
                    await asyncio.sleep(0.2)
                    pages_map[url] = [trigger_expanded, mirror]

                asyncio.ensure_future(expand_later())
            else:
                p.emit("download", dl)

        page = _MockPage(url, pages_map=pages_map, click_handler=on_click)
        hint = {"tag": "button", "classes": ["download-accordion-trigger"], "text": "Download"}
        with patch("engine.browser_solver.list_verdicts", return_value=AsyncMock(return_value=False)):
            res = asyncio.run(follow(page, url, button_hint=hint))

        self.assertEqual(res.direct_url, "https://cdn.gofile.test/silksong.zip")
        self.assertIsNone(res.error)
        self.assertEqual(clicked_texts, [(0, "trigger"), (1, "gofile")])
        self.assertTrue(dl.cancelled)

    def test_same_url_initial_load_does_not_abort_delayed_popup(self) -> None:
        ctx = _MockContext()
        dl = _MockDownload("https://cdn.vcloud.test/movie.mkv", "movie.mkv")
        start = "https://nexdrive.example/genxfm123/"
        popup_url = "https://vcloud.example/vxw123"
        popup_page = _MockPage(
            popup_url,
            context=ctx,
            pages_map={popup_url: [_cand(0, "Direct Download", "https://cdn.vcloud.test/movie.mkv")]},
        )

        async def popup_click(p: _MockPage, _idx: int) -> None:
            p.emit("download", dl)

        popup_page._click_handler = popup_click

        async def main_click(p: _MockPage, _idx: int) -> None:
            # Initial page finishes `load` before delayed window.open() popup fires.
            p.trigger_load()

            async def open_popup_later() -> None:
                await asyncio.sleep(0.2)
                ctx.emit("page", popup_page)

            asyncio.ensure_future(open_popup_later())

        btn = _cand(0, "⚡ V-Cloud [Resumable]", "", tag="button", classes=["btn", "btn-sm", "btn-outline"])
        main_page = _MockPage(start, context=ctx, pages_map={start: [btn]}, click_handler=main_click)
        hint = {"tag": "button", "classes": ["btn", "btn-sm", "btn-outline"], "text": "⚡ V-Cloud [Resumable]"}
        with patch("engine.browser_solver.list_verdicts", return_value=AsyncMock(return_value=False)), \
             patch("engine.browser_solver.hide_ads", new=AsyncMock()):
            res = asyncio.run(follow(main_page, start, button_hint=hint))

        self.assertEqual(res.direct_url, "https://cdn.vcloud.test/movie.mkv")
        self.assertIsNone(res.error)
        self.assertTrue(dl.cancelled)

    def test_popup_with_delayed_js_candidates_waits_and_clicks(self) -> None:
        ctx = _MockContext()
        dl = _MockDownload("https://cdn.mirror.test/file.zip", "file.zip")
        start = "https://post.example/item/"
        popup_url = "https://nexdrive.example/hydrated/"
        popup_pages: dict[str, list[dict[str, Any]]] = {popup_url: []}
        popup_page = _MockPage(popup_url, context=ctx, pages_map=popup_pages)

        async def popup_click(p: _MockPage, _idx: int) -> None:
            p.emit("download", dl)

        popup_page._click_handler = popup_click

        async def main_click(_p: _MockPage, _idx: int) -> None:
            ctx.emit("page", popup_page)

            async def render_later() -> None:
                await asyncio.sleep(0.15)
                popup_pages[popup_url] = [
                    _cand(0, "⚡ Filepress [G-Drive]", "", tag="button", classes=["btn", "btn-outline"])
                ]

            asyncio.ensure_future(render_later())

        main_page = _MockPage(
            start,
            context=ctx,
            pages_map={start: [_cand(0, "Download Now", "", tag="button", classes=["dwd-button"])]},
            click_handler=main_click,
        )
        with patch("engine.browser_solver.list_verdicts", return_value=AsyncMock(return_value=False)), \
             patch("engine.browser_solver.hide_ads", new=AsyncMock()):
            res = asyncio.run(follow(main_page, start))

        self.assertEqual(res.direct_url, "https://cdn.mirror.test/file.zip")
        self.assertIsNone(res.error)

    def test_popup_cloudflare_interstitial_returns_clean_gate_url(self) -> None:
        ctx = _MockContext()
        start = "https://nexdrive.example/item/"
        raw_popup = "https://vcloud.my/vxw1jj6xr6641mt?keep=1&__cf_chl_rt_tk=secretToken123"
        expected_clean = "https://vcloud.my/vxw1jj6xr6641mt?keep=1"
        cf_popup = _MockPage(raw_popup, context=ctx, pages_map={raw_popup: []}, body_text="")

        async def main_click(_p: _MockPage, _idx: int) -> None:
            ctx.emit("page", cf_popup)

        btn = _cand(0, "⚡ V-Cloud [Resumable]", "", tag="button", classes=["btn", "btn-sm", "btn-outline"])
        main_page = _MockPage(start, context=ctx, pages_map={start: [btn]}, click_handler=main_click)
        t0 = time.monotonic()
        with patch("engine.browser_solver.list_verdicts", return_value=AsyncMock(return_value=False)), \
             patch("engine.browser_solver.hide_ads", new=AsyncMock()):
            res = asyncio.run(follow(main_page, start, button_hint={"tag": "button", "text": btn["text"]}))
        elapsed = time.monotonic() - t0

        self.assertTrue(res.gated)
        self.assertEqual(res.outcome, "redirect_to_gate")
        self.assertEqual(res.final_url, expected_clean)
        self.assertIsNone(res.error)
        self.assertLess(elapsed, 1.5)
        self.assertEqual(button_follower._strip_cf_challenge_params(raw_popup), expected_clean)
        self.assertTrue(button_follower._is_challenge_interstitial_url(raw_popup))
        self.assertFalse(button_follower._is_challenge_interstitial_url(expected_clean))

    def test_popunder_blocked_retries_once_and_succeeds(self) -> None:
        ctx = _MockContext()
        blocker = _FakeBlocker({"https://pop.evil.test/ad"})
        ad_popup = _MockPage("https://pop.evil.test/ad", context=ctx)
        dl = _MockDownload("https://cdn.kryo.test/shred.zip", "shred.zip")
        clicks = {"n": 0}
        url = "https://kryo.example/game/shred"
        btn = _cand(0, "Download · 205 MB First press is an ad!", "", tag="button", classes=["bg-primary"])

        async def on_click(p: _MockPage, _idx: int) -> None:
            clicks["n"] += 1
            if clicks["n"] == 1:
                ctx.emit("page", ad_popup)
            else:
                p.emit("download", dl)

        page = _MockPage(url, context=ctx, pages_map={url: [btn]}, click_handler=on_click)
        telemetry_events: list[str] = []
        orig_record = button_follower.telemetry_bus.record

        def spy_record(*args: Any, **kwargs: Any) -> Any:
            telemetry_events.append(str(kwargs.get("message") or ""))
            return orig_record(*args, **kwargs)

        with patch("engine.browser_solver.list_verdicts", return_value=AsyncMock(return_value=False)), \
             patch.object(button_follower.telemetry_bus, "record", side_effect=spy_record):
            res = asyncio.run(follow(page, url, blocker=blocker, button_hint={"tag": "button", "text": btn["text"]}))

        self.assertEqual(clicks["n"], 2)
        self.assertTrue(ad_popup.closed)
        self.assertEqual(res.direct_url, "https://cdn.kryo.test/shred.zip")
        self.assertIsNone(res.error)
        self.assertTrue(any("[FOLLOW_POPUNDER_RETRY]" in m for m in telemetry_events))

    def test_a_button_that_only_opens_adverts_is_given_up(self) -> None:
        ctx = _MockContext()
        blocker = _FakeBlocker({"https://pop.evil.test/ad"})
        clicks = {"n": 0}
        url = "https://kryo.example/game/loop"
        btn = _cand(0, "Download · 205 MB First press is an ad!", "", tag="button", classes=["bg-primary"])

        async def on_click(_p: _MockPage, _idx: int) -> None:
            clicks["n"] += 1
            ctx.emit("page", _MockPage("https://pop.evil.test/ad", context=ctx))

        page = _MockPage(url, context=ctx, pages_map={url: [btn]}, click_handler=on_click)
        with patch("engine.browser_solver.list_verdicts", return_value=AsyncMock(return_value=False)):
            res = asyncio.run(follow(page, url, blocker=blocker, button_hint={"tag": "button", "text": btn["text"]}))

        self.assertEqual(clicks["n"], 1 + button_follower.MAX_ADVERT_REPRESSES)
        self.assertIsNone(res.direct_url)
        self.assertIn("only opened adverts", res.error or "")

    def test_hint_matching_handles_whitespace_badges_truncation_and_unique_class(self) -> None:
        hint = {"tag": "button", "classes": ["file-download-btnn"], "text": "Direct Download"}
        # Zero-width char + extra whitespace
        c_zw = _cand(0, "Direct\u200b   Download", "", tag="button", classes=["file-download-btnn"])
        self.assertIs(button_follower._match_hint([c_zw], hint, set(), set()), c_zw)
        # Badge/size suffix on same tag & class
        c_badge = _cand(1, "Direct Download ▾ (2.1 GB)", "", tag="button", classes=["File-Download-Btnn"])
        self.assertIs(button_follower._match_hint([c_badge], hint, set(), set()), c_badge)
        # Truncated label (> 120 chars)
        long_text = "Direct Download " + ("Archive Part " * 12)
        long_hint = {"tag": "button", "classes": ["file-download-btnn"], "text": long_text}
        c_trunc = _cand(2, long_text[:120], "", tag="button", classes=["file-download-btnn"])
        self.assertIs(button_follower._match_hint([c_trunc], long_hint, set(), set()), c_trunc)
        # Unique custom class when text changed slightly
        c_cls = _cand(3, "Direct DL (PC)", "", tag="button", classes=["file-download-btnn"])
        self.assertIs(button_follower._match_hint([c_cls], hint, set(), set()), c_cls)
        # Ambiguous custom class with two differing buttons returns None safely
        c_cls_2 = _cand(4, "Direct Mirror (Android)", "", tag="button", classes=["file-download-btnn"])
        self.assertIsNone(button_follower._match_hint([c_cls, c_cls_2], hint, set(), set()))
        # Beyond early index (180+ candidates) still matches
        noise = [_cand(i, f"Item {i}", f"https://site.test/{i}") for i in range(185)]
        target = _cand(185, "Direct Download", "", tag="button", classes=["file-download-btnn"])
        self.assertIs(button_follower._match_hint(noise + [target], hint, set(), set()), target)

    def test_popup_telemetry_preserves_follow_request_context(self) -> None:
        import contextvars
        from engine.telemetry import _current_req_id, bind_log_context

        url = "https://post.test/item"
        popup_url = "https://cuttty.com/jaZo"
        ctx = _MockContext()
        btn = _cand(0, "Link 1", "", tag="a", classes=["boolk"])
        captured_req_ids: list[str | None] = []
        orig_record = button_follower.telemetry_bus.record

        def spy_record(*args, **kwargs):
            if "[FOLLOW_POPUP_FOLLOWED]" in str(kwargs.get("message", "")):
                captured_req_ids.append(_current_req_id.get())
            return orig_record(*args, **kwargs)

        stale_ctx = contextvars.Context()

        async def on_click(_p: _MockPage, _idx: int) -> None:
            def _emit_from_stale() -> None:
                with bind_log_context(req_id="ui-stale-795"):
                    ctx.emit("page", _MockPage(popup_url, context=ctx))

            stale_ctx.run(_emit_from_stale)

        page = _MockPage(url, context=ctx, pages_map={url: [btn]}, click_handler=on_click)

        async def _run() -> button_follower.FollowResult:
            with bind_log_context(req_id="ui-live-867"):
                with patch.object(button_follower.telemetry_bus, "record", side_effect=spy_record):
                    return await follow(page, url, button_hint={"tag": "a", "text": "Link 1"})

        res = asyncio.run(_run())
        self.assertTrue(res.gated)
        self.assertEqual(res.outcome, "monetized_ad_gate")
        self.assertEqual(captured_req_ids, ["ui-live-867"])


if __name__ == "__main__":
    unittest.main()
