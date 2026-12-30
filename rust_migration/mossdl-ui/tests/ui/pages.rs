//! The History and Captchas pages.

use gpui_kit::{point, px, size, Modifiers, MouseButton, MouseDownEvent, MouseUpEvent, TestAppContext, VisualTestContext};
use mossdl_ui::live::EngineApi as _;
use serde_json::{json, Value};

use crate::support::{click, draw, open, task, Recorder, right_click};

/// The smallest PNG: one pixel.
const PIXEL: &str = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==";

fn record(id: &str, name: &str, state: &str) -> Value {
    json!({
        "id": id, "display_name": name, "source_url": format!("https://host.test/{name}"), "state": state, "size": 4_500_000,
        "destination": "D:/Downloads", "provider": "generic", "started_at": 1000.0, "finished_at": 1010.0,
    })
}

fn answer(engine: &Recorder, method: &'static str, value: Value) {
    engine.answers.lock().unwrap().insert(method, value);
}

fn waiting(engine: &Recorder, list: Value) {
    engine.sections.lock().unwrap().insert("captcha_pending".into(), list);
}

/// The parameters of every request for `method`, oldest first.
fn params(engine: &Recorder, method: &str) -> Vec<Value> {
    engine.sent().into_iter().filter(|(sent, _)| sent == method).map(|(_, params)| params).collect()
}

fn next_snapshot(view: &gpui_kit::Entity<mossdl_ui::shell_view::MossdlAppView>, cx: &mut VisualTestContext) {
    view.update(cx, |view, cx| view.refresh(cx));
    draw(cx);
    draw(cx);
}

fn on_screen(cx: &mut VisualTestContext, selector: &'static str) -> bool {
    cx.debug_bounds(selector).is_some()
}

fn hold(cx: &mut VisualTestContext, selector: &'static str, modifiers: Modifiers) {
    let at = cx.debug_bounds(selector).unwrap_or_else(|| panic!("{selector} is not on screen")).center();
    cx.simulate_click(at, modifiers);
    draw(cx);
}

fn double_click(cx: &mut VisualTestContext, selector: &'static str) {
    let position = cx.debug_bounds(selector).unwrap_or_else(|| panic!("{selector} is not on screen")).center();
    for click_count in [1, 2] {
        cx.simulate_event(MouseDownEvent { position, button: MouseButton::Left, click_count, ..Default::default() });
        cx.simulate_event(MouseUpEvent { position, button: MouseButton::Left, click_count, ..Default::default() });
    }
    draw(cx);
}

fn open_history(cx: &mut TestAppContext, records: Value) -> (std::sync::Arc<Recorder>, &mut VisualTestContext) {
    let (engine, view, cx) = open(cx, json!([]));
    answer(&engine, "history_list", records);
    answer(&engine, "task_activity_counts", json!({}));
    next_snapshot(&view, cx);
    click(cx, "nav-history");
    draw(cx);
    (engine, cx)
}

#[gpui_kit::test]
fn history_shows_the_engine_records_and_filters_them(cx: &mut TestAppContext) {
    let (engine, cx) = open_history(cx, json!([record("a", "one.pdf", "completed"), record("b", "two.bin", "failed")]));
    assert_eq!(params(&engine, "history_list")[0], json!({ "limit": 5000 }));
    assert_eq!(params(&engine, "task_activity_counts")[0], json!({ "ids": ["a", "b"] }));
    assert!(on_screen(cx, "hist-row-0") && on_screen(cx, "hist-row-1"));
    click(cx, "hfilt-failed");
    assert!(on_screen(cx, "hist-row-0") && !on_screen(cx, "hist-row-1"));
    click(cx, "hfilt-cancelled");
    assert!(!on_screen(cx, "hist-row-0"));
    click(cx, "hfilt-all");
    click(cx, "history-search");
    cx.simulate_input("two");
    draw(cx);
    assert!(on_screen(cx, "hist-row-0") && !on_screen(cx, "hist-row-1"));
    assert!(on_screen(cx, "hist-retry-0"), "the search kept the failed one");
}

#[gpui_kit::test]
fn history_details_ask_for_the_timeline(cx: &mut TestAppContext) {
    let (engine, cx) = open_history(cx, json!([record("a", "one.pdf", "failed")]));
    answer(&engine, "task_timeline", json!({ "events": [], "captchas": { "total": 0 } }));
    let closed = cx.debug_bounds("hist-row-0").unwrap();
    click(cx, "hist-expand-0");
    assert_eq!(params(&engine, "task_timeline"), [json!({ "id": "a" })]);
    assert_eq!(cx.debug_bounds("hist-row-0").unwrap(), closed);
    double_click(cx, "hist-row-0");
    double_click(cx, "hist-row-0");
    assert_eq!(params(&engine, "task_timeline").len(), 2, "opened again after closing");
}

#[gpui_kit::test]
fn retry_adds_a_cleared_download_again_in_its_folder(cx: &mut TestAppContext) {
    let (engine, cx) = open_history(cx, json!([record("a", "one.pdf", "failed")]));
    click(cx, "hist-retry-0");
    assert_eq!(params(&engine, "add_task"), [json!({ "url": "https://host.test/one.pdf", "destination": "D:/Downloads" })]);
    assert_eq!(params(&engine, "download_task"), [json!({ "id": "new" })]);
    assert!(params(&engine, "retry_task").is_empty());
}

#[gpui_kit::test]
fn retry_does_not_restart_what_another_download_has(cx: &mut TestAppContext) {
    let (engine, cx) = open_history(cx, json!([record("a", "one.pdf", "failed")]));
    answer(&engine, "add_task", json!({ "id": "b", "display_name": "one.pdf", "duplicate": { "status": "finished", "existing_task_id": "b" } }));
    click(cx, "hist-retry-0");
    assert!(params(&engine, "download_task").is_empty(), "the other download is left alone");
    answer(&engine, "add_task", json!({ "id": "new" }));
    click(cx, "toast-action-0");
    assert_eq!(params(&engine, "add_task")[1], json!({ "url": "https://host.test/one.pdf", "destination": "D:/Downloads", "add_anyway": true }));
    assert_eq!(params(&engine, "download_task"), [json!({ "id": "new" })]);
}

#[gpui_kit::test]
fn retry_keeps_a_download_that_is_still_listed(cx: &mut TestAppContext) {
    let (engine, _, cx) = open(cx, json!([task("a", "failed")]));
    answer(&engine, "history_list", json!([]));
    click(cx, "nav-history");
    click(cx, "hist-retry-0");
    assert_eq!(params(&engine, "retry_task"), [json!({ "id": "a", "expected_revision": 7 })]);
    assert!(params(&engine, "add_task").is_empty());
}

#[gpui_kit::test]
fn removing_one_leaves_the_rest_and_the_files(cx: &mut TestAppContext) {
    let records = json!([record("a", "one.pdf", "completed"), record("b", "two.bin", "completed")]);
    let (engine, cx) = open_history(cx, records);
    right_click(cx, "hist-row-1");
    click(cx, "hist-menu-delete");
    assert_eq!(params(&engine, "history_clear"), [json!({ "task_ids": ["b"] })]);
    assert!(params(&engine, "delete_task").is_empty(), "nothing in Downloads to remove");
}

#[gpui_kit::test]
fn clear_completed_never_touches_downloads(cx: &mut TestAppContext) {
    let (engine, _, cx) = open(cx, json!([task("a", "completed"), task("x", "downloading")]));
    let records = json!([record("a", "one.pdf", "completed"), record("b", "two.bin", "failed")]);
    answer(&engine, "history_list", records);
    click(cx, "nav-history");
    draw(cx);
    click(cx, "hist-row-0");
    click(cx, "history-clear-completed");
    assert_eq!(params(&engine, "history_clear"), [json!({ "task_ids": ["a"] })]);
    assert!(!engine.sent().iter().any(|(method, _)| method.contains("delete") || method == "clear_completed"));
}

#[gpui_kit::test]
fn history_selection_follows_ctrl_shift_and_keys(cx: &mut TestAppContext) {
    let names = ["a.pdf", "b.pdf", "c.pdf", "d.pdf"];
    let (engine, cx) = open_history(cx, names.iter().map(|n| record(n, n, "completed")).collect());
    click(cx, "hist-row-0");
    let secondary = cx.update(|_, cx| Modifiers::secondary_key(cx));
    hold(cx, "hist-row-2", secondary);
    cx.simulate_keystrokes("delete");
    draw(cx);
    assert_eq!(params(&engine, "history_clear"), [json!({ "task_ids": ["a.pdf", "c.pdf"] })]);
    click(cx, "hist-row-1");
    hold(cx, "hist-row-3", Modifiers::shift());
    cx.simulate_keystrokes("escape");
    draw(cx);
    assert!(!on_screen(cx, "history-delete"));
    cx.simulate_keystrokes("secondary-a");
    draw(cx);
    click(cx, "history-delete");
    assert_eq!(params(&engine, "history_clear")[1], json!({ "task_ids": names }));
}

#[gpui_kit::test]
fn parts_of_one_archive_share_a_row(cx: &mut TestAppContext) {
    let records = json!([record("2", "Show.part02.rar", "completed"), record("1", "Show.part01.rar", "completed")]);
    let (engine, cx) = open_history(cx, records);
    assert!(on_screen(cx, "hist-row-0") && !on_screen(cx, "hist-row-1"));
    click(cx, "hist-expand-0");
    assert!(on_screen(cx, "hist-row-2"));
    click(cx, "hist-row-0");
    click(cx, "history-delete");
    assert_eq!(params(&engine, "history_clear"), [json!({ "task_ids": ["1", "2"] })]);
}

#[gpui_kit::test]
fn five_thousand_entries_draw_only_what_shows(cx: &mut TestAppContext) {
    let records = (0..5000).map(|n| record(&n.to_string(), &format!("file {n}.pdf"), "completed")).collect();
    let (engine, cx) = open_history(cx, records);
    assert!(on_screen(cx, "hist-row-0") && !on_screen(cx, "hist-row-60"));
    let sizes: Vec<usize> = params(&engine, "task_activity_counts").iter().map(|p| p["ids"].as_array().unwrap().len()).collect();
    assert_eq!(sizes, [2000, 2000, 1000], "the engine takes 2000 at a time");
    let start = std::time::Instant::now();
    for _ in 0..20 {
        cx.update(|window, cx| window.draw(cx).clear(cx));
    }
    let frame = start.elapsed() / 20;
    assert!(frame.as_millis() < 60, "one frame took {frame:?} in a debug build");
}

#[gpui_kit::test]
fn both_pages_fit_a_small_window(cx: &mut TestAppContext) {
    let (_, cx) = open_history(cx, json!([record("a", "one.pdf", "failed")]));
    cx.simulate_resize(size(px(900.0), px(600.0)));
    draw(cx);
    for selector in ["history-search", "hist-row-0", "hist-retry-0"] {
        assert!(cx.debug_bounds(selector).unwrap().right() <= px(900.0), "{selector} is cut off");
    }
    click(cx, "nav-captchas");
    cx.simulate_keystrokes("secondary-= secondary-=");
    draw(cx);
    assert!(cx.debug_bounds("cap-open-browser").unwrap().right() <= px(900.0));
}

fn challenge(id: &str, kind: &str) -> Value {
    json!({
        "id": id, "captcha_type": kind, "provider_id": "host", "status": "pending", "time_remaining": 90,
        "loopback_url": "http://127.0.0.1:9/c", "params": { "page_url": "https://host.test/page" },
        "lifecycle": { "state": "manual_required", "generation": 3, "next_action": "answer" },
    })
}

fn open_waiting(cx: &mut TestAppContext, list: Value) -> (std::sync::Arc<Recorder>, &mut VisualTestContext) {
    let (engine, view, cx) = open(cx, json!([]));
    waiting(&engine, list);
    next_snapshot(&view, cx);
    click(cx, "nav-captchas");
    (engine, cx)
}

#[gpui_kit::test]
fn a_picture_captcha_takes_typed_characters(cx: &mut TestAppContext) {
    let mut picture = challenge("c1", "image_text");
    picture["params"]["image_data"] = json!(PIXEL);
    let (engine, cx) = open_waiting(cx, json!([picture]));
    assert!(on_screen(cx, "captcha-card-0"), "Waiting opens first when something waits");
    click(cx, "captcha-submit-0");
    assert!(params(&engine, "captcha_solve").is_empty(), "nothing typed yet");
    click(cx, "captcha-answer");
    cx.simulate_input("K7P2");
    cx.simulate_keystrokes("enter");
    draw(cx);
    assert_eq!(params(&engine, "captcha_solve"), [json!({ "challenge_id": "c1", "solution": { "text": "K7P2" }, "generation": 3 })]);
}

#[gpui_kit::test]
fn tokens_links_solver_browser_and_skip(cx: &mut TestAppContext) {
    let (engine, cx) = open_waiting(cx, json!([challenge("c1", "turnstile")]));
    let solve = |solution: Value| json!({ "challenge_id": "c1", "solution": solution, "generation": 3 });
    click(cx, "captcha-answer");
    cx.simulate_input("token-1");
    draw(cx);
    click(cx, "captcha-submit-0");
    let link = "https://host.test/file.zip";
    click(cx, "captcha-answer");
    cx.simulate_input(link);
    draw(cx);
    click(cx, "captcha-submit-0");
    click(cx, "captcha-auto-0");
    let sent = params(&engine, "captcha_solve");
    assert_eq!(sent, [solve(json!({ "token": "token-1" })), solve(json!({ "link": link, "token": link, "direct": link })), solve(json!({}))]);

    answer(&engine, "captcha_handoff_open", json!({ "outcome": "opened", "url": "https://host.test/page" }));
    click(cx, "captcha-browser-0");
    assert_eq!(params(&engine, "captcha_handoff_open"), [json!({ "challenge_id": "c1", "generation": 3 })]);
    assert_eq!(cx.opened_url().as_deref(), Some("https://host.test/page"));
    click(cx, "captcha-skip-0");
    assert_eq!(params(&engine, "captcha_skip"), [json!({ "challenge_id": "c1", "scope": "single", "generation": 3 })]);
}

#[gpui_kit::test]
fn a_refused_answer_keeps_what_was_typed(cx: &mut TestAppContext) {
    let (engine, cx) = open_waiting(cx, json!([challenge("c1", "turnstile")]));
    answer(&engine, "captcha_solve", json!({ "success": false, "outcome": "stale" }));
    click(cx, "captcha-answer");
    cx.simulate_input("token-1");
    draw(cx);
    click(cx, "captcha-submit-0");
    assert!(on_screen(cx, "captcha-dismiss"), "the reason is shown");
    click(cx, "captcha-submit-0");
    assert_eq!(params(&engine, "captcha_solve").len(), 2, "the text is still there to send");
}

#[gpui_kit::test]
fn a_click_picture_opens_over_any_page(cx: &mut TestAppContext) {
    let (engine, view, cx) = open(cx, json!([]));
    let mut picture = challenge("c1", "positional_click");
    picture["params"]["image_data"] = json!(PIXEL);
    waiting(&engine, json!([picture]));
    next_snapshot(&view, cx);
    draw(cx);
    let area = cx.debug_bounds("click-check-picture").expect("the dialog shows on Downloads");
    cx.simulate_click(point(area.origin.x + area.size.width * 0.5, area.origin.y + area.size.height * 0.5), Modifiers::default());
    draw(cx);
    let sent = &params(&engine, "captcha_solve")[0];
    let near_half = |value: &Value| (value.as_f64().unwrap() - 0.5).abs() < 0.01;
    assert_eq!((&sent["challenge_id"], &sent["generation"]), (&json!("c1"), &json!(3)));
    assert!(near_half(&sent["solution"]["click"]["x"]) && near_half(&sent["solution"]["click"]["y"]), "{sent}");
    click(cx, "click-check-skip");
    assert_eq!(params(&engine, "captcha_skip").len(), 1);
}

#[gpui_kit::test]
fn new_captchas_open_the_browser_only_when_asked(cx: &mut TestAppContext) {
    let (engine, view, cx) = open(cx, json!([]));
    waiting(&engine, json!([challenge("c1", "turnstile")]));
    next_snapshot(&view, cx);
    assert_eq!(cx.opened_url(), None);
    let settings = json!({ "general": { "onboardingCompleted": true }, "captcha": { "captchaAutoOpenManual": true } });
    engine.sections.lock().unwrap().insert("settings".into(), settings);
    next_snapshot(&view, cx);
    assert_eq!(cx.opened_url().as_deref(), Some("https://host.test/page"), "Turnstile needs the site's own page");
    waiting(&engine, json!([challenge("c1", "turnstile"), challenge("c2", "hcaptcha")]));
    next_snapshot(&view, cx);
    assert_eq!(cx.opened_url().as_deref(), Some("http://127.0.0.1:9/c"));
}

#[gpui_kit::test]
fn captcha_history_and_shortlinks_come_from_the_engine(cx: &mut TestAppContext) {
    let (engine, _, cx) = open(cx, json!([]));
    answer(&engine, "captcha_history", json!([{ "outcome": "solved", "type_label": "Turnstile" }, { "outcome": "failed" }]));
    answer(&engine, "shortlink_history", json!([]));
    let url = "https://host.test/f";
    answer(&engine, "shortlink_resolve", json!({ "final_url": url, "hops": [{ "hop_number": 1, "strategy": "http_redirect" }] }));
    click(cx, "nav-captchas");
    assert_eq!(params(&engine, "captcha_history")[0], json!({ "limit": 200 }));
    click(cx, "capfilt-solved");
    click(cx, "captab-shortlinks");
    assert_eq!(params(&engine, "shortlink_history")[0], json!({ "limit": 30 }));
    click(cx, "shortlink-box");
    cx.simulate_input("https://short.test/x");
    draw(cx);
    click(cx, "shortlink-go");
    let asked = json!({ "url": "https://short.test/x", "method": "GET", "form_data": null, "explore": true });
    assert_eq!(params(&engine, "shortlink_resolve"), [asked]);
    click(cx, "shortlink-copy");
    assert_eq!(cx.read_from_clipboard().and_then(|c| c.text()).as_deref(), Some(url));
    click(cx, "shortlink-download");
    assert!(engine.sent().iter().any(|(method, p)| method == "add_task" && p["url"] == url), "{:?}", engine.sent());
}

#[gpui_kit::test]
fn solvers_save_keys_and_install_browsers(cx: &mut TestAppContext) {
    let (engine, _, cx) = open(cx, json!([]));
    let solver = json!({ "id": "twocaptcha", "name": "2Captcha", "enabled": false, "priority": 1, "has_key": true, "masked_key": "ab***" });
    answer(&engine, "captcha_get_config", json!({ "solvers": [solver] }));
    answer(&engine, "clearcote_status", json!({ "installed": false, "supported": true }));
    answer(&engine, "camoufox_status", json!({ "installed": true, "supported": true, "version": "1", "size_mb": 10 }));
    for idle in ["clearcote_install_progress", "camoufox_install_progress", "stealth_browsers_install_progress"] {
        answer(&engine, idle, json!({ "running": false }));
    }
    answer(&engine, "flaresolverr_check_health", json!({ "available": false, "endpoint": "http://127.0.0.1:8191" }));
    answer(&engine, "captcha_check_balance", json!({ "balance": 2.5 }));
    click(cx, "nav-captchas");
    click(cx, "captab-solvers");
    draw(cx);
    let config = |solver: Value| json!({ "config": { "solvers": [solver] } });
    click(cx, "solver-use-twocaptcha");
    click(cx, "solver-key");
    cx.simulate_input("secret");
    draw(cx);
    click(cx, "solver-save-twocaptcha");
    let saved = params(&engine, "captcha_set_config");
    assert_eq!(saved, [config(json!({ "id": "twocaptcha", "enabled": true })), config(json!({ "id": "twocaptcha", "api_key": "secret" }))]);
    click(cx, "solver-balance-twocaptcha");
    assert_eq!(params(&engine, "captcha_check_balance"), [json!({ "solver_id": "twocaptcha" })]);

    click(cx, "camoufox-uninstall");
    assert_eq!(params(&engine, "camoufox_uninstall").len(), 1);
    click(cx, "clearcote-install");
    assert_eq!(params(&engine, "clearcote_install_start"), [json!({})]);
    click(cx, "solvers-install");
    assert_eq!(params(&engine, "stealth_browsers_install_start"), [json!({ "targets": ["node", "clearcote", "camoufox"] })]);
    click(cx, "flare-save");
    assert_eq!(params(&engine, "flaresolverr_configure"), [json!({ "endpoint": "http://127.0.0.1:8191" })]);
}

#[gpui_kit::test]
fn an_engine_error_is_shown_not_hidden(cx: &mut TestAppContext) {
    let (engine, _, cx) = open(cx, json!([]));
    *engine.refuse.lock().unwrap() = Some("database is locked");
    click(cx, "nav-history");
    draw(cx);
    assert!(on_screen(cx, "error-note"));
    assert_eq!(engine.request("x", json!({})), Err("database is locked".into()));
}
