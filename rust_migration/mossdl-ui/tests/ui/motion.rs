//! Messages and dialogs come and go softly, and stand still when Windows asks for less motion.

use std::time::Duration;

use gpui_kit::{TestAppContext, VisualTestContext};
use serde_json::json;

use super::support::{click, draw, open, press, task};

fn shown(cx: &mut VisualTestContext, selector: &'static str) -> bool {
    draw(cx);
    cx.debug_bounds(selector).is_some()
}

fn wait(cx: &mut VisualTestContext, ms: u64) {
    cx.executor().advance_clock(Duration::from_millis(ms));
    draw(cx);
}

#[gpui_kit::test]
fn a_message_fades_out_and_a_newer_one_stays(cx: &mut TestAppContext) {
    let (_, view, cx) = open(cx, json!([task("a", "paused")]));
    let say = |cx: &mut VisualTestContext| {
        view.update(cx, |app, cx| {
            app.push_toast("Copied");
            cx.notify();
        });
        assert!(shown(cx, "toast-pill"));
    };
    say(cx);
    click(cx, "toast-dismiss");
    assert!(shown(cx, "toast-pill"), "it is still fading");
    wait(cx, 300);
    assert!(!shown(cx, "toast-pill"));

    say(cx);
    click(cx, "toast-dismiss");
    say(cx);
    wait(cx, 300);
    assert!(shown(cx, "toast-pill"), "the newer message went with the old one");
    wait(cx, 4000);
    wait(cx, 300);
    assert!(!shown(cx, "toast-pill"));

    cx.update(|_, cx| cx.set_reduce_motion(true));
    say(cx);
    click(cx, "toast-dismiss");
    assert!(!shown(cx, "toast-pill"), "without motion it goes at once");
}

#[gpui_kit::test]
fn a_dialog_can_be_used_while_it_arrives(cx: &mut TestAppContext) {
    let (_, _, cx) = open(cx, json!([task("a", "paused")]));
    press(cx, "secondary-n");
    assert!(shown(cx, "active-modal"));
    click(cx, "modal-cancel");
    assert!(!shown(cx, "active-modal"));
}
