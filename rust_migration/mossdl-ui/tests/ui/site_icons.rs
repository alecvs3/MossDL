//! The engine's site icons beside the downloads.

use std::time::Duration;

use gpui_kit::{TestAppContext, VisualTestContext};
use mossdl_ui::site_icons::pictures_in_memory;
use serde_json::{json, Value};

use super::support::{click, draw, open, task};

/// One blue pixel.
const DOT: &str = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPj/HwADBwIAMCbHYQAAAABJRU5ErkJggg==";

fn from(host: &str, id: &str) -> Value {
    let mut item = task(id, "paused");
    item["source_url"] = json!(format!("https://{host}/{id}.zip"));
    item
}

fn settle(cx: &mut VisualTestContext) {
    for _ in 0..3 {
        cx.executor().advance_clock(Duration::from_millis(40));
        draw(cx);
    }
}

#[gpui_kit::test]
fn icons_are_asked_for_once_together_and_freed_when_out_of_sight(cx: &mut TestAppContext) {
    let tasks = json!([from("one.example", "a"), from("www.one.example", "b"), from("two.example", "c"), from("127.0.0.1:80", "d")]);
    let (engine, _, cx) = open(cx, tasks);
    engine.answers.lock().unwrap().insert("favicons_get", json!({ "icons": { "one.example": DOT, "two.example": null }, "pending": [] }));
    settle(cx);
    let asked = || engine.sent().into_iter().filter(|(method, _)| method == "favicons_get").map(|(_, params)| params).collect::<Vec<_>>();
    assert_eq!(asked(), [json!({ "hosts": ["one.example", "two.example"] })]);
    assert_eq!(cx.update(|_, cx| pictures_in_memory(cx)), ["one.example"]);
    click(cx, "nav-settings");
    settle(cx);
    assert!(cx.update(|_, cx| pictures_in_memory(cx)).is_empty(), "nobody sees it");
    click(cx, "nav-downloads");
    settle(cx);
    assert_eq!(cx.update(|_, cx| pictures_in_memory(cx)), ["one.example"]);
    assert_eq!(asked().len(), 1, "the answer is remembered");
}
