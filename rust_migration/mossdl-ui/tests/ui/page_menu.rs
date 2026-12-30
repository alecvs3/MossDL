//! A right click on empty space, and only there.

use gpui_kit::{AppContext as _, Entity, Modifiers, MouseButton, TestAppContext, VisualTestContext};
use mossdl_ui::shell_view::MossdlAppView;
use serde_json::json;

use crate::support::*;

fn right_click_low(cx: &mut VisualTestContext) {
    let window = cx.debug_bounds("menubar").unwrap();
    let at = gpui_kit::point(window.center().x, gpui_kit::px(600.0));
    cx.simulate_mouse_down(at, MouseButton::Right, Modifiers::default());
    cx.simulate_mouse_up(at, MouseButton::Right, Modifiers::default());
    draw(cx);
}

fn page(view: &Entity<MossdlAppView>, cx: &mut VisualTestContext) -> String {
    cx.read_entity(view, |view, _| view.model.active_page.clone())
}

#[gpui_kit::test]
fn empty_space_has_a_menu_and_a_row_keeps_its_own(cx: &mut TestAppContext) {
    let (_, view, cx) = open(cx, json!([task("a", "completed"), task("b", "paused")]));
    right_click(cx, "dl-row-1");
    assert!(cx.debug_bounds("page-menu").is_none());
    press(cx, "escape");
    right_click_low(cx);
    assert!(cx.debug_bounds("page-menu").is_some());
    assert!(cx.debug_bounds("page-go-downloads").is_none(), "it is this page");
    click(cx, "page-select-all");
    cx.read_entity(&view, |view, _| assert_eq!(view.model.selection.selected_ids.len(), 2));
    assert!(cx.debug_bounds("page-menu").is_none());
    right_click_low(cx);
    press(cx, "escape");
    assert!(cx.debug_bounds("page-menu").is_none());
    cx.read_entity(&view, |view, _| assert_eq!(view.model.selection.selected_ids.len(), 2, "Escape only closes the menu"));
    right_click_low(cx);
    click(cx, "page-go-explore");
    assert_eq!(page(&view, cx), "explore");
    right_click_low(cx);
    assert!(cx.debug_bounds("page-clear-finished").is_none() && cx.debug_bounds("page-go-explore").is_none());
    click(cx, "page-add-url");
    assert!(cx.debug_bounds("add-url-submit").is_some());
}

#[gpui_kit::test]
fn diagnostics_opens_the_settings(cx: &mut TestAppContext) {
    let (_, view, cx) = open(cx, json!([]));
    click(cx, "menu-tools");
    click(cx, "mi-tools-diagnostics");
    assert_eq!(page(&view, cx), "settings");
}

#[gpui_kit::test]
fn an_update_is_told_until_it_is_dismissed(cx: &mut TestAppContext) {
    let (engine, view, cx) = open(cx, json!([]));
    assert!(engine.sent().is_empty(), "the tests' window does not watch");
    view.update(cx, |view, _| {
        view.watch_for_whats_new();
        view.model.set_setting("general", "lastSeenTourVersion", json!("0.4.0")).unwrap();
    });
    draw(cx);
    assert!(cx.debug_bounds("news-banner").is_some());
    click(cx, "news-dismiss");
    assert!(cx.debug_bounds("news-banner").is_none());
    let saved = engine.sent().into_iter().find(|(method, _)| method == "ui_settings_update").unwrap().1;
    assert_eq!(saved["settings"]["general"]["lastSeenTourVersion"], env!("CARGO_PKG_VERSION"));
}
