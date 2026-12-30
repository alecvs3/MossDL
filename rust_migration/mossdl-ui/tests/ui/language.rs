//! The pages in another language: what was English text in the code must follow the setting.

use gpui_kit::TestAppContext;
use serde_json::json;

use gpui_kit::VisualTestContext;

use crate::support::{click, draw, open, right_click, task, Recorder};

/// Per page: labels that were English text in the code, and their German text.
const PAGES: [(&str, &[(&str, &str)]); 6] = [
    ("nav-downloads", &[("Progress", "Fortschritt"), ("Filter downloads (Ctrl+F)", "Downloads filtern (Ctrl+F)"), ("ADD URL", "URL HINZUFÜGEN")]),
    ("nav-explore", &[("Check visible links", "Sichtbare Links prüfen"), ("Select everything shown", "Alles Angezeigte auswählen")]),
    ("nav-captchas", &[("Solve automatically", "Automatisch lösen"), ("Open in browser", "Im Browser öffnen")]),
    ("nav-routes", &[("Check all servers", "Alle Server prüfen"), ("Find a provider", "Anbieter suchen")]),
    ("nav-history", &[("Search history", "Verlauf durchsuchen"), ("Show download history", "")]),
    ("nav-settings", &[("Plugins", "Plugins"), ("General", "Allgemein")]),
];

/// Shortcuts are named as on this system.
fn shown(text: &str) -> String {
    if cfg!(target_os = "macos") { text.replace("Ctrl", "⌘") } else { text.into() }
}

#[gpui_kit::test]
fn the_pages_follow_the_chosen_language(cx: &mut TestAppContext) {
    let (engine, view, cx) = open(cx, json!([task("a", "failed"), task("b", "paused")]));
    engine.sections.lock().unwrap().insert(
        "settings".into(),
        json!({ "general": { "onboardingCompleted": true }, "appearance": { "themeName": "graphite", "language": "de" } }),
    );
    view.update(cx, |app, cx| app.refresh(cx));
    draw(cx);
    for (nav, texts) in PAGES {
        click(cx, nav);
        let labels: Vec<String> = cx
            .update(|window, _| gpui_kit::base::test_support::snapshots(window))
            .iter()
            .filter_map(|s| s.label().map(str::to_string))
            .collect();
        for (english, german) in texts.iter().map(|&(english, german)| (shown(english), shown(german))) {
            if english != german {
                assert!(!labels.iter().any(|l| *l == english), "{nav} still says “{english}”");
            }
            if !german.is_empty() {
                assert!(labels.iter().any(|l| *l == german), "{nav} lacks “{german}”: {labels:?}");
            }
        }
    }
}

fn german<'a>(cx: &mut TestAppContext, tasks: serde_json::Value) -> (std::sync::Arc<Recorder>, &mut VisualTestContext) {
    let (engine, view, cx) = open(cx, tasks);
    engine.sections.lock().unwrap().insert(
        "settings".into(),
        json!({ "general": { "onboardingCompleted": true }, "appearance": { "themeName": "graphite", "language": "de" } }),
    );
    view.update(cx, |app, cx| app.refresh(cx));
    draw(cx);
    (engine, cx)
}

fn labels(cx: &mut VisualTestContext) -> Vec<String> {
    cx.update(|window, _| gpui_kit::base::test_support::snapshots(window)).iter().filter_map(|s| s.label().map(str::to_string)).collect()
}

#[gpui_kit::test]
fn shortcuts_are_named_in_the_chosen_language(cx: &mut TestAppContext) {
    let (_engine, cx) = german(cx, json!([]));
    click(cx, "nav-settings");
    click(cx, "stab-shortcuts");
    let labels = labels(cx);
    assert!(labels.iter().any(|l| l == "Tastenkürzel für Alle pausieren entfernen"), "{labels:?}");
    assert!(!labels.iter().any(|l| l.starts_with("Remove shortcut")), "{labels:?}");
}

#[gpui_kit::test]
fn explore_rows_and_menus_follow_the_chosen_language(cx: &mut TestAppContext) {
    let (engine, cx) = german(cx, json!([]));
    engine.answers.lock().unwrap().insert("list_events", json!([]));
    engine.answers.lock().unwrap().insert("capture_review_list", json!({ "batches": [] }));
    engine.answers.lock().unwrap().insert("explore_file_details", json!({}));
    engine.answers.lock().unwrap().insert(
        "crawl_page_matrix",
        json!({ "url": "https://site.test/files", "title": "All files", "elements": [{ "id": "1", "tag": "a", "text": "a.zip", "target_url": "https://files.test/a.zip",
            "host": "files.test", "score": 90, "file_kind": "archives", "filename_hint": "a.zip", "category": "high_utility", "followable": false }] }),
    );
    click(cx, "nav-explore");
    draw(cx);
    cx.simulate_keystrokes("secondary-l");
    cx.simulate_input("https://site.test/files");
    cx.simulate_keystrokes("enter");
    draw(cx);
    draw(cx);
    right_click(cx, "explore-row-2");
    let labels = labels(cx).join("\n");
    assert!(labels.contains("Dateinamen kopieren"), "{labels}");
    assert!(!labels.contains("Copy file name"), "{labels}");
}

#[gpui_kit::test]
fn provider_setup_and_menus_follow_the_chosen_language(cx: &mut TestAppContext) {
    let (engine, cx) = german(cx, json!([]));
    engine.answers.lock().unwrap().insert("routes_list", json!([{ "id": "direct", "kind": "direct", "enabled": true }]));
    cx.simulate_resize(gpui_kit::size(gpui_kit::px(1280.0), gpui_kit::px(1600.0)));
    click(cx, "nav-routes");
    draw(cx);
    let list = labels(cx).join("\n");
    assert!(!list.contains("native."), "{list}");
    right_click(cx, "vpn-prov-mullvad");
    let menu = labels(cx).join("\n");
    assert!(menu.contains("Open-Source-Anleitung (gluetun-Wiki)"), "{menu}");
    assert!(!menu.contains("Open-source guide"), "{menu}");
    cx.simulate_keystrokes("escape");
    click(cx, "vpn-prov-mullvad");
    let setup = labels(cx).join("\n");
    assert!(setup.contains(".conf-Dateien hier ablegen oder durchsuchen"), "{setup}");
}

#[gpui_kit::test]
fn the_account_form_follows_the_chosen_language(cx: &mut TestAppContext) {
    let (_engine, cx) = german(cx, json!([]));
    click(cx, "nav-settings");
    click(cx, "stab-accounts");
    click(cx, "account-add");
    let form = labels(cx).join("\n");
    assert!(form.contains("Neues Konto"), "{form}");
    assert!(!form.contains("New account") && !form.contains("native."), "{form}");
}
