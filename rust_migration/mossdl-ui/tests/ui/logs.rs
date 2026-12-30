//! The log panel: open it, filter it, and copy without anything private.

use gpui_kit::{px, TestAppContext};
use serde_json::{json, Value};

use crate::support::*;

fn event(id: u64, level: &str, subsystem: &str, message: &str) -> Value {
    json!({ "id": id, "epoch_ms": 1000 + id, "source": "shell", "level": level, "tier": "shell", "subsystem": subsystem, "message": message })
}

fn answer() -> Value {
    json!({ "shell_max_id": 3, "engine_max_id": 0, "events": [
        event(1, "INFO", "shell:boot", "started"),
        event(2, "WARNING", "engine:vpn", "slow tunnel"),
        event(3, "ERROR", "engine:download", "refused https://host.test/private?token=abc"),
    ] })
}

fn copied(cx: &mut gpui_kit::VisualTestContext) -> String {
    cx.update(|_, cx| cx.read_from_clipboard().and_then(|item| item.text())).unwrap_or_default()
}

#[gpui_kit::test]
fn the_panel_opens_filters_and_copies(cx: &mut TestAppContext) {
    let (engine, _, cx) = open(cx, json!([]));
    engine.answers.lock().unwrap().insert("logs_query", answer());
    press(cx, "secondary-`");
    for line in ["log-line-0", "log-line-1", "log-line-2"] {
        assert!(cx.debug_bounds(line).is_some(), "{line}");
    }
    assert!(engine.sent().iter().any(|(method, params)| method == "logs_query" && params["limit"] == 250));
    click(cx, "log-error");
    assert!(cx.debug_bounds("log-line-0").is_some() && cx.debug_bounds("log-line-1").is_none());
    click(cx, "log-copy");
    let text = copied(cx);
    assert!(text.contains("[ERROR] [engine:download] refused [link]") && !text.contains("tunnel") && !text.contains("abc"), "{text}");
    click(cx, "log-all");
    click(cx, "log-cat-routes");
    click(cx, "log-copy");
    assert!(copied(cx).contains("slow tunnel") && !copied(cx).contains("started"));
    click(cx, "log-report");
    assert!(copied(cx).contains("Errors: 1 | Warnings: 1") && !copied(cx).contains("host.test"));
    click(cx, "log-clear");
    assert!(engine.sent().iter().any(|(method, _)| method == "logs_clear"));
    assert!(cx.debug_bounds("log-line-0").is_none());
    press(cx, "secondary-`");
    assert!(cx.debug_bounds("log-console").is_none());
}

#[gpui_kit::test]
fn the_search_box_keeps_its_letters_and_the_shortcut_still_closes(cx: &mut TestAppContext) {
    let (engine, _, cx) = open(cx, json!([]));
    engine.answers.lock().unwrap().insert("logs_query", answer());
    press(cx, "secondary-`");
    click(cx, "log-search");
    cx.simulate_input("tunnel");
    draw(cx);
    assert!(cx.debug_bounds("log-line-0").is_some() && cx.debug_bounds("log-line-1").is_none());
    press(cx, "secondary-`");
    assert!(cx.debug_bounds("log-console").is_none());
    press(cx, "secondary-n");
    assert!(cx.debug_bounds("add-url-submit").is_some(), "shortcuts reach nothing");
}

#[gpui_kit::test]
fn the_edge_changes_the_height_within_limits(cx: &mut TestAppContext) {
    let (_, _, cx) = open(cx, json!([]));
    press(cx, "secondary-`");
    let height = |cx: &mut gpui_kit::VisualTestContext| cx.debug_bounds("log-console").unwrap().size.height;
    let before = height(cx);
    for (by, at_least, at_most) in [(-100.0, before + px(90.0), before + px(110.0)), (380.0, px(150.0), before), (-560.0, before, px(620.0))] {
        let from = cx.debug_bounds("log-edge").unwrap().center();
        let to = gpui_kit::point(from.x, from.y + px(by));
        cx.simulate_mouse_down(from, gpui_kit::MouseButton::Left, Default::default());
        cx.simulate_mouse_move(to, gpui_kit::MouseButton::Left, Default::default());
        cx.simulate_mouse_up(to, gpui_kit::MouseButton::Left, Default::default());
        draw(cx);
        let now = height(cx);
        assert!(now >= at_least && now <= at_most, "{by}: {before} became {now}");
    }
}
