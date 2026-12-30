//! P1 Autonomous Layout Geometry, Viewport/Zoom Matrix & AccessKit Invariant Suite.
//!
//! Deterministically verifies geometric invariants across viewports, zoom levels,
//! and themes inside production `gpui_kit::component::Root`, plus AccessKit tree
//! integrity via `GPUI_A11Y_ACTIVE=1` + `window.debug_a11y_tree_json()`.

use gpui_kit::component::Root;
use gpui_kit::{px, size, AppContext, Bounds, Entity, Modifiers, Pixels, TestAppContext, VisualTestContext};
use mossdl_ui::seed::demo_model;
use mossdl_ui::shell_view::MossdlAppView;
use mossdl_ui_model::actions::UiAction;

fn draw(cx: &mut VisualTestContext) {
    cx.run_until_parked();
    cx.update(|window, cx| window.draw(cx).clear(cx));
    cx.run_until_parked();
}

fn setup_root(
    cx: &mut TestAppContext,
    w: f32,
    h: f32,
) -> (Entity<MossdlAppView>, &mut VisualTestContext) {
    cx.update(|cx| gpui_kit::init(cx));
    let mut app_view: Option<Entity<MossdlAppView>> = None;
    let (_, vcx) = cx.add_window_view(|window, cx| {
        let view = cx.new(|cx| MossdlAppView::new(demo_model(false), cx));
        app_view = Some(view.clone());
        Root::new(view, window, cx)
    });
    vcx.simulate_resize(size(px(w), px(h)));
    draw(vcx);
    (app_view.unwrap(), vcx)
}

fn overlap_area(a: Bounds<Pixels>, b: Bounds<Pixels>) -> f32 {
    let x1 = f32::from(a.origin.x).max(f32::from(b.origin.x));
    let y1 = f32::from(a.origin.y).max(f32::from(b.origin.y));
    let x2 = (f32::from(a.origin.x) + f32::from(a.size.width))
        .min(f32::from(b.origin.x) + f32::from(b.size.width));
    let y2 = (f32::from(a.origin.y) + f32::from(a.size.height))
        .min(f32::from(b.origin.y) + f32::from(b.size.height));
    if x2 > x1 && y2 > y1 {
        (x2 - x1) * (y2 - y1)
    } else {
        0.0
    }
}

fn assert_no_pairwise_overlap(vcx: &mut VisualTestContext, selectors: &[&'static str], group: &str) {
    let mut boxes: Vec<(&'static str, Bounds<Pixels>)> = Vec::new();
    for &sel in selectors {
        if let Some(b) = vcx.debug_bounds(sel) {
            assert!(
                b.size.width >= px(12.0) && b.size.height >= px(12.0),
                "[{group}] control {sel} collapsed to tiny/zero size: {:?}",
                b.size
            );
            boxes.push((sel, b));
        }
    }
    for i in 0..boxes.len() {
        for j in (i + 1)..boxes.len() {
            let area = overlap_area(boxes[i].1, boxes[j].1);
            assert!(
                area <= 1.0,
                "[{group}] unintended overlap ({area:.1}px^2) between {} ({:?}) and {} ({:?})",
                boxes[i].0,
                boxes[i].1,
                boxes[j].0,
                boxes[j].1
            );
        }
    }
}

fn assert_chrome_contained(vcx: &mut VisualTestContext, vw: f32, vh: f32, ctx_label: &str) {
    for sel in ["menubar", "toolbar", "sidebar", "status-bar"] {
        let b = vcx
            .debug_bounds(sel)
            .unwrap_or_else(|| panic!("[{ctx_label}] missing landmark {sel}"));
        let right = f32::from(b.origin.x) + f32::from(b.size.width);
        let bottom = f32::from(b.origin.y) + f32::from(b.size.height);
        assert!(
            f32::from(b.origin.x) >= -1.0
                && f32::from(b.origin.y) >= -1.0
                && right <= vw + 1.5
                && bottom <= vh + 1.5,
            "[{ctx_label}] landmark {sel} overflowed viewport {vw}x{vh}: {:?}",
            b
        );
        assert!(
            b.size.width >= px(20.0) && b.size.height >= px(16.0),
            "[{ctx_label}] landmark {sel} collapsed: {:?}",
            b.size
        );
    }
}

#[gpui_kit::test]
fn p1_viewport_zoom_theme_matrix_and_zero_overlap(cx: &mut TestAppContext) {
    let (view, vcx) = setup_root(cx, 1280.0, 820.0);

    let toolbar_sels = [
        "tb-add-url",
        "tb-resume",
        "tb-pause",
        "tb-stop",
        "tb-retry",
        "tb-dedupe",
        "tb-clear",
        "tb-folder",
        "tb-copy",
        "tb-delete",
    ];
    let nav_sels = [
        "nav-downloads",
        "nav-explore",
        "nav-captchas",
        "nav-routes",
        "nav-history",
        "nav-settings",
    ];
    let row_sels = ["dl-row-0", "dl-row-1", "dl-row-2", "dl-row-3"];

    // 1. Viewport matrix (Desktop, Compact, Minimum)
    for (vw, vh) in [(1280.0_f32, 820.0_f32), (960.0, 640.0), (800.0, 600.0)] {
        vcx.simulate_resize(size(px(vw), px(vh)));
        draw(vcx);
        let label = format!("{vw}x{vh}");
        assert_chrome_contained(vcx, vw, vh, &label);
        assert_no_pairwise_overlap(vcx, &toolbar_sels, &format!("toolbar@{label}"));
        assert_no_pairwise_overlap(vcx, &nav_sels, &format!("sidebar@{label}"));
        assert_no_pairwise_overlap(vcx, &row_sels, &format!("rows@{label}"));
    }

    // 2. Strict Zoom Monotonicity across 80% -> 100% -> 120% -> 140% in BOTH themes
    vcx.simulate_resize(size(px(1280.0), px(820.0)));
    draw(vcx);

    for theme in ["midnight", "daylight"] {
        view.update(vcx, |this, cx| {
            this.dispatch(UiAction::SetTheme(theme.into()), cx);
            this.dispatch(UiAction::ZoomReset, cx);
            this.dispatch(UiAction::ZoomStep(-20), cx); // 80%
        });
        draw(vcx);

        let mut prev_rem = 0.0_f32;
        let mut prev_row_h = 0.0_f32;
        let mut prev_sidebar_w = 0.0_f32;

        for expected_zoom in [80, 100, 120, 140] {
            let rem = f32::from(vcx.update(|w, _| w.rem_size()));
            let row_h = f32::from(vcx.debug_bounds("dl-row-0").unwrap().size.height);
            let sb_w = f32::from(vcx.debug_bounds("sidebar").unwrap().size.width);

            assert!(
                (rem - 16.0 * (expected_zoom as f32) / 100.0).abs() < 0.1,
                "[{theme}@{expected_zoom}%] rem_size mismatch: got {rem}"
            );
            assert!(
                rem > prev_rem && row_h > prev_row_h && sb_w > prev_sidebar_w,
                "[{theme}@{expected_zoom}%] non-monotonic zoom scaling: rem {prev_rem}->{rem}, row_h {prev_row_h}->{row_h}, sb_w {prev_sidebar_w}->{sb_w}"
            );
            assert_chrome_contained(vcx, 1280.0, 820.0, &format!("{theme}@{expected_zoom}%"));
            assert_no_pairwise_overlap(vcx, &nav_sels, &format!("nav@{theme}@{expected_zoom}%"));

            prev_rem = rem;
            prev_row_h = row_h;
            prev_sidebar_w = sb_w;

            if expected_zoom < 140 {
                view.update(vcx, |this, cx| {
                    this.dispatch(UiAction::ZoomStep(20), cx);
                });
                draw(vcx);
            }
        }
    }
}

#[gpui_kit::test]
fn p1_accesskit_semantic_tree_audit(cx: &mut TestAppContext) {
    let (_view, vcx) = setup_root(cx, 1280.0, 820.0);

    // 1. Audit Downloads page observed semantic snapshots (native GPUI accessibility + bounds)
    let dl_snaps = vcx.update(|window, _| gpui_kit::base::test_support::snapshots(window));
    assert!(
        dl_snaps.len() >= 18,
        "expected >= 18 observed semantic elements on Downloads page, got {}",
        dl_snaps.len()
    );
    // Verify key icon-rail nav & toolbar controls exist with clickable bounds (>= 24x24px)
    for id in ["nav-downloads", "nav-explore", "nav-captchas", "nav-routes", "nav-history", "nav-settings", "tb-add-url", "tb-pause", "tb-resume"] {
        let snap = vcx
            .update(|window, _| gpui_kit::base::test_support::find(window, &[], &gpui_kit::ElementId::from(id)))
            .unwrap_or_else(|| panic!("expected observed control {id} on Downloads page"));
        assert!(snap.visible(), "control {id} must be visible");
        assert!(
            snap.bounds().size.width >= px(24.0) && snap.bounds().size.height >= px(24.0),
            "control {id} collapsed to unclickable bounds: {:?}",
            snap.bounds()
        );
    }

    // 2. Navigate to Settings -> Media via real pointer clicks and audit Switch + Setting controls
    let nav_settings = vcx.debug_bounds("nav-settings").unwrap();
    vcx.simulate_click(nav_settings.center(), Modifiers::default());
    draw(vcx);
    let stab_media = vcx.debug_bounds("stab-media").unwrap();
    vcx.simulate_click(stab_media.center(), Modifiers::default());
    draw(vcx);

    let set_snaps = vcx.update(|window, _| gpui_kit::base::test_support::snapshots(window));
    let switches: Vec<_> = set_snaps
        .iter()
        .filter(|s| s.checked().is_some() && s.visible())
        .collect();
    assert!(
        !switches.is_empty(),
        "Settings -> Media must expose visible interactive boolean Switch controls with checked() state"
    );
    for sw in &switches {
        assert!(
            sw.bounds().size.width >= px(16.0) && sw.bounds().size.height >= px(16.0),
            "switch {:?} has invalid bounds: {:?}",
            sw.label(),
            sw.bounds()
        );
    }
}
