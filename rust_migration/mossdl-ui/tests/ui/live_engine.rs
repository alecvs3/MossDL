//! The window against an engine: clicks become requests, and only the engine's answers change the list.

use gpui_kit::TestAppContext;
use mossdl_ui_model::actions::UiAction;
use serde_json::json;

use crate::support::*;

#[gpui_kit::test]
fn two_downloads_with_the_same_name_stay_apart(cx: &mut TestAppContext) {
    let (engine, view, cx) = open(cx, json!([task("a", "downloading"), task("b", "downloading")]));
    view.read_with(cx, |app, _| assert_eq!(app.model.theme, "graphite", "settings come from the engine"));

    click(cx, "dl-row-1");
    view.read_with(cx, |app, _| assert_eq!(app.model.selection.focused_id.as_deref(), Some("b")));
    click(cx, "tb-pause");
    assert_eq!(engine.sent(), [("pause_task".into(), json!({ "id": "b", "expected_revision": 7 }))]);
    view.read_with(cx, |app, _| assert_eq!(app.model.downloads[1].state, "downloading", "not paused until the engine says so"));

    *engine.tasks.lock().unwrap() = json!([task("a", "downloading"), task("b", "paused")]);
    view.update(cx, |app, cx| app.refresh(cx));
    draw(cx);
    view.read_with(cx, |app, _| {
        assert_eq!(app.model.downloads[1].state, "paused");
        assert_eq!(app.model.downloads[1].speed_bps, 0.0, "a paused download has no speed");
    });
}

#[gpui_kit::test]
fn a_refused_command_is_shown_and_changes_nothing(cx: &mut TestAppContext) {
    let (engine, view, cx) = open(cx, json!([task("a", "downloading")]));
    *engine.refuse.lock().unwrap() = Some("the file is in use");
    click(cx, "dl-row-0");
    cx.simulate_keystrokes("delete");
    draw(cx);
    view.update_in(cx, |app, window, cx| app.dispatch_with_window(UiAction::PressEscape, Some(window), cx));
    draw(cx);
    assert!(engine.sent().is_empty(), "Escape must not delete");
    click(cx, "tb-stop");
    view.read_with(cx, |app, _| {
        assert_eq!(app.model.toasts, ["the file is in use"]);
        assert_eq!(app.model.downloads.len(), 1);
        assert_eq!(app.model.downloads[0].state, "downloading");
    });
}

#[gpui_kit::test]
fn a_refused_setting_returns_to_the_engine_value(cx: &mut TestAppContext) {
    let (engine, view, cx) = open(cx, json!([]));
    *engine.refuse.lock().unwrap() = Some("disk full");
    view.update(cx, |app, cx| {
        app.dispatch(UiAction::SetTheme("indigo".into()), cx);
    });
    draw(cx);
    let patch = json!({ "settings": { "appearance": { "themeName": "indigo" } } });
    assert_eq!(engine.sent(), [("ui_settings_update".into(), patch)]);
    view.read_with(cx, |app, _| {
        assert_eq!(app.model.theme, "graphite");
        assert_eq!(app.model.toasts, ["Couldn't save: disk full"]);
    });
}

#[gpui_kit::test]
fn news_from_the_engine_is_told_once_and_confirmed(cx: &mut TestAppContext) {
    let (engine, view, cx) = open(cx, json!([task("a", "downloading")]));
    engine.answers.lock().unwrap().insert("list_events", json!([
        { "id": 7, "event_type": "CnlBatchReceived", "payload": { "count": 3 }, "published_at": null },
        { "id": 8, "event_type": "TaskQueued", "payload": {}, "published_at": null },
    ]));
    view.update(cx, |app, cx| app.refresh(cx));
    draw(cx);
    view.read_with(cx, |app, _| assert_eq!(app.model.toasts, ["Click'N'Load links captured: 3"]));
    assert_eq!(engine.sent()[0], ("ack_event".into(), json!({ "event_ids": [7, 8] })));
    view.read_with(cx, |app, _| assert_eq!(app.model.active_page, "explore", "the first links open their page"));

    view.update(cx, |app, cx| app.dispatch(UiAction::Navigate("downloads".into()), cx));
    engine.answers.lock().unwrap().insert("list_events", json!([
        { "id": 9, "event_type": "CnlBatchReceived", "payload": { "count": 1 }, "published_at": null },
    ]));
    view.update(cx, |app, cx| app.refresh(cx));
    draw(cx);
    view.read_with(cx, |app, _| assert_eq!(app.model.active_page, "downloads", "more links at once leave the user alone"));

    engine.answers.lock().unwrap().insert("list_events", json!([]));
    view.update(cx, |app, cx| app.refresh(cx));
    draw(cx);
    let asked = engine.calls.lock().unwrap().iter().filter(|(m, _)| m == "list_events").last().unwrap().1.clone();
    assert_eq!(asked["after_id"], 9, "it goes on after the last one");
    click(cx, "toast-action-0");
    view.read_with(cx, |app, _| assert_eq!(app.model.active_page, "explore"));
}
