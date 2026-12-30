//! The Explore page.

use std::time::Duration;

use gpui_kit::{Entity, InputEvent as _, Keystroke, MouseButton, MouseDownEvent, MouseUpEvent, TestAppContext, VisualTestContext};
use mossdl_ui::shell_view::MossdlAppView;
use serde_json::{json, Value};

use crate::support::{click, draw, open, Recorder, right_click};

const PAGE: &str = "https://site.test/files";

fn answer(engine: &Recorder, method: &'static str, value: Value) {
    engine.answers.lock().unwrap().insert(method, value);
}

/// The parameters of every request for `method`, oldest first.
fn params(engine: &Recorder, method: &str) -> Vec<Value> {
    engine.sent().into_iter().filter(|(sent, _)| sent == method).map(|(_, params)| params).collect()
}

fn shown(cx: &mut VisualTestContext, selector: &'static str) -> bool {
    cx.debug_bounds(selector).is_some()
}

fn keys(cx: &mut VisualTestContext, keys: &str) {
    cx.simulate_keystrokes(keys);
    draw(cx);
    draw(cx);
}

fn wait(cx: &mut VisualTestContext, ms: u64) {
    cx.executor().advance_clock(Duration::from_millis(ms));
    draw(cx);
    draw(cx);
}

fn double_click(cx: &mut VisualTestContext, selector: &'static str) {
    let position = cx.debug_bounds(selector).unwrap_or_else(|| panic!("{selector} is not on screen")).center();
    for click_count in [1, 2] {
        cx.simulate_event(MouseDownEvent { position, button: MouseButton::Left, click_count, ..Default::default() });
        cx.simulate_event(MouseUpEvent { position, button: MouseButton::Left, click_count, ..Default::default() });
    }
    draw(cx);
    draw(cx);
}

fn toast(view: &Entity<MossdlAppView>, cx: &mut VisualTestContext) -> String {
    view.read_with(cx, |view, _| view.model.toasts.last().cloned().unwrap_or_default())
}

fn file(id: &str, name: &str, score: u32) -> Value {
    json!({ "id": id, "tag": "a", "text": name, "target_url": format!("https://files.test/{name}"), "host": "files.test", "score": score,
        "file_kind": "archives", "filename_hint": name, "size_hint": "2 MB", "category": "high_utility", "followable": false })
}

fn button() -> Value {
    json!({ "id": "9", "tag": "button", "text": "Get the file", "element_id": "dl", "score": 90, "category": "high_utility", "followable": true })
}

fn page(elements: Vec<Value>) -> Value {
    json!({ "url": PAGE, "title": "All files", "elements": elements })
}

/// Opens Explore with an engine that has nothing to report yet.
fn explore(cx: &mut TestAppContext) -> (std::sync::Arc<Recorder>, Entity<MossdlAppView>, &mut VisualTestContext) {
    let (engine, view, cx) = open(cx, json!([]));
    answer(&engine, "list_events", json!([]));
    answer(&engine, "capture_review_list", json!({ "batches": [] }));
    answer(&engine, "explore_file_details", json!({}));
    click(cx, "nav-explore");
    draw(cx);
    (engine, view, cx)
}

fn look_at(cx: &mut VisualTestContext, address: &str) {
    keys(cx, "secondary-l");
    cx.simulate_input(address);
    keys(cx, "enter");
    draw(cx);
}

/// Rows: 0 page, 1 heading, then the files.
fn listed(cx: &mut TestAppContext, elements: Vec<Value>) -> (std::sync::Arc<Recorder>, Entity<MossdlAppView>, &mut VisualTestContext) {
    let (engine, view, cx) = explore(cx);
    answer(&engine, "crawl_page_matrix", page(elements));
    look_at(cx, PAGE);
    assert!(shown(cx, "explore-row-2"), "the page's files are listed");
    (engine, view, cx)
}

fn two_files() -> Vec<Value> {
    vec![file("1", "a.zip", 95), file("2", "b.zip", 90)]
}

#[gpui_kit::test]
fn an_empty_page_shows_no_examples(cx: &mut TestAppContext) {
    let (engine, _, cx) = explore(cx);
    assert!(shown(cx, "explore-empty") && !shown(cx, "explore-row-0"));
    click(cx, "explore-go");
    assert!(engine.sent().iter().all(|(method, _)| method == "capture_review_list"), "{:?}", engine.sent());
}

#[gpui_kit::test]
fn a_page_is_looked_up_and_its_files_are_added(cx: &mut TestAppContext) {
    let (engine, view, cx) = explore(cx);
    answer(&engine, "crawl_page_matrix", page(two_files()));
    click(cx, "explore-use-browser");
    look_at(cx, PAGE);
    let asked = params(&engine, "crawl_page_matrix");
    assert_eq!((asked.len(), &asked[0]["url"], &asked[0]["force_headless"]), (1, &json!(PAGE), &json!(true)));
    assert!(asked[0]["explore_progress_id"].is_string() && asked[0].get("auth").is_none() && asked[0].get("request").is_none());
    assert_eq!(params(&engine, "add_task"), Vec::<Value>::new());

    double_click(cx, "explore-row-2");
    let added = params(&engine, "add_task");
    assert_eq!((added.len(), &added[0]["url"], &added[0]["destination"]), (1, &json!("https://files.test/a.zip"), &json!("D:/Downloads")));
    assert_eq!(params(&engine, "download_task"), [json!({ "id": "new" })]);
    assert_eq!(toast(&view, cx), "Added “a.zip” to Downloads");
    // It lies over the Download button.
    click(cx, "toast-dismiss");
    cx.executor().advance_clock(std::time::Duration::from_millis(400));
    draw(cx);

    click(cx, "explore-check-0");
    click(cx, "explore-download");
    draw(cx);
    assert_eq!(params(&engine, "add_task").len(), 3);
    assert!(!shown(cx, "explore-selected"), "adding clears the selection");
}

#[gpui_kit::test]
fn a_file_the_engine_already_has_is_not_started_again(cx: &mut TestAppContext) {
    let (engine, view, cx) = listed(cx, two_files());
    answer(&engine, "add_task", json!({ "id": "old", "duplicate": true }));
    double_click(cx, "explore-row-2");
    assert!(params(&engine, "download_task").is_empty());
    assert_eq!(toast(&view, cx), "Already in Downloads: a.zip");
}

/// Presses a key and draws, before any answer can arrive.
fn press_now(cx: &mut VisualTestContext, key: &'static str) {
    cx.update(|window, cx| {
        window.dispatch_keystroke(Keystroke::parse(key).unwrap(), cx);
        window.draw(cx).clear(cx);
    });
}

#[gpui_kit::test]
fn a_running_look_up_can_be_stopped(cx: &mut TestAppContext) {
    let (engine, _, cx) = listed(cx, two_files());
    click(cx, "explore-recent");
    press_now(cx, "down");
    press_now(cx, "enter");
    let stop = cx.debug_bounds("explore-stop").expect("Stop shows while a page is looked up").center();
    cx.update(|window, cx| {
        let (position, button, click_count) = (stop, MouseButton::Left, 1);
        window.dispatch_event(MouseDownEvent { position, button, click_count, ..Default::default() }.to_platform_input(), cx);
        window.dispatch_event(MouseUpEvent { position, button, click_count, ..Default::default() }.to_platform_input(), cx);
    });
    draw(cx);
    let (asked, stopped) = (params(&engine, "crawl_page_matrix"), params(&engine, "explore_search_cancel"));
    assert_eq!(stopped, [json!({ "explore_progress_id": asked[1]["explore_progress_id"] })]);
    assert!(!shown(cx, "explore-stop"));
}

#[gpui_kit::test]
fn a_failed_look_up_says_why(cx: &mut TestAppContext) {
    let (engine, _, cx) = explore(cx);
    *engine.refuse.lock().unwrap() = Some("The site did not answer");
    look_at(cx, PAGE);
    assert!(shown(cx, "explore-row-0") && !shown(cx, "explore-stop"));
}

#[gpui_kit::test]
fn keys_move_tick_and_clear(cx: &mut TestAppContext) {
    let (engine, _, cx) = listed(cx, two_files());
    keys(cx, "escape down down down space");
    assert!(shown(cx, "explore-selected"));
    keys(cx, "secondary-d");
    assert!(!shown(cx, "explore-selected"));
    keys(cx, "home left");
    assert!(!shown(cx, "explore-row-1"), "Left closes a page");
    keys(cx, "right secondary-a down down enter");
    let mut added: Vec<Value> = params(&engine, "add_task").iter().map(|p| p["url"].clone()).collect();
    added.sort_by_key(Value::to_string);
    assert_eq!(added, [json!("https://files.test/a.zip"), json!("https://files.test/b.zip")]);
}

#[gpui_kit::test]
fn sorting_and_filters_change_the_list(cx: &mut TestAppContext) {
    let mut elements = two_files();
    elements.push(json!({ "id": "3", "tag": "a", "text": "c.pdf", "target_url": "https://docs.test/c.pdf", "host": "docs.test", "score": 88,
        "file_kind": "documents", "filename_hint": "c.pdf", "category": "high_utility", "followable": false }));
    let (engine, _, cx) = listed(cx, elements);
    assert!(shown(cx, "explore-row-4"));
    click(cx, "explore-kind-documents");
    assert!(shown(cx, "explore-row-2") && !shown(cx, "explore-row-3"));
    double_click(cx, "explore-row-2");
    assert_eq!(params(&engine, "add_task")[0]["url"], "https://docs.test/c.pdf");
    click(cx, "explore-filters-reset");
    click(cx, "explore-host-files.test");
    assert!(shown(cx, "explore-row-3") && !shown(cx, "explore-row-4"));
    click(cx, "explore-filters-reset");
    click(cx, "explore-size-large");
    assert!(shown(cx, "explore-empty"));
    click(cx, "explore-clear-filters");
    click(cx, "explore-sort-name");
    click(cx, "explore-sort-name");
    double_click(cx, "explore-row-2");
    assert_eq!(params(&engine, "add_task")[1]["url"], "https://docs.test/c.pdf", "Z to A");
    click(cx, "explore-group");
    click(cx, "explore-group-host");
    assert!(shown(cx, "explore-row-0"));
}

#[gpui_kit::test]
fn the_search_box_narrows_and_takes_operators(cx: &mut TestAppContext) {
    let (engine, _, cx) = listed(cx, two_files());
    keys(cx, "secondary-f");
    cx.simulate_input("ext:zip -a.zip");
    draw(cx);
    draw(cx);
    assert!(shown(cx, "explore-row-2") && !shown(cx, "explore-row-3"));
    double_click(cx, "explore-row-2");
    assert_eq!(params(&engine, "add_task")[0]["url"], "https://files.test/b.zip");
    click(cx, "explore-search-clear");
    draw(cx);
    assert!(shown(cx, "explore-row-3"));
    click(cx, "explore-search-help");
    assert!(shown(cx, "explore-menu"));
}

#[gpui_kit::test]
fn a_button_is_followed_to_its_file(cx: &mut TestAppContext) {
    let (engine, _, cx) = listed(cx, vec![button()]);
    answer(&engine, "follow_download", json!({ "final_url": "https://cdn.test/real.zip", "direct_url": "https://cdn.test/real.zip", "filename": "real.zip", "hops": [] }));
    double_click(cx, "explore-row-2");
    let asked = params(&engine, "follow_download");
    assert_eq!((asked.len(), &asked[0]["url"]), (1, &json!(PAGE)));
    assert_eq!(asked[0]["button_hint"], json!({ "text": "Get the file", "element_id": "dl", "tag": "button" }));
    assert!(shown(cx, "explore-row-3"), "the file appears under the button");
    double_click(cx, "explore-row-3");
    assert_eq!(params(&engine, "add_task")[0]["url"], "https://cdn.test/real.zip");
}

#[gpui_kit::test]
fn adding_a_button_follows_it_first(cx: &mut TestAppContext) {
    let (engine, _, cx) = listed(cx, vec![button()]);
    answer(&engine, "follow_download", json!({ "final_url": "https://cdn.test/real.zip", "direct_url": "https://cdn.test/real.zip", "filename": "real.zip", "hops": [] }));
    click(cx, "explore-check-2");
    click(cx, "explore-download");
    draw(cx);
    assert_eq!(params(&engine, "follow_download").len(), 1);
    assert_eq!(params(&engine, "add_task")[0]["url"], "https://cdn.test/real.zip");
}

#[gpui_kit::test]
fn names_and_sizes_are_filled_in_later(cx: &mut TestAppContext) {
    let (engine, _, cx) = explore(cx);
    let link = "https://host.test/d/abc";
    let element = json!({ "id": "1", "tag": "a", "text": "Mirror 1", "target_url": link, "host": "host.test", "score": 90, "category": "high_utility", "followable": true });
    answer(&engine, "crawl_page_matrix", page(vec![element]));
    answer(&engine, "explore_file_details", json!({ "known": {}, "pending": [link] }));
    look_at(cx, PAGE);
    assert_eq!(params(&engine, "explore_file_details"), [json!({ "urls": [link], "pages": { PAGE: { "title": "All files", "urls": [link] } } })]);
    assert!(!shown(cx, "explore-row-3"));
    answer(&engine, "list_events", json!([{ "id": 8, "event_type": "ExploreFileDetails", "payload": { "url": link, "name": "Real.zip", "size": 1234, "files": 1, "kind": "archives" } }]));
    wait(cx, 500);
    assert!(shown(cx, "explore-row-3"), "the named file appears under its link");
}

#[gpui_kit::test]
fn mirrors_that_refuse_are_asked_about(cx: &mut TestAppContext) {
    let (engine, _, cx) = explore(cx);
    let mut one = file("1", "a.zip", 95);
    one["mirrors"] = json!([{ "host": "other.test", "url": "https://other.test/a.zip" }]);
    answer(&engine, "crawl_page_matrix", page(vec![one]));
    look_at(cx, PAGE);
    wait(cx, 1_600);
    let hosts = params(&engine, "hosts_refusing");
    assert!(!hosts.is_empty() && hosts[0]["hosts"].as_array().is_some_and(|h| h.contains(&json!("files.test"))), "{hosts:?}");
}

#[gpui_kit::test]
fn a_blocked_page_offers_a_way_on(cx: &mut TestAppContext) {
    let (engine, _, cx) = explore(cx);
    answer(&engine, "camoufox_status", json!({ "installed": false }));
    answer(&engine, "camoufox_install_start", json!({ "running": true, "percent": 5 }));
    answer(&engine, "camoufox_install_progress", json!({ "running": false, "percent": 100 }));
    answer(&engine, "crawl_page_matrix", json!({ "url": PAGE, "elements": [], "gated": true, "terminal": true, "terminal_reason": "The site asks for a check", "gate_type": "captcha_gate" }));
    look_at(cx, PAGE);
    assert!(shown(cx, "explore-banner") && shown(cx, "explore-install"));
    click(cx, "explore-verify");
    assert!(shown(cx, "explore-verify-dialog"));
    click(cx, "explore-verify-retry");
    let asked = params(&engine, "crawl_page_matrix");
    assert_eq!((asked.len(), &asked[1]["auth"], &asked[1]["force_headless"]), (2, &json!({ "use_saved": true }), &json!(true)));
    click(cx, "explore-install");
    wait(cx, 500);
    assert_eq!(params(&engine, "camoufox_install_start").len(), 1);
    assert_eq!(params(&engine, "crawl_page_matrix").len(), 3, "the page is tried again after the install");
    click(cx, "explore-banner-close");
    assert!(!shown(cx, "explore-banner"));
}

#[gpui_kit::test]
fn sign_in_details_go_with_the_look_up(cx: &mut TestAppContext) {
    let (engine, _, cx) = explore(cx);
    click(cx, "explore-auth");
    click(cx, "explore-auth-user");
    cx.simulate_input("sam");
    click(cx, "explore-auth-password");
    cx.simulate_input("pw");
    click(cx, "explore-auth-save");
    click(cx, "explore-auth-done");
    assert!(!shown(cx, "explore-auth-sheet"));
    look_at(cx, PAGE);
    let auth = json!({ "username": "sam", "password": "pw", "cookies": "", "save_for_domain": true, "use_saved": true });
    assert_eq!(params(&engine, "crawl_page_matrix")[0]["auth"], auth);
}

#[gpui_kit::test]
fn several_links_and_link_grabber_entries_are_listed(cx: &mut TestAppContext) {
    let (engine, view, cx) = explore(cx);
    answer(&engine, "urls_extract", json!({ "urls": ["https://a.test/1.zip", "https://a.test/2.zip"] }));
    look_at(cx, "https://a.test/1.zip https://a.test/2.zip");
    assert_eq!(params(&engine, "linkgrabber_add"), [json!({ "text": "https://a.test/1.zip\nhttps://a.test/2.zip", "source": "manual" })]);
    assert_eq!(toast(&view, cx), "Added 2 links to Explore");
    let entry = json!({ "id": "e1", "url": "https://a.test/1.zip", "title": "1.zip", "source": "cnl", "state": "resolved", "file_kind": "archives" });
    engine.sections.lock().unwrap().insert("linkgrabber".into(), json!([entry]));
    view.update(cx, |view, cx| view.refresh(cx));
    draw(cx);
    draw(cx);
    assert!(shown(cx, "explore-row-1"));
    double_click(cx, "explore-row-1");
    assert_eq!(params(&engine, "linkgrabber_enqueue"), [json!({ "ids": ["e1"] })]);
}

#[gpui_kit::test]
fn browser_captures_are_imported(cx: &mut TestAppContext) {
    let (engine, _, cx) = open(cx, json!([]));
    let candidate = json!({ "candidate_id": "c1", "url": "https://cdn.test/film.mkv", "filename": "film.mkv", "size": 5000, "confidence": 0.9, "file_kind": "video" });
    answer(&engine, "capture_review_list", json!({ "batches": [{ "batch_id": "b1", "page_url": "https://cdn.test/p", "page_origin": "https://cdn.test", "state": "pending", "candidates": [candidate], "created_at": 1.0 }] }));
    click(cx, "nav-explore");
    draw(cx);
    assert_eq!(params(&engine, "capture_review_list")[0], json!({ "limit": 50 }));
    assert!(shown(cx, "explore-row-0"));
    if !shown(cx, "explore-row-1") {
        click(cx, "explore-open-0");
    }
    double_click(cx, "explore-row-1");
    let sent = params(&engine, "capture_import");
    assert_eq!((sent.len(), &sent[0]["batch_id"], &sent[0]["candidate_id"], &sent[0]["candidate_index"]), (1, &json!("b1"), &json!("c1"), &json!(0)));
    assert_eq!((&sent[0]["destination"], &sent[0]["queue_id"]), (&json!("D:/Downloads"), &json!("default")));
}

#[gpui_kit::test]
fn removed_rows_come_back_with_undo(cx: &mut TestAppContext) {
    let (_, _, cx) = listed(cx, two_files());
    keys(cx, "escape home delete");
    assert!(shown(cx, "explore-empty"));
    click(cx, "explore-undo");
    assert!(shown(cx, "explore-row-2"));
    keys(cx, "home delete");
    wait(cx, 9_000);
    assert!(shown(cx, "explore-empty") && !shown(cx, "explore-undo"));
    look_at(cx, "https://other.test/page");
    assert!(shown(cx, "explore-row-2"), "a new page is not hidden by the removal");
}

#[gpui_kit::test]
fn menus_open_with_mouse_and_keys(cx: &mut TestAppContext) {
    let (engine, _, cx) = listed(cx, two_files());
    right_click(cx, "explore-row-2");
    assert!(shown(cx, "explore-menu"));
    keys(cx, "enter");
    assert!(shown(cx, "explore-menu"), "nothing is picked yet");
    keys(cx, "down enter");
    assert!(!shown(cx, "explore-menu"));
    assert_eq!(params(&engine, "add_task").len(), 1);
    keys(cx, "down shift-f10");
    assert!(shown(cx, "explore-menu"));
    keys(cx, "escape");
    assert!(!shown(cx, "explore-menu"));
    click(cx, "explore-recent");
    click(cx, "explore-menu-1");
    draw(cx);
    assert_eq!(params(&engine, "crawl_page_matrix").len(), 2, "a recent page is looked at again");
}

#[gpui_kit::test]
fn links_are_checked_on_request(cx: &mut TestAppContext) {
    let (engine, view, cx) = listed(cx, two_files());
    answer(&engine, "probe_links", json!({ "outcomes": [
        { "url": "https://files.test/a.zip", "alive": true, "latency_ms": 12.4 }, { "url": "https://files.test/b.zip", "alive": false },
    ] }));
    click(cx, "explore-check-links");
    draw(cx);
    assert_eq!(params(&engine, "probe_links"), [json!({ "urls": ["https://files.test/a.zip", "https://files.test/b.zip"] })]);
    assert_eq!(toast(&view, cx), "Checked 2 links: 1 live, 1 dead");
}

#[gpui_kit::test]
fn a_described_file_is_searched_for(cx: &mut TestAppContext) {
    let (engine, view, cx) = explore(cx);
    click(cx, "explore-describe");
    assert_eq!(params(&engine, "ui_settings_update"), [json!({ "settings": { "general": { "exploreRequest": true } } })]);
    view.update(cx, |view, _| view.model.set_setting("general", "exploreRequest", json!(true)).unwrap());
    draw(cx);
    click(cx, "explore-request");
    cx.simulate_input("portable for Windows");
    look_at(cx, PAGE);
    assert_eq!(params(&engine, "crawl_page_matrix")[0]["request"], "portable for Windows");
}

#[gpui_kit::test]
fn the_list_comes_back_after_a_restart(cx: &mut TestAppContext) {
    let dir = std::env::temp_dir().join(format!("mossdl-explore-ui-{}", std::process::id()));
    std::fs::create_dir_all(&dir).unwrap();
    let (engine, view, cx) = explore(cx);
    view.update(cx, |view, _| view.keep_explore_in(dir.clone()));
    answer(&engine, "crawl_page_matrix", page(two_files()));
    look_at(cx, PAGE);
    let file = dir.join("explore-session.json");
    let kept = std::fs::read(&file).unwrap();
    keys(cx, "escape home delete");
    wait(cx, 9_000);
    assert!(shown(cx, "explore-empty"));
    // A page id from an earlier start, as a new window would find it.
    let kept = String::from_utf8(kept).unwrap().replace("\"id\":\"x1\"", "\"id\":\"x7\"");
    std::fs::write(&file, kept).unwrap();
    view.update(cx, |view, cx| {
        view.keep_explore_in(dir.clone());
        cx.notify();
    });
    draw(cx);
    assert!(shown(cx, "explore-row-2"));
    std::fs::remove_dir_all(dir).unwrap();
}

#[gpui_kit::test]
fn thousands_of_results_draw_only_what_fits(cx: &mut TestAppContext) {
    let elements = (0..5_000).map(|i| file(&i.to_string(), &format!("file-{i:04}.zip"), 90)).collect();
    let (_, _, cx) = listed(cx, elements);
    assert!(shown(cx, "explore-row-10") && !shown(cx, "explore-row-200"));
    let started = std::time::Instant::now();
    keys(cx, "escape end");
    assert!(shown(cx, "explore-row-5001"), "End reaches the last row");
    for _ in 0..20 {
        keys(cx, "up");
    }
    let each = started.elapsed() / 21;
    assert!(each < Duration::from_millis(400), "one key took {each:?} (two frames, debug build)");
}
