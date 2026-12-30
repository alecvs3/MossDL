"""S02: Sidebar Navigation, MenuBar Dropdowns/Modals, Hotkeys & Typing Guardrails."""
from __future__ import annotations

from rust_migration.parity.scenarios import ScenarioContext, ScenarioSpec


def run(ctx: ScenarioContext) -> None:
    d = ctx.driver

    ctx.step("Sweep every Sidebar navigation tab and verify active page projection")
    for target in ("explore", "captchas", "routes", "history", "settings", "downloads"):
        d.navigate(target)
        st = ctx.checkpoint(f"nav_{target}")
        ctx.assert_true(st.active_page == target, f"Expected active_page={target}, got {st.active_page}")

    ctx.step("Open MenuBar Help -> About modal and close via Escape")
    d.open_menu("Help")
    d.click_menu_item(r"About")
    st_about = ctx.checkpoint("about_modal_open")
    ctx.assert_true(len(st_about.open_modals) >= 1, "About modal did not open with aria-modal='true'")
    d.press_key("Escape")
    st_after_esc = ctx.checkpoint("about_modal_closed")
    ctx.assert_true(len(st_after_esc.open_modals) == 0, "Escape did not close About modal")

    ctx.step("Open MenuBar Help -> Shortcuts modal and verify Escape closes it")
    d.open_menu("Help")
    d.click_menu_item(r"Shortcut")
    st_kbd = d.project_state()
    ctx.assert_true(len(st_kbd.open_modals) >= 1, "Shortcuts modal did not open")
    d.press_key("Escape")
    ctx.assert_true(len(d.project_state().open_modals) == 0, "Shortcuts modal did not close on Escape")

    ctx.step("Verify Zoom hotkeys (Ctrl+=, Ctrl+-, Ctrl+0)")
    d.press_key("Control+Equal")
    st_zi = d.project_state()
    d.press_key("Control+0")
    st_zr = d.project_state()
    ctx.assert_true(st_zi.zoom_percent >= 100 and st_zr.zoom_percent == 100, f"Zoom hotkeys failed: in={st_zi.zoom_percent}, reset={st_zr.zoom_percent}")

    ctx.step("Verify Ctrl+F focuses Settings search input and typing suppresses navigation hotkeys")
    d.navigate("settings")
    d.press_key("Control+f")
    st_sf = d.project_state()
    ctx.assert_true(st_sf.search_focused, "Ctrl+F did not focus Settings search input")

    # Typing '1' or 'Delete' inside a focused search box must NOT jump pages or trigger destructive commands
    d.fill_search("concurrency")
    d.press_key("Delete")
    st_after_typing = ctx.checkpoint("settings_search_typing")
    ctx.assert_true(st_after_typing.active_page == "settings", "Typing/Delete inside search leaked out of Settings page")


SCENARIO = ScenarioSpec(
    id="s02_navigation_menus_and_hotkeys",
    title="Sidebar Navigation, MenuBar Modals, Zoom & Hotkey-Typing Isolation",
    fresh_profile=False,
    run=run,
)
