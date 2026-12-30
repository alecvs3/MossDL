//! Menus by keyboard: the same keys in every menu, and the focus back where it was.

use gpui_kit::base::test_support::{find, ElementSnapshot};
use gpui_kit::{ElementId, Modifiers, MouseButton, Role, TestAppContext, VisualTestContext};
use serde_json::json;

use crate::support::{click, draw, open, press, right_click, task};

fn look(cx: &mut VisualTestContext, id: &'static str) -> ElementSnapshot {
    cx.update(|window, _| find(window, &[], &ElementId::from(id))).unwrap_or_else(|| panic!("{id} is not on screen"))
}

#[gpui_kit::test]
fn arrows_and_enter_run_a_row_of_the_download_menu(cx: &mut TestAppContext) {
    let (engine, view, cx) = open(cx, json!([task("a", "downloading"), task("b", "queued")]));
    right_click(cx, "dl-row-0");
    assert_eq!(look(cx, "context-menu").role(), Some(Role::Menu));
    assert_eq!(look(cx, "ctx-pause").role(), Some(Role::MenuItem));
    // Up from the panel is the last row, Remove; a letter goes to the next row that starts with it, here "Preview".
    press(cx, "up p p enter");
    let sent: Vec<String> = engine.sent().into_iter().map(|(method, _)| method).collect();
    assert!(sent.iter().any(|method| method.contains("pause")), "{sent:?}");
    view.read_with(cx, |view, _| assert!(!view.model.context_menu_open));
    assert_eq!(engine.sent().len(), 1, "the list under the menu acted too");
}

#[gpui_kit::test]
fn a_menu_goes_round_and_gives_the_focus_back(cx: &mut TestAppContext) {
    let (engine, view, cx) = open(cx, json!([task("a", "downloading"), task("b", "queued")]));
    press(cx, "down");
    let before = view.read_with(cx, |view, _| view.model.selection.focused_id.clone());
    right_click(cx, "dl-row-0");
    // Home, one back over the top to the end, and one forward again.
    press(cx, "home up down");
    press(cx, "escape");
    view.read_with(cx, |view, _| {
        assert!(!view.model.context_menu_open);
        assert_eq!(view.model.selection.focused_id, before, "the keys moved in the list");
    });
    press(cx, "down");
    view.read_with(cx, |view, _| assert_ne!(view.model.selection.focused_id, before, "the list has no keys after the menu closed"));
    right_click(cx, "dl-row-0");
    press(cx, "tab");
    view.read_with(cx, |view, _| assert!(!view.model.context_menu_open, "Tab closes"));
    assert!(engine.sent().is_empty());
}

#[gpui_kit::test]
fn the_columns_menu_stays_open_and_skips_what_is_off(cx: &mut TestAppContext) {
    let (_, _, cx) = open(cx, json!([task("a", "downloading")]));
    right_click(cx, "downloads-header");
    // "Reset columns" is off, so the row after the first is a column.
    press(cx, "home down");
    let shown = |cx: &mut VisualTestContext| look(cx, "col-menu-toggle-status").checked();
    assert_eq!(shown(cx), Some(true));
    press(cx, "s space");
    assert_eq!(shown(cx), Some(false), "Space did not switch the column");
    press(cx, "space");
    assert_eq!(shown(cx), Some(true), "the focus was lost with the first switch");
}

#[gpui_kit::test]
fn the_pointer_and_the_keys_share_one_row(cx: &mut TestAppContext) {
    let (engine, _, cx) = open(cx, json!([task("a", "downloading")]));
    right_click(cx, "dl-row-0");
    let pause = look(cx, "ctx-pause").bounds().center();
    cx.simulate_mouse_move(pause, None::<MouseButton>, Modifiers::default());
    draw(cx);
    press(cx, "enter");
    assert_eq!(engine.sent().len(), 1, "{:?}", engine.sent());
}

#[gpui_kit::test]
fn a_menu_in_the_title_bar_follows_the_keys_too(cx: &mut TestAppContext) {
    let (_, view, cx) = open(cx, json!([]));
    let at = cx.debug_bounds("menu-view").unwrap().center();
    cx.simulate_mouse_down(at, MouseButton::Left, Modifiers::default());
    cx.simulate_mouse_up(at, MouseButton::Left, Modifiers::default());
    draw(cx);
    press(cx, "s");
    press(cx, "enter");
    view.read_with(cx, |view, _| {
        assert_eq!(view.model.active_page, "settings");
        assert_eq!(view.model.menu_open, None);
    });
}

#[gpui_kit::test]
fn the_list_of_languages_is_searched_and_then_walked(cx: &mut TestAppContext) {
    let (engine, _, cx) = open(cx, json!([]));
    click(cx, "nav-settings");
    press(cx, "secondary-f");
    cx.simulate_input("display language");
    draw(cx);
    click(cx, "sel-language");
    cx.simulate_input("fran");
    draw(cx);
    press(cx, "down enter");
    let saved = engine.sent();
    assert!(saved.iter().any(|(_, params)| params["settings"]["appearance"]["language"] == "fr"), "{saved:?}");
}

#[gpui_kit::test]
fn arrows_change_the_tab_and_keep_going(cx: &mut TestAppContext) {
    let (engine, view, cx) = open(cx, json!([]));
    engine.sections.lock().unwrap().insert("providers".into(), json!([{ "id": "alpha", "display_name": "Alpha", "category": "video" }]));
    view.update(cx, |view, cx| view.refresh(cx));
    draw(cx);
    click(cx, "nav-settings");
    click(cx, "stab-plugins");
    click(cx, "plcat-all");
    press(cx, "right right");
    assert_eq!(look(cx, "plcat-file-host").selected(), Some(true));
    press(cx, "end right");
    assert_eq!(look(cx, "plcat-all").selected(), Some(true), "the row goes round");
    press(cx, "left home");
    assert_eq!(look(cx, "plcat-all").selected(), Some(true));
}
