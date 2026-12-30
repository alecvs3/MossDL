//! The window of the first start.

use gpui_kit::{Entity, TestAppContext, VisualTestContext};
use mossdl_ui::shell_view::MossdlAppView;
use serde_json::{json, Value};
use std::sync::Arc;

use crate::support::{click, draw, open, press, Recorder};

fn first_start(cx: &mut TestAppContext) -> (Arc<Recorder>, Entity<MossdlAppView>, &mut VisualTestContext) {
    let (engine, view, cx) = open(cx, json!([]));
    engine.sections.lock().unwrap().insert("settings".into(), json!({ "general": { "onboardingCompleted": false } }));
    view.update(cx, |app, cx| {
        app.model.settings.set("general", "onboardingCompleted", json!(false)).unwrap();
        app.model.wizard_visible = true;
        cx.notify();
    });
    draw(cx);
    (engine, view, cx)
}

/// The captcha choices that were saved.
fn captcha(engine: &Recorder) -> Vec<Value> {
    let saved = engine.sent().into_iter().filter(|(method, _)| method == "ui_settings_update");
    saved.map(|(_, params)| params["settings"]["captcha"].clone()).filter(|v| !v.is_null()).collect()
}

#[gpui_kit::test]
fn every_step_opens_and_finishing_agrees_to_solving(cx: &mut TestAppContext) {
    let (engine, view, cx) = first_start(cx);
    for (method, answer) in [
        ("clearcote_status", json!({ "supported": true, "installed": false })),
        ("camoufox_status", json!({ "supported": true, "installed": false })),
        ("media_capabilities", json!({ "ffmpeg_available": false })),
        ("media_components", json!({ "running": false })),
    ] {
        engine.answers.lock().unwrap().insert(method, answer);
    }
    assert!(cx.debug_bounds("wiz-folder").is_some() && cx.debug_bounds("wiz-back").is_none());
    click(cx, "wiz-next");
    draw(cx);
    click(cx, "clearcote-install");
    click(cx, "wiz-next");
    draw(cx);
    click(cx, "ffmpeg-install");
    click(cx, "wiz-next");
    click(cx, "theme-card-daylight");
    view.read_with(cx, |app, _| assert_eq!(app.model.theme, "daylight"));
    click(cx, "wiz-next");
    assert!(cx.debug_bounds("wiz-chrome").is_some() && cx.debug_bounds("wiz-next").is_none());
    assert_eq!(captcha(&engine), [] as [Value; 0], "nothing is agreed to before the end");
    let sent = engine.sent();
    assert!(sent.iter().any(|(method, _)| method == "clearcote_install_start"));
    assert!(sent.contains(&("media_components".into(), json!({ "action": "ffmpeg" }))));
    click(cx, "wiz-finish");
    assert_eq!(captcha(&engine), [json!({ "captchaAcknowledged": true, "captchaMaster": true, "captchaAutoSolve": true })]);
    view.read_with(cx, |app, _| assert!(!app.model.wizard_visible && app.model.tour_visible));
}

#[gpui_kit::test]
fn closing_or_switching_off_agrees_to_nothing(cx: &mut TestAppContext) {
    let (engine, view, cx) = first_start(cx);
    press(cx, "escape");
    view.read_with(cx, |app, _| assert!(app.model.wizard_visible, "Escape is no answer"));
    click(cx, "wiz-close");
    assert_eq!(captcha(&engine), [] as [Value; 0]);
    view.update(cx, |app, cx| {
        app.model.tour_visible = false;
        app.model.settings.set("general", "onboardingCompleted", json!(false)).unwrap();
        app.model.wizard_visible = true;
        cx.notify();
    });
    draw(cx);
    click(cx, "wiz-solve");
    click(cx, "wiz-step-extension");
    click(cx, "wiz-finish");
    assert!(!captcha(&engine).iter().any(|c| c["captchaMaster"] == true || c["captchaAutoSolve"] == true));
}
