//! The tours: their steps, the sample downloads, and that nothing of them stays.

use gpui_kit::{Entity, TestAppContext, VisualTestContext};
use mossdl_ui::shell_view::MossdlAppView;
use mossdl_ui::tour::TourId;
use serde_json::{json, Value};

use crate::support::{click, draw, open, Recorder};

fn session() -> Value {
    json!({ "demo_dir": "D:/tutorial-demo", "explore_url": "http://127.0.0.1:1/showcase", "multipart_urls": ["http://127.0.0.1:1/a", "http://127.0.0.1:1/b"] })
}

fn sent(engine: &Recorder, method: &str) -> Vec<Value> {
    engine.sent().into_iter().filter(|(name, _)| name == method).map(|(_, params)| params).collect()
}

fn at(view: &Entity<MossdlAppView>, cx: &mut VisualTestContext) -> (TourId, &'static str, String) {
    view.read_with(cx, |app, _| (app.tour_ui.tour, app.tour_ui.step().id, app.model.active_page.clone()))
}

#[gpui_kit::test]
fn the_quickstart_runs_its_samples_and_clears_them(cx: &mut TestAppContext) {
    let (engine, view, cx) = open(cx, json!([]));
    for method in ["tutorial_demo_start", "tutorial_demo_status"] {
        engine.answers.lock().unwrap().insert(method, session());
    }
    click(cx, "menu-help");
    click(cx, "mi-help-tutorial");
    draw(cx);
    assert_eq!(at(&view, cx).1, "welcome");
    click(cx, "tour-next");
    draw(cx);
    let added: Vec<Value> = sent(&engine, "add_task").iter().map(|p| json!([p["url"], p["destination"]])).collect();
    assert_eq!(added, [json!(["http://127.0.0.1:1/a", "D:/tutorial-demo"]), json!(["http://127.0.0.1:1/b", "D:/tutorial-demo"])]);
    cx.simulate_keystrokes("right right");
    draw(cx);
    assert_eq!(at(&view, cx), (TourId::Quickstart, "explore", "explore".into()));
    cx.simulate_keystrokes("left");
    draw(cx);
    assert_eq!(at(&view, cx).1, "toolbar");

    *engine.tasks.lock().unwrap() = json!([
        { "id": "sample", "destination": "D:/tutorial-demo", "state": "downloading" },
        { "id": "mine", "destination": "D:/Downloads", "state": "downloading" },
    ]);
    cx.simulate_keystrokes("escape");
    draw(cx);
    view.read_with(cx, |app, _| assert!(!app.model.tour_visible));
    assert_eq!(sent(&engine, "delete_task"), [json!({ "ids": ["sample"], "delete_files": true })], "only the samples");
    assert_eq!(sent(&engine, "tutorial_demo_stop").len(), 1);
    assert!(sent(&engine, "ui_settings_update").iter().any(|p| p["settings"]["general"]["tutorialCompleted"] == true));
}

#[gpui_kit::test]
fn the_end_of_the_first_tour_leads_to_the_second(cx: &mut TestAppContext) {
    let (engine, view, cx) = open(cx, json!([]));
    view.update(cx, |app, cx| {
        app.model.tour_visible = true;
        cx.notify();
    });
    draw(cx);
    for _ in 0..4 {
        click(cx, "tour-next");
        draw(cx);
    }
    click(cx, "tour-advanced");
    draw(cx);
    assert_eq!(at(&view, cx), (TourId::Advanced, "routes", "routes".into()));
    let (stops, before) = (sent(&engine, "tutorial_demo_stop").len(), sent(&engine, "tutorial_demo_start").len());
    assert_eq!(stops, 1, "the first tour's server is stopped");
    for _ in 0..3 {
        click(cx, "tour-next");
        draw(cx);
    }
    view.read_with(cx, |app, _| assert!(!app.model.tour_visible));
    assert_eq!(sent(&engine, "tutorial_demo_start").len(), before, "the second tour has no samples");
}

#[gpui_kit::test]
fn a_finished_tour_can_be_taken_again(cx: &mut TestAppContext) {
    let (engine, view, cx) = open(cx, json!([]));
    engine.sections.lock().unwrap().insert("general".into(), json!({ "tutorialCompleted": true, "onboardingCompleted": true }));
    view.update(cx, |app, cx| app.refresh(cx));
    draw(cx);
    view.update(cx, |app, cx| {
        app.model.tour_visible = true;
        cx.notify();
    });
    draw(cx);
    // The next look at the settings must not close it.
    view.update(cx, |app, cx| app.refresh(cx));
    draw(cx);
    view.read_with(cx, |app, _| assert!(app.model.tour_visible));
}
