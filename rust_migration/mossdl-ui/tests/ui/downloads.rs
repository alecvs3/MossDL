//! The Downloads page: rows, menu, keys, packages and details.

use gpui_kit::{point, px, Modifiers, TestAppContext, VisualTestContext};
use serde_json::{json, Value};

use crate::support::*;

pub(crate) fn with(mut task: Value, extra: Value) -> Value {
    task.as_object_mut().unwrap().extend(extra.as_object().unwrap().clone());
    task
}

pub(crate) fn part(id: &str, number: u32, state: &str) -> Value {
    with(task(id, state), json!({ "package_key": "pkg:film", "package_part_number": number, "package_part_count": null }))
}

#[gpui_kit::test]
fn the_menu_acts_on_the_row_or_on_the_whole_selection(cx: &mut TestAppContext) {
    let (engine, view, cx) = open(cx, json!([task("a", "downloading"), task("b", "downloading"), task("c", "downloading")]));
    right_click(cx, "dl-row-2");
    click(cx, "ctx-pause");
    assert_eq!(engine.sent(), [("pause_task".into(), json!({ "id": "c", "expected_revision": 7 }))]);

    engine.calls.lock().unwrap().clear();
    click(cx, "select-row-a");
    click(cx, "select-row-b");
    assert!(cx.debug_bounds("selection-bar").is_some());
    right_click(cx, "dl-row-0");
    click(cx, "ctx-pause");
    let ids: Vec<Value> = engine.sent().into_iter().map(|(_, params)| params["id"].clone()).collect();
    assert_eq!(ids, ["a", "b"]);
    view.read_with(cx, |app, _| assert!(!app.model.context_menu_open));
}

#[gpui_kit::test]
fn a_click_beside_the_menu_only_closes_it(cx: &mut TestAppContext) {
    let (engine, view, cx) = open(cx, json!([task("a", "downloading")]));
    right_click(cx, "dl-row-0");
    assert!(cx.debug_bounds("context-menu").is_some());
    cx.simulate_click(point(px(700.0), px(600.0)), Modifiers::default());
    draw(cx);
    assert!(cx.debug_bounds("context-menu").is_none());
    view.read_with(cx, |app, _| assert!(!app.model.context_menu_open));
    assert!(engine.sent().is_empty());
}

#[gpui_kit::test]
fn remove_deletes_only_what_was_asked(cx: &mut TestAppContext) {
    let (engine, _, cx) = open(cx, json!([task("a", "paused"), task("b", "paused"), task("c", "paused")]));
    click(cx, "select-row-a");
    right_click(cx, "dl-row-2");
    click(cx, "ctx-remove");
    assert!(engine.sent().is_empty(), "the dialog asks first");
    click(cx, "del-files");
    click(cx, "del-confirm");
    let sent = engine.sent();
    assert_eq!((sent[0].0.as_str(), &sent[0].1["ids"], &sent[0].1["delete_files"]), ("delete_task", &json!(["c"]), &json!(false)));
}

#[gpui_kit::test]
fn arrows_move_and_shift_extends(cx: &mut TestAppContext) {
    let tasks: Vec<Value> = (0..400).map(|n| task(&format!("t{n}"), "queued")).collect();
    let (engine, view, cx) = open(cx, json!(tasks));
    assert!(cx.debug_bounds("dl-row-399").is_none(), "rows out of sight are not built");
    press(cx, "down down");
    view.read_with(cx, |app, _| assert_eq!(app.model.selection.focused_id.as_deref(), Some("t1")));
    press(cx, "shift-down shift-down");
    view.read_with(cx, |app, _| assert_eq!(app.model.selection.selected_ids, ["t1", "t2", "t3"]));
    press(cx, "end");
    view.read_with(cx, |app, _| assert_eq!(app.model.selection.focused_id.as_deref(), Some("t399")));
    draw(cx);
    assert!(cx.debug_bounds("dl-row-399").is_some(), "the list scrolls to the focused row");
    assert!(engine.sent().is_empty());
}

#[gpui_kit::test]
fn renaming_sends_the_new_name_and_escape_does_not(cx: &mut TestAppContext) {
    let (engine, view, cx) = open(cx, json!([task("a", "paused")]));
    click(cx, "dl-row-0");
    press(cx, "f2");
    press(cx, "escape");
    assert!(engine.sent().is_empty());
    press(cx, "f2");
    press(cx, "secondary-a");
    cx.simulate_input("new.zip");
    draw(cx);
    press(cx, "enter");
    let wanted = json!({ "id": "a", "display_name": "new.zip" });
    assert_eq!(engine.sent(), [("set_task_options".into(), wanted)]);
    view.read_with(cx, |app, _| assert_eq!(app.model.downloads[0].name, "same.zip", "unchanged until the engine says so"));
}

#[gpui_kit::test]
fn a_package_shows_its_failure_and_acts_on_all_parts(cx: &mut TestAppContext) {
    let tasks = json!([part("p1", 1, "completed"), part("p2", 2, "failed"), part("p3", 3, "completed")]);
    let (engine, view, cx) = open(cx, tasks);
    assert!(cx.debug_bounds("bucket-4").is_some() && cx.debug_bounds("bucket-3").is_none(), "listed as failed");
    right_click(cx, "dl-row-0");
    click(cx, "ctx-retry");
    assert_eq!(engine.sent(), [("retry_task".into(), json!({ "id": "p2", "expected_revision": 7 }))]);
    click(cx, "dl-row-0");
    assert!(cx.debug_bounds("dl-row-3").is_some(), "opens to its three parts");
    assert!(cx.debug_bounds("bucket-3").is_none(), "finished parts stay in their package");
    click(cx, "dl-row-0");
    press(cx, "secondary-a");
    view.read_with(cx, |app, _| assert_eq!(app.model.selection.selected_ids.len(), 3, "a closed package is selected whole"));
}

#[gpui_kit::test]
fn arrow_keys_stop_on_packages_and_fold_them(cx: &mut TestAppContext) {
    let tasks = json!([task("z", "downloading"), part("p1", 1, "paused"), part("p2", 2, "paused"), task("y", "completed")]);
    let (engine, view, cx) = open(cx, tasks);
    let state = |cx: &mut VisualTestContext| {
        view.read_with(cx, |app, _| {
            let mut ids: Vec<_> = app.model.selection.selected_ids.iter().cloned().collect();
            ids.sort();
            (app.model.selection.focused_id.clone().unwrap_or_default(), ids.join(" "))
        })
    };
    let is = |focus: &str, selected: &str| (focus.to_string(), selected.to_string());
    press(cx, "down down");
    assert_eq!(state(cx), is("p1", "p1 p2"), "a closed package is one stop and selected whole");
    press(cx, "right");
    assert!(cx.debug_bounds("dl-row-4").is_some(), "Right opens it");
    press(cx, "right");
    assert_eq!(state(cx), is("p1", ""), "Right again goes to the first part");
    press(cx, "down down");
    assert_eq!(state(cx).0, "y", "past the parts");
    press(cx, "up left");
    assert_eq!(state(cx), is("p1", "p1 p2"), "Left on a part goes to its package");
    press(cx, "left");
    assert!(cx.debug_bounds("dl-row-4").is_none(), "Left closes it");
    press(cx, "enter");
    assert!(cx.debug_bounds("dl-row-4").is_some(), "Enter opens and closes too");
    press(cx, "enter up");
    assert_eq!(state(cx), is("z", ""));
    press(cx, "shift-down");
    assert_eq!(state(cx).1, "p1 p2 z", "a growing selection takes the whole closed package");
    press(cx, "shift-down");
    assert_eq!(state(cx).1, "p1 p2 y z");
    assert_eq!(engine.sent(), [], "looking around changes nothing");
}

#[gpui_kit::test]
fn details_explain_a_failure_and_offer_what_helps(cx: &mut TestAppContext) {
    let gone = with(task("a", "failed"), json!({ "stage_detail": { "failure_code": "removed" }, "error": "HTTP 404" }));
    let login = with(task("b", "failed"), json!({ "stage_detail": { "failure_code": "login" }, "error": "HTTP 403" }));
    let (_, view, cx) = open(cx, json!([gone, login]));
    click(cx, "dl-row-0");
    click(cx, "dl-row-0");
    assert!(cx.debug_bounds("details-sheet").is_some());
    assert!(cx.debug_bounds("sheet-retry").is_none(), "retrying cannot bring a deleted file back");
    click(cx, "sheet-close");
    assert!(cx.debug_bounds("details-sheet").is_none());
    press(cx, "down enter");
    assert!(cx.debug_bounds("sheet-retry").is_some());
    click(cx, "sheet-fix");
    view.read_with(cx, |app, _| assert_eq!((app.model.active_page.as_str(), app.model.settings_tab.as_str()), ("settings", "accounts")));
}

#[gpui_kit::test]
fn a_used_up_limit_can_go_on_from_another_address(cx: &mut TestAppContext) {
    let limit = |id, scope| with(task(id, "needs_user"), json!({ "user_action": "quota", "user_challenge": { "scope": scope }, "error": "Wait 2 hours" }));
    let (engine, view, cx) = open(cx, json!([limit("a", "ip"), limit("b", "account")]));
    click(cx, "dl-row-0");
    click(cx, "dl-row-0");
    for (answer, said) in [
        (json!({ "route": null }), "No other working connection is available"),
        (json!({ "route": { "id": "r", "region": "Oslo" }, "ip_changed": true, "new_ip": "9.9.9.9" }), "Switched to Oslo \u{b7} 9.9.9.9. Trying the download again."),
    ] {
        engine.answers.lock().unwrap().insert("route_next_healthy", answer);
        click(cx, "sheet-new-ip");
        draw(cx);
        view.read_with(cx, |app, _| assert_eq!(app.model.toasts.last().map(String::as_str), Some(said)));
    }
    assert_eq!(engine.sent(), [("route_next_healthy".into(), json!({ "task_id": "a" })), ("route_next_healthy".into(), json!({ "task_id": "a" }))]);
    click(cx, "sheet-close");
    press(cx, "down enter");
    assert!(cx.debug_bounds("sheet-new-ip").is_none(), "another address does not change an account's limit");
    click(cx, "sheet-connections");
    view.read_with(cx, |app, _| assert_eq!(app.model.active_page, "routes"));
}

#[gpui_kit::test]
fn verifying_asks_the_engine_for_the_finished_file(cx: &mut TestAppContext) {
    let (engine, _, cx) = open(cx, json!([task("a", "completed")]));
    engine.answers.lock().unwrap().insert("verify_download", json!({ "state": "verified", "observed_checksum": "abc" }));
    click(cx, "dl-row-0");
    click(cx, "dl-row-0");
    click(cx, "sheet-verify");
    let sent = engine.sent();
    assert_eq!(sent.len(), 1);
    assert_eq!((sent[0].0.as_str(), &sent[0].1["path"]), ("verify_download", &json!("D:/Downloads/same.zip")));
}

#[gpui_kit::test]
fn a_waiting_captcha_can_be_solved_from_here(cx: &mut TestAppContext) {
    let (engine, view, cx) = open(cx, json!([task("a", "needs_user")]));
    assert!(cx.debug_bounds("banner-solve").is_none());
    let busy = json!({ "id": "c1", "captcha_type": "turnstile", "params": { "coordinator_state": "clearcote_active" } });
    let open_one = json!({ "id": "c2", "captcha_type": "turnstile" });
    engine.sections.lock().unwrap().insert("captcha_pending".into(), json!([busy, open_one]));
    view.update(cx, |app, cx| app.refresh(cx));
    draw(cx);
    click(cx, "banner-solve");
    assert_eq!(engine.sent(), [("captcha_solve".into(), json!({ "challenge_id": "c2", "solver_id": "clearcote" }))]);
}

#[gpui_kit::test]
fn a_download_its_host_stopped_can_go_on_elsewhere(cx: &mut TestAppContext) {
    let page = "https://host.test/album";
    let mut stopped = task("a", "needs_user");
    stopped["user_action"] = json!("browser_handoff");
    stopped["user_challenge"] = json!({ "other_hosts": ["one.test", "two.test"], "can_show_page": true, "url": page });
    let mut twin = task("b", "paused");
    twin["source_url"] = json!("https://www.other.test/b");
    let (engine, view, cx) = open(cx, json!([stopped, twin]));
    let mut choose = |line| {
        right_click(cx, "dl-row-0");
        click(cx, line);
    };
    choose("ctx-usehost1");
    choose("ctx-backuphost");
    assert_eq!(engine.sent(), [
        ("switch_task_host".into(), json!({ "id": "a", "host": "two.test" })),
        ("use_as_other_host".into(), json!({ "id": "a", "into": "b" })),
    ]);
    choose("ctx-explore");
    view.read_with(cx, |app, _| assert_eq!(app.model.active_page, "explore"));
    assert!(engine.sent().iter().any(|(_, params)| params["url"] == page), "{:?}", engine.sent());

    // While the app works on the check itself, nothing is offered.
    let mut solving = task("a", "needs_user");
    solving["user_challenge"] = json!({ "other_hosts": ["one.test"], "solver_active": true });
    engine.sections.lock().unwrap().insert("tasks".into(), json!([solving]));
    view.update(cx, |app, cx| app.refresh(cx));
    press(cx, "secondary-1");
    draw(cx);
    right_click(cx, "dl-row-0");
    assert!(cx.debug_bounds("ctx-usehost0").is_none() && cx.debug_bounds("ctx-remove").is_some());
}

#[gpui_kit::test]
fn the_bottom_bar_follows_a_captcha_being_solved(cx: &mut TestAppContext) {
    let mut solving = task("a", "needs_user");
    solving["user_challenge"] = json!({ "solver_active": true });
    let (_, _, cx) = open(cx, json!([task("b", "needs_user"), solving]));
    assert!(cx.debug_bounds("dock-title").is_some() && cx.debug_bounds("dock-doing").is_some());
    click(cx, "dock-details");
    assert!(cx.debug_bounds("sheet-card").is_some() || cx.debug_bounds("details-sheet").is_some());
}

#[gpui_kit::test]
fn narrow_windows_keep_name_and_actions(cx: &mut TestAppContext) {
    let (_, _, cx) = open(cx, json!([task("a", "paused")]));
    for width in [1280.0, 1000.0, 720.0] {
        cx.simulate_resize(gpui_kit::size(px(width), px(600.0)));
        draw(cx);
        let row = cx.debug_bounds("dl-row-0").unwrap();
        assert!(row.right() <= px(width), "row ends at {:?} in a {width} px window", row.right());
        let size = cx.debug_bounds("sort-size").unwrap();
        assert!(size.right() <= px(width) && size.left() > cx.debug_bounds("sort-name").unwrap().right());
    }
}

#[gpui_kit::test]
fn shortcuts_work_after_a_text_box_closes(cx: &mut TestAppContext) {
    let (engine, view, cx) = open(cx, json!([task("a", "paused")]));
    let adding = |cx: &mut VisualTestContext| view.read_with(cx, |app, _| app.model.modal_stack == ["Add URL"]);
    press(cx, "secondary-n");
    cx.simulate_input("https://host.test/a.zip");
    press(cx, "enter");
    assert!(engine.sent().iter().any(|(method, _)| method == "add_task") && !adding(cx));
    press(cx, "secondary-n");
    assert!(adding(cx), "after adding a link");
    press(cx, "escape");
    press(cx, "secondary-n");
    assert!(adding(cx), "after Escape");
    press(cx, "escape");
    click(cx, "dl-row-0");
    press(cx, "f2");
    press(cx, "enter");
    press(cx, "secondary-n");
    assert!(adding(cx), "after renaming");
}

#[gpui_kit::test]
fn a_screen_reader_hears_place_level_and_state(cx: &mut TestAppContext) {
    let tasks = json!([task("z", "downloading"), part("p1", 1, "paused"), part("p2", 2, "paused")]);
    let (_, _, cx) = open(cx, tasks);
    cx.simulate_accessibility_activation();
    press(cx, "down down right");
    draw(cx);
    let tree = cx.update(|window, _| window.debug_a11y_tree_json()).expect("nothing is told to screen readers");
    let tree: Value = serde_json::from_str(&tree).unwrap();
    let nodes: Vec<&Value> = tree["nodes"].as_object().unwrap().values().map(|node| &node["aria"]).collect();
    let list = nodes.iter().find(|aria| aria["role"] == "Tree").expect("the list");
    assert_eq!((&list["label"], &list["size_of_set"]), (&json!("Downloads"), &json!(4)));
    let mut rows: Vec<_> = nodes
        .iter()
        .filter(|aria| aria["role"] == "TreeItem")
        .map(|aria| json!([aria["position_in_set"], aria["size_of_set"], aria["level"], aria["selected"], aria["expanded"]]))
        .collect();
    rows.sort_by_key(|row| row[0].as_u64());
    // The package is open and selected with both parts; the group headers are not counted.
    let told = [json!([1, 4, 1, false, null]), json!([2, 4, 1, true, true]), json!([3, 4, 2, true, null]), json!([4, 4, 2, true, null])];
    assert_eq!(rows, told);
}
