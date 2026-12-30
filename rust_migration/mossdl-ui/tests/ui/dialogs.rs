//! The questions MossDL asks: remove, clear, a full drive, an archive's password.

use gpui_kit::TestAppContext;
use serde_json::{json, Value};

use crate::support::*;

fn sent(engine: &Recorder, method: &str) -> Vec<Value> {
    engine.sent().into_iter().filter(|(name, _)| name == method).map(|(_, params)| params).collect()
}

#[gpui_kit::test]
fn removing_takes_the_files_unless_unticked_each_time(cx: &mut TestAppContext) {
    let (engine, view, cx) = open(cx, json!([task("a", "completed"), task("b", "paused")]));
    engine.answers.lock().unwrap().insert("delete_task", json!({ "affected_ids": ["a"], "skipped": [] }));
    click(cx, "select-row-a");
    press(cx, "delete");
    click(cx, "del-files");
    press(cx, "escape");
    assert!(view.read_with(cx, |app, _| app.model.modal_stack.is_empty()));
    press(cx, "delete");
    assert!(engine.sent().is_empty(), "the dialog asks first");
    press(cx, "enter");
    assert_eq!(sent(&engine, "delete_task"), [json!({ "ids": ["a"], "delete_files": true })], "the tick is back");
    assert_eq!(sent(&engine, "history_clear"), [json!({ "task_ids": ["a"] })]);
}

#[gpui_kit::test]
fn nothing_removed_leaves_history_alone(cx: &mut TestAppContext) {
    let (engine, view, cx) = open(cx, json!([task("a", "completed")]));
    engine.answers.lock().unwrap().insert("delete_task", json!({ "affected_ids": [], "skipped": [{ "id": "a", "reason": "task not found" }] }));
    click(cx, "select-row-a");
    press(cx, "delete enter");
    assert!(sent(&engine, "history_clear").is_empty(), "an empty list would clear all of History");
    assert!(view.read_with(cx, |app, _| app.model.toasts[0].contains("task not found")));
}

#[gpui_kit::test]
fn files_that_stay_behind_are_reported(cx: &mut TestAppContext) {
    let (engine, view, cx) = open(cx, json!([task("a", "completed")]));
    let answer = json!({ "affected_ids": ["a"], "skipped": [], "file_delete_error": "in use" });
    engine.answers.lock().unwrap().insert("delete_task", answer);
    click(cx, "select-row-a");
    press(cx, "delete enter");
    assert!(view.read_with(cx, |app, _| app.model.toasts[0].contains("still on disk: in use")));
}

#[gpui_kit::test]
fn clearing_can_stop_asking(cx: &mut TestAppContext) {
    let (engine, view, cx) = open(cx, json!([task("a", "completed")]));
    press(cx, "secondary-shift-l");
    click(cx, "clr-dont-ask");
    assert!(sent(&engine, "clear_completed_tasks").is_empty());
    click(cx, "clr-confirm");
    assert_eq!(sent(&engine, "clear_completed_tasks").len(), 1);
    assert!(engine.sent().iter().any(|(_, params)| params["settings"]["general"]["confirmClear"] == false), "{:?}", engine.sent());
    press(cx, "secondary-shift-l");
    assert_eq!(sent(&engine, "clear_completed_tasks").len(), 2, "no question the second time");
    assert!(view.read_with(cx, |app, _| app.model.modal_stack.is_empty()));
}

fn full(id: &str) -> Value {
    let mut full = task(id, "needs_user");
    full["user_action"] = json!("disk_space");
    full["user_challenge"] = json!({ "kind": "disk_space", "destination": "D:\\Files", "free_bytes": 1000, "needed_bytes": 5000, "shortfall_bytes": 4000 });
    full
}

#[gpui_kit::test]
fn a_full_drive_is_told_once(cx: &mut TestAppContext) {
    let (engine, view, cx) = open(cx, json!([full("a"), task("b", "paused")]));
    assert!(cx.debug_bounds("low-disk-facts").is_some(), "it opens by itself");
    click(cx, "modal-cancel");
    assert!(view.read_with(cx, |app, _| app.model.modal_stack.is_empty()), "it stays closed");
    assert!(engine.sent().is_empty());
}

#[gpui_kit::test]
fn retry_resumes_only_the_downloads_without_room(cx: &mut TestAppContext) {
    let (engine, _, cx) = open(cx, json!([full("a"), task("b", "paused")]));
    press(cx, "enter");
    let resumed = sent(&engine, "resume_task");
    assert_eq!(resumed.iter().map(|r| &r["id"]).collect::<Vec<_>>(), ["a"]);
    assert!(sent(&engine, "tasks_resume_all").is_empty());
}

fn locked(id: &str, reason: &str) -> Value {
    let mut locked = task(id, "completed");
    locked["stage"] = json!("archive_needs_user");
    locked["stage_detail"] = json!({ "job_id": format!("job-{id}"), "recovery_reason": reason });
    locked
}

#[gpui_kit::test]
fn a_stopped_archive_unpacks_again_or_elsewhere(cx: &mut TestAppContext) {
    let mut full = locked("a", "low_space");
    full["stage"] = json!("archive_failed");
    let (engine, view, cx) = open(cx, json!([full, locked("b", "password_required"), task("c", "completed")]));
    // Listed by state: b needs an answer, c is done, a failed.
    right_click(cx, "dl-row-1");
    assert!(cx.debug_bounds("ctx-unpackagain").is_none(), "nothing stopped here");
    press(cx, "escape");
    right_click(cx, "dl-row-2");
    click(cx, "ctx-unpackagain");
    draw(cx);
    assert_eq!(sent(&engine, "retry_archive_job"), [json!({ "job_id": "job-a" })]);

    engine.answers.lock().unwrap().insert("list_archive_jobs", json!([{ "id": "job-b", "state": "needs_user", "revision": 7 }]));
    engine.answers.lock().unwrap().insert("secret_put", json!({ "credential_ref": "ref-1" }));
    view.update_in(cx, |app, window, cx| app.unpack_again(&["a".into(), "b".into()], Some("E:/out".into()), window, cx));
    draw(cx);
    cx.simulate_input("moss");
    press(cx, "enter");
    let again = sent(&engine, "retry_archive_job");
    assert_eq!(again[1], json!({ "job_id": "job-a", "output_directory": "E:/out" }));
    assert_eq!(again[2], json!({ "job_id": "job-b", "password_ref": "ref-1", "expected_revision": 7, "output_directory": "E:/out" }));
}

#[gpui_kit::test]
fn archives_ask_for_their_passwords_in_turn(cx: &mut TestAppContext) {
    let (engine, view, cx) = open(cx, json!([locked("a", "password_required"), locked("b", "wrong_password")]));
    let mut answers = engine.answers.lock().unwrap();
    answers.insert("list_archive_jobs", json!([
        { "id": "job-a", "state": "needs_user", "revision": 4 },
        { "id": "job-b", "state": "needs_user", "revision": 7 },
    ]));
    answers.insert("archive_password_suggestions", json!({ "hints": ["moss"], "saved_for_origin": false, "source_origin": "files.test", "persistent": true }));
    answers.insert("secret_put", json!({ "credential_ref": "ref-1" }));
    drop(answers);
    press(cx, "secondary-a");
    right_click(cx, "dl-row-0");
    click(cx, "ctx-password");
    assert!(cx.debug_bounds("password-wrong").is_none());
    click(cx, "password-hint-0");
    click(cx, "password-remember");
    click(cx, "password-submit");
    assert_eq!(sent(&engine, "secret_put"), [json!({ "value": "moss", "kind": "archive_password" })]);
    let expected = json!({ "job_id": "job-a", "password_ref": "ref-1", "expected_revision": 4, "remember_for_origin": true });
    assert_eq!(sent(&engine, "retry_archive_job"), [expected]);
    draw(cx);
    assert!(cx.debug_bounds("password-wrong").is_some(), "the second archive had a wrong one");
    cx.simulate_input("second");
    press(cx, "enter");
    assert_eq!(sent(&engine, "secret_put")[1]["value"], "second", "the first password is not carried over");
    assert_eq!(sent(&engine, "retry_archive_job")[1], json!({ "job_id": "job-b", "password_ref": "ref-1", "expected_revision": 7 }));
    assert!(view.read_with(cx, |app, _| app.model.modal_stack.is_empty()));
}
