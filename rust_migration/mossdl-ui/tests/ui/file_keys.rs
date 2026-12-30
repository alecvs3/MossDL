//! Keys for files, as in Explorer: they act on what is ticked, or else on the row with the focus.

use gpui_kit::{Entity, TestAppContext, VisualTestContext};
use mossdl_ui::shell_view::MossdlAppView;
use serde_json::{json, Value};

use super::downloads::{part, with};
use super::support::{click, draw, open, press, task};

fn typed(cx: &mut VisualTestContext, text: &str) {
    cx.simulate_input(text);
    draw(cx);
    press(cx, "enter");
}

fn renamed(id: &str, name: &str) -> (String, Value) {
    ("set_task_options".into(), json!({ "id": id, "display_name": name }))
}

fn copied(cx: &mut VisualTestContext) -> String {
    cx.read_from_clipboard().and_then(|item| item.text()).unwrap_or_default()
}

#[gpui_kit::test]
fn f2_marks_the_name_without_its_extension(cx: &mut TestAppContext) {
    let (engine, _, cx) = open(cx, json!([task("a", "paused")]));
    click(cx, "dl-row-0");
    press(cx, "f2");
    typed(cx, "new");
    assert_eq!(engine.sent(), [renamed("a", "new.zip")]);
}

#[gpui_kit::test]
fn f2_works_on_a_row_that_is_only_ticked(cx: &mut TestAppContext) {
    let (engine, view, cx) = open(cx, json!([task("a", "paused"), task("b", "paused")]));
    click(cx, "select-row-b");
    view.update(cx, |app, _| app.model.selection.focused_id = None);
    press(cx, "f2");
    typed(cx, "new");
    assert_eq!(engine.sent(), [renamed("b", "new.zip")]);
}

#[gpui_kit::test]
fn f2_on_a_closed_package_opens_it_and_renames_its_first_part(cx: &mut TestAppContext) {
    let (engine, _, cx) = open(cx, json!([part("p1", 1, "paused"), part("p2", 2, "paused")]));
    press(cx, "down");
    assert!(cx.debug_bounds("dl-row-1").is_none(), "closed at first");
    press(cx, "f2");
    assert!(cx.debug_bounds("dl-row-1").is_some());
    typed(cx, "new");
    assert_eq!(engine.sent(), [renamed("p1", "new.zip")]);
}

#[gpui_kit::test]
fn keys_in_the_name_box_edit_text_and_leave_the_download_alone(cx: &mut TestAppContext) {
    let (engine, view, cx) = open(cx, json!([task("a", "paused")]));
    click(cx, "dl-row-0");
    press(cx, "f2");
    press(cx, "delete");
    press(cx, "f5");
    press(cx, "secondary-r");
    view.read_with(cx, |app, _| assert!(app.model.modal_stack.is_empty()));
    press(cx, "escape");
    assert_eq!(engine.sent(), []);
}

#[gpui_kit::test]
fn copying_pausing_and_retrying_act_on_everything_ticked(cx: &mut TestAppContext) {
    let (engine, _, cx) = open(cx, json!([task("a", "downloading"), task("b", "downloading"), task("c", "downloading")]));
    click(cx, "select-row-a");
    click(cx, "select-row-c");
    press(cx, "secondary-c");
    assert_eq!(copied(cx).lines().count(), 2);
    press(cx, "secondary-p");
    let paused = |id| ("pause_task".to_string(), json!({ "id": id, "expected_revision": 7 }));
    assert_eq!(engine.sent(), [paused("a"), paused("c")]);
}

#[gpui_kit::test]
fn f5_retries_and_nothing_happens_without_a_row(cx: &mut TestAppContext) {
    let (engine, _, cx) = open(cx, json!([task("a", "failed")]));
    for key in ["f2", "f5", "secondary-c", "secondary-p", "secondary-r", "secondary-enter", "alt-enter", "secondary-shift-up", "shift-f10"] {
        press(cx, key);
    }
    assert_eq!(engine.sent(), [], "no row has the focus yet");
    press(cx, "down f5");
    assert_eq!(engine.sent(), [("retry_task".into(), json!({ "id": "a", "expected_revision": 7 }))]);
}

#[gpui_kit::test]
fn the_path_of_a_finished_file_is_copied(cx: &mut TestAppContext) {
    let done = with(task("a", "completed"), json!({ "destination": "C:\\Files" }));
    let (_, _, cx) = open(cx, json!([done]));
    press(cx, "down secondary-shift-c");
    let path = copied(cx);
    assert!(path.starts_with("C:\\Files"), "{path}");
}

#[gpui_kit::test]
fn details_menu_and_delete_open_from_the_keyboard(cx: &mut TestAppContext) {
    let (engine, view, cx) = open(cx, json!([task("a", "paused")]));
    let menu = |view: &Entity<MossdlAppView>, cx: &mut VisualTestContext| view.read_with(cx, |app, _| app.model.context_menu_open);
    press(cx, "down alt-enter");
    assert!(cx.debug_bounds("details-sheet").is_some());
    press(cx, "escape");
    for key in ["shift-f10", "menu"] {
        press(cx, key);
        assert!(menu(&view, cx), "{key}");
        assert!(cx.debug_bounds("context-menu").is_some());
        press(cx, "escape");
        assert!(!menu(&view, cx), "Escape closes it again");
    }
    press(cx, "shift-delete");
    view.read_with(cx, |app, _| assert!(!app.model.modal_stack.is_empty(), "it asks first, as Delete does"));
    assert_eq!(engine.sent(), []);
}

#[gpui_kit::test]
fn the_list_above_the_bar_opens_and_closes_with_the_same_button(cx: &mut TestAppContext) {
    let (_, _, cx) = open(cx, json!([task("a", "downloading"), task("b", "downloading")]));
    let shown = |cx: &mut VisualTestContext| {
        draw(cx);
        cx.debug_bounds("dock-list").is_some()
    };
    click(cx, "dock-title");
    assert!(shown(cx));
    click(cx, "dock-title");
    assert!(!shown(cx), "a second click closes it");
    click(cx, "dock-title");
    press(cx, "escape");
    assert!(!shown(cx), "Escape closes it");
    click(cx, "dock-title");
    click(cx, "dock-pick-a");
    assert!(!shown(cx));
}

#[gpui_kit::test]
fn a_download_on_its_way_says_so_and_can_be_stopped(cx: &mut TestAppContext) {
    let mut moving = task("a", "paused");
    moving["stage"] = "moving".into();
    moving["stage_detail"] = json!({ "done": 34, "total": 100, "to": "D:\\Films" });
    let (engine, view, cx) = open(cx, json!([moving, task("b", "paused")]));
    view.read_with(cx, |app, _| {
        let of = |id: &str| app.model.downloads.iter().find(|d| d.id == id).unwrap().bucket_order();
        assert_eq!((of("a"), of("b")), (0, 2), "it keeps its place among the running ones");
    });
    click(cx, "dl-row-0");
    press(cx, "shift-f10");
    click(cx, "ctx-stopmoving");
    assert_eq!(engine.sent(), [("cancel_move".to_string(), json!({ "id": "a" }))]);
}
