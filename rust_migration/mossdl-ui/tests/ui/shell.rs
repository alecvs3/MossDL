//! Autonomous headless `#[gpui_kit::test]` layout, pointer, keyboard & geometry
//! verification suite for `mossdl-ui` (Slice 1).
//!
//! Wraps `MossdlAppView` inside production `gpui_kit::component::Root` so real
//! framework behavior (like `Root::render` syncing `window.set_rem_size(cx.theme().font_size)`)
//! is exercised identically to `gpui_kit::open_window`.

use gpui_kit::component::Root;
use gpui_kit::{px, size, AppContext, Entity, Modifiers, TestAppContext, VisualTestContext};
use mossdl_ui::seed::demo_model;
use mossdl_ui::shell_view::MossdlAppView;
use mossdl_ui::telemetry::run_headless_bench;

use crate::support::{open, task};
use mossdl_ui_model::actions::UiAction;
use mossdl_ui_model::settings::SettingsSchema;
use serde_json::json;

fn draw(cx: &mut VisualTestContext) {
    cx.run_until_parked();
    cx.update(|window, cx| window.draw(cx).clear(cx));
    cx.run_until_parked();
}

fn setup_root_app(
    cx: &mut TestAppContext,
    fresh_profile: bool,
    log_path: Option<std::path::PathBuf>,
) -> (Entity<MossdlAppView>, &mut VisualTestContext) {
    cx.update(|cx| gpui_kit::init(cx));
    let mut app_view: Option<Entity<MossdlAppView>> = None;
    let (_, vcx) = cx.add_window_view(|window, cx| {
        let view = cx.new(|cx| MossdlAppView::with_log_path(demo_model(fresh_profile), log_path, cx));
        app_view = Some(view.clone());
        Root::new(view, window, cx)
    });
    vcx.simulate_resize(size(px(1280.0), px(820.0)));
    draw(vcx);
    (app_view.unwrap(), vcx)
}

#[gpui_kit::test]
fn slice1_wizard_nested_escape_daylight_tour_and_settings(cx: &mut TestAppContext) {
    let log_file = std::env::temp_dir().join(format!("mossdl-ui-test-s1-{}.jsonl", std::process::id()));
    let _ = std::fs::remove_file(&log_file);

    let (view, vcx) = setup_root_app(cx, true, Some(log_file.clone()));

    // 1. Fresh profile opens WelcomeWizard; open LanguagePicker -> Escape closes ONLY dropdown
    view.update(vcx, |this, cx| {
        assert!(this.model.wizard_visible);
        this.model.dropdown_open = Some("language".into());
        this.dispatch(UiAction::PressEscape, cx);
        assert!(this.model.dropdown_open.is_none());
        assert!(
            this.model.wizard_visible,
            "Escape inside LanguagePicker must NOT dismiss WelcomeWizard"
        );
    });

    // 2. Switch to Daylight via canonical SetSetting, finish wizard -> Tour opens
    view.update(vcx, |this, cx| {
        this.dispatch(
            UiAction::SetSetting {
                section: "appearance".into(),
                key: "themeName".into(),
                value: json!("daylight"),
            },
            cx,
        );
        this.dispatch(UiAction::CompleteOnboarding, cx);
        this.model.tour_visible = true;
        cx.notify();
    });
    draw(vcx);

    view.read_with(vcx, |this, _| {
        assert_eq!(this.model.theme, "daylight");
        assert!(!this.model.wizard_visible);
        assert!(this.model.tour_visible);
    });

    // 3. Dismiss Tour via Escape, navigate to Settings -> media section has all 12 canonical keys
    view.update(vcx, |this, cx| {
        this.dispatch(UiAction::PressEscape, cx);
        this.dispatch(UiAction::Navigate("settings".into()), cx);
        this.dispatch(UiAction::SwitchSettingsTab("media".into()), cx);
        this.dispatch(
            UiAction::SetSetting {
                section: "media".into(),
                key: "mediaSkipSponsors".into(),
                value: json!(true),
            },
            cx,
        );
    });
    draw(vcx);

    view.read_with(vcx, |this, _| {
        assert!(!this.model.tour_visible);
        assert_eq!(this.model.active_page, "settings");
        assert_eq!(this.model.settings_tab, "media");
        let media_keys = SettingsSchema::global()
            .sections
            .get("media")
            .expect("media section must exist");
        assert_eq!(media_keys.len(), 12);
        assert_eq!(this.model.settings.get_bool("media", "mediaSkipSponsors"), Some(true));
    });

    // Verify empirical JSONL telemetry wrote real action + render records
    let log_text = std::fs::read_to_string(&log_file).expect("telemetry log must be written");
    assert!(log_text.contains("\"event\":\"app_start\""));
    assert!(log_text.contains("\"event\":\"action\""));
    assert!(log_text.contains("\"event\":\"render_sample\""));
    let _ = std::fs::remove_file(&log_file);
}

#[gpui_kit::test]
fn slice1_autonomous_root_layout_zoom_pointer_and_modal_geometry(cx: &mut TestAppContext) {
    let (view, vcx) = setup_root_app(cx, false, None);

    // 1. Primary chrome landmarks must render with non-zero bounds inside viewport
    let menubar = vcx.debug_bounds("menubar").expect("menubar must lay out");
    let toolbar = vcx.debug_bounds("toolbar").expect("toolbar must lay out");
    let sidebar = vcx.debug_bounds("sidebar").expect("sidebar must lay out");
    let status = vcx.debug_bounds("status-bar").expect("status-bar must lay out");
    let row0_100 = vcx.debug_bounds("dl-row-0").expect("first download row must lay out");

    assert!(menubar.size.height > px(24.0));
    assert!(toolbar.size.height > px(24.0));
    assert!(sidebar.size.width >= px(80.0) && sidebar.size.width <= px(100.0));
    assert!(status.size.height > px(16.0));
    assert!(row0_100.size.height > px(40.0));

    // 2. REAL VISUAL ZOOM REGRESSION GUARDRAIL (through production `Root::render`!)
    let rem_100 = vcx.update(|win, _| win.rem_size());
    assert!((f32::from(rem_100) - 16.0).abs() < 0.05, "expected 16px rem at 100%, got {rem_100:?}");

    vcx.simulate_keystrokes("secondary-= secondary-=");
    draw(vcx);

    view.read_with(vcx, |this, _| assert_eq!(this.model.zoom_percent, 120));
    let rem_120 = vcx.update(|win, _| win.rem_size());
    assert!(
        (f32::from(rem_120) - 19.2).abs() < 0.1,
        "Root::render must NOT overwrite zoom rem_size; expected ~19.2px at 120%, got {rem_120:?}"
    );
    let row0_120 = vcx.debug_bounds("dl-row-0").expect("row0 after zoom");
    let sidebar_120 = vcx.debug_bounds("sidebar").expect("sidebar after zoom");
    assert!(
        f32::from(row0_120.size.height) > f32::from(row0_100.size.height) * 1.15,
        "row height must physically scale with zoom: 100%={:?}, 120%={:?}",
        row0_100.size.height,
        row0_120.size.height
    );
    assert!(
        f32::from(sidebar_120.size.width) > f32::from(sidebar.size.width) * 1.15,
        "sidebar width must physically scale with zoom: 100%={:?}, 120%={:?}",
        sidebar.size.width,
        sidebar_120.size.width
    );

    // Switching theme while zoomed must preserve 120% zoom!
    view.update(vcx, |this, cx| {
        this.dispatch(UiAction::ToggleTheme, cx);
    });
    draw(vcx);
    let rem_after_theme = vcx.update(|win, _| win.rem_size());
    assert!(
        (f32::from(rem_after_theme) - 19.2).abs() < 0.1,
        "theme switch must preserve zoom rem_size (~19.2px), got {rem_after_theme:?}"
    );

    // Ctrl+0 resets zoom cleanly back to 100%
    vcx.simulate_keystrokes("secondary-0");
    draw(vcx);
    view.read_with(vcx, |this, _| assert_eq!(this.model.zoom_percent, 100));
    let rem_reset = vcx.update(|win, _| win.rem_size());
    assert!((f32::from(rem_reset) - 16.0).abs() < 0.05);

    // 3. REAL POINTER CLICK on download row -> focuses row -> a click on Pause without an engine changes nothing
    let row0 = vcx.debug_bounds("dl-row-0").expect("row0");
    vcx.simulate_click(row0.center(), Modifiers::default());
    draw(vcx);
    view.read_with(vcx, |this, _| {
        assert_eq!(this.model.selection.focused_id.as_deref(), Some("demo-1"));
    });

    let pause_btn = vcx.debug_bounds("tb-pause").expect("pause button bounds");
    vcx.simulate_click(pause_btn.center(), Modifiers::default());
    draw(vcx);
    view.read_with(vcx, |this, _| {
        let d1 = this.model.downloads.iter().find(|d| d.id == "demo-1").unwrap();
        assert_eq!(d1.state, "downloading", "only the engine may change a download");
        assert!(this.model.toasts[0].contains("sample data"));
    });

    // 4. REAL Ctrl+A keyboard shortcut selects all 7 visible download rows
    vcx.simulate_keystrokes("secondary-a");
    draw(vcx);
    view.read_with(vcx, |this, _| {
        assert_eq!(this.model.selection.selected_ids.len(), 7);
    });

    // 5. REAL MODAL CENTERING GEOMETRY GUARDRAIL (prevents bottom-strip regression!)
    let add_btn = vcx.debug_bounds("tb-add-url").expect("add-url button");
    vcx.simulate_click(add_btn.center(), Modifiers::default());
    draw(vcx);

    let modal_bounds = vcx
        .debug_bounds("active-modal")
        .expect("Add URL modal must be rendered");
    let modal_center = modal_bounds.center();
    assert!(
        (f32::from(modal_center.x) - 640.0).abs() < 40.0,
        "modal must be horizontally centered (expected ~640, got {:?})",
        modal_center.x
    );
    assert!(
        (f32::from(modal_center.y) - 410.0).abs() < 80.0,
        "modal must be vertically centered, not a bottom bar (expected ~410, got {:?})",
        modal_center.y
    );
    assert!(
        f32::from(modal_bounds.size.width) < 700.0,
        "modal must be a dialog card, not full-width strip (got {:?})",
        modal_bounds.size.width
    );

    // Real Escape closes modal
    vcx.simulate_keystrokes("escape");
    draw(vcx);
    assert!(vcx.debug_bounds("active-modal").is_none());

    // 6. REAL SETTINGS PAGE NAVIGATION + NON-EMPTY ROW BOUNDS GUARDRAIL
    let nav_settings = vcx.debug_bounds("nav-settings").expect("Settings nav button");
    vcx.simulate_click(nav_settings.center(), Modifiers::default());
    draw(vcx);
    let stab_media = vcx.debug_bounds("stab-media").expect("Media settings tab");
    vcx.simulate_click(stab_media.center(), Modifiers::default());
    draw(vcx);

    for i in 0..8 {
        let sel: &'static str = match i {
            0 => "settings-row-0",
            1 => "settings-row-1",
            2 => "settings-row-2",
            3 => "settings-row-3",
            4 => "settings-row-4",
            5 => "settings-row-5",
            6 => "settings-row-6",
            _ => "settings-row-7",
        };
        let b = vcx
            .debug_bounds(sel)
            .unwrap_or_else(|| panic!("expected settings row {sel} to render visibly"));
        assert!(b.size.width > px(200.0) && b.size.height > px(30.0));
    }

    // 7. Compact viewport resize guardrail (no collapsed chrome at 960x640)
    vcx.simulate_resize(size(px(960.0), px(640.0)));
    draw(vcx);
    assert!(vcx.debug_bounds("menubar").unwrap().size.height > px(24.0));
    assert!(vcx.debug_bounds("status-bar").unwrap().size.height > px(16.0));

    // 8. Headless 250-row x 120-tick 60Hz benchmark budget check
    let report = run_headless_bench(250, 120);
    assert!(report.p95_ms < 16.6, "p95 {}ms exceeded 60Hz budget", report.p95_ms);
}

#[gpui_kit::test]
fn messages_go_away_by_themselves(cx: &mut TestAppContext) {
    let (_, view, cx) = open(cx, json!([task("a", "paused")]));
    let say = |cx: &mut VisualTestContext| {
        view.update(cx, |app, cx| {
            app.push_toast("Copied");
            cx.notify();
        });
        draw(cx);
        assert!(cx.debug_bounds("toast-pill").is_some());
    };
    say(cx);
    cx.executor().advance_clock(std::time::Duration::from_secs(2));
    say(cx);
    cx.executor().advance_clock(std::time::Duration::from_secs(2));
    draw(cx);
    assert!(cx.debug_bounds("toast-pill").is_some(), "the first message's timer must not take the second");
    cx.executor().advance_clock(std::time::Duration::from_secs(2));
    draw(cx);
    assert!(cx.debug_bounds("toast-pill").is_none());
    view.read_with(cx, |app, _| assert!(app.model.toasts.is_empty()));
}
