//! The Add download window: what it shows for each kind of link and what it sends.

use gpui_kit::{px, size, ClipboardItem, Entity, Keystroke, TestAppContext, VisualTestContext};
use mossdl_ui::shell_view::MossdlAppView;
use serde_json::{json, Value};

use crate::support::*;

const FILE: &str = "https://host.test/a.zip";

fn params(engine: &Recorder, method: &str) -> Vec<Value> {
    engine.sent().into_iter().filter(|(sent, _)| sent == method).map(|(_, params)| params).collect()
}

fn answer(engine: &Recorder, method: &'static str, value: Value) {
    engine.answers.lock().unwrap().insert(method, value);
}

fn copy(cx: &mut VisualTestContext, text: &str) {
    cx.update(|_, cx| cx.write_to_clipboard(ClipboardItem::new_string(text.into())));
}

/// Opens the window with these links on the clipboard.
fn paste(cx: &mut VisualTestContext, text: &str) {
    copy(cx, text);
    press(cx, "secondary-n");
}

fn is_open(view: &Entity<MossdlAppView>, cx: &mut VisualTestContext) -> bool {
    view.read_with(cx, |app, _| app.model.modal_stack == ["Add URL"])
}

fn message(view: &Entity<MossdlAppView>, cx: &mut VisualTestContext) -> String {
    view.read_with(cx, |app, _| app.model.toasts.join(" "))
}

/// Keys without letting the engine answer in between.
fn press_at_once(cx: &mut VisualTestContext, keys: &[&'static str]) {
    for key in keys {
        let mut stroke = Keystroke::parse(key).unwrap();
        stroke.key_char = (key.chars().count() == 1).then(|| key.to_string());
        cx.update(|window, cx| window.dispatch_keystroke(stroke, cx));
    }
}

#[gpui_kit::test]
fn it_is_ready_for_typing_and_enter_adds(cx: &mut TestAppContext) {
    let (engine, view, cx) = open(cx, json!([]));
    for opener in ["empty-add", "tb-add-url"] {
        click(cx, opener);
        cx.simulate_input(FILE);
        press(cx, "enter");
        assert_eq!(params(&engine, "add_task").len(), 1, "{opener}: {:?}", engine.sent());
        let sent = params(&engine, "add_task").remove(0);
        assert_eq!((&sent["url"], &sent["destination"]), (&json!(FILE), &json!("D:/Downloads")));
        assert!(sent.get("display_name").is_none() && sent.get("browser_context").is_none(), "a plain file must not wake Python: {sent}");
        assert_eq!(params(&engine, "download_task"), [json!({ "id": "new" })]);
        assert!(!is_open(&view, cx));
        engine.calls.lock().unwrap().clear();
    }
}

#[gpui_kit::test]
fn early_enters_wait_for_the_check_and_add_once(cx: &mut TestAppContext) {
    let (engine, view, cx) = open(cx, json!([]));
    press(cx, "secondary-n");
    cx.simulate_input(FILE);
    press_at_once(cx, &["enter", "enter", "enter"]);
    assert!(params(&engine, "add_task").is_empty(), "nothing is added before the link was checked");
    draw(cx);
    assert_eq!(params(&engine, "add_task").len(), 1);
    assert!(!is_open(&view, cx));
}

#[gpui_kit::test]
fn an_early_enter_does_not_skip_a_warning(cx: &mut TestAppContext) {
    let (engine, view, cx) = open(cx, json!([]));
    answer(&engine, "intake_analyze", json!({ "url": FILE, "kind": "unknown", "message": "The site did not answer" }));
    press(cx, "secondary-n");
    cx.simulate_input(FILE);
    press_at_once(cx, &["enter"]);
    draw(cx);
    assert!(is_open(&view, cx) && params(&engine, "add_task").is_empty());
    assert!(cx.debug_bounds("add-message").is_some());
    press(cx, "enter");
    assert_eq!(params(&engine, "add_task").len(), 1, "a second Enter means it");
}

#[gpui_kit::test]
fn a_link_typed_while_another_is_added_is_kept(cx: &mut TestAppContext) {
    let (engine, view, cx) = open(cx, json!([]));
    paste(cx, FILE);
    press_at_once(cx, &["enter", "enter", "x"]);
    draw(cx);
    assert_eq!(params(&engine, "add_task").len(), 1, "the second Enter adds nothing");
    assert!(is_open(&view, cx), "the window stays for the new text");
    press(cx, "enter");
    assert_eq!(params(&engine, "add_task")[1]["url"], format!("{FILE}x"));
    assert!(!is_open(&view, cx));
}

#[gpui_kit::test]
fn copied_links_are_filled_in_and_can_be_cleared(cx: &mut TestAppContext) {
    let (engine, _, cx) = open(cx, json!([]));
    paste(cx, "no link here");
    assert!(cx.debug_bounds("add-clear").is_none() && params(&engine, "intake_analyze").is_empty());
    press(cx, "escape");
    paste(cx, &format!("see {FILE}, thanks"));
    assert_eq!(params(&engine, "intake_analyze"), [json!({ "url": FILE })]);
    assert!(cx.debug_bounds("add-file").is_some());
    click(cx, "add-clear");
    assert!(cx.debug_bounds("add-file").is_none() && cx.debug_bounds("add-clear").is_none());
    cx.simulate_input("https://host.test/b.zip");
    press(cx, "enter");
    assert_eq!(params(&engine, "add_task")[0]["url"], "https://host.test/b.zip");
}

#[gpui_kit::test]
fn a_typed_name_and_folder_are_used_for_this_download_only(cx: &mut TestAppContext) {
    let (engine, _, cx) = open(cx, json!([]));
    paste(cx, FILE);
    for (field, text) in [("add-name", "mine.zip"), ("add-folder", "E:/Other")] {
        click(cx, field);
        press(cx, "secondary-a");
        cx.simulate_input(text);
    }
    press(cx, "enter");
    let sent = params(&engine, "add_task").remove(0);
    assert_eq!((&sent["display_name"], &sent["destination"]), (&json!("mine.zip"), &json!("E:/Other")));
    assert!(params(&engine, "ui_settings_update").is_empty(), "the usual folder stays as it is");
    press(cx, "escape");
    press(cx, "secondary-n");
    press(cx, "enter");
    assert_eq!(params(&engine, "add_task")[1]["destination"], "D:/Downloads");
}

#[gpui_kit::test]
fn a_list_adds_what_is_ticked_and_leaves_pages_out(cx: &mut TestAppContext) {
    let (engine, view, cx) = open(cx, json!([]));
    let page = json!({ "url": "https://site.test/", "kind": "page", "page": { "url": "https://site.test/", "title": "Site", "save_as": "Site.html" } });
    answer(&engine, "intake_analyze https://site.test/", page);
    paste(cx, "https://host.test/1.zip https://host.test/2.zip https://site.test/ https://host.test/3.zip");
    click(cx, "add-tick-1");
    click(cx, "add-tick-2");
    click(cx, "add-url-submit");
    let added: Vec<Value> = params(&engine, "add_task").iter().map(|p| p["url"].clone()).collect();
    assert_eq!(added, ["https://host.test/1.zip", "https://host.test/3.zip"]);
    assert_eq!(message(&view, cx), "2 downloads added");

    press(cx, "secondary-n");
    click(cx, "add-review-2");
    assert!(cx.debug_bounds("add-page").is_some(), "Review shows the page alone");
    click(cx, "add-url-submit");
    let saved = params(&engine, "add_task").pop().unwrap();
    assert_eq!((&saved["display_name"], &saved["auto_extract"]), (&json!("Site.html"), &json!(false)));
}

#[gpui_kit::test]
fn enter_opens_a_web_page_in_explore(cx: &mut TestAppContext) {
    let (engine, view, cx) = open(cx, json!([]));
    let page = json!({ "url": "https://site.test/", "kind": "page", "page": { "url": "https://site.test/", "title": "Site", "save_as": "Site.html" } });
    answer(&engine, "intake_analyze", page);
    paste(cx, "https://site.test/");
    press(cx, "enter");
    assert!(!is_open(&view, cx) && params(&engine, "add_task").is_empty());
    view.read_with(cx, |app, _| assert_eq!(app.model.active_page, "explore"));
    assert_eq!(params(&engine, "crawl_page_matrix")[0]["url"], "https://site.test/");
}

#[gpui_kit::test]
fn a_folder_lists_its_files_and_sends_the_ticked_ones(cx: &mut TestAppContext) {
    let (engine, _, cx) = open(cx, json!([]));
    answer(&engine, "intake_analyze", json!({ "url": "https://mega.test/f", "kind": "folder", "provider_id": "mega", "provider_name": "Mega" }));
    let files = json!([
        { "item_id": "f", "display_name": "Season", "metadata": { "type": "folder", "node": "n1" } },
        { "item_id": "a", "display_name": "a.mkv", "size": 10, "metadata": { "parent_id": "n1" } },
        { "item_id": "b", "display_name": "b.mkv", "size": 20, "metadata": { "parent_id": "n1" } },
        { "item_id": "r", "display_name": "readme.txt", "size": 1, "metadata": {} },
    ]);
    answer(&engine, "enumerate", files);
    paste(cx, "https://mega.test/f");
    click(cx, "add-file-1");
    click(cx, "add-name-0");
    assert!(cx.debug_bounds("add-file-2").is_none(), "the folder is folded away");
    click(cx, "add-url-submit");
    assert_eq!(params(&engine, "add_task")[0]["selected_item_ids"], json!(["b", "r"]));

    press(cx, "secondary-n");
    click(cx, "add-tick-all");
    click(cx, "add-url-submit");
    assert_eq!(params(&engine, "add_task").len(), 1, "nothing is ticked");
}

#[gpui_kit::test]
fn a_known_download_is_not_started_again_unasked(cx: &mut TestAppContext) {
    let (engine, view, cx) = open(cx, json!([task("a", "paused")]));
    answer(&engine, "add_task", json!({ "id": "a", "display_name": "same.zip", "duplicate": { "status": "active", "existing_task_id": "a" } }));
    paste(cx, FILE);
    press(cx, "enter");
    assert!(params(&engine, "download_task").is_empty(), "a paused download must stay paused");
    assert_eq!(message(&view, cx), "Already in Downloads: same.zip");
    click(cx, "toast-action-0");
    view.read_with(cx, |app, _| assert!(app.model.selection.selected_ids.iter().any(|id| id == "a")));

    paste(cx, FILE);
    press(cx, "enter");
    answer(&engine, "add_task", json!({ "id": "second" }));
    click(cx, "toast-action-1");
    assert_eq!(params(&engine, "add_task")[2]["add_anyway"], json!(true));
    assert_eq!(params(&engine, "download_task"), [json!({ "id": "second" })]);
}

#[gpui_kit::test]
fn a_refused_link_stays_in_the_box_and_the_reason_is_shown(cx: &mut TestAppContext) {
    let (engine, view, cx) = open(cx, json!([]));
    paste(cx, FILE);
    *engine.refuse.lock().unwrap() = Some("The disk is full");
    press(cx, "enter");
    assert!(is_open(&view, cx));
    assert_eq!(message(&view, cx), "The disk is full");
    assert!(cx.debug_bounds("toast-pill").is_some(), "the message is visible over the window");
    *engine.refuse.lock().unwrap() = None;
    press(cx, "enter");
    assert!(!is_open(&view, cx), "the same link can be tried again");
}

#[gpui_kit::test]
fn an_unchecked_link_can_be_added_anyway(cx: &mut TestAppContext) {
    let (engine, _, cx) = open(cx, json!([]));
    press(cx, "secondary-n");
    *engine.refuse.lock().unwrap() = Some("timed out");
    cx.simulate_input(FILE);
    cx.executor().advance_clock(std::time::Duration::from_secs(1));
    draw(cx);
    assert!(cx.debug_bounds("add-failed").is_some());
    *engine.refuse.lock().unwrap() = None;
    click(cx, "add-url-submit");
    assert_eq!(params(&engine, "add_task")[0]["url"], FILE);
}

#[gpui_kit::test]
fn archive_parts_go_to_their_own_folder(cx: &mut TestAppContext) {
    let (engine, _, cx) = open(cx, json!([]));
    paste(cx, FILE);
    assert!(cx.debug_bounds("add-extract").is_none(), "one whole archive has no such choices");
    press(cx, "escape");
    paste(cx, "https://host.test/Film.part1.rar https://host.test/Film.part2.rar");
    click(cx, "add-delete-parts");
    click(cx, "add-url-submit");
    let sent = params(&engine, "add_task");
    assert_eq!(sent.len(), 2);
    assert!(sent.iter().all(|p| p["destination"] == "D:/Downloads/Film" && p["auto_extract"] == true && p["delete_archives_after_extract"] == false), "{sent:?}");
}

#[gpui_kit::test]
fn a_shortcut_adds_the_copied_links_at_once(cx: &mut TestAppContext) {
    let (engine, view, cx) = open(cx, json!([]));
    copy(cx, FILE);
    press(cx, "secondary-shift-v");
    assert_eq!(params(&engine, "add_task")[0]["url"], FILE);
    assert!(!is_open(&view, cx));
    copy(cx, "nothing");
    press(cx, "secondary-shift-v");
    assert!(is_open(&view, cx), "without a link there is something to type into");
}

#[gpui_kit::test]
fn answers_for_a_closed_window_are_dropped(cx: &mut TestAppContext) {
    let (engine, view, cx) = open(cx, json!([]));
    press(cx, "secondary-n");
    cx.simulate_input(FILE);
    press_at_once(cx, &["enter", "escape"]);
    draw(cx);
    assert!(!is_open(&view, cx) && params(&engine, "add_task").is_empty(), "Escape takes the early Enter back");
    press(cx, "secondary-n");
    assert!(cx.debug_bounds("add-file").is_none(), "it opens empty again");
}

#[gpui_kit::test]
fn hundreds_of_links_leave_the_buttons_in_view(cx: &mut TestAppContext) {
    let (engine, view, cx) = open(cx, json!([]));
    let links: Vec<String> = (0..300).map(|n| format!("https://host.test/Set.part{n:03}.rar")).collect();
    cx.simulate_resize(size(px(720.0), px(600.0)));
    view.update(cx, |app, _| app.model.zoom_percent = 120);
    paste(cx, &links.join("\n"));
    let (dialog, submit) = (cx.debug_bounds("active-modal").unwrap(), cx.debug_bounds("add-url-submit").unwrap());
    assert!(dialog.top() >= px(0.0) && dialog.bottom() <= px(600.0) && dialog.right() <= px(720.0), "{dialog:?}");
    assert!(submit.bottom() <= dialog.bottom() && submit.right() <= dialog.right(), "{submit:?} in {dialog:?}");
    assert!(cx.debug_bounds("add-tick-250").is_none(), "only what shows is drawn");
    click(cx, "add-url-submit");
    assert_eq!(params(&engine, "add_task").len(), 300);
}
