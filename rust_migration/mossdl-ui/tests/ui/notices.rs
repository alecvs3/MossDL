//! A click on a Windows notification leads to its download.

use gpui_kit::{AppContext as _, SystemNotificationResponse, TestAppContext};
use mossdl_ui_model::actions::UiAction;
use serde_json::json;

use crate::support::*;

#[gpui_kit::test]
fn a_click_shows_the_download(cx: &mut TestAppContext) {
    let (_, view, cx) = open(cx, json!([task("a", "completed"), task("b", "failed")]));
    let (clicked, clicks) = async_channel::unbounded();
    let handle = cx.update(|window, _| window.window_handle());
    view.update(cx, |view, cx| {
        view.dispatch(UiAction::Navigate("history".into()), cx);
        view.follow_notices(clicks, false, handle, cx);
    });
    draw(cx);
    clicked.try_send(SystemNotificationResponse { tag: "b".into(), action_id: None }).unwrap();
    draw(cx);
    cx.read_entity(&view, |view, _| {
        assert_eq!(view.model.active_page, "downloads");
        assert_eq!(view.model.selection.selected_ids, ["b"]);
    });
    // One about several downloads, or about one that is gone, keeps what is chosen.
    clicked.try_send(SystemNotificationResponse { tag: "several-false".into(), action_id: None }).unwrap();
    draw(cx);
    cx.read_entity(&view, |view, _| assert_eq!(view.model.selection.selected_ids, ["b"]));
}
