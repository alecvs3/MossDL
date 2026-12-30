//! The tray menu, keeping the computer awake, and links the browser extension sent.

use gpui_kit::{TestAppContext, VisualTestContext};
use serde_json::{json, Value};

use crate::support::*;

fn shown(cx: &mut VisualTestContext, selector: &'static str) -> bool {
    cx.debug_bounds(selector).is_some()
}

fn methods(engine: &Recorder) -> Vec<String> {
    engine.sent().into_iter().map(|(method, _)| method).filter(|m| m != "capture_review_list").collect()
}

#[gpui_kit::test]
fn the_tray_menu_runs_the_usual_commands(cx: &mut TestAppContext) {
    let (engine, view, cx) = open(cx, json!([task("a", "downloading")]));
    let (clicked, clicks) = async_channel::unbounded();
    cx.update(|window, cx| {
        let handle = window.window_handle();
        view.update(cx, |app, cx| app.follow_tray(None, clicks, handle, cx));
    });
    for command in ["pause-all", "resume-all", "go-history"] {
        clicked.try_send(command.to_string()).unwrap();
        draw(cx);
    }
    assert_eq!(methods(&engine)[..2], ["tasks_pause_all", "tasks_resume_all"]);
    view.read_with(cx, |app, _| assert_eq!((app.model.active_page.as_str(), &app.model.toasts), ("history", &vec![])));
    clicked.try_send("add-url".into()).unwrap();
    draw(cx);
    view.read_with(cx, |app, _| assert_eq!(app.model.modal_stack, ["Add URL"]));
    assert!(view.update(cx, |app, cx| app.may_close(cx)), "without an icon nothing could bring the window back");
}

#[gpui_kit::test]
fn the_computer_stays_awake_only_while_something_runs(cx: &mut TestAppContext) {
    let (engine, view, cx) = open(cx, json!([task("a", "downloading")]));
    view.read_with(cx, |app, _| assert!(app.keep_awake.is_active()));
    *engine.tasks.lock().unwrap() = json!([task("a", "paused"), task("b", "queued")]);
    view.update(cx, |app, cx| app.refresh(cx));
    draw(cx);
    view.read_with(cx, |app, _| assert!(!app.keep_awake.is_active()));
}

fn batch(id: &str, names: &[&str]) -> Value {
    let links: Vec<Value> = names
        .iter()
        .map(|name| json!({ "candidate_id": format!("c-{name}"), "url": format!("https://cdn.test/{name}"), "filename": name, "size": 5000, "referrer": "https://site.test/p", "headers": { "Accept": "*/*" } }))
        .collect();
    json!({ "batch_id": id, "page_url": "https://site.test/p", "page_origin": "https://site.test", "session_ref": "s", "state": "pending", "candidates": links, "created_at": 1.0 })
}

/// The engine reports that the extension sent `batches`.
fn arrive(engine: &Recorder, view: &gpui_kit::Entity<mossdl_ui::shell_view::MossdlAppView>, cx: &mut VisualTestContext, batches: Value) {
    engine.answers.lock().unwrap().insert("capture_review_list", json!({ "batches": batches }));
    engine.answers.lock().unwrap().insert("list_events", json!([{ "id": 7, "event_type": "CaptureBatchReceived", "payload": { "candidate_count": 1 }, "published_at": null }]));
    view.update(cx, |app, cx| app.refresh(cx));
    draw(cx);
    draw(cx);
}

#[gpui_kit::test]
fn a_cancelled_capture_is_dismissed_and_the_older_one_waits_in_the_banner(cx: &mut TestAppContext) {
    let (engine, view, cx) = open(cx, json!([]));
    arrive(&engine, &view, cx, json!([batch("b2", &["film.mkv"]), batch("b1", &["film.mkv"]), batch("b0", &["other.mkv"])]));
    view.read_with(cx, |app, _| assert_eq!(app.model.modal_stack, ["Add URL"]));
    engine.answers.lock().unwrap().insert("capture_review_list", json!({ "batches": [batch("b0", &["other.mkv"])] }));
    press(cx, "escape");
    draw(cx);
    draw(cx);
    view.read_with(cx, |app, _| assert!(app.model.modal_stack.is_empty(), "the next capture must not open by itself"));
    assert!(engine.sent().contains(&("capture_dismiss".into(), json!({ "batch_ids": ["b2", "b1"] }))));
    assert!(shown(cx, "capture-banner"));

    // The same link again is a new capture, and is offered again.
    arrive(&engine, &view, cx, json!([batch("b3", &["film.mkv"]), batch("b0", &["other.mkv"])]));
    view.read_with(cx, |app, _| assert_eq!(app.model.modal_stack, ["Add URL"]));
}

#[gpui_kit::test]
fn a_capture_with_several_links_stays_when_its_window_is_cancelled(cx: &mut TestAppContext) {
    let (engine, view, cx) = open(cx, json!([]));
    arrive(&engine, &view, cx, json!([batch("b1", &["a.zip", "b.zip"])]));
    click(cx, "capture-review");
    draw(cx);
    press(cx, "escape");
    draw(cx);
    assert!(shown(cx, "capture-banner"));
    assert!(engine.sent().iter().all(|(method, _)| method != "capture_dismiss"));
}

#[gpui_kit::test]
fn one_captured_link_is_offered_and_keeps_its_page(cx: &mut TestAppContext) {
    let (engine, view, cx) = open(cx, json!([]));
    arrive(&engine, &view, cx, json!([batch("b1", &["film.mkv"])]));
    view.read_with(cx, |app, _| assert_eq!(app.model.modal_stack, ["Add URL"]));
    click(cx, "add-url-submit");
    draw(cx);
    let sent = engine.sent().into_iter().find(|(method, _)| method == "add_task").expect("added").1;
    assert_eq!((&sent["url"], &sent["capture_batch_id"], &sent["referrer"]), (&json!("https://cdn.test/film.mkv"), &json!("b1"), &json!("https://site.test/p")));
    assert_eq!(sent["browser_context"]["page_url"], "https://site.test/p");
    assert_eq!(sent["browser_context"]["candidate_id"], "c-film.mkv");
    assert_eq!(sent["request_headers"], json!({ "Accept": "*/*" }));
    view.read_with(cx, |app, _| assert!(app.model.modal_stack.is_empty()));
    assert!(engine.sent().iter().all(|(method, _)| method != "capture_dismiss"), "it would hide that the link was imported");
}

#[gpui_kit::test]
fn several_captured_links_wait_in_the_banner(cx: &mut TestAppContext) {
    let (engine, view, cx) = open(cx, json!([]));
    arrive(&engine, &view, cx, json!([batch("b1", &["a.zip", "b.zip"])]));
    view.read_with(cx, |app, _| {
        assert!(app.model.modal_stack.is_empty());
        assert_eq!(app.model.sidebar_badges["explore"], 1);
    });
    engine.answers.lock().unwrap().insert("capture_review_list", json!({ "batches": [] }));
    click(cx, "capture-dismiss");
    draw(cx);
    assert!(engine.sent().contains(&("capture_dismiss".into(), json!({ "batch_ids": ["b1"] }))));
    assert!(!shown(cx, "capture-banner"));
}
