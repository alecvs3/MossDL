"""S05: Live Updates, Stale-Revision Rejection, Burst Updates & CAPTCHA/Archive Events."""
from __future__ import annotations

from rust_migration.parity.scenarios import ScenarioContext, ScenarioSpec


def run(ctx: ScenarioContext) -> None:
    d = ctx.driver
    h = ctx.harness

    ctx.step("Seed active download at 20% (revision=2) and verify live progress tick to 75% (revision=10)")
    tid = h.seed_task(
        name="live-stream.mkv",
        url="https://example.test/live-stream.mkv",
        state="downloading",
        size=100_000_000,
        completed_bytes=20_000_000,
        speed_bps=8_000_000,
        revision=2,
        category="video",
    )
    d.force_refresh()

    h.update_task_db(tid, completed_bytes=75_000_000, revision=10)
    h.inject_event(
        "TaskProgress",
        {
            "task_id": tid,
            "state": "downloading",
            "completed_bytes": 75_000_000,
            "size": 100_000_000,
            "speed_bytes_per_second": 9_500_000,
            "revision": 10,
        },
        task_id=tid,
    )
    d.force_refresh()
    ctx.checkpoint("live_progress_75pct", check_engine_truth=True)

    ctx.step("Inject stale out-of-order event (revision=4, 15%) -> UI MUST reject stale rewind")
    h.inject_event(
        "TaskProgress",
        {
            "task_id": tid,
            "state": "downloading",
            "completed_bytes": 15_000_000,
            "size": 100_000_000,
            "revision": 4,
        },
        task_id=tid,
    )
    d.force_refresh()
    if d.name == "tauri-web":
        row_text = d.page.locator("[role='row'], .dl-row").filter(has_text="live-stream.mkv").first.inner_text()  # type: ignore[attr-defined]
        ctx.assert_true("15%" not in row_text, f"Stale revision rewound UI progress bar! Row text: {row_text!r}")

    ctx.step("Fire 100-event rapid progress burst while Downloads search input is focused -> must keep focus")
    d.press_key("Control+f")
    d.fill_search("live-stream")
    for step_i in range(11, 111):
        done = min(99_000_000, 75_000_000 + (step_i - 10) * 200_000)
        h.inject_event(
            "TaskProgress",
            {"task_id": tid, "state": "downloading", "completed_bytes": done, "size": 100_000_000, "revision": step_i},
            task_id=tid,
        )
    h.update_task_db(tid, completed_bytes=95_000_000, revision=110)
    d.force_refresh()
    st_burst = ctx.checkpoint("after_burst_progress")
    ctx.assert_true(st_burst.search_focused, "Rapid live-update burst stole focus from active search input!")
    d.fill_search("")
    d.press_key("Escape")

    ctx.step("Inject pending CAPTCHA challenge and verify Captchas sidebar badge updates live")
    h.set_synthetic_captchas(
        [
            {
                "id": "cap-parity-01",
                "task_id": tid,
                "captcha_type": "turnstile",
                "status": "pending",
                "site_url": "https://example.test/download",
                "generation": 1,
            }
        ]
    )
    d.force_refresh()
    st_cap = ctx.checkpoint("captcha_badge_live")
    ctx.assert_true(
        st_cap.sidebar_badges.get("captchas", 0) >= 1,
        f"Captchas sidebar badge did not update on live pending challenge: {st_cap.sidebar_badges}",
    )
    h.set_synthetic_captchas([])
    d.force_refresh()


SCENARIO = ScenarioSpec(
    id="s05_live_updates_and_races",
    title="Live Progress Deltas, Stale-Revision Rejection, Burst Focus & Live Badges",
    fresh_profile=False,
    run=run,
)
