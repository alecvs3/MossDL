"""S03: Every GlobalToolbar Button, Add URL, Row Focus/Sheet, Context Menu, Sort & Filter."""
from __future__ import annotations

from rust_migration.parity.scenarios import ScenarioContext, ScenarioSpec


def run(ctx: ScenarioContext) -> None:
    d = ctx.driver
    h = ctx.harness

    ctx.step("Verify empty-state toolbar enablement (only Add URL enabled)")
    st_empty = ctx.checkpoint("downloads_empty", check_engine_truth=True)
    ctx.assert_true(st_empty.toolbar_buttons.get("add-url") is True, "Add URL button should be enabled")
    ctx.assert_true(st_empty.toolbar_buttons.get("delete") is False, "Delete button must be disabled when empty")
    ctx.assert_true(st_empty.toolbar_buttons.get("clear") is False, "Clear completed must be disabled when empty")

    ctx.step("Open Add URL window via toolbar button and submit a direct file URL")
    d.click_toolbar("add-url")
    d.submit_add_url("https://example.test/releases/mossdl-sample-alpha.zip")
    d.force_refresh()
    st_added = ctx.checkpoint("after_add_url", check_engine_truth=True)
    ctx.assert_true(
        any("mossdl-sample-alpha.zip" in r.name for r in st_added.visible_rows),
        f"Added task missing from Downloads table: {[r.name for r in st_added.visible_rows]}",
    )

    ctx.step("Seed active, failed, and completed tasks to exercise EVERY GlobalToolbar button")
    t_dl = h.seed_task(
        name="active-video.mp4",
        url="https://example.test/active-video.mp4",
        state="downloading",
        size=100_000_000,
        completed_bytes=40_000_000,
        speed_bps=5_000_000,
        category="video",
    )
    t_fail = h.seed_task(
        name="broken-archive.7z",
        url="https://example.test/broken-archive.7z",
        state="failed",
        error="HTTP 503 Service Unavailable",
        category="archives",
    )
    h.seed_task(
        name="finished-doc.pdf",
        url="https://example.test/finished-doc.pdf",
        state="completed",
        size=2_000_000,
        completed_bytes=2_000_000,
        category="documents",
    )
    d.force_refresh()
    st_mixed = ctx.checkpoint("mixed_states_loaded", check_engine_truth=True)
    ctx.assert_true(st_mixed.toolbar_buttons.get("pause") is True, "Pause should be enabled with active download")
    ctx.assert_true(st_mixed.toolbar_buttons.get("stop") is True, "Stop should be enabled with active download")
    ctx.assert_true(st_mixed.toolbar_buttons.get("retry") is True, "Retry should be enabled with failed task")
    ctx.assert_true(st_mixed.toolbar_buttons.get("clear") is True, "Clear Completed should be enabled")
    ctx.assert_true(st_mixed.toolbar_buttons.get("folder") is True, "Open Folder should be enabled")

    ctx.step("Click Retry Failed toolbar button and verify failed task requeues")
    d.click_toolbar("retry")
    d.force_refresh()
    retried_task = h.get_task_dict(t_fail)
    ctx.assert_true(retried_task is not None and retried_task["state"] != "failed", f"Retry failed task did not requeue: {retried_task}")

    ctx.step("Click Pause toolbar button and verify engine transitions active task to paused")
    d.click_toolbar("pause")
    d.force_refresh()
    paused_task = h.get_task_dict(t_dl)
    ctx.assert_true(paused_task is not None and paused_task["state"] == "paused", f"Expected paused, got {paused_task}")
    ctx.checkpoint("after_toolbar_pause", check_engine_truth=True)

    ctx.step("Click Resume toolbar button and verify active task resumes")
    d.click_toolbar("resume")
    d.force_refresh()
    resumed_task = h.get_task_dict(t_dl)
    ctx.assert_true(resumed_task is not None and resumed_task["state"] == "downloading", f"Expected downloading, got {resumed_task}")

    ctx.step("Click Clear Completed toolbar button (confirm dialog) and verify completed row clears")
    d.click_toolbar("clear")
    if d.project_state().open_modals:
        d.click_button_text(r"Clear|Confirm|Remove|Yes", within_modal=True)
    d.force_refresh()
    st_cleared = ctx.checkpoint("after_clear_completed", check_engine_truth=True)
    ctx.assert_true(
        not any("finished-doc.pdf" in r.name for r in st_cleared.visible_rows),
        "Completed task still visible after Clear Completed",
    )

    ctx.step("Test row click -> focus -> second click opens DownloadSheet, right-click opens context menu")
    d.click_download_row("active-video.mp4")
    d.click_download_row("active-video.mp4")
    d.wait_ms(180)
    d.press_key("Escape")
    d.click_download_row("active-video.mp4", right_click=True)
    st_ctx = d.project_state()
    ctx.assert_true(st_ctx.context_menu_open, "Right-click on download row did not open context menu")
    d.press_key("Escape")

    ctx.step("Test column sorting (Name, Size) and Downloads search filter")
    d.click_sort_column(r"Name")
    d.click_sort_column(r"Size")
    d.press_key("Control+f")
    d.fill_search("active-video")
    st_filtered = ctx.checkpoint("downloads_filtered")
    ctx.assert_true(len(st_filtered.visible_rows) == 1, f"Filter expected 1 row, got {len(st_filtered.visible_rows)}")
    d.fill_search("")
    d.press_key("Escape")

    ctx.step("Select row via Ctrl+Click, open DeleteConfirmModal -> Cancel (must keep row) -> Confirm (deletes)")
    d.click_download_row("active-video.mp4", ctrl=True)
    d.click_toolbar("delete")
    st_del_modal = ctx.checkpoint("delete_confirm_open")
    ctx.assert_true(len(st_del_modal.open_modals) >= 1, "DeleteConfirmModal did not open")
    d.press_key("Escape")
    ctx.assert_true(h.get_task_dict(t_dl) is not None, "Canceling DeleteConfirmModal still deleted task!")

    d.click_toolbar("delete")
    d.click_button_text(r"Delete|Remove|Confirm", within_modal=True)
    d.force_refresh()
    ctx.assert_true(h.get_task_dict(t_dl) is None, "Confirmed delete did not remove task from SQLite")
    ctx.checkpoint("after_delete_confirm", check_engine_truth=True)


SCENARIO = ScenarioSpec(
    id="s03_downloads_buttons_and_lifecycle",
    title="All GlobalToolbar Buttons, Add URL, Row Sheet, Context Menu, Sort & Delete Modal",
    fresh_profile=False,
    run=run,
)
