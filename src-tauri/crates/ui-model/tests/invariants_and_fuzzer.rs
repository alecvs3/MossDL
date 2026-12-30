//! Comprehensive invariant tests, WCAG AA audit, and Zed-style seeded
//! deterministic state-machine fuzzer for `mossdl-ui-model`.

use mossdl_ui_model::actions::{UiAction, UiEffect};
use mossdl_ui_model::downloads::{compute_toolbar_buttons, DownloadItem, SortColumn, SortDir};
use mossdl_ui_model::events::{apply_task_event, EngineEvent};
use mossdl_ui_model::selection::SelectionMachine;
use mossdl_ui_model::settings::{SettingsSchema, SettingsState};
use mossdl_ui_model::shell::{AppUiModel, DEFAULT_ZOOM, MAX_ZOOM, MIN_ZOOM};
use mossdl_ui_model::theme_guard::{audit_theme_wcag_aa, ALL_THEMES};
use serde_json::json;

fn sample_item(id: &str, name: &str, state: &str, rev: i64) -> DownloadItem {
    DownloadItem {
        id: id.into(),
        name: name.into(),
        url: format!("https://example.test/{name}"),
        destination: format!("/downloads/{name}"),
        state: state.into(),
        size: 100_000,
        completed_bytes: if state == "completed" { 100_000 } else { 25_000 },
        speed_bps: if state == "downloading" { 5_000.0 } else { 0.0 },
        revision: rev,
        stage: Some(state.into()),
        error: if state == "failed" { Some("503".into()) } else { None },
        package_key: None,
        package_part_number: None,
        package_part_count: None,
        package_name: None,
        ..Default::default()
    }
}

#[test]
fn all_themes_pass_wcag_aa_contrast() {
    for theme in ALL_THEMES {
        let failures = audit_theme_wcag_aa(theme);
        assert!(failures.is_empty(), "WCAG AA failures: {failures:?}");
    }
}

#[test]
fn selection_machine_matches_ts_contract() {
    let order: Vec<String> = ["a", "b", "c", "d"].iter().map(|s| (*s).into()).collect();
    assert_eq!(SelectionMachine::select_range(&order, "b", "d"), vec!["b", "c", "d"]);
    assert_eq!(SelectionMachine::select_range(&order, "d", "b"), vec!["b", "c", "d"]);

    let mut sel = SelectionMachine::default();
    sel.ctrl_click("a");
    sel.shift_click("c", &order);
    assert_eq!(sel.selected_ids, vec!["a", "b", "c"]);

    sel.ctrl_click("b");
    assert_eq!(sel.selected_ids, vec!["a", "c"]);

    // Pruning removed rows drops dead IDs cleanly
    sel.prune(&["a".into(), "d".into()]);
    assert_eq!(sel.selected_ids, vec!["a"]);
}

#[test]
fn nested_escape_stack_and_modal_delete_isolation() {
    let mut app = AppUiModel::default();
    app.set_downloads(vec![sample_item("t1", "alpha.zip", "queued", 1)]);
    app.selection.ctrl_click("t1");

    // Open wizard + inner LanguagePicker dropdown
    app.wizard_visible = true;
    app.dropdown_open = Some("language".into());

    // Delete key MUST NOT leak while wizard is open
    assert!(!app.press_delete_key());
    assert!(app.modal_stack.is_empty());

    // First Escape closes ONLY dropdown, keeping wizard open!
    assert_eq!(app.press_escape(), "closed_dropdown");
    assert!(app.wizard_visible);

    // Search typing also suppresses Delete hotkey
    app.wizard_visible = false;
    app.focus_search();
    assert!(!app.press_delete_key());
    assert_eq!(app.press_escape(), "blurred_search");

    // Now Delete opens confirmation modal
    assert!(app.press_delete_key());
    assert_eq!(app.modal_stack.len(), 1);
    assert_eq!(app.press_escape(), "closed_modal");
    assert!(app.modal_stack.is_empty());
}

#[test]
fn stale_revision_events_are_strictly_rejected() {
    let mut item = sample_item("t1", "video.mkv", "downloading", 10);
    item.completed_bytes = 75_000;

    let stale = EngineEvent {
        id: 1,
        event_type: "TaskProgress".into(),
        task_id: Some("t1".into()),
        payload: json!({ "completed_bytes": 15_000, "revision": 4 }),
    };
    assert!(!apply_task_event(&mut item, &stale));
    assert_eq!(item.completed_bytes, 75_000);
    assert_eq!(item.revision, 10);

    let fresh = EngineEvent {
        id: 2,
        event_type: "TaskProgress".into(),
        task_id: Some("t1".into()),
        payload: json!({ "completed_bytes": 90_000, "revision": 11 }),
    };
    assert!(apply_task_event(&mut item, &fresh));
    assert_eq!(item.completed_bytes, 90_000);
    assert_eq!(item.revision, 11);
}

#[test]
fn multipart_package_expansion_survives_bucket_transition() {
    let mut app = AppUiModel::default();
    let mut parts = Vec::new();
    for i in 1..=3 {
        let mut d = sample_item(&format!("p{i}"), &format!("Mega.part{i}.rar"), "downloading", 1);
        d.package_key = Some("pkg:mega".into());
        d.package_part_number = Some(i);
        d.package_part_count = Some(3);
        parts.push(d);
    }
    app.set_downloads(parts);
    assert!(app.toggle_package_expanded("pkg:mega"));

    // Transition all 3 parts downloading -> completed (moves bucket)
    for d in &mut app.downloads {
        d.state = "completed".into();
        d.completed_bytes = d.size;
    }
    let state = app.to_canonical_state();
    let pkg_row = state.visible_rows.iter().find(|r| r.is_package).expect("package row");
    assert!(pkg_row.expanded, "Expanded package must stay open across bucket transition");
    assert_eq!(state.visible_rows.len(), 4); // 1 header + 3 parts
}

/// Deterministic xorshift64* PRNG (zero extra dependencies) for Zed-style seeded fuzzing.
fn next_u64(state: &mut u64) -> u64 {
    let mut x = *state;
    x ^= x >> 12;
    x ^= x << 25;
    x ^= x >> 27;
    *state = x;
    x.wrapping_mul(0x2545_F491_4F6C_DD1D)
}

#[test]
fn deterministic_seeded_ui_state_machine_fuzzer_500_steps() {
    for seed in [42_u64, 1337_u64, 99999_u64] {
        let mut rng = seed;
        let mut app = AppUiModel::default();
        app.set_downloads(vec![
            sample_item("t1", "alpha.zip", "downloading", 1),
            sample_item("t2", "beta.mp4", "paused", 1),
            sample_item("t3", "gamma.7z", "failed", 1),
            sample_item("t4", "delta.pdf", "completed", 1),
        ]);

        let pages = ["downloads", "explore", "captchas", "routes", "history", "settings"];
        for step in 0..500 {
            match next_u64(&mut rng) % 10 {
                0 => app.navigate(pages[(next_u64(&mut rng) as usize) % pages.len()]),
                1 => app.open_modal(format!("modal-{step}")),
                2 => { app.press_escape(); }
                3 => app.zoom_step(if next_u64(&mut rng) % 2 == 0 { 10 } else { -10 }),
                4 => app.zoom_reset(),
                5 => app.focus_search(),
                6 => {
                    let was_modal = app.has_open_modal();
                    let was_typing = app.search_focused;
                    let deleted = app.press_delete_key();
                    if was_modal || was_typing {
                        assert!(!deleted, "seed={seed} step={step}: Delete leaked!");
                    }
                }
                7 => {
                    let order = app.visual_order();
                    if let Some(id) = order.get((next_u64(&mut rng) as usize) % order.len().max(1)) {
                        app.selection.ctrl_click(id);
                    }
                }
                8 => {
                    let order = app.visual_order();
                    if let Some(id) = order.get((next_u64(&mut rng) as usize) % order.len().max(1)) {
                        app.selection.shift_click(id, &order);
                    }
                }
                _ => {
                    // Inject random stale or fresh event
                    let rev = ((next_u64(&mut rng) % 20) as i64) + 1;
                    let prev_rev = app.downloads[0].revision;
                    let prev_bytes = app.downloads[0].completed_bytes;
                    let ev = EngineEvent {
                        id: step as i64,
                        event_type: "TaskProgress".into(),
                        task_id: Some("t1".into()),
                        payload: json!({ "completed_bytes": rev * 1000, "revision": rev }),
                    };
                    app.apply_events(&[ev]);
                    if rev < prev_rev {
                        assert_eq!(app.downloads[0].completed_bytes, prev_bytes, "Stale event rewound bytes!");
                    }
                }
            }

            // Universal invariants checked on EVERY single transition!
            assert!((MIN_ZOOM..=MAX_ZOOM).contains(&app.zoom_percent), "Zoom out of bounds");
            let tb = compute_toolbar_buttons(&app.downloads, &app.selection);
            assert_eq!(tb.get("add-url"), Some(&true), "Add URL must always be enabled");
            let st = app.to_canonical_state();
            assert_eq!(st.selected_row_count, st.visible_rows.iter().filter(|r| r.selected).count());
        }
    }
}

#[test]
fn canonical_settings_schema_defaults_validation_and_search() {
    let schema = SettingsSchema::load();
    let expected_sections = [
        "general",
        "media",
        "network",
        "appearance",
        "notifications",
        "captcha",
        "routes",
    ];
    assert_eq!(schema.sections.len(), expected_sections.len());
    for section in expected_sections {
        assert!(schema.sections.contains_key(section), "Missing canonical section: {section}");
    }
    assert!(
        schema.sections["media"].len() >= 11,
        "Expected >= 11 media keys, got {}",
        schema.sections["media"].len()
    );

    let mut state = SettingsState::defaults();
    assert_eq!(state.get_str("general", "hostControl"), Some("rust"));
    assert_eq!(state.get_str("appearance", "fontFamily"), Some("system-ui"));
    assert_eq!(state.get_str("appearance", "themeName"), Some("midnight"));
    assert_eq!(state.get_f64("general", "maxConcurrent"), Some(6.0));
    assert_eq!(state.get_bool("general", "autoStart"), Some(true));

    // Every schema key has its exact canonical default hydrated
    for (sec, fields) in &schema.sections {
        for (key, spec) in fields {
            assert_eq!(state.get(sec, key), Some(&spec.default), "Default mismatch for {sec}.{key}");
        }
    }

    // Strict validation rejects unknown sections/keys, bad types, out-of-range numbers, and invalid enums
    assert!(state.set("nonexistent", "foo", json!(true)).is_err());
    assert!(state.set("general", "noSuchKey", json!(1)).is_err());
    assert!(state.set("general", "autoStart", json!("yes")).is_err());
    assert!(state.set("general", "maxConcurrent", json!(true)).is_err());
    assert!(state.set("general", "maxConcurrent", json!(0)).is_err());
    assert!(state.set("general", "maxConcurrent", json!(65)).is_err());
    assert!(state.set("network", "connectionsPerFile", json!(33)).is_err());
    assert!(state.set("general", "hostControl", json!("wasm")).is_err());
    assert!(state.set("general", "directUnpackMode", json!("sometimes")).is_err());

    // Valid mutations report changed=true once, then changed=false when repeated
    assert_eq!(state.set("general", "maxConcurrent", json!(12)), Ok(true));
    assert_eq!(state.set("general", "maxConcurrent", json!(12)), Ok(false));
    assert_eq!(state.set("general", "hostControl", json!("shadow")), Ok(true));
    assert_eq!(state.get_str("general", "hostControl"), Some("shadow"));

    // Instant Ctrl+F search over canonical settings
    let theme_hits = schema.search("theme");
    assert!(
        theme_hits.contains(&("appearance".to_string(), "themeName".to_string())),
        "Expected appearance.themeName in search('theme'), got {theme_hits:?}"
    );
    let humanized_hits = schema.search("theme name");
    assert!(humanized_hits.contains(&("appearance".to_string(), "themeName".to_string())));
    assert!(schema.search("   ").is_empty());
}

#[test]
fn dispatch_actions_navigation_selection_modals_delete_and_settings() {
    let mut app = AppUiModel::default();
    let mut pkg_part1 = sample_item("p1", "Bundle.part1.rar", "paused", 1);
    pkg_part1.package_key = Some("pkg:bundle".into());
    pkg_part1.package_part_number = Some(1);
    pkg_part1.package_part_count = Some(2);
    let mut pkg_part2 = sample_item("p2", "Bundle.part2.rar", "paused", 1);
    pkg_part2.package_key = Some("pkg:bundle".into());
    pkg_part2.package_part_number = Some(2);
    pkg_part2.package_part_count = Some(2);

    app.set_downloads(vec![
        sample_item("t1", "alpha.zip", "downloading", 1),
        sample_item("t2", "beta.mp4", "paused", 1),
        pkg_part1,
        pkg_part2,
    ]);

    // Navigation & Settings tab switch
    let nav = app.dispatch(UiAction::Navigate("settings".into()));
    assert!(nav.is_ok() && nav.changed);
    assert_eq!(app.active_page, "settings");
    let tab = app.dispatch(UiAction::SwitchSettingsTab("appearance".into()));
    assert!(tab.is_ok() && tab.changed);
    assert_eq!(app.settings_tab, "appearance");

    // SetSetting validates & syncs appearance.themeName -> model.theme
    let bad = app.dispatch(UiAction::SetSetting {
        section: "general".into(),
        key: "maxConcurrent".into(),
        value: json!(999),
    });
    assert!(!bad.is_ok() && !bad.changed);
    assert!(bad.error.is_some());

    let theme_set = app.dispatch(UiAction::SetSetting {
        section: "appearance".into(),
        key: "themeName".into(),
        value: json!("daylight"),
    });
    assert!(theme_set.is_ok() && theme_set.changed);
    assert_eq!(app.theme, "daylight");
    assert!(theme_set.effects.contains(&UiEffect::ThemeChanged {
        theme: "daylight".into()
    }));
    assert!(theme_set.effects.contains(&UiEffect::PersistSetting {
        section: "appearance".into(),
        key: "themeName".into(),
        value: json!("daylight"),
    }));

    // ToggleTheme flips daylight -> midnight and keeps settings in sync
    let toggled = app.dispatch(UiAction::ToggleTheme);
    assert!(toggled.is_ok() && toggled.changed);
    assert_eq!(app.theme, "midnight");
    assert_eq!(app.settings.get_str("appearance", "themeName"), Some("midnight"));

    // Navigate back to downloads & exercise selection, sort, package toggle, and toolbar
    app.dispatch(UiAction::Navigate("downloads".into()));
    let sort1 = app.dispatch(UiAction::ToggleSort(SortColumn::Size));
    assert!(sort1.changed);
    assert_eq!(app.sort, Some((SortColumn::Size, SortDir::Asc)));
    app.dispatch(UiAction::ToggleSort(SortColumn::Size));
    assert_eq!(app.sort, Some((SortColumn::Size, SortDir::Desc)));

    let pkg_open = app.dispatch(UiAction::TogglePackage("pkg:bundle".into()));
    assert_eq!(pkg_open.detail, "package_expanded");

    // RowClick focuses first, second click opens details sheet
    let c1 = app.dispatch(UiAction::RowClick("t1".into()));
    assert_eq!(c1.detail, "row_focused");
    assert_eq!(app.details_sheet_id, None);
    let c2 = app.dispatch(UiAction::RowClick("t1".into()));
    assert_eq!(c2.detail, "opened_details_sheet");
    assert_eq!(app.details_sheet_id.as_deref(), Some("t1"));

    // RowCtrlClick / RowShiftClick / SelectAll / RowRightClick
    app.dispatch(UiAction::RowCtrlClick("t1".into()));
    app.dispatch(UiAction::RowShiftClick("t2".into()));
    assert!(app.selection.selected_ids.contains(&"t1".to_string()));
    assert!(app.selection.selected_ids.contains(&"t2".to_string()));

    let sel_all = app.dispatch(UiAction::SelectAll);
    assert!(sel_all.is_ok());
    assert_eq!(app.selection.selected_ids.len(), 4);

    let rc = app.dispatch(UiAction::RowRightClick("t1".into()));
    assert!(rc.changed && app.context_menu_open);

    // Toolbar pause emits TransferCommand effect
    let pause = app.dispatch(UiAction::ClickToolbar("pause".into()));
    assert!(pause.is_ok());
    assert!(matches!(
        pause.effects.as_slice(),
        [UiEffect::TransferCommand { variant, .. }] if variant == "pause"
    ));

    // Nested Escape stack & Delete gating via dispatch
    app.dispatch(UiAction::OpenModal("Add URL".into()));
    assert_eq!(app.modal_stack, vec!["Add URL"]);
    let blocked_del = app.dispatch(UiAction::PressDelete);
    assert!(!blocked_del.changed);
    assert_eq!(app.modal_stack, vec!["Add URL"]);

    // Search focus blocked while modal open
    let blocked_search = app.dispatch(UiAction::FocusSearch);
    assert!(!blocked_search.changed && !app.search_focused);

    let closed_top = app.dispatch(UiAction::CloseTopModal);
    assert!(closed_top.changed && app.modal_stack.is_empty());

    // Search typing suppresses Delete; Escape blurs search, then Escape closes details sheet
    app.dispatch(UiAction::SetSearchQuery("alpha".into()));
    assert!(app.search_focused && app.search_query == "alpha");
    assert!(!app.dispatch(UiAction::PressDelete).changed);
    assert_eq!(app.dispatch(UiAction::PressEscape).detail, "closed_sheet");
    assert_eq!(app.dispatch(UiAction::PressEscape).detail, "blurred_search");

    // Now Delete opens Delete downloads confirmation modal, and Escape closes it
    let del = app.dispatch(UiAction::PressDelete);
    assert!(del.changed);
    assert_eq!(app.modal_stack, vec!["Delete downloads"]);
    assert_eq!(app.dispatch(UiAction::PressEscape).detail, "closed_modal");
    assert!(app.modal_stack.is_empty());

    // Zoom, onboarding, and tour lifecycle
    app.wizard_visible = true;
    app.tour_visible = true;
    app.dispatch(UiAction::ZoomStep(20));
    assert_eq!(app.zoom_percent, DEFAULT_ZOOM + 20);
    app.dispatch(UiAction::ZoomReset);
    assert_eq!(app.zoom_percent, DEFAULT_ZOOM);

    let done_ob = app.dispatch(UiAction::CompleteOnboarding);
    assert!(done_ob.changed && !app.wizard_visible);
    assert_eq!(app.settings.get_bool("general", "onboardingCompleted"), Some(true));

    let done_tour = app.dispatch(UiAction::DismissTour);
    assert!(done_tour.changed && !app.tour_visible);
    assert_eq!(app.settings.get_bool("general", "tutorialCompleted"), Some(true));
}
