//! Getting around without the mouse: the menu bar, the rows of tabs, and being sent to one setting.

use gpui_kit::{KeyUpEvent, Keystroke, TestAppContext};
use serde_json::json;

use crate::support::{click, draw, open};

#[gpui_kit::test]
fn f10_opens_the_menu_bar_and_the_arrows_go_along_it(cx: &mut TestAppContext) {
    let (_, view, cx) = open(cx, json!([]));
    let menu = |cx: &mut gpui_kit::VisualTestContext| view.read_with(cx, |app, _| app.model.menu_open.clone());
    cx.simulate_keystrokes("f10");
    draw(cx);
    let first = menu(cx).expect("the first menu is open");
    cx.simulate_keystrokes("right");
    draw(cx);
    let second = menu(cx).expect("the next menu is open");
    assert_ne!(first, second);
    for _ in 0..2 {
        cx.simulate_keystrokes("left");
        draw(cx);
    }
    assert_eq!(menu(cx).as_deref(), Some("help"));
    cx.simulate_keystrokes("f10");
    draw(cx);
    assert_eq!(menu(cx), None);
}

#[gpui_kit::test]
fn arrows_change_the_settings_tab_and_shortcuts_go_on_working(cx: &mut TestAppContext) {
    let (_, view, cx) = open(cx, json!([]));
    click(cx, "nav-settings");
    draw(cx);
    let tab = |cx: &mut gpui_kit::VisualTestContext| view.read_with(cx, |app, _| app.model.settings_tab.clone());
    let before = tab(cx);
    // Tab goes from part to part until it stands on the row of tabs.
    for _ in 0..80 {
        cx.simulate_keystrokes("tab");
        draw(cx);
        cx.simulate_keystrokes("down");
        draw(cx);
        if tab(cx) != before {
            break;
        }
    }
    let after = tab(cx);
    assert_ne!(before, after);
    cx.simulate_keystrokes("down up");
    draw(cx);
    assert_eq!(tab(cx), after);
    cx.simulate_keystrokes("secondary-n");
    draw(cx);
    view.read_with(cx, |app, _| assert!(!app.model.modal_stack.is_empty()));
}

#[gpui_kit::test]
fn a_failure_leads_to_the_setting_that_helps(cx: &mut TestAppContext) {
    let task = json!([{ "id": "a", "file_name": "film.mp4", "source_url": "https://site.test/film", "state": "failed", "error": "ffmpeg is not installed", "stage_detail": { "failure_code": "ffmpeg" } }]);
    let (_, view, cx) = open(cx, task);
    view.update(cx, |app, cx| {
        app.model.details_sheet_id = Some("a".into());
        cx.notify();
    });
    draw(cx);
    click(cx, "sheet-fix");
    draw(cx);
    draw(cx);
    let list = cx.debug_bounds("settings-scroll-body").expect("Settings is open");
    let row = cx.debug_bounds("settings-wanted").expect("the setting is marked");
    assert!(row.top() >= list.top() && row.bottom() <= list.bottom(), "{row:?} is outside {list:?}");
}

#[gpui_kit::test]
fn tab_reaches_buttons_and_space_presses_them(cx: &mut TestAppContext) {
    let (_, view, cx) = open(cx, json!([]));
    let page = |cx: &mut gpui_kit::VisualTestContext| view.read_with(cx, |app, _| app.model.active_page.clone());
    let mut seen = Vec::new();
    // Each time from the start, because some of the buttons open a dialog.
    for steps in 1..24 {
        view.update_in(cx, |app, window, cx| {
            app.model.modal_stack.clear();
            app.refocus_root(window, cx);
            cx.notify();
        });
        draw(cx);
        for _ in 0..steps {
            cx.simulate_keystrokes("tab");
        }
        cx.simulate_keystrokes("space");
        cx.simulate_event(KeyUpEvent { keystroke: Keystroke::parse("space").unwrap() });
        draw(cx);
        seen.push(page(cx));
    }
    assert!(seen.iter().any(|page| page == "history") && seen.iter().any(|page| page == "routes"), "{seen:?}");
}

#[gpui_kit::test]
fn tab_stays_inside_an_open_dialog(cx: &mut TestAppContext) {
    let (_, view, cx) = open(cx, json!([]));
    view.update(cx, |app, cx| {
        app.model.modal_stack = vec!["About MossDL".into()];
        cx.notify();
    });
    draw(cx);
    // Whatever is pressed belongs to the dialog, so the page behind it never changes.
    for _ in 0..12 {
        cx.simulate_keystrokes("tab");
        draw(cx);
        view.read_with(cx, |app, _| assert_eq!((app.model.active_page.as_str(), app.model.modal_stack.len()), ("downloads", 1)));
    }
    cx.simulate_keystrokes("escape");
    draw(cx);
    view.read_with(cx, |app, _| assert!(app.model.modal_stack.is_empty()));
}
