"""S08: Fault Injection, 250-Row Stress, Viewport Overflow & Deterministic Seeded UI Fuzzer."""
from __future__ import annotations

import random
import time

from rust_migration.parity.scenarios import ScenarioContext, ScenarioSpec


def run(ctx: ScenarioContext) -> None:
    d = ctx.driver
    h = ctx.harness

    ctx.step("Fault Injection: fail `pause_task` RPC and verify UI does NOT simulate paused state or crash")
    tid = h.seed_task(
        name="fault-target.bin",
        url="https://example.test/fault-target.bin",
        state="downloading",
        size=20_000_000,
        completed_bytes=5_000_000,
        speed_bps=2_000_000,
    )
    d.force_refresh()
    h.inject_fault("pause_task", "Simulated engine lock timeout", remaining=1)
    d.click_toolbar("pause")
    d.force_refresh()
    still_dl = h.get_task_dict(tid)
    ctx.assert_true(still_dl is not None and still_dl["state"] == "downloading", "Fault-injected pause mutated DB unexpectedly")
    h.clear_faults()
    ctx.checkpoint("after_fault_injection", check_engine_truth=True)

    ctx.step("Viewport Responsiveness: narrow 900x650 and wide 1600x950 with zero horizontal overflow")
    for w, h_px in ((900, 650), (1600, 950), (1280, 820)):
        d.set_viewport(w, h_px)
        violations = d.check_layout_and_accessibility()
        hard = [v for v in violations if v.severity == "error"]
        ctx.assert_true(not hard, f"Layout guardrail violation at {w}x{h_px}: {hard}")

    ctx.step("Stress Test: seed 250 tasks, verify render settle < 4s & search filter stays responsive")
    for idx in range(249):
        h.seed_task(
            name=f"stress-file-{idx:03d}.bin",
            url=f"https://example.test/stress/{idx:03d}.bin",
            state="queued" if idx % 3 else "completed",
            size=1_000_000 + idx * 1024,
            completed_bytes=1_000_000 + idx * 1024 if idx % 3 == 0 else 0,
        )
    t0 = time.perf_counter()
    d.force_refresh()
    settle_ms = (time.perf_counter() - t0) * 1000
    ctx.assert_true(settle_ms < 4000, f"250-task list render exceeded 4s budget: {settle_ms:.0f}ms")
    d.press_key("Control+f")
    d.fill_search("stress-file-123")
    st_stress = ctx.checkpoint("stress_250_filtered")
    ctx.assert_true(len(st_stress.visible_rows) == 1, f"250-row filter expected 1 match, got {len(st_stress.visible_rows)}")
    d.fill_search("")
    d.press_key("Escape")

    ctx.step(f"Deterministic Seeded UI State-Machine Fuzzer (seed={ctx.seed}, steps={ctx.fuzz_steps})")
    rng = random.Random(ctx.seed)
    pages = ["downloads", "explore", "captchas", "routes", "history", "settings"]
    actions = ["nav", "menu_esc", "zoom", "hotkey_find", "sort"]
    for i in range(ctx.fuzz_steps):
        act = rng.choice(actions)
        if act == "nav":
            target = rng.choice(pages)
            d.navigate(target)
            st = d.project_state()
            ctx.assert_true(st.active_page == target, f"Fuzz step {i}: nav({target}) landed on {st.active_page}")
        elif act == "menu_esc":
            d.open_menu(rng.choice(["File", "View", "Help"]))
            d.press_key("Escape")
        elif act == "zoom":
            d.press_key(rng.choice(["Control+Equal", "Control+Minus", "Control+0"]))
        elif act == "hotkey_find":
            d.press_key("Control+f")
            d.press_key("Escape")
        elif act == "sort":
            d.navigate("downloads")
            d.click_sort_column(rng.choice([r"Name", r"Size"]))
        errs = d.collect_runtime_errors()
        ctx.assert_true(not errs, f"Fuzz step {i} (seed={ctx.seed}, act={act}) caused runtime errors: {errs}")

    d.press_key("Control+0")
    d.navigate("downloads")
    ctx.checkpoint("fuzz_complete")


SCENARIO = ScenarioSpec(
    id="s08_fault_injection_and_stress",
    title="Fault Injection, Responsive Overflow, 250-Row Stress & Seeded UI Fuzzer",
    fresh_profile=False,
    run=run,
)
