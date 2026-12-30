//! The Settings page against a recording engine: what it sends, and what it shows without answers.

use gpui_kit::{Entity, TestAppContext, VisualTestContext};
use mossdl_ui::shell_view::MossdlAppView;
use serde_json::{json, Value};

use crate::support::{click, draw, open, Recorder};

fn settings<'a>(
    cx: &'a mut TestAppContext,
    sections: Value,
    answers: &[(&'static str, Value)],
) -> (std::sync::Arc<Recorder>, Entity<MossdlAppView>, &'a mut VisualTestContext) {
    let (engine, view, vcx) = open(cx, json!([]));
    engine.sections.lock().unwrap().extend(sections.as_object().unwrap().clone());
    engine.answers.lock().unwrap().extend(answers.iter().cloned());
    view.update(vcx, |app, cx| app.refresh(cx));
    draw(vcx);
    click(vcx, "nav-settings");
    (engine, view, vcx)
}

fn sent(engine: &Recorder, method: &str) -> Vec<Value> {
    engine.sent().into_iter().filter(|(m, _)| m == method).map(|(_, params)| params).collect()
}

fn saved(engine: &Recorder) -> Vec<Value> {
    sent(engine, "ui_settings_update").into_iter().map(|p| p["settings"].clone()).collect()
}

fn type_into(vcx: &mut VisualTestContext, selector: &'static str, text: &str) {
    click(vcx, selector);
    vcx.simulate_keystrokes("secondary-a");
    vcx.simulate_input(text);
    vcx.simulate_keystrokes("enter");
    draw(vcx);
}

/// Tabs are clicked; rows further down are reached with the search box, which shows the same control.
fn search(vcx: &mut VisualTestContext, view: &Entity<MossdlAppView>, query: &str) {
    view.update(vcx, |app, cx| app.dispatch(mossdl_ui_model::actions::UiAction::Navigate("settings".into()), cx));
    vcx.simulate_keystrokes("secondary-f");
    vcx.simulate_keystrokes("secondary-a");
    vcx.simulate_input(query);
    draw(vcx);
}

#[gpui_kit::test]
fn switches_lists_and_typed_text_reach_the_engine(cx: &mut TestAppContext) {
    let (engine, view, vcx) = settings(cx, json!({}), &[]);
    click(vcx, "sw-autoStart");
    assert_eq!(saved(&engine).last(), Some(&json!({ "general": { "autoStart": false } })));

    search(vcx, &view, "speed cap");
    type_into(vcx, "speedLimitVal", "25");
    assert_eq!(saved(&engine).last(), Some(&json!({ "network": { "speedLimitVal": 25 } })));

    search(vcx, &view, "subtitles");
    click(vcx, "sel-mediaSubtitles");
    click(vcx, "opt-sidecar");
    assert_eq!(saved(&engine).last(), Some(&json!({ "media": { "mediaSubtitles": "sidecar" } })));

    search(vcx, &view, "unpack while");
    click(vcx, "sel-directUnpackMode");
    click(vcx, "opt-never");
    assert_eq!(saved(&engine).last(), Some(&json!({ "general": { "directUnpackMode": "never" } })));
}

#[gpui_kit::test]
fn settings_that_need_a_second_call_make_it(cx: &mut TestAppContext) {
    let (engine, view, vcx) = settings(cx, json!({}), &[]);
    click(vcx, "sw-startWithWindows");
    let calls = sent(&engine, "app_set_autostart");
    assert_eq!(calls[0]["enabled"], true);
    assert!(calls[0]["command"].as_str().is_some_and(|c| c.starts_with('"')), "{calls:?}");

    click(vcx, "sw-clipboardWatcher");
    assert_eq!(sent(&engine, "clipboard_set_enabled"), [json!({ "enabled": true })]);

    search(vcx, &view, "flaresolverr");
    click(vcx, "sw-captchaFlare");
    type_into(vcx, "captchaFlareEndpoint", "http://127.0.0.1:9999");
    assert_eq!(sent(&engine, "flaresolverr_configure"), [json!({ "endpoint": "http://127.0.0.1:9999" })]);
}

#[gpui_kit::test]
fn a_proxy_is_saved_only_with_a_usable_address(cx: &mut TestAppContext) {
    let (engine, view, vcx) = settings(cx, json!({}), &[]);
    search(vcx, &view, "proxy");
    click(vcx, "sw-proxy");
    assert!(saved(&engine).is_empty(), "the switch alone must not save");
    type_into(vcx, "proxyAddr", "nonsense");
    assert!(saved(&engine).is_empty());
    type_into(vcx, "proxyAddr", "127.0.0.1:8080");
    assert_eq!(saved(&engine), [json!({ "network": { "proxy": true, "proxyAddr": "127.0.0.1:8080" } })]);
}

#[gpui_kit::test]
fn captcha_solving_asks_before_it_turns_on(cx: &mut TestAppContext) {
    let (engine, view, vcx) = settings(cx, json!({}), &[]);
    search(vcx, &view, "automated captcha solving");
    click(vcx, "sw-captchaMaster");
    assert!(saved(&engine).is_empty(), "disabled until the risks are accepted");
    search(vcx, &view, "accept the risks");
    click(vcx, "sw-captchaAcknowledged");
    click(vcx, "stab-captcha");
    click(vcx, "sw-captchaMaster");
    assert!(vcx.debug_bounds("captcha-confirm").is_some());
    assert_eq!(saved(&engine).len(), 1);
    click(vcx, "captcha-enable");
    assert_eq!(saved(&engine).last(), Some(&json!({ "captcha": { "captchaMaster": true } })));
}

#[gpui_kit::test]
fn captcha_solving_asks_also_when_found_by_search(cx: &mut TestAppContext) {
    let (engine, view, vcx) = settings(cx, json!({}), &[]);
    search(vcx, &view, "accept the risks");
    click(vcx, "sw-captchaAcknowledged");
    search(vcx, &view, "automated captcha solving");
    click(vcx, "sw-captchaMaster");
    assert!(vcx.debug_bounds("captcha-confirm").is_some(), "the switch must not seem to do nothing");
    click(vcx, "captcha-enable");
    assert_eq!(saved(&engine).last(), Some(&json!({ "captcha": { "captchaMaster": true } })));
}

#[gpui_kit::test]
fn an_account_is_added_and_removed_through_the_engine(cx: &mut TestAppContext) {
    let accounts = json!([{ "id": "acc-1", "provider_id": "real-debrid", "label": "Mine", "state": "unverified" }]);
    let (engine, view, vcx) = settings(cx, json!({ "accounts": accounts }), &[("account_create", json!({ "state": "unverified" }))]);
    click(vcx, "stab-accounts");
    click(vcx, "account-add");
    click(vcx, "account-provider");
    click(vcx, "opt-torbox");
    type_into(vcx, "account-label", "Box");
    type_into(vcx, "account-secret", "test-token");
    click(vcx, "account-save");
    let created = json!({ "provider_id": "torbox", "label": "Box", "account_type": "api_key", "secret_value": "test-token", "verify": false });
    assert_eq!(sent(&engine, "account_create"), [created]);
    assert!(vcx.debug_bounds("account-form").is_none());
    view.read_with(vcx, |app, _| assert_eq!(app.model.toasts, ["Saved 'Box' (not yet checked with the provider)"]));

    click(vcx, "account-remove-0");
    assert!(sent(&engine, "account_delete").is_empty(), "the first press only asks");
    click(vcx, "account-remove-0");
    assert_eq!(sent(&engine, "account_delete"), [json!({ "account_id": "acc-1" })]);
}

#[gpui_kit::test]
fn a_refused_account_keeps_the_form_and_says_why(cx: &mut TestAppContext) {
    let (engine, view, vcx) = settings(cx, json!({ "accounts": [] }), &[]);
    click(vcx, "stab-accounts");
    click(vcx, "account-add");
    type_into(vcx, "account-label", "A");
    type_into(vcx, "account-secret", "b");
    *engine.refuse.lock().unwrap() = Some("no keyring");
    click(vcx, "account-save");
    assert!(vcx.debug_bounds("account-form").is_some());
    assert!(vcx.debug_bounds("error-note").is_some());
    view.read_with(vcx, |app, _| assert!(app.model.toasts.is_empty(), "{:?}", app.model.toasts));
}

#[gpui_kit::test]
fn plugins_come_from_the_engine_and_can_be_turned_off(cx: &mut TestAppContext) {
    let providers = json!([{ "id": "alpha", "display_name": "Alpha", "hosts": ["alpha.test"], "enabled": true, "capabilities": [], "category": "video" }]);
    let (engine, _, vcx) = settings(cx, json!({ "providers": providers }), &[("set_plugin_state", json!({ "enabled": false }))]);
    click(vcx, "stab-plugins");
    assert!(vcx.debug_bounds("plugin-alpha").is_some());
    click(vcx, "sw-plugin-alpha");
    click(vcx, "sw-plugin-alpha");
    let calls = sent(&engine, "set_plugin_state");
    assert_eq!(calls, [json!({ "plugin_id": "alpha", "enabled": false }), json!({ "plugin_id": "alpha", "enabled": true })]);
    click(vcx, "plcat-audio");
    assert!(vcx.debug_bounds("plugin-alpha").is_none());
}

#[gpui_kit::test]
fn media_tools_show_only_what_the_engine_says(cx: &mut TestAppContext) {
    let answers = [
        ("media_capabilities", json!({ "ffmpeg_available": false, "ytdlp_version": "1.0" })),
        ("media_components", json!({ "running": false, "percent": 0, "auto": false, "gallery": "2.0", "available": true })),
    ];
    let (engine, _, vcx) = settings(cx, json!({}), &answers);
    click(vcx, "stab-media");
    let asked: Vec<Value> = sent(&engine, "media_components");
    // Two questions at once, in any order.
    assert!(asked.len() == 2 && ["status", "rar_status"].iter().all(|action| asked.contains(&json!({ "action": action }))), "{asked:?}");
    assert!(vcx.debug_bounds("media-progress").is_none());
}

#[gpui_kit::test]
fn a_tab_without_an_answer_says_why(cx: &mut TestAppContext) {
    let (engine, _, vcx) = settings(cx, json!({}), &[]);
    *engine.refuse.lock().unwrap() = Some("engine is off");
    click(vcx, "stab-network");
    click(vcx, "stab-accounts");
    assert!(vcx.debug_bounds("error-note").is_some());
    assert!(vcx.debug_bounds("account-remove-0").is_none());
}

#[gpui_kit::test]
fn shortcuts_rebind_persists_and_executes_immediately(cx: &mut TestAppContext) {
    let (engine, view, vcx) = settings(cx, json!({}), &[]);
    click(vcx, "stab-shortcuts");
    assert!(vcx.debug_bounds("sc-intro").is_some());
    assert!(vcx.debug_bounds("sc-row-add-clipboard").is_some());
    assert!(vcx.debug_bounds("sc-row-pause-all").is_some());
    assert!(vcx.debug_bounds("sc-reset-all").is_none());

    // Escape cancels recording without saving.
    click(vcx, "sc-change-pause-all");
    assert!(vcx.debug_bounds("sc-recording-pause-all").is_some());
    vcx.simulate_keystrokes("escape");
    draw(vcx);
    assert!(vcx.debug_bounds("sc-recording-pause-all").is_none());
    assert!(saved(&engine).is_empty());

    // Bare Tab is rejected while recording stays active; Ctrl+Shift+Z records and persists.
    click(vcx, "sc-change-pause-all");
    vcx.simulate_keystrokes("tab");
    draw(vcx);
    assert!(vcx.debug_bounds("sc-recording-pause-all").is_some(), "bare Tab must not be bound");
    vcx.simulate_keystrokes("secondary-shift-z");
    draw(vcx);
    assert!(vcx.debug_bounds("sc-recording-pause-all").is_none());
    assert!(vcx.debug_bounds("sc-reset-pause-all").is_some());
    assert!(vcx.debug_bounds("sc-reset-all").is_some());
    assert_eq!(
        saved(&engine).last(),
        Some(&json!({ "general": { "hotkeys": "{\"pause-all\":[\"ctrl+shift+z\"]}" } }))
    );

    // Old shortcut is released; new shortcut fires immediately.
    vcx.simulate_keystrokes("secondary-shift-p");
    draw(vcx);
    assert!(sent(&engine, "tasks_pause_all").is_empty(), "old default binding must be released");
    vcx.simulate_keystrokes("secondary-shift-z");
    draw(vcx);
    assert_eq!(sent(&engine, "tasks_pause_all").len(), 1, "new binding must execute immediately");
    let ctrl = if cfg!(target_os = "macos") { "⌘" } else { "Ctrl" };
    view.read_with(vcx, |app, _| {
        let map = mossdl_ui::hotkeys::parse_hotkey_map(app.model.settings.get_str("general", "hotkeys").unwrap_or(""));
        assert_eq!(mossdl_ui::hotkeys::primary_menu_label("pause-all", &map), Some(format!("{ctrl}+Shift+Z")));
    });
}

#[gpui_kit::test]
fn shortcuts_conflicts_clear_and_reset_work(cx: &mut TestAppContext) {
    let (engine, _, vcx) = settings(cx, json!({}), &[]);
    click(vcx, "stab-shortcuts");

    // Rebinding Pause all to Resume all's key steals it cleanly (no silent clash).
    click(vcx, "sc-change-pause-all");
    vcx.simulate_keystrokes("secondary-shift-r");
    draw(vcx);
    assert!(vcx.debug_bounds("sc-conflict-banner").is_none());

    // Resetting Resume all restores Ctrl+Shift+R, surfacing a visible clash on both rows.
    click(vcx, "sc-reset-resume-all");
    assert!(vcx.debug_bounds("sc-conflict-banner").is_some());
    assert!(vcx.debug_bounds("sc-clash-pause-all").is_some());
    assert!(vcx.debug_bounds("sc-clash-resume-all").is_some());

    // Clearing Pause all resolves the clash.
    click(vcx, "sc-clear-pause-all");
    assert!(vcx.debug_bounds("sc-conflict-banner").is_none());

    // Binding a fixed shortcut (Ctrl+A) highlights a conflict on both rows.
    click(vcx, "sc-change-pause-all");
    vcx.simulate_keystrokes("secondary-a");
    draw(vcx);
    assert!(vcx.debug_bounds("sc-conflict-banner").is_some());
    assert!(vcx.debug_bounds("sc-clash-pause-all").is_some());
    assert!(vcx.debug_bounds("sc-clash-select-all").is_some());

    // Reset all restores clean defaults and saves empty string.
    click(vcx, "sc-reset-all");
    assert!(vcx.debug_bounds("sc-conflict-banner").is_none());
    assert!(vcx.debug_bounds("sc-reset-all").is_none());
    assert_eq!(saved(&engine).last(), Some(&json!({ "general": { "hotkeys": "" } })));
}

#[gpui_kit::test]
fn shortcuts_never_eat_typed_text_or_leak_through_modals(cx: &mut TestAppContext) {
    let (engine, view, vcx) = settings(cx, json!({}), &[]);
    click(vcx, "stab-shortcuts");

    // Rebind Pause all to single letter "k".
    click(vcx, "sc-change-pause-all");
    vcx.simulate_keystrokes("k");
    draw(vcx);

    // Typing "k" inside Settings search must NOT fire Pause all and MUST reach the input.
    vcx.simulate_keystrokes("secondary-f");
    vcx.simulate_input("k");
    draw(vcx);
    assert!(sent(&engine, "tasks_pause_all").is_empty(), "typing in search must not trigger single-key shortcut");
    assert!(vcx.debug_bounds("settings-search-clear").is_some(), "typed 'k' must reach the search input");

    // Clicking Clear returns focus to root; opening Add URL modal blocks Pause all too.
    click(vcx, "settings-search-clear");
    vcx.simulate_keystrokes("secondary-n");
    draw(vcx);
    assert!(view.read_with(vcx, |app, _| app.model.has_open_modal()));
    vcx.simulate_keystrokes("k");
    draw(vcx);
    assert!(sent(&engine, "tasks_pause_all").is_empty(), "shortcuts must not leak behind open modals");
    vcx.simulate_keystrokes("escape");
    draw(vcx);
    assert!(view.read_with(vcx, |app, _| !app.model.has_open_modal()));
}

#[gpui_kit::test]
fn shortcuts_modal_and_settings_search_integrate(cx: &mut TestAppContext) {
    let (_, view, vcx) = settings(cx, json!({}), &[]);

    // Searching Settings for a shortcut name surfaces the interactive shortcut row.
    search(vcx, &view, "pause all");
    assert!(vcx.debug_bounds("sc-row-pause-all").is_some());
    assert!(vcx.debug_bounds("sc-change-pause-all").is_some());

    // Help -> Keyboard Shortcuts dialog opens and its button jumps to Settings -> Shortcuts.
    click(vcx, "settings-search-clear");
    click(vcx, "nav-downloads");
    click(vcx, "menu-help");
    click(vcx, "mi-help-shortcuts");
    assert!(vcx.debug_bounds("sc-open-settings").is_some());
    click(vcx, "sc-open-settings");
    view.read_with(vcx, |app, _| {
        assert!(app.model.modal_stack.is_empty());
        assert_eq!(app.model.active_page, "settings");
        assert_eq!(app.model.settings_tab, "shortcuts");
    });
}

#[gpui_kit::test]
fn an_accent_is_chosen_and_a_theme_brings_its_own(cx: &mut TestAppContext) {
    let (engine, view, cx) = open(cx, json!([]));
    view.update(cx, |app, cx| {
        app.model.active_page = "settings".into();
        app.model.settings_tab = "appearance".into();
        cx.notify();
    });
    draw(cx);
    let accent = |cx: &mut gpui_kit::VisualTestContext| view.read_with(cx, |app, _| app.look.accent);
    assert_eq!(accent(cx), None);
    click(cx, "accent-red");
    draw(cx);
    assert_eq!(accent(cx), Some(0xe81123));
    assert!(engine.sent().iter().any(|(_, params)| params["settings"]["appearance"]["colorAccent"] == "#E81123"));
    click(cx, "theme-card-indigo");
    draw(cx);
    assert_eq!(accent(cx), None);
    let sent = |key: &str, value: &str| engine.sent().iter().any(|(_, params)| params["settings"]["appearance"][key] == value);
    assert!(sent("themeName", "indigo") && sent("colorAccent", "#7c6cff"));
}
