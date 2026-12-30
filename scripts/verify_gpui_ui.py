#!/usr/bin/env python3
"""Autonomous D3D11 Visual & Semantic Verifier for MossDL 0.6.0 (`mossdl-ui`).

Drives the compiled native GPUI app invisibly on Windows via `GPUI_KIT_DRIVER=stdin`
and `--hidden` (zero desktop popups, zero cursor hijacking), captures real DirectX 11
PNG screenshots across 10 key UI states, runs semantic pixel & contrast assertions,
and writes an inspection report + PNG bundle to `scratch/ui_verify/`.
"""

from __future__ import annotations

import json
import math
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from PIL import Image, ImageChops, ImageStat

REPO_ROOT = Path(__file__).resolve().parent.parent
MANIFEST = REPO_ROOT / "rust_migration" / "mossdl-ui" / "Cargo.toml"
OUT_DIR = REPO_ROOT / "scratch" / "ui_verify"


def build_driver_binary(skip_build: bool = False) -> Path:
    target = Path(os.environ.get("CARGO_TARGET_DIR") or REPO_ROOT / "rust_migration" / "mossdl-ui" / "target")
    exe = target / "debug" / f"mossdl-ui{'.exe' if os.name == 'nt' else ''}"
    if skip_build and exe.exists():
        return exe
    env = os.environ.copy()
    print("[verify_gpui_ui] Building mossdl-ui (--features driver)...", flush=True)
    subprocess.run(
        [
            "cargo",
            "build",
            "--features",
            "driver",
            "--manifest-path",
            str(MANIFEST),
        ],
        cwd=str(REPO_ROOT),
        env=env,
        check=True,
    )
    if not exe.exists():
        raise FileNotFoundError(f"Expected driver binary at {exe}")
    return exe


class GpuiDriverSession:
    def __init__(self, exe: Path, *, fresh_profile: bool = False, size: str = "1280x820", data_dir: Path | None = None, extra: list[str] | None = None) -> None:
        env = os.environ.copy()
        env["GPUI_KIT_DRIVER"] = "stdin"
        env["GPUI_KIT_DRIVER_SIZE"] = size
        env["GPUI_A11Y_ACTIVE"] = "1"
        # With a data folder the window runs on the real engine, which can log more than a pipe holds.
        cmd = [str(exe), "--offscreen", *(["--data-dir", str(data_dir)] if data_dir else ["--demo"]), *(extra or [])]
        errors = open(data_dir / "ui-stderr.log", "w", encoding="utf-8") if data_dir else subprocess.PIPE
        if fresh_profile:
            cmd.append("--fresh-profile")
        self.proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=errors,
            text=True,
            encoding="utf-8",
            bufsize=1,
            env=env,
        )

    def send(self, command: str) -> dict[str, Any]:
        assert self.proc.stdin is not None and self.proc.stdout is not None
        if self.proc.poll() is not None:
            raise RuntimeError(f"The app ended with code {self.proc.returncode:#x} before `{command}`")
        self.proc.stdin.write(command + "\n")
        self.proc.stdin.flush()
        line = self.proc.stdout.readline()
        if not line:
            stderr_tail = self.proc.stderr.read() if self.proc.stderr else ""
            raise RuntimeError(f"Driver closed stdout on `{command}`. stderr:\n{stderr_tail}")
        reply = json.loads(line)
        if not reply.get("ok", False):
            raise RuntimeError(f"Driver command failed: `{command}` -> {reply}")
        return reply

    def screenshot(self, filename: str) -> Path:
        path = OUT_DIR / filename
        self.send("frame 2")
        self.send(f'screenshot "{path.as_posix()}"')
        if not path.exists() or path.stat().st_size == 0:
            raise RuntimeError(f"Screenshot file missing or empty: {path}")
        return path

    def close(self) -> None:
        try:
            self.send("quit")
        except Exception:
            pass
        try:
            self.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait(timeout=15)  # its file stays in use until it is really gone


def mean_luma(img: Image.Image) -> float:
    gray = img.convert("L")
    return float(ImageStat.Stat(gray).mean[0])


def pct_pixels_different(a: Image.Image, b: Image.Image, box: tuple[int, int, int, int] | None = None) -> float:
    im_a = a.convert("RGB")
    im_b = b.convert("RGB")
    if box is not None:
        im_a = im_a.crop(box)
        im_b = im_b.crop(box)
    if im_a.size != im_b.size:
        im_b = im_b.resize(im_a.size)
    diff = ImageChops.difference(im_a, im_b).convert("L")
    hist = diff.histogram()
    total = sum(hist) or 1
    changed = sum(hist[12:])  # ignore minor subpixel noise (<12/255)
    return 100.0 * changed / total


def non_bg_ink_pct(img: Image.Image, box: tuple[int, int, int, int]) -> float:
    crop = img.convert("L").crop(box)
    hist = crop.histogram()
    # Dominant pixel bin is the background color; count pixels >= 15 luma away from dominant bin.
    bg_luma = max(range(256), key=lambda i: hist[i])
    total = sum(hist) or 1
    ink = sum(count for val, count in enumerate(hist) if abs(val - bg_luma) >= 15)
    return 100.0 * ink / total


def main() -> int:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    skip_build = "--no-build" in sys.argv
    exe = build_driver_binary(skip_build=skip_build)
    shots: dict[str, str] = {}
    metrics: dict[str, Any] = {}
    failures: list[str] = []

    print("[verify_gpui_ui] Running 9-state main D3D11 walkthrough (hidden window)...", flush=True)
    drv = GpuiDriverSession(exe, fresh_profile=False, size="1280x820")
    try:
        win_info = drv.send("windows")
        metrics["windows"] = win_info
        drv.send("frame 2")

        # 1. Default Midnight Dark @ 100%
        p01 = drv.screenshot("01_downloads_dark_100.png")
        shots["01_downloads_dark_100"] = str(p01)
        row0_info = drv.send('find id:"row-demo-1"')
        metrics["row0_100"] = row0_info

        # 2. Single-click row-demo-1 + click Pause
        drv.send('click id:"row-demo-1"')
        drv.send('click id:"tb-pause"')
        p02 = drv.screenshot("02_downloads_focused_paused.png")
        shots["02_downloads_focused_paused"] = str(p02)

        # 3. Second click row-demo-1 -> Details Sheet opens!
        drv.send('click id:"row-demo-1"')
        p03 = drv.screenshot("03_downloads_details_sheet.png")
        shots["03_downloads_details_sheet"] = str(p03)

        # 4. Close sheet -> Ctrl+A select all
        drv.send("key escape")
        drv.send("key ctrl-a")
        p04 = drv.screenshot("04_downloads_ctrl_a.png")
        shots["04_downloads_ctrl_a"] = str(p04)

        # 5. Visual Zoom 120% (ctrl-= twice)
        drv.send("key ctrl-=")
        drv.send("key ctrl-=")
        p05 = drv.screenshot("05_downloads_zoom_120.png")
        shots["05_downloads_zoom_120"] = str(p05)
        row0_120_info = drv.send('find id:"row-demo-1"')
        metrics["row0_120"] = row0_120_info

        # 6. Reset zoom -> Switch to Daylight theme
        drv.send("key ctrl-0")
        drv.send('click id:"menu-view"')
        shots["13_view_menu"] = str(drv.screenshot("13_view_menu.png"))
        drv.send('click id:"mi-view-toggle-theme"')
        p06 = drv.screenshot("06_downloads_daylight.png")
        shots["06_downloads_daylight"] = str(p06)

        # 7. Open Add URL modal (centered overlay with real Input box)
        drv.send('click id:"tb-add-url"')
        p07 = drv.screenshot("07_add_url_modal.png")
        shots["07_add_url_modal"] = str(p07)
        metrics["modal_bounds"] = drv.send('find id:"active-modal"')

        # 8. Close modal -> Midnight Dark -> Settings -> Media
        drv.send("key escape")
        drv.send('click id:"menu-view"')
        drv.send('click id:"mi-view-toggle-theme"')
        drv.send('click id:"nav-settings"')
        drv.send('click id:"stab-media"')
        p08 = drv.screenshot("08_settings_media_dark.png")
        shots["08_settings_media_dark"] = str(p08)

        # 9. Slice 5A/5B/5C/6 pages: Explore, Captchas, Connections/Routes, History
        drv.send('click id:"nav-explore"')
        p09_exp = drv.screenshot("09_explore_dark.png")
        shots["09_explore_dark"] = str(p09_exp)

        drv.send('click id:"nav-captchas"')
        p10_cap = drv.screenshot("10_captchas_dark.png")
        shots["10_captchas_dark"] = str(p10_cap)

        # 9b. Captchas -> History header check (exact screen for vertical separator alignment)
        drv.send('click id:"captab-history"')
        p14_cap_hist = drv.screenshot("14_captchas_history_header.png")
        shots["14_captchas_history_header"] = str(p14_cap_hist)
        metrics["captchas_header_bounds"] = drv.send('find id:"hdr-bar-captchas-history"')

        drv.send('click id:"nav-routes"')
        p11_rt = drv.screenshot("11_routes_dark.png")
        shots["11_routes_dark"] = str(p11_rt)

        drv.send('click id:"nav-history"')
        drv.send("resize 900 600")
        p12_hist = drv.screenshot("12_history_narrow_900x600.png")
        shots["12_history_narrow_900x600"] = str(p12_hist)

        # 10. Live DirectX 11 Header Reorder Drag + Context Menu Walkthrough on Downloads
        drv.send("resize 1280 820")
        drv.send('click id:"nav-downloads"')
        drv.send("frame 2")
        status_before = drv.send('find id:"colhdr-downloads-status"')["elements"][0]["bounds"]
        speed_before = drv.send('find id:"colhdr-downloads-speed"')["elements"][0]["bounds"]
        start_x = int(status_before["x"] + status_before["width"] * 0.5)
        start_y = int(status_before["y"] + status_before["height"] * 0.5)
        mid_x = int(speed_before["x"] + speed_before["width"] * 0.55)
        # Hold Status and drag horizontally over Speed -> capture mid-drag ghost & clean opened slot!
        drv.send(f"down {start_x} {start_y}")
        drv.send(f"move {int((start_x + mid_x) / 2)} {start_y}")
        drv.send(f"move {mid_x} {start_y}")
        p15_drag_mid = drv.screenshot("15_downloads_header_drag_mid.png")
        shots["15_downloads_header_drag_mid"] = str(p15_drag_mid)
        metrics["header_drag_ghost"] = drv.send('find id:"col-ghost-downloads"')
        # Release and wait for 150ms settle glide -> capture post-reorder header!
        drv.send(f"up {mid_x} {start_y}")
        drv.send("wait 260")
        p16_drag_after = drv.screenshot("16_downloads_header_drag_after.png")
        shots["16_downloads_header_drag_after"] = str(p16_drag_after)
        metrics["header_status_before"] = status_before
        metrics["header_status_after"] = drv.send('find id:"colhdr-downloads-status"')["elements"][0]["bounds"]
        metrics["header_host_after"] = drv.send('find id:"colhdr-downloads-host"')["elements"][0]["bounds"]
        # Right-click header -> capture live Explorer column context menu!
        drv.send('click id:"colhdr-downloads-status" right')
        p17_col_menu = drv.screenshot("17_header_context_menu.png")
        shots["17_header_context_menu"] = str(p17_col_menu)
        metrics["header_col_menu"] = drv.send('find id:"col-menu"')
        drv.send("key escape")
    finally:
        drv.close()

    print("[verify_gpui_ui] Running fresh-profile Setup Wizard walkthrough...", flush=True)
    wiz = GpuiDriverSession(exe, fresh_profile=True, size="1280x820")
    try:
        wiz.send("frame 2")
        p10 = wiz.screenshot("10_fresh_wizard_dark.png")
        shots["10_fresh_wizard_dark"] = str(p10)
    finally:
        wiz.close()

    # Semantic pixel assertions on real D3D11 PNGs
    im_dark = Image.open(shots["01_downloads_dark_100"])
    im_paused = Image.open(shots["02_downloads_focused_paused"])
    im_zoom = Image.open(shots["05_downloads_zoom_120"])
    im_light = Image.open(shots["06_downloads_daylight"])
    im_modal = Image.open(shots["07_add_url_modal"])
    im_settings = Image.open(shots["08_settings_media_dark"])

    dark_luma = mean_luma(im_dark)
    light_luma = mean_luma(im_light)
    luma_delta = light_luma - dark_luma
    metrics["dark_luma"] = round(dark_luma, 2)
    metrics["light_luma"] = round(light_luma, 2)
    metrics["luma_delta"] = round(luma_delta, 2)
    if luma_delta < 80.0:
        failures.append(f"Dark vs Daylight luma delta too small: {luma_delta:.1f} (dark={dark_luma:.1f}, light={light_luma:.1f})")

    zoom_diff_pct = pct_pixels_different(im_dark, im_zoom)
    metrics["zoom_100_to_120_pixel_diff_pct"] = round(zoom_diff_pct, 2)
    if zoom_diff_pct < 8.0:
        failures.append(f"Zoom 100% -> 120% barely changed rendered pixels: {zoom_diff_pct:.2f}%")

    row_click_diff_pct = pct_pixels_different(im_dark, im_paused)
    metrics["row_click_pause_pixel_diff_pct"] = round(row_click_diff_pct, 2)
    if row_click_diff_pct < 0.3:
        failures.append(f"Focusing a row barely changed rendered pixels: {row_click_diff_pct:.2f}%")

    w, h = im_settings.size
    settings_ink = non_bg_ink_pct(im_settings, (int(w * 0.28), int(h * 0.16), int(w * 0.96), int(h * 0.92)))
    metrics["settings_media_ink_pct"] = round(settings_ink, 2)
    if settings_ink < 1.2:
        failures.append(f"Settings Media content area looks blank: only {settings_ink:.2f}% non-bg ink")

    mw, mh = im_modal.size
    modal_center_diff = pct_pixels_different(
        im_light,
        im_modal,
        (int(mw * 0.25), int(mh * 0.2), int(mw * 0.75), int(mh * 0.8)),
    )
    metrics["modal_center_diff_pct"] = round(modal_center_diff, 2)
    if modal_center_diff < 15.0:
        failures.append(f"Centered Add URL modal did not visibly paint center viewport: {modal_center_diff:.2f}%")

    # Verify toolbar renders crisp dark chrome (not washed-out white)
    tb_crop = im_dark.convert("RGB").crop((0, 36, 700, 88))
    r_mean, g_mean, b_mean = ImageStat.Stat(tb_crop).mean
    metrics["toolbar_mean_rgb"] = [round(r_mean, 1), round(g_mean, 1), round(b_mean, 1)]
    if r_mean > 180 and g_mean > 180 and b_mean > 180:
        failures.append(f"Dark toolbar looks washed-out light: RGB=({r_mean:.1f},{g_mean:.1f},{b_mean:.1f})")

    # Verify live D3D11 column reorder actually swapped Status past Host and rendered the drag ghost cleanly!
    ghost_els = metrics.get("header_drag_ghost", {}).get("elements", [])
    if not ghost_els:
        failures.append("Mid-drag column ghost (`col-ghost-downloads`) was not rendered in live D3D11 pass")
    s_after = metrics.get("header_status_after", {})
    h_after = metrics.get("header_host_after", {})
    if s_after.get("x", 0) <= h_after.get("x", 0):
        failures.append(f"Live D3D11 header drag did not reorder Status past Host: status={s_after}, host={h_after}")

    # Verify mid-drag and post-reorder header strips actually differ visually in D3D11 pixels
    im_drag_mid = Image.open(shots["15_downloads_header_drag_mid"])
    im_drag_after = Image.open(shots["16_downloads_header_drag_after"])
    hdr_drag_diff = pct_pixels_different(im_dark, im_drag_mid, (88, 86, 1270, 134))
    hdr_reorder_diff = pct_pixels_different(im_dark, im_drag_after, (88, 86, 1270, 134))
    metrics["header_drag_mid_diff_pct"] = round(hdr_drag_diff, 2)
    metrics["header_reorder_after_diff_pct"] = round(hdr_reorder_diff, 2)
    if hdr_drag_diff < 2.0:
        failures.append(f"Mid-drag header strip barely changed visually: {hdr_drag_diff:.2f}%")
    if hdr_reorder_diff < 1.5:
        failures.append(f"Post-reorder header strip barely changed visually: {hdr_reorder_diff:.2f}%")

    # Verify Captchas History header separators do NOT protrude below the header bottom hairline!
    cap_hdr = metrics.get("captchas_header_bounds", {}).get("elements", [{}])[0].get("bounds", {})
    if cap_hdr:
        im_cap_hist = Image.open(shots["14_captchas_history_header"])
        # Sample a 3px strip 2px below the bottom border of the header bar across the empty area
        y_below = int(cap_hdr["y"] + cap_hdr["height"]) + 2
        x_left = int(cap_hdr["x"]) + 20
        x_right = int(cap_hdr["x"] + cap_hdr["width"]) - 20
        if y_below + 3 < im_cap_hist.height and x_right > x_left:
            below_ink = non_bg_ink_pct(im_cap_hist, (x_left, y_below, x_right, y_below + 3))
            metrics["captchas_below_header_overhang_pct"] = round(below_ink, 3)
            if below_ink > 0.5:
                failures.append(f"Vertical separator pixels appear to protrude below Captchas History header: {below_ink:.2f}%")

    report = {
        "ok": len(failures) == 0,
        "screenshots": shots,
        "metrics": metrics,
        "failures": failures,
    }
    report_path = OUT_DIR / "report.json"
    report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2))
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main())
