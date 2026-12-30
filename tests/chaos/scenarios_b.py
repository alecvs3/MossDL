"""Layer 2 Chaos Scenarios 4-6: DASH pause, active delete cleanup, CSP & loop guard."""

from __future__ import annotations

import asyncio
import re
import threading
import time
import unittest
import urllib.request
from pathlib import Path
from typing import Any

from engine import service as service_mod
from engine import task_runner as task_runner_mod
from engine.browser_solver import _is_challenge_interstitial_title, hide_ads
from engine.errors import NeedsCaptcha
from engine.models import ResolvedItem
from tests.chaos.chaos_hoster import ChaosHoster, ChaosRouteSpec
from tests.chaos.ffmpeg_shim import create_ffmpeg_shim
from tests.chaos.helpers import (
    TelemetryCapture,
    assert_zero_orphans,
    await_future_settled,
    chaos_engine_env,
    deterministic_bytes,
    sha256_hex,
    wait_task_states,
    wait_until,
)


def run_dash_concurrent_pause(test: unittest.TestCase) -> None:
    """Scenario 4: DASH 2-item task stays downloading when audio finishes first; pause/resume works."""
    hoster = ChaosHoster()
    try:
        video_bytes = deterministic_bytes(256 * 1024, seed=401)
        audio_bytes = deterministic_bytes(64 * 1024, seed=402)
        v_sha, a_sha = sha256_hex(video_bytes), sha256_hex(audio_bytes)
        hoster.set_route("/dash/video.mp4", ChaosRouteSpec(
            body=video_bytes, chunk_size=16384, chunk_delay=0.14, accept_ranges=True,
        ))
        hoster.set_route("/dash/audio.m4a", ChaosRouteSpec(
            body=audio_bytes, chunk_size=16384, chunk_delay=0.06, accept_ranges=True,
        ))

        with chaos_engine_env("mossdl_chaos_s4_") as (_workdir, dest_dir, service, _cap):
            service.resolution_broker.resolve = lambda context, resolver: resolver(context.source_url)  # type: ignore[assignment]
            service.plugins.resolve_chain = lambda url, *_a, **_kw: [
                ResolvedItem("generic", url, "video.mp4", size=len(video_bytes),
                             checksum=f"sha256:{v_sha}", direct_url=f"{hoster.base_url}/dash/video.mp4"),
                ResolvedItem("generic", url, "audio.m4a", size=len(audio_bytes),
                             checksum=f"sha256:{a_sha}", direct_url=f"{hoster.base_url}/dash/audio.m4a"),
            ]

            created = service.dispatch("add_task", {
                "url": f"{hoster.base_url}/dash/watch",
                "destination": str(dest_dir),
                "display_name": "dash_clip",
            })
            tid = created["id"]
            service.dispatch("download_task", {"id": tid})

            wait_until(lambda: (dest_dir / "audio.m4a").is_file(), timeout=10.0,
                       msg="audio.m4a did not finish first")
            time.sleep(0.15)
            mid_task = service.store.get(tid)
            test.assertIsNotNone(mid_task)
            test.assertEqual(mid_task.state, "downloading", f"Expected downloading, got {mid_task.state}")
            test.assertNotIn("verifying", [h.get("to") for h in (mid_task.stage_history or [])])

            fut_before_pause = service._futures.get(tid)
            service.dispatch("pause_task", {"id": tid})
            paused = wait_task_states(service, tid, {"paused"}, timeout=10.0)
            test.assertEqual(paused.state, "paused")
            await_future_settled(fut_before_pause, timeout=5.0)

            hoster.set_route("/dash/video.mp4", ChaosRouteSpec(body=video_bytes, accept_ranges=True))
            service.dispatch("resume_task", {"id": tid})
            done = wait_task_states(service, tid, {"completed", "failed"}, timeout=15.0)
            test.assertEqual(done.state, "completed", done.error)
            test.assertEqual(done.integrity_state, "verified")
            test.assertEqual(sha256_hex((dest_dir / "video.mp4").read_bytes()), v_sha)
            test.assertEqual(sha256_hex((dest_dir / "audio.m4a").read_bytes()), a_sha)
            assert_zero_orphans(dest_dir)
    finally:
        hoster.close()


def run_active_delete_cleanup(test: unittest.TestCase) -> None:
    """Scenario 5: delete_task mid-download, mid-verifying, and mid-FFmpeg mux leaves 0 orphans."""
    hoster = ChaosHoster()
    try:
        big_payload = deterministic_bytes(4 * 1024 * 1024, seed=501)
        small_payload = deterministic_bytes(64 * 1024, seed=502)
        hoster.set_route("/del/big.bin", ChaosRouteSpec(
            body=big_payload, chunk_size=65536, chunk_delay=0.08, accept_ranges=True,
        ))
        hoster.set_route("/del/small.bin", ChaosRouteSpec(body=small_payload, accept_ranges=True))
        hoster.set_route("/del/v.mp4", ChaosRouteSpec(body=small_payload, accept_ranges=True))
        hoster.set_route("/del/a.m4a", ChaosRouteSpec(body=small_payload, accept_ranges=True))

        # 5A: Delete mid-download
        with chaos_engine_env("mossdl_chaos_s5a_") as (_workdir, dest_dir, service, _cap):
            service.resolution_broker.resolve = lambda context, resolver: resolver(context.source_url)  # type: ignore[assignment]
            service.plugins.resolve_chain = lambda url, *_a, **_kw: [ResolvedItem(
                "generic", url, "big.bin", size=len(big_payload), direct_url=f"{hoster.base_url}/del/big.bin",
            )]
            tid = service.dispatch("add_task", {"url": f"{hoster.base_url}/del/big.bin", "destination": str(dest_dir)})["id"]
            service.dispatch("download_task", {"id": tid})
            wait_until(lambda: any(dest_dir.glob("*.part")), timeout=10.0, msg=".part not created mid-download")
            fut = service._futures.get(tid)
            service.dispatch("delete_task", {"id": tid, "delete_files": True, "recycle": False})
            await_future_settled(fut, timeout=10.0)
            assert_zero_orphans(dest_dir)

        # 5B: Delete mid-verifying
        with chaos_engine_env("mossdl_chaos_s5b_") as (_workdir, dest_dir, service, _cap):
            service.resolution_broker.resolve = lambda context, resolver: resolver(context.source_url)  # type: ignore[assignment]
            service.plugins.resolve_chain = lambda url, *_a, **_kw: [ResolvedItem(
                "generic", url, "small.bin", size=len(small_payload),
                checksum=f"sha256:{sha256_hex(small_payload)}", direct_url=f"{hoster.base_url}/del/small.bin",
            )]
            entered = threading.Event()
            release = threading.Event()
            orig_verify = task_runner_mod.verify_file

            def _blocked_verify(path, **kw):
                if Path(path).name == "small.bin":
                    entered.set()
                    release.wait(timeout=5.0)
                return orig_verify(path, **kw)

            task_runner_mod.verify_file = _blocked_verify  # type: ignore[assignment]
            service_mod.verify_file = _blocked_verify  # type: ignore[assignment]
            try:
                tid = service.dispatch("add_task", {"url": f"{hoster.base_url}/del/small.bin", "destination": str(dest_dir)})["id"]
                service.dispatch("download_task", {"id": tid})
                test.assertTrue(entered.wait(timeout=10.0), "verify_file was never reached")
                wait_task_states(service, tid, {"verifying"}, timeout=5.0)
                fut = service._futures.get(tid)
                service.dispatch("delete_task", {"id": tid, "delete_files": True, "recycle": False})
                release.set()
                await_future_settled(fut, timeout=10.0)
                assert_zero_orphans(dest_dir)
            finally:
                task_runner_mod.verify_file = orig_verify  # type: ignore[assignment]
                service_mod.verify_file = orig_verify  # type: ignore[assignment]

        # 5C: Delete mid-FFmpeg mux (using deterministic ffmpeg_shim file path)
        with chaos_engine_env("mossdl_chaos_s5c_") as (workdir, dest_dir, service, _cap):
            stop_file = workdir / "ffmpeg_mux.stop"
            shim_path = create_ffmpeg_shim(workdir / "shim", stop_file=stop_file)
            mux_spec = {"type": "media_mux", "action": "mux", "container": "mp4", "output_name": "muxed.mp4"}
            service.resolution_broker.resolve = lambda context, resolver: resolver(context.source_url)  # type: ignore[assignment]
            service.plugins.resolve_chain = lambda url, *_a, **_kw: [
                ResolvedItem("generic", url, "v.mp4", size=len(small_payload),
                             direct_url=f"{hoster.base_url}/del/v.mp4",
                             metadata={"media_track": "video", "media_mux": dict(mux_spec)}),
                ResolvedItem("generic", url, "a.m4a", size=len(small_payload),
                             direct_url=f"{hoster.base_url}/del/a.m4a",
                             metadata={"media_track": "audio", "media_mux": dict(mux_spec)}),
            ]
            tid = service.dispatch("add_task", {
                "url": f"{hoster.base_url}/del/mux",
                "destination": str(dest_dir),
                "display_name": "muxed.mp4",
                "browser_context": {"media_options": {"mediaFfmpegPath": str(shim_path)}},
            })["id"]
            service.dispatch("download_task", {"id": tid})
            wait_task_states(service, tid, {"postprocessing"}, timeout=10.0)
            wait_until(lambda: any(dest_dir.glob(".*.muxing*")), timeout=10.0, msg=".muxing temp file not created")
            fut = service._futures.get(tid)
            service.dispatch("delete_task", {"id": tid, "delete_files": True, "recycle": False})
            stop_file.write_text("stop", encoding="utf-8")
            await_future_settled(fut, timeout=10.0)
            assert_zero_orphans(dest_dir)
    finally:
        hoster.close()


class _ChaosCspPage:
    """Lightweight Playwright-compatible adapter backed by real ChaosHoster HTTP responses."""

    def __init__(self, url: str) -> None:
        self.url = url
        self._csp = ""
        self._title = ""
        self.reload()

    def reload(self) -> None:
        with urllib.request.urlopen(self.url, timeout=5.0) as resp:
            self._csp = str(resp.headers.get("Content-Security-Policy") or "")
            html = resp.read().decode("utf-8", "replace")
        m = re.search(r"<title>(.*?)</title>", html, re.I | re.S)
        self._title = m.group(1).strip() if m else ""

    async def title(self) -> str:
        return self._title

    async def evaluate(self, _script: str) -> tuple[list[str], list[str]]:
        return ["ad-banner"], ["ad-slot"]

    async def add_style_tag(self, content: str = "") -> None:
        if "style-src" in self._csp.lower() and "'none'" in self._csp.lower():
            raise RuntimeError("Refused to apply inline style because it violates CSP: style-src 'none'")


class _FakeCosmeticBlocker:
    def cosmetic(self, _url: str, _classes: list[str], _ids: list[str]) -> dict[str, list[str]]:
        return {"hide_selectors": [".ad-banner", "#ad-slot"]}


def run_captcha_csp_and_loop_guard(test: unittest.TestCase) -> None:
    """Scenario 6: Strict-CSP hide_ads() + Client Challenge interstitial + 2-strike loop guard."""
    hoster = ChaosHoster()
    try:
        hoster.set_route("/csp-challenge", ChaosRouteSpec(sequence=[
            (200, {"Content-Security-Policy": "style-src 'none'"},
             b"<html><head><title>Client Challenge</title></head><body>Wait</body></html>"),
            (200, {"Content-Security-Policy": "style-src 'none'"},
             b"<html><head><title>Download Ready</title></head><body>Ready</body></html>"),
        ]))
        hoster.set_route("/loop-target", ChaosRouteSpec(body=b"never-reached"))

        # 6A: Strict-CSP hide_ads() survives style-src 'none' & interstitial clearance transitions.
        with TelemetryCapture() as csp_cap:
            page = _ChaosCspPage(f"{hoster.base_url}/csp-challenge")
            blocker = _FakeCosmeticBlocker()

            async def _exercise_csp() -> tuple[int, str, str]:
                hidden = await hide_ads(page, blocker)
                t1 = await page.title()
                test.assertTrue(_is_challenge_interstitial_title(t1))
                for _ in range(5):
                    page.reload()
                    t2 = await page.title()
                    if not _is_challenge_interstitial_title(t2):
                        return hidden, t1, t2
                return hidden, t1, await page.title()

            hidden, t1, t2 = asyncio.run(_exercise_csp())
            test.assertEqual(hidden, 0)
            test.assertEqual(t1, "Client Challenge")
            test.assertEqual(t2, "Download Ready")
            test.assertTrue(csp_cap.has_message("[HIDE_ADS_SKIPPED]"))

        # 6B: Hostile infinite-captcha resolver -> 2-strike [CAPTCHA_LOOP_GUARD] halt.
        with chaos_engine_env("mossdl_chaos_s6_") as (_workdir, dest_dir, service, cap):
            service.dispatch("ui_settings_update", {"settings": {"captcha": {"captchaAutoSolve": True}}})
            solve_count = 0

            async def _always_solve(challenge, _force=False):
                nonlocal solve_count
                solve_count += 1
                sol = {
                    "token": f"tok-{solve_count}",
                    "turnstile_token": f"tok-{solve_count}",
                    "cf-turnstile-response": f"tok-{solve_count}",
                    "engine": "ChaosLoopSolver",
                }
                service.captcha.solve_challenge(challenge.id, sol, "chaos")
                return sol

            service.captcha.request_solution = _always_solve  # type: ignore[assignment]
            service.resolution_broker.resolve = lambda context, resolver: resolver(context.source_url)  # type: ignore[assignment]

            def _always_captcha(url: str, *_a, **_kw):
                raise NeedsCaptcha("turnstile required", "turnstile", {
                    "page_url": url, "url": url, "site_key": "0xCHAOSLOOP",
                })

            service.plugins.resolve_chain = _always_captcha  # type: ignore[assignment]

            tid = service.dispatch("add_task", {
                "url": f"{hoster.base_url}/loop-target",
                "destination": str(dest_dir),
                "display_name": "loop_target.bin",
            })["id"]
            service.dispatch("download_task", {"id": tid})

            halted = wait_until(
                lambda: (
                    t if (t := service.store.get(tid)) is not None
                    and t.state == "needs_user"
                    and isinstance(t.user_challenge, dict)
                    and t.user_challenge.get("auto_solve_halted") is True
                    else None
                ),
                timeout=15.0,
                msg="CAPTCHA loop guard did not halt infinite captcha loop",
            )
            test.assertEqual(solve_count, 2)
            test.assertTrue(halted.user_challenge.get("auto_solve_halted"))
            test.assertTrue(bool(halted.user_challenge.get("solver_error")))
            test.assertTrue(cap.has_message("[CAPTCHA_LOOP_GUARD]"))
            assert_zero_orphans(dest_dir)
    finally:
        hoster.close()
