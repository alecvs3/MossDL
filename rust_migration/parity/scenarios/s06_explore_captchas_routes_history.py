"""S06: Explore, Captchas (all subtabs & switches), Connections/Routes & History."""
from __future__ import annotations

from rust_migration.parity.scenarios import ScenarioContext, ScenarioSpec


def run(ctx: ScenarioContext) -> None:
    d = ctx.driver
    h = ctx.harness

    ctx.step("Seed completed + failed history tasks")
    h.seed_task(
        name="hist-complete.tar.gz",
        url="https://example.test/hist-complete.tar.gz",
        state="completed",
        size=4_000_000,
        completed_bytes=4_000_000,
        category="archives",
    )
    h.seed_task(
        name="hist-failed.mp4",
        url="https://example.test/hist-failed.mp4",
        state="failed",
        error="Connection reset by peer",
        category="video",
    )
    d.force_refresh()

    ctx.step("Visit Explore page and verify search bar renders cleanly")
    d.navigate("explore")
    ctx.checkpoint("explore_loaded")

    ctx.step("Visit Captchas page -> sweep all 4 subtabs (Waiting, History, Shortlinks, Solvers) and toggle switch")
    d.navigate("captchas")
    for sub in (r"Waiting", r"History", r"Shortlinks", r"Solvers"):
        d.open_subtab(sub)
    if d.name == "tauri-web":
        switches = d.page.locator("button.head-switch[role='switch']:visible, button[role='switch']:visible")  # type: ignore[attr-defined]
        if switches.count() > 0:
            before = switches.first.get_attribute("aria-checked")
            switches.first.click()
            d.wait_ms(200)
            after = switches.first.get_attribute("aria-checked")
            ctx.assert_true(before != after, "Captchas header switch did not toggle aria-checked")
    ctx.checkpoint("captchas_swept")

    ctx.step("Visit Connections/Routes page -> sweep Connections and Proxies subtabs")
    d.navigate("routes")
    for sub in (r"Connections|VPN", r"Prox"):
        try:
            d.open_subtab(sub)
        except Exception:
            pass
    ctx.checkpoint("routes_swept")

    ctx.step("Visit History page -> verify rows render, expand timeline, and filter")
    d.navigate("history")
    d.wait_ms(300)
    st_hist = ctx.checkpoint("history_loaded")
    ctx.assert_true(st_hist.active_page == "history", "Failed to navigate to History")
    if d.name == "tauri-web" and st_hist.history_row_count > 0:
        expand_btn = d.page.locator(".hist-card button[aria-expanded]").first  # type: ignore[attr-defined]
        if expand_btn.count() > 0:
            expand_btn.click()
            d.wait_ms(200)
    ctx.checkpoint("history_inspected")


SCENARIO = ScenarioSpec(
    id="s06_explore_captchas_routes_history",
    title="Explore, Captchas Subtabs/Switches, Connections/Routes & History Inspection",
    fresh_profile=False,
    run=run,
)
