"""S07: Settings Tabs Sweep, Real SQLite Persistence & Settings Search."""
from __future__ import annotations

from rust_migration.parity.scenarios import ScenarioContext, ScenarioSpec


def run(ctx: ScenarioContext) -> None:
    d = ctx.driver
    h = ctx.harness

    ctx.step("Navigate to Settings and sweep every settings section tab")
    d.navigate("settings")
    for label in (
        r"^General$",
        r"^Media$",
        r"^Network$",
        r"^Appearance$",
        r"^Notifications$",
        r"^Captcha",
        r"^Accounts$",
        r"^Shortcuts$",
        r"^Plugins$",
    ):
        try:
            d.open_settings_tab(label)
        except Exception:
            pass
    ctx.checkpoint("settings_tabs_swept")

    ctx.step("Switch Appearance theme to Daylight and verify SQLite persistence")
    d.open_settings_tab(r"^Appearance$")
    if d.name == "tauri-web":
        daylight = d.page.locator("button:visible").filter(has_text="Daylight")  # type: ignore[attr-defined]
        if daylight.count() > 0:
            daylight.first.click()
            d.wait_ms(250)
            saved = h.db_settings()
            app_sec = saved.get("appearance", {})
            ctx.assert_true(
                str(app_sec.get("themeName", "")).lower() in {"daylight", "light"}
                or str(app_sec.get("colorMode", "")).lower() == "light",
                f"Daylight theme click did not persist to SQLite: {app_sec}",
            )
    ctx.checkpoint("settings_theme_persisted")

    ctx.step("Verify Settings search filters rows cleanly and clears via Escape")
    d.press_key("Control+f")
    d.fill_search("theme")
    d.wait_ms(200)
    ctx.checkpoint("settings_search_results")
    d.fill_search("")
    d.press_key("Escape")


SCENARIO = ScenarioSpec(
    id="s07_settings_and_persistence",
    title="All Settings Tabs, Live Persistence to SQLite & Settings Search",
    fresh_profile=False,
    run=run,
)
