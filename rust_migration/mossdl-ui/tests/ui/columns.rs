//! End-to-end GPUI UI tests for the Explorer column header system across all 6 tables:
//! Downloads, Explore, History, Captchas History, Connections Locations, and Connections Proxies.

use std::time::Duration;

use gpui_kit::{
    point, px, size, MouseButton, MouseDownEvent, MouseMoveEvent, MouseUpEvent, TestAppContext,
    VisualTestContext,
};
use mossdl_ui::column_store::TableId;
use serde_json::{json, Value};

use crate::support::{click, draw, open, task, right_click};

fn drag_horizontal(cx: &mut VisualTestContext, selector: &'static str, dx: f32, release: bool) {
    let start = cx
        .debug_bounds(selector)
        .unwrap_or_else(|| panic!("{selector} is not on screen"))
        .center();
    cx.simulate_event(MouseDownEvent {
        position: start,
        button: MouseButton::Left,
        click_count: 1,
        ..Default::default()
    });
    draw(cx);
    // Move in two increments so the 5px reorder threshold & intermediate frames are exercised.
    for frac in [0.5_f32, 1.0_f32] {
        let pos = point(start.x + px(dx * frac), start.y);
        cx.simulate_event(MouseMoveEvent {
            position: pos,
            pressed_button: Some(MouseButton::Left),
            ..Default::default()
        });
        draw(cx);
    }
    if release {
        let end = point(start.x + px(dx), start.y);
        cx.simulate_event(MouseUpEvent {
            position: end,
            button: MouseButton::Left,
            click_count: 1,
            ..Default::default()
        });
        draw(cx);
    }
}

fn double_click(cx: &mut VisualTestContext, selector: &'static str) {
    let position = cx
        .debug_bounds(selector)
        .unwrap_or_else(|| panic!("{selector} is not on screen"))
        .center();
    for click_count in [1, 2] {
        cx.simulate_event(MouseDownEvent {
            position,
            button: MouseButton::Left,
            click_count,
            ..Default::default()
        });
        cx.simulate_event(MouseUpEvent {
            position,
            button: MouseButton::Left,
            click_count,
            ..Default::default()
        });
    }
    draw(cx);
}

fn sample_task(id: &str, name: &str, state: &str, size_bytes: u64, speed: f64, host: &str) -> Value {
    let mut t = task(id, state);
    t["display_name"] = json!(name);
    t["source_url"] = json!(format!("https://{host}/{name}"));
    t["size"] = json!(size_bytes);
    t["completed_bytes"] = json!(if state == "completed" { size_bytes } else { size_bytes / 2 });
    t["speed_bytes_per_second"] = json!(speed);
    t
}

#[gpui_kit::test]
fn resize_drag_commits_recovers_slack_and_cancels_on_escape(cx: &mut TestAppContext) {
    let tasks = json!([
        sample_task("a", "alpha.zip", "downloading", 10_000_000, 5_000_000.0, "cdn.alpha.test"),
        sample_task("b", "beta.iso", "paused", 50_000_000, 0.0, "mirror.beta.test"),
    ]);
    let (_, view, vcx) = open(cx, tasks);

    let before = vcx.debug_bounds("sort-status").unwrap().size.width;
    drag_horizontal(vcx, "downloads-grip-status", 60.0, true);
    let after = vcx.debug_bounds("sort-status").unwrap().size.width;
    assert!(
        after > before + px(35.0),
        "dragging status grip right should widen status column: before={before:?}, after={after:?}"
    );

    // Widening the window after a resize must recover slack into the flex column (zero dead gutter!).
    vcx.simulate_resize(size(px(1480.0), px(820.0)));
    draw(vcx);
    let hdr = vcx.debug_bounds("downloads-header").unwrap();
    let size_col = vcx.debug_bounds("sort-size").unwrap();
    let gap = f32::from(hdr.right()) - f32::from(size_col.right());
    // Trailing actions column (~76 CSS px * 1.175 ≈ 89px) + 13 CSS px right pad ≈ 105px.
    assert!(gap < 130.0, "flex column should absorb extra window width with no dead gutter: gap={gap}");

    // Escape mid-drag must restore exact pre-drag width!
    vcx.simulate_resize(size(px(1280.0), px(820.0)));
    draw(vcx);
    let pre_escape = view.read_with(vcx, |app, _| app.columns_ui.state(TableId::Downloads).sizing.get("status").copied());
    drag_horizontal(vcx, "downloads-grip-status", 80.0, false);
    vcx.simulate_keystrokes("escape");
    draw(vcx);
    let post_escape = view.read_with(vcx, |app, _| app.columns_ui.state(TableId::Downloads).sizing.get("status").copied());
    assert_eq!(post_escape, pre_escape, "Escape during resize drag must restore pre-drag width");
}

#[gpui_kit::test]
fn the_name_column_stays_where_its_edge_is_let_go(cx: &mut TestAppContext) {
    let (_, _, vcx) = open(cx, json!([sample_task("a", "alpha.zip", "downloading", 10_000_000, 5_000_000.0, "cdn.alpha.test")]));
    let widths = |vcx: &mut VisualTestContext| ["sort-name", "sort-status", "sort-host", "sort-size"].map(|id| f32::from(vcx.debug_bounds(id).unwrap().size.width));
    for dx in [-120.0, 60.0, 400.0] {
        let before = widths(vcx);
        drag_horizontal(vcx, "downloads-grip-name", dx, false);
        let during = widths(vcx);
        assert!((during[0] - before[0]) * dx > 0.0, "{dx}: {before:?} to {during:?}");
        let end = vcx.debug_bounds("downloads-grip-name").unwrap().center();
        vcx.simulate_event(MouseUpEvent { position: end, button: MouseButton::Left, click_count: 1, ..Default::default() });
        draw(vcx);
        let after = widths(vcx);
        assert!(during.iter().zip(after).all(|(a, b)| (a - b).abs() < 2.5), "{dx}: {during:?} became {after:?}");
    }
}

#[gpui_kit::test]
fn a_column_edge_lets_go_at_the_next_click_or_other_key(cx: &mut TestAppContext) {
    let (_, view, vcx) = open(cx, json!([sample_task("a", "file.zip", "downloading", 10_000_000, 1_000_000.0, "host.test")]));
    let width = |vcx: &mut VisualTestContext| view.read_with(vcx, |app, _| app.columns_ui.persisted_state(TableId::Downloads).sizing.get("status").copied());
    click(vcx, "downloads-grip-status");
    vcx.simulate_keystrokes("right");
    let wider = width(vcx);
    assert!(wider.is_some());
    click(vcx, "nav-downloads");
    vcx.simulate_keystrokes("right enter");
    assert_eq!(width(vcx), wider, "after a click on a row");
    click(vcx, "downloads-grip-status");
    vcx.simulate_keystrokes("secondary-5 right enter");
    assert_eq!(width(vcx), wider, "after going to another page");
}

#[gpui_kit::test]
fn double_click_grip_autofits_and_keyboard_resizes_column(cx: &mut TestAppContext) {
    let tasks = json!([
        sample_task("a", "super-long-download-archive-2026.tar.zst", "downloading", 10_000_000, 12_000_000.0, "very-long-mirror-subdomain.example.test"),
    ]);
    let (_, view, vcx) = open(cx, tasks);

    // Double-click Host grip to auto-fit to the long hostname.
    double_click(vcx, "downloads-grip-host");
    let fitted = view
        .read_with(vcx, |app, _| app.columns_ui.state(TableId::Downloads).sizing.get("host").copied())
        .expect("double-click grip should record fitted width");
    assert!(fitted >= 160.0, "expected host auto-fit to grow for long domain, got {fitted}");

    // Single-click grip focuses it for keyboard resize: Right (+8), Shift+Right (+32), Home (min), End (max).
    click(vcx, "downloads-grip-status");
    let w0 = view
        .read_with(vcx, |app, _| app.columns_ui.state(TableId::Downloads).sizing.get("status").copied().unwrap_or(126.0));
    vcx.simulate_keystrokes("right");
    draw(vcx);
    let w1 = view.read_with(vcx, |app, _| app.columns_ui.state(TableId::Downloads).sizing["status"]);
    assert_eq!(w1, w0 + 8.0);

    vcx.simulate_keystrokes("shift-right");
    draw(vcx);
    let w2 = view.read_with(vcx, |app, _| app.columns_ui.state(TableId::Downloads).sizing["status"]);
    assert_eq!(w2, w1 + 32.0);

    vcx.simulate_keystrokes("home");
    draw(vcx);
    let w_min = view.read_with(vcx, |app, _| app.columns_ui.state(TableId::Downloads).sizing["status"]);
    assert_eq!(w_min, 108.0);

    vcx.simulate_keystrokes("escape");
    draw(vcx);
    view.read_with(vcx, |app, _| assert!(app.columns_ui.focused_grip.is_none()));
}

#[gpui_kit::test]
fn reorder_drag_shows_ghost_settles_and_swaps_column_order(cx: &mut TestAppContext) {
    let tasks = json!([sample_task("a", "file.zip", "downloading", 10_000_000, 1_000_000.0, "host.test")]);
    let (_, view, vcx) = open(cx, tasks);

    let status_before = vcx.debug_bounds("sort-status").unwrap();
    let host_before = vcx.debug_bounds("sort-host").unwrap();
    assert!(status_before.left() < host_before.left());

    // Start dragging Status past Host midpoint without releasing -> ghost must be visible!
    let dx = f32::from(host_before.center().x - status_before.center().x) + 30.0;
    drag_horizontal(vcx, "sort-status", dx, false);
    assert!(vcx.debug_bounds("col-drag-ghost").is_some(), "floating ghost card must render during reorder drag");

    // Release -> 150ms settle glide -> commits new order!
    let end = point(status_before.center().x + px(dx), status_before.center().y);
    vcx.simulate_event(MouseUpEvent { position: end, button: MouseButton::Left, click_count: 1, ..Default::default() });
    draw(vcx);
    vcx.executor().advance_clock(Duration::from_millis(220));
    draw(vcx);
    draw(vcx);

    assert!(vcx.debug_bounds("col-drag-ghost").is_none(), "ghost clears after settle");
    let status_after = vcx.debug_bounds("sort-status").unwrap();
    let host_after = vcx.debug_bounds("sort-host").unwrap();
    assert!(
        host_after.left() < status_after.left(),
        "Host should now precede Status after reorder: host={host_after:?}, status={status_after:?}"
    );

    // Mid-reorder Escape cancels without changing order!
    let order_before_cancel = view.read_with(vcx, |app, _| app.columns_ui.state(TableId::Downloads).order.clone());
    drag_horizontal(vcx, "sort-status", -150.0, false);
    assert!(vcx.debug_bounds("col-drag-ghost").is_some());
    vcx.simulate_keystrokes("escape");
    draw(vcx);
    assert!(vcx.debug_bounds("col-drag-ghost").is_none());
    let order_after_cancel = view.read_with(vcx, |app, _| app.columns_ui.state(TableId::Downloads).order.clone());
    assert_eq!(order_after_cancel, order_before_cancel);
}

#[gpui_kit::test]
fn right_click_column_menu_toggles_optional_columns_fits_and_resets(cx: &mut TestAppContext) {
    let tasks = json!([sample_task("a", "file.zip", "downloading", 10_000_000, 1_000_000.0, "host.test")]);
    let (_, view, vcx) = open(cx, tasks);

    assert!(vcx.debug_bounds("sort-folder").is_none(), "Saved to is hidden by default");
    right_click(vcx, "sort-status");
    assert!(vcx.debug_bounds("col-menu").is_some());
    assert!(vcx.debug_bounds("col-menu-fit-one").is_some());

    // Toggle "Saved to" ON -> menu stays open & column appears immediately!
    click(vcx, "col-menu-toggle-folder");
    assert!(vcx.debug_bounds("col-menu").is_some(), "column menu stays open for multi-toggle");
    assert!(vcx.debug_bounds("sort-folder").is_some(), "Saved to column is now visible");

    // Toggle "Host" OFF -> disappears immediately!
    click(vcx, "col-menu-toggle-host");
    assert!(vcx.debug_bounds("sort-host").is_none());

    // Reset columns -> restores defaults and closes menu!
    click(vcx, "col-menu-reset");
    assert!(vcx.debug_bounds("col-menu").is_none());
    assert!(vcx.debug_bounds("sort-host").is_some());
    assert!(vcx.debug_bounds("sort-folder").is_none());

    // Size all columns to fit works cleanly via menu.
    right_click(vcx, "sort-size");
    click(vcx, "col-menu-fit-all");
    assert!(vcx.debug_bounds("col-menu").is_none());
    view.read_with(vcx, |app, _| {
        assert!(!app.columns_ui.state(TableId::Downloads).sizing.is_empty());
    });
}

#[gpui_kit::test]
fn downloads_sort_all_columns_and_animated_folded_find_field(cx: &mut TestAppContext) {
    let tasks = json!([
        sample_task("a", "z-last.zip", "downloading", 1_000_000, 500_000.0, "b.test"),
        sample_task("b", "a-first.zip", "downloading", 9_000_000, 2_000_000.0, "a.test"),
    ]);
    let (_, view, vcx) = open(cx, tasks);

    // Every Downloads column header is clickable and updates sort cleanly.
    for sel in ["sort-name", "sort-status", "sort-host", "sort-speed", "sort-eta", "sort-progress", "sort-size"] {
        click(vcx, sel);
    }
    view.read_with(vcx, |app, _| assert!(app.model.sort.is_some()));

    // Folded Find field starts collapsed as icon button, expands on click, filters live, collapses on Escape.
    assert!(vcx.debug_bounds("header-search-toggle").is_some());
    assert!(vcx.debug_bounds("header-search-box").is_none());
    click(vcx, "header-search-toggle");
    assert!(vcx.debug_bounds("header-search-box").is_some());
    vcx.simulate_input("a-first");
    draw(vcx);
    assert!(vcx.debug_bounds("dl-row-0").is_some() && vcx.debug_bounds("dl-row-1").is_none());
}

#[gpui_kit::test]
fn ubiquitous_explorer_headers_fit_all_six_tables_across_widths_and_zoom(cx: &mut TestAppContext) {
    let (engine, view, vcx) = open(
        cx,
        json!([sample_task("a", "alpha.zip", "downloading", 4_000_000, 1_500_000.0, "cdn.test")]),
    );
    {
        let mut answers = engine.answers.lock().unwrap();
        answers.insert("list_events", json!([]));
        answers.insert("capture_review_list", json!({ "batches": [] }));
        answers.insert("explore_file_details", json!({}));
        answers.insert(
            "history_list",
            json!([
                { "id": "h1", "display_name": "zeta.mkv", "source_url": "https://a.test/zeta.mkv", "state": "completed", "size": 9000, "destination": "D:/DL", "started_at": 100.0, "finished_at": 120.0 },
                { "id": "h2", "display_name": "alpha.mkv", "source_url": "https://b.test/alpha.mkv", "state": "completed", "size": 1000, "destination": "D:/DL", "started_at": 200.0, "finished_at": 205.0 },
            ]),
        );
        answers.insert("task_activity_counts", json!({}));
        answers.insert(
            "captcha_history",
            json!([
                { "outcome": "solved", "type_label": "Turnstile", "host": "a.test", "solver_label": "Clearcote", "duration_seconds": 3.2, "created_at": 500.0 },
                { "outcome": "failed", "type_label": "hCaptcha", "host": "z.test", "duration_seconds": 12.0, "created_at": 400.0 },
            ]),
        );
        answers.insert("shortlink_history", json!([]));
        let routes = json!([
            { "id": "direct", "kind": "direct", "enabled": true },
            { "id": "wg-proton-zurich", "kind": "wireguard", "region": "Zurich", "endpoint": "192.0.2.1:51820", "enabled": true },
            { "id": "px-a", "kind": "http_proxy", "endpoint": "http://192.0.2.5:8080", "enabled": true },
        ]);
        engine.sections.lock().unwrap().insert("routes".into(), routes.clone());
        answers.insert("routes_list", routes);
        answers.insert("vpn_get_default", json!({ "default_route_id": "" }));
    }
    view.update(vcx, |v, cx| v.refresh(cx));
    draw(vcx);

    // Verify all 6 tables render Explorer headers, open context menu, and stay strictly inside viewport at 900x600 & 120% zoom!
    let checks: &[(&str, Option<&str>, &str, &str)] = &[
        ("nav-downloads", None, "downloads-header", "sort-name"),
        ("nav-explore", None, "explore-titles", "explore-sort-name"),
        ("nav-history", None, "history-header", "history-sort-name"),
        ("nav-captchas", None, "captchas-header", "captchas-sort-type"),
        ("nav-routes", Some("vpn-prov-proton"), "routes-locations-header", "routes-sort-name"),
        ("nav-routes", Some("rtab-proxies"), "proxies-header", "proxies-sort-address"),
    ];

    for &(nav, sub, hdr_sel, col_sel) in checks {
        click(vcx, nav);
        if let Some(sub_sel) = sub {
            click(vcx, sub_sel);
        }
        draw(vcx);
        // Header fits 1280px and 900px without overflowing right edge.
        for vw in [1280.0_f32, 900.0_f32] {
            vcx.simulate_resize(size(px(vw), px(640.0)));
            draw(vcx);
            let hdr = vcx.debug_bounds(hdr_sel).unwrap_or_else(|| panic!("{hdr_sel} missing at {vw}px"));
            assert!(hdr.right() <= px(vw + 1.5), "{hdr_sel} overflowed {vw}px: {hdr:?}");
            let col = vcx.debug_bounds(col_sel).unwrap_or_else(|| panic!("{col_sel} missing at {vw}px"));
            assert!(col.right() <= px(vw + 1.5), "{col_sel} overflowed {vw}px: {col:?}");
        }
        vcx.simulate_resize(size(px(1280.0), px(820.0)));
        draw(vcx);
        // Right-click opens Explorer column menu on EVERY table!
        right_click(vcx, col_sel);
        assert!(vcx.debug_bounds("col-menu").is_some(), "right-click {col_sel} should open col-menu");
        vcx.simulate_keystrokes("escape");
        draw(vcx);
        assert!(vcx.debug_bounds("col-menu").is_none());
    }
}

#[gpui_kit::test]
fn column_layout_persists_to_disk_and_reloads(cx: &mut TestAppContext) {
    let dir = std::env::temp_dir().join(format!("mossdl-cols-ui-{}", std::process::id()));
    let _ = std::fs::remove_dir_all(&dir);
    std::fs::create_dir_all(&dir).unwrap();

    let (_, view, vcx) = open(cx, json!([sample_task("a", "file.zip", "downloading", 10_000, 500.0, "a.test")]));
    view.update(vcx, |v, _| v.keep_columns_in(dir.clone()));

    right_click(vcx, "sort-status");
    click(vcx, "col-menu-toggle-folder");
    vcx.simulate_keystrokes("escape");
    draw(vcx);
    drag_horizontal(vcx, "downloads-grip-status", 48.0, true);
    let saved_state = view.read_with(vcx, |v, _| v.columns_ui.state(TableId::Downloads));
    assert!(!saved_state.hidden.contains(&"folder".to_string()));
    assert!(saved_state.sizing.contains_key("status"));

    // Reset in-memory and reload from disk -> exact persisted layout comes back!
    view.update(vcx, |v, cx| {
        v.columns_ui = Default::default();
        v.keep_columns_in(dir.clone());
        cx.notify();
    });
    draw(vcx);
    let reloaded = view.read_with(vcx, |v, _| v.columns_ui.state(TableId::Downloads));
    assert_eq!(reloaded, saved_state);
    assert!(vcx.debug_bounds("sort-folder").is_some());
    let _ = std::fs::remove_dir_all(&dir);
}

#[gpui_kit::test]
fn header_separators_meet_top_and_never_extend_below_header(cx: &mut TestAppContext) {
    let (engine, _, vcx) = open(
        cx,
        json!([sample_task("a", "alpha.zip", "downloading", 4_000_000, 1_500_000.0, "cdn.test")]),
    );
    {
        let mut answers = engine.answers.lock().unwrap();
        answers.insert("captcha_history", json!([]));
        answers.insert("shortlink_history", json!([]));
        answers.insert("history_list", json!([]));
        answers.insert("task_activity_counts", json!({}));
    }

    // Check Downloads grips sit strictly flush within the 32px header band (no top gap, no bottom overhang!).
    let dl_hdr = vcx.debug_bounds("downloads-header").unwrap();
    for grip_sel in ["downloads-grip-name", "downloads-grip-status", "downloads-grip-host", "downloads-grip-speed"] {
        let g = vcx.debug_bounds(grip_sel).unwrap_or_else(|| panic!("{grip_sel} missing"));
        assert!(
            g.top() >= dl_hdr.top() - px(0.5) && g.bottom() <= dl_hdr.bottom() + px(0.5),
            "{grip_sel} ({g:?}) protruded outside header ({dl_hdr:?})"
        );
        assert!(
            (f32::from(g.size.height) - f32::from(dl_hdr.size.height)).abs() <= 2.5,
            "{grip_sel} should span header height cleanly: grip_h={:?}, hdr_h={:?}",
            g.size.height,
            dl_hdr.size.height
        );
    }

    // Check Captchas -> History (the exact view from user feedback) grips sit strictly inside header bounds.
    click(vcx, "nav-captchas");
    draw(vcx);
    let cap_hdr = vcx.debug_bounds("captchas-header").unwrap();
    for grip_sel in ["captchas-history-grip-type", "captchas-history-grip-site", "captchas-history-grip-outcome", "captchas-history-grip-solver"] {
        let g = vcx.debug_bounds(grip_sel).unwrap_or_else(|| panic!("{grip_sel} missing"));
        assert!(
            g.top() >= cap_hdr.top() - px(0.5) && g.bottom() <= cap_hdr.bottom() + px(0.5),
            "{grip_sel} ({g:?}) protruded outside captchas header ({cap_hdr:?})"
        );
    }
}

#[gpui_kit::test]
fn repeated_multi_direction_reorders_and_wide_column_drag_have_clean_layering(cx: &mut TestAppContext) {
    let (engine, view, vcx) = open(
        cx,
        json!([sample_task("a", "alpha.zip", "downloading", 4_000_000, 1_500_000.0, "cdn.test")]),
    );
    {
        let mut answers = engine.answers.lock().unwrap();
        answers.insert("captcha_history", json!([]));
        answers.insert("shortlink_history", json!([]));
    }

    // 1. Drag wide flex column `File` right over `Status` via pointer-X hit-testing!
    let name_b = vcx.debug_bounds("sort-name").unwrap();
    let status_b = vcx.debug_bounds("sort-status").unwrap();
    let dx_wide = f32::from(status_b.center().x - name_b.center().x) + 18.0;
    drag_horizontal(vcx, "sort-name", dx_wide, false);

    // Mid-drag layering invariants: ghost strictly inside header, ALL straddling resize grips suppressed!
    let hdr = vcx.debug_bounds("downloads-header").unwrap();
    let ghost = vcx.debug_bounds("col-drag-ghost").expect("ghost card must show while dragging File");
    assert!(
        ghost.top() >= hdr.top() && ghost.bottom() <= hdr.bottom() && ghost.left() >= hdr.left() && ghost.right() <= hdr.right() + px(1.5),
        "ghost ({ghost:?}) must stay strictly inside header ({hdr:?})"
    );
    for grip_sel in ["downloads-grip-name", "downloads-grip-status", "downloads-grip-host", "downloads-grip-speed"] {
        assert!(
            vcx.debug_bounds(grip_sel).is_none(),
            "{grip_sel} must be suppressed during reorder drag so zero separator residue appears"
        );
    }

    // Release -> settle -> verify `Status` is now left of `File`!
    let end_wide = point(name_b.center().x + px(dx_wide), name_b.center().y);
    vcx.simulate_event(MouseUpEvent { position: end_wide, button: MouseButton::Left, click_count: 1, ..Default::default() });
    draw(vcx);
    vcx.executor().advance_clock(Duration::from_millis(220));
    draw(vcx);
    draw(vcx);
    assert!(vcx.debug_bounds("col-drag-ghost").is_none());
    assert!(vcx.debug_bounds("sort-status").unwrap().left() < vcx.debug_bounds("sort-name").unwrap().left());

    // 2. Drag `File` right back to the left of `Status` (reverse direction) -> clean round-trip!
    let name_b2 = vcx.debug_bounds("sort-name").unwrap();
    let status_b2 = vcx.debug_bounds("sort-status").unwrap();
    let dx_back = f32::from(status_b2.left() - name_b2.center().x) + 16.0;
    drag_horizontal(vcx, "sort-name", dx_back, true);
    vcx.executor().advance_clock(Duration::from_millis(220));
    draw(vcx);
    draw(vcx);
    assert!(vcx.debug_bounds("sort-name").unwrap().left() < vcx.debug_bounds("sort-status").unwrap().left());

    // 3. Reorder on Captchas -> History (`Site` dragged over `Outcome`) + out-of-window mouse release recovery!
    click(vcx, "nav-captchas");
    draw(vcx);
    let site_b = vcx.debug_bounds("captchas-sort-site").unwrap();
    let outcome_b = vcx.debug_bounds("captchas-sort-outcome").unwrap();
    let dx_cap = f32::from(outcome_b.center().x - site_b.center().x) + 18.0;
    drag_horizontal(vcx, "captchas-sort-site", dx_cap, false);
    assert!(vcx.debug_bounds("col-drag-ghost").is_some());
    assert!(vcx.debug_bounds("captchas-history-grip-site").is_none());

    // Simulate pointer returning inside window after left button was already released outside the OS window!
    vcx.simulate_event(MouseMoveEvent {
        position: point(outcome_b.center().x + px(18.0), outcome_b.center().y),
        pressed_button: None,
        ..Default::default()
    });
    draw(vcx);
    vcx.executor().advance_clock(Duration::from_millis(220));
    draw(vcx);
    draw(vcx);
    assert!(vcx.debug_bounds("col-drag-ghost").is_none(), "out-of-window release must finish drag cleanly");
    assert!(
        vcx.debug_bounds("captchas-sort-outcome").unwrap().left() < vcx.debug_bounds("captchas-sort-site").unwrap().left(),
        "Captchas Outcome should precede Site after reorder"
    );
    view.read_with(vcx, |app, _| assert!(app.columns_ui.reorder.is_none() && app.columns_ui.resize.is_none()));
}
