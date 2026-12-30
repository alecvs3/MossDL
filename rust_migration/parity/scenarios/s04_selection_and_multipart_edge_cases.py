"""S04: Selection Machine (Ctrl/Shift/Ctrl+A/Prune), Multi-Part Packages & Modal Hotkey Guard."""
from __future__ import annotations

from rust_migration.parity.scenarios import ScenarioContext, ScenarioSpec


def run(ctx: ScenarioContext) -> None:
    d = ctx.driver
    h = ctx.harness

    ctx.step("Seed 4 individual downloads + 1 3-part RAR package")
    for idx in range(1, 5):
        h.seed_task(
            name=f"item-0{idx}.iso",
            url=f"https://example.test/item-0{idx}.iso",
            state="queued",
            size=10_000_000 * idx,
            category="archives",
        )
    pkg_ids = h.seed_multipart_package("MegaRelease", parts=3, state="downloading")
    d.force_refresh()
    ctx.checkpoint("seeded_selection_and_package", check_engine_truth=True)

    ctx.step("Ctrl+Click item-01 and Shift+Click item-03 -> verify contiguous 3-row selection")
    d.click_download_row("item-01.iso", ctrl=True)
    d.click_download_row("item-03.iso", shift=True)
    st_range = ctx.checkpoint("after_shift_range")
    ctx.assert_true(st_range.selected_row_count >= 3, f"Expected >=3 selected rows after Shift+Click, got {st_range.selected_row_count}")
    ctx.assert_true(st_range.toolbar_buttons.get("delete") is True, "Delete must be enabled with 3 selected rows")
    ctx.assert_true(st_range.toolbar_buttons.get("copy") is True, "Copy URL must be enabled with 3 selected rows")

    ctx.step("Ctrl+Click item-02 to toggle it OFF without clearing other selections")
    d.click_download_row("item-02.iso", ctrl=True)
    st_toggled = d.project_state()
    ctx.assert_true(st_toggled.selected_row_count == st_range.selected_row_count - 1, "Ctrl+Click toggle did not decrement selection by 1")

    ctx.step("Verify Delete key while Add URL modal is open does NOT delete background selected rows")
    before_count = len(h.db_tasks())
    d.click_toolbar("add-url")
    d.press_key("Delete")
    d.wait_ms(200)
    d.press_key("Escape")
    ctx.assert_true(len(h.db_tasks()) == before_count, "Delete hotkey leaked through open modal and mutated tasks!")

    ctx.step("Expand MegaRelease multi-part package and verify expansion survives status bucket transition")
    d.toggle_package_row("MegaRelease")
    ctx.assert_true(d.is_package_expanded("MegaRelease"), "MegaRelease package failed to expand")

    # Transition all 3 parts from downloading -> completed (moves package from Transferring group to Completed group!)
    for pid in pkg_ids:
        h.update_task_db(pid, state="completed", completed_bytes=50_000_000, stage="completed", revision=5)
        h.inject_event("TaskCompleted", {"task_id": pid, "state": "completed", "completed_bytes": 50_000_000, "revision": 5}, task_id=pid)
    # Wait deterministically until the UI actually applies the completed bucket move
    for _ in range(12):
        d.force_refresh()
        if d.project_state().toolbar_buttons.get("clear") is True:
            break
    ctx.assert_true(
        d.project_state().toolbar_buttons.get("clear") is True,
        "UI never reflected MegaRelease transitioning into the Completed bucket",
    )
    ctx.assert_true(
        d.is_package_expanded("MegaRelease"),
        "Expanded multi-part package snapped shut when its parts transitioned from downloading -> completed!",
    )
    ctx.checkpoint("package_stayed_expanded_across_bucket_move", check_engine_truth=True)


SCENARIO = ScenarioSpec(
    id="s04_selection_and_multipart_edge_cases",
    title="Selection Machine, Multi-Part Expansion Persistence & Modal Delete Guard",
    fresh_profile=False,
    run=run,
)
