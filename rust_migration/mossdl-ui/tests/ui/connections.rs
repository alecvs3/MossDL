//! The Connections page. Everything runs against the recording engine: no VPN or proxy is contacted.

use std::sync::Arc;
use std::time::Duration;

use gpui_kit::{
    ClipboardItem, Entity, ExternalPaths, FileDropEvent, TestAppContext, VisualTestContext,
};
use mossdl_ui::shell_view::MossdlAppView;
use serde_json::{json, Value};

use crate::support::{click, draw, open, Recorder, right_click};

fn wireguard(id: &str, region: &str) -> Value {
    json!({ "id": id, "kind": "wireguard", "region": region, "endpoint": "192.0.2.1:51820", "enabled": true, "tunnel": "core" })
}

fn sample_routes() -> Value {
    json!([
        { "id": "direct", "kind": "direct", "enabled": true },
        wireguard("wg-proton-zurich", "Zurich"),
        wireguard("wg-proton-oslo", "Oslo"),
        { "id": "px-a", "kind": "http_proxy", "endpoint": "http://192.0.2.5:8080", "enabled": true },
        { "id": "px-b", "kind": "socks5", "endpoint": "socks5://192.0.2.6:1080", "enabled": true },
    ])
}

type Page<'a> = (Arc<Recorder>, Entity<MossdlAppView>, &'a mut VisualTestContext);

/// The page with `active` in use. The checks made by opening it are forgotten.
fn page<'a>(cx: &'a mut TestAppContext, active: &str) -> Page<'a> {
    let (engine, view, vcx) = open(cx, json!([]));
    {
        let mut sections = engine.sections.lock().unwrap();
        sections.insert("routes".into(), sample_routes());
        let general = json!({ "onboardingCompleted": true });
        sections.insert("settings".into(), json!({ "general": general, "routes": { "activeLocation": active } }));
        let mut answers = engine.answers.lock().unwrap();
        answers.insert("routes_list", sample_routes());
        answers.insert("vpn_get_default", json!({ "default_route_id": "" }));
        answers.insert("route_health", json!({ "healthy": true, "checked_at": 1.0, "public_ip": "198.51.100.9" }));
        answers.insert("tunnel_status", json!({}));
    }
    view.update(vcx, |view, cx| view.refresh(cx));
    draw(vcx);
    click(vcx, "nav-routes");
    draw(vcx);
    (engine, view, vcx)
}

fn sent(engine: &Recorder, method: &str) -> Vec<Value> {
    engine.sent().into_iter().filter(|(name, _)| name == method).map(|(_, params)| params).collect()
}

fn forget(engine: &Recorder) {
    engine.calls.lock().unwrap().clear();
}

fn answer(engine: &Recorder, method: &'static str, value: Value) {
    engine.answers.lock().unwrap().insert(method, value);
}

fn toasts(view: &Entity<MossdlAppView>, cx: &mut VisualTestContext) -> String {
    view.read_with(cx, |view, _| format!("{:?}", view.model.toasts))
}

fn paste(cx: &mut VisualTestContext, selector: &'static str, text: &str) {
    click(cx, selector);
    cx.write_to_clipboard(ClipboardItem::new_string(text.into()));
    cx.simulate_keystrokes("secondary-v");
    draw(cx);
}

fn wait(cx: &mut VisualTestContext, time: Duration) {
    cx.executor().advance_clock(time);
    draw(cx);
}

#[gpui_kit::test]
fn opening_checks_only_the_route_in_use(cx: &mut TestAppContext) {
    let (engine, view, _) = page(cx, "wg-proton-zurich");
    assert_eq!(sent(&engine, "route_health"), [json!({ "profile_id": "wg-proton-zurich" })]);
    assert!(sent(&engine, "vpn_connect").is_empty());
    view.read_with(cx, |view, _| assert_eq!(view.routes_ui.health.len(), 1));
}

#[gpui_kit::test]
fn connect_sends_the_picked_location(cx: &mut TestAppContext) {
    let (engine, view, vcx) = page(cx, "direct");
    let connected = json!({
        "active_route_id": "wg-proton-oslo", "previous_route_id": "direct", "connected": true,
        "health": { "healthy": true, "checked_at": 2.0, "public_ip": "198.51.100.20" }, "tunnel": { "handshake_age": 3.0 },
    });
    answer(&engine, "vpn_connect", connected);
    click(vcx, "vpn-prov-proton");
    click(vcx, "route-loc-wg-proton-oslo");
    click(vcx, "route-connect-cta");
    assert_eq!(sent(&engine, "vpn_connect"), [json!({ "profile_id": "wg-proton-oslo" })]);
    assert!(toasts(&view, vcx).contains("Switched to Oslo · 198.51.100.20"));
}

#[gpui_kit::test]
fn a_refused_connection_is_never_shown_as_connected(cx: &mut TestAppContext) {
    let (engine, view, vcx) = page(cx, "direct");
    click(vcx, "vpn-prov-proton");
    click(vcx, "route-loc-wg-proton-oslo");
    *engine.refuse.lock().unwrap() = Some("handshake timed out");
    click(vcx, "route-connect-cta");
    let shown = toasts(&view, vcx);
    assert!(shown.contains("Could not connect to Oslo: handshake timed out"), "{shown}");
    assert!(!shown.contains("Switched to"));
    view.read_with(vcx, |view, _| {
        let health = &view.routes_ui.health["wg-proton-oslo"];
        assert!(!health.healthy && !health.checking);
        assert_eq!(health.error.as_deref(), Some("handshake timed out"));
        assert!(!view.routes_ui.switching);
        assert_ne!(view.model.settings.get_str("routes", "activeLocation"), Some("wg-proton-oslo"));
    });
    assert!(vcx.debug_bounds("route-problem").is_some());
}

#[gpui_kit::test]
fn disconnect_next_best_and_check_all(cx: &mut TestAppContext) {
    let (engine, view, vcx) = page(cx, "wg-proton-zurich");
    forget(&engine);
    click(vcx, "route-check-all");
    let mut checked: Vec<_> = sent(&engine, "route_health").iter().map(|p| p["profile_id"].clone()).collect();
    checked.sort_by_key(Value::to_string);
    assert_eq!(checked, [json!("wg-proton-oslo"), json!("wg-proton-zurich")]);

    answer(&engine, "route_next_healthy", json!({ "route": null }));
    click(vcx, "route-next-best");
    assert_eq!(sent(&engine, "route_next_healthy"), [json!({ "current": "wg-proton-zurich" })]);
    assert!(toasts(&view, vcx).contains("No other healthy connection right now"));

    answer(&engine, "vpn_disconnect", json!({ "active_route_id": "direct", "previous_route_id": "wg-proton-zurich" }));
    click(vcx, "route-disconnect");
    assert_eq!(sent(&engine, "vpn_disconnect"), [json!({})]);
}

#[gpui_kit::test]
fn keys_move_connect_and_never_touch_downloads(cx: &mut TestAppContext) {
    let (engine, _, vcx) = page(cx, "direct");
    click(vcx, "vpn-prov-proton");
    click(vcx, "route-loc-wg-proton-oslo");
    forget(&engine);
    vcx.simulate_keystrokes("down enter");
    draw(vcx);
    assert_eq!(sent(&engine, "vpn_connect"), [json!({ "profile_id": "wg-proton-zurich" })]);
    vcx.simulate_keystrokes("delete");
    draw(vcx);
    assert!(vcx.debug_bounds("route-undo").is_some());
    assert!(sent(&engine, "route_delete").is_empty());
}

#[gpui_kit::test]
fn removing_waits_for_undo(cx: &mut TestAppContext) {
    let (engine, _, vcx) = page(cx, "direct");
    click(vcx, "vpn-prov-proton");
    right_click(vcx, "route-loc-wg-proton-oslo");
    click(vcx, "rm-remove");
    assert!(vcx.debug_bounds("route-loc-wg-proton-oslo").is_none());
    click(vcx, "route-undo");
    wait(vcx, Duration::from_secs(7));
    assert!(sent(&engine, "route_delete").is_empty());
    assert!(vcx.debug_bounds("route-loc-wg-proton-oslo").is_some());

    right_click(vcx, "route-loc-wg-proton-oslo");
    click(vcx, "rm-remove");
    wait(vcx, Duration::from_secs(7));
    assert_eq!(sent(&engine, "route_delete"), [json!({ "profile_id": "wg-proton-oslo" })]);
}

#[gpui_kit::test]
fn location_menu_sets_default_and_skips(cx: &mut TestAppContext) {
    let (engine, _, vcx) = page(cx, "direct");
    click(vcx, "vpn-prov-proton");
    right_click(vcx, "route-loc-wg-proton-oslo");
    click(vcx, "rm-default");
    assert_eq!(sent(&engine, "vpn_set_default"), [json!({ "profile_id": "wg-proton-oslo" })]);
    right_click(vcx, "route-loc-wg-proton-oslo");
    click(vcx, "rm-skip");
    let mut expected = wireguard("wg-proton-oslo", "Oslo");
    expected["enabled"] = false.into();
    assert_eq!(sent(&engine, "route_save"), [expected]);
}

#[gpui_kit::test]
fn switches_save_their_setting(cx: &mut TestAppContext) {
    let (engine, _, vcx) = page(cx, "direct");
    for (switch, key) in [
        ("sw-route-quota", "autoSwitchOnQuota"),
        ("sw-route-proxies", "switchIncludesProxies"),
        ("sw-route-fallback", "allowDirectFallback"),
    ] {
        let before = sent(&engine, "ui_settings_update").len();
        click(vcx, switch);
        let saved = sent(&engine, "ui_settings_update");
        assert_eq!(saved.len(), before + 1, "{switch} saves once");
        assert!(saved[before]["settings"]["routes"][key].is_boolean(), "{saved:?}");
    }
}

#[gpui_kit::test]
fn search_filters_the_providers(cx: &mut TestAppContext) {
    let (_, _, vcx) = page(cx, "direct");
    click(vcx, "vpn-search");
    vcx.simulate_input("mull");
    draw(vcx);
    assert!(vcx.debug_bounds("vpn-prov-mullvad").is_some());
    assert!(vcx.debug_bounds("vpn-prov-proton").is_none());
}

#[gpui_kit::test]
fn a_pasted_config_is_checked_then_saved(cx: &mut TestAppContext) {
    let (engine, _, vcx) = page(cx, "direct");
    answer(&engine, "route_import_wireguard", json!({ "endpoint": "192.0.2.77:51820" }));
    click(vcx, "vpn-import");
    paste(vcx, "conf-text", "[Interface]");
    wait(vcx, Duration::from_millis(300));
    assert_eq!(sent(&engine, "route_import_wireguard"), [json!({ "conf_text": "[Interface]" })]);
    draw(vcx);
    click(vcx, "conf-import");
    let saved = json!({ "id": "wg-custom-192-0-2-77", "conf_text": "[Interface]", "region": "192.0.2.77" });
    assert_eq!(sent(&engine, "route_save_wireguard"), [saved]);
}

#[gpui_kit::test]
fn dropped_files_become_locations(cx: &mut TestAppContext) {
    let (engine, _, vcx) = page(cx, "direct");
    let folder = std::env::temp_dir().join(format!("mossdl-conf-{}", std::process::id()));
    std::fs::create_dir_all(&folder).unwrap();
    let file = folder.join("Bergen.conf");
    std::fs::write(&file, "[Interface]\nx").unwrap();
    click(vcx, "vpn-import");
    let position = vcx.debug_bounds("conf-drop").unwrap().center();
    vcx.simulate_event(FileDropEvent::Entered { position, paths: ExternalPaths([file].into_iter().collect()) });
    vcx.simulate_event(FileDropEvent::Submit { position });
    draw(vcx);
    std::fs::remove_dir_all(&folder).unwrap();
    let saved = sent(&engine, "route_save_wireguard");
    assert_eq!(saved.len(), 1);
    assert_eq!(saved[0]["region"], "Bergen");
    assert_eq!(saved[0]["conf_text"], "[Interface]\nx");
}

#[gpui_kit::test]
fn sign_in_sends_the_account_and_shows_the_refusal(cx: &mut TestAppContext) {
    let (engine, view, vcx) = page(cx, "direct");
    click(vcx, "vpn-prov-mullvad");
    click(vcx, "sign-in");
    assert!(sent(&engine, "provider_account_login").is_empty(), "nothing typed yet");
    click(vcx, "sign-in-first");
    vcx.simulate_input("1234 5678 9012 3456");
    draw(vcx);
    *engine.refuse.lock().unwrap() = Some("account expired");
    click(vcx, "sign-in");
    let login = json!({ "provider": "mullvad", "account_number": "1234567890123456" });
    assert_eq!(sent(&engine, "provider_account_login"), [login]);
    view.read_with(vcx, |view, _| {
        let form = view.routes_ui.setup.as_ref().unwrap();
        assert_eq!(form.sign_in_error.as_deref(), Some("account expired"));
        assert!(!form.busy);
    });
}

#[gpui_kit::test]
fn proxies_are_pasted_with_logins_in_the_secret_store(cx: &mut TestAppContext) {
    let (engine, _, vcx) = page(cx, "direct");
    answer(&engine, "secret_put", json!({ "credential_ref": "ref-1" }));
    click(vcx, "rtab-proxies");
    click(vcx, "proxy-add");
    paste(vcx, "proxy-text", "socks5://bob:pw@192.0.2.8:1080");
    click(vcx, "proxy-import");
    let secrets = sent(&engine, "secret_put");
    assert_eq!(secrets.len(), 1);
    assert_eq!(secrets[0]["value"], "bob:pw");
    let saved = sent(&engine, "route_save");
    assert_eq!(saved.len(), 1);
    assert_eq!(saved[0]["kind"], "socks5");
    assert_eq!(saved[0]["credential_ref"], "ref-1");
    assert!(!saved[0].to_string().contains("pw"), "no password in the route");
}

#[gpui_kit::test]
fn proxies_check_select_and_remove_together(cx: &mut TestAppContext) {
    let (engine, view, vcx) = page(cx, "direct");
    answer(&engine, "routes_test_proxy_download", json!({ "ok": true, "latency_ms": 42.0, "egress_ip": "198.51.100.3" }));
    click(vcx, "rtab-proxies");
    click(vcx, "proxy-check-all");
    let checks = sent(&engine, "routes_test_proxy_download");
    assert_eq!(checks.len(), 2);
    assert!(checks.iter().any(|c| c["endpoint"] == "http://192.0.2.5:8080" && c["kind"] == "http_proxy"), "{checks:?}");
    view.read_with(vcx, |view, _| assert_eq!(view.routes_ui.health["px-a"].latency_ms, Some(42.0)));

    click(vcx, "proxy-select-all");
    click(vcx, "proxy-bulk-disable");
    let saved = sent(&engine, "route_save");
    assert_eq!(saved.len(), 2);
    assert!(saved.iter().all(|route| route["enabled"] == false));
    click(vcx, "proxy-bulk-remove");
    wait(vcx, Duration::from_secs(7));
    assert_eq!(sent(&engine, "route_delete").len(), 2);
}

#[gpui_kit::test]
fn using_a_proxy_names_its_address(cx: &mut TestAppContext) {
    let (engine, view, vcx) = page(cx, "direct");
    answer(&engine, "vpn_connect", json!({ "connected": true, "active_route_id": "px-a", "health": { "healthy": true, "public_ip": "198.51.100.3" } }));
    click(vcx, "rtab-proxies");
    right_click(vcx, "proxy-row-px-a");
    click(vcx, "rm-use");
    assert_eq!(sent(&engine, "vpn_connect"), [json!({ "profile_id": "px-a" })]);
    let said = toasts(&view, vcx);
    assert!(said.contains("Switched to 192.0.2.5:8080"), "{said}");
}

#[gpui_kit::test]
fn settings_choose_the_connection_for_new_downloads(cx: &mut TestAppContext) {
    let (engine, _, vcx) = page(cx, "direct");
    click(vcx, "rtab-settings");
    click(vcx, "route-new-downloads");
    click(vcx, "rs-wg-proton-oslo");
    let saved = sent(&engine, "ui_settings_update");
    assert_eq!(saved, [json!({ "settings": { "routes": { "activeLocation": "wg-proton-oslo" } } })]);
    click(vcx, "rset-direct-fallback");
    assert_eq!(sent(&engine, "ui_settings_update").len(), 2);
}

#[gpui_kit::test]
fn every_sign_in_form_sends_what_its_provider_needs(cx: &mut TestAppContext) {
    let (engine, _, vcx) = page(cx, "direct");
    *engine.refuse.lock().unwrap() = Some("offline");
    click(vcx, "vpn-search");
    let forms = [
        ("ivpn", "vpn-prov-ivpn", "i-ABCD-EFGH-IJKL", "123456", json!({ "account_id": "i-ABCD-EFGH-IJKL", "totp": "123456" })),
        ("nordvpn", "vpn-prov-nordvpn", "0123456789abcdef01", "", json!({ "access_token": "0123456789abcdef01" })),
        ("pia", "vpn-prov-pia", "p1234567", "pass word", json!({ "username": "p1234567", "password": "pass word" })),
        ("warp", "vpn-prov-warp", "", "", json!({})),
    ];
    for (provider, row, first, second, mut expected) in forms {
        forget(&engine);
        click(vcx, row);
        for (field, text) in [("sign-in-first", first), ("sign-in-second", second)] {
            if !text.is_empty() {
                click(vcx, field);
                vcx.simulate_input(text);
                draw(vcx);
            }
        }
        click(vcx, "sign-in");
        expected["provider"] = provider.into();
        assert_eq!(sent(&engine, "provider_account_login"), [expected]);
    }
}

#[gpui_kit::test]
fn a_signed_in_account_can_refresh_and_sign_out(cx: &mut TestAppContext) {
    let (engine, view, vcx) = page(cx, "direct");
    let mut city = wireguard("wg-mullvad-oslo", "Oslo");
    city["peer_public_key"] = "key".into();
    let routes = json!([{ "id": "direct", "kind": "direct", "enabled": true }, city]);
    engine.sections.lock().unwrap().insert("routes".into(), routes.clone());
    answer(&engine, "routes_list", routes);
    view.update(vcx, |view, cx| view.refresh(cx));
    draw(vcx);
    click(vcx, "vpn-prov-mullvad");
    click(vcx, "route-import-more");
    click(vcx, "account-refresh");
    assert_eq!(sent(&engine, "provider_account_refresh"), [json!({ "provider": "mullvad" })]);
    click(vcx, "account-logout");
    assert_eq!(sent(&engine, "provider_account_logout"), [json!({ "provider": "mullvad" })]);
}

#[gpui_kit::test]
fn a_vpn_already_running_in_windows_can_be_used(cx: &mut TestAppContext) {
    let (engine, _, vcx) = page(cx, "direct");
    answer(&engine, "vpn_detect_adapters", json!({ "adapters": [{ "name": "Work VPN", "description": "TAP", "status": "Up" }] }));
    vcx.simulate_resize(gpui_kit::size(gpui_kit::px(1280.0), gpui_kit::px(1200.0)));
    click(vcx, "vpn-import");
    click(vcx, "adapters-scan");
    assert_eq!(sent(&engine, "vpn_detect_adapters"), [json!({ "force": true })]);
    click(vcx, "adapter-use-0");
    let saved = json!({ "id": "sys-system-work-vpn", "kind": "system_vpn", "region": "Work VPN", "enabled": true });
    assert_eq!(sent(&engine, "route_save"), [saved]);
}

#[gpui_kit::test]
fn expressvpn_is_signed_in_and_connected_to_a_region(cx: &mut TestAppContext) {
    let (engine, view, vcx) = page(cx, "direct");
    let status = |logged_in: bool, connected: bool| {
        json!({ "installed": true, "logged_in": logged_in, "connected": connected, "region": "usa-new-york", "regions": ["usa-new-york", "japan"] })
    };
    answer(&engine, "expressvpn_status", status(false, false));
    vcx.simulate_resize(gpui_kit::size(gpui_kit::px(1280.0), gpui_kit::px(1600.0)));
    draw(vcx);
    click(vcx, "vpn-prov-expressvpn");
    draw(vcx);
    click(vcx, "express-code");
    vcx.simulate_input("ABC123");
    draw(vcx);
    answer(&engine, "expressvpn_login", status(true, false));
    answer(&engine, "expressvpn_status", status(true, false));
    click(vcx, "express-sign-in");
    assert_eq!(sent(&engine, "expressvpn_login"), [json!({ "activation_code": "ABC123" })]);
    draw(vcx);
    let typed = view.read_with(vcx, |view, cx| view.routes_ui.setup.as_ref().map(|form| form.first.read(cx).value().to_string()));
    assert_eq!(typed.as_deref(), Some(""), "the code is not kept");

    click(vcx, "express-region");
    click(vcx, "express-region-1");
    answer(&engine, "expressvpn_connect", status(true, true));
    click(vcx, "express-connect");
    assert_eq!(sent(&engine, "expressvpn_connect"), [json!({ "region": "usa-new-york" })]);
    let saved = json!({ "id": "sys-expressvpn-usa-new-york", "kind": "system_vpn", "region": "USA New York", "enabled": true });
    assert_eq!(sent(&engine, "route_save"), [saved]);
}

#[gpui_kit::test]
fn a_vpn_turned_on_in_its_own_app_is_noticed_and_can_be_used(cx: &mut TestAppContext) {
    let (engine, _, vcx) = page(cx, "direct");
    let state = |connected: bool| json!({ "adapters": [], "expressvpn": { "installed": true, "logged_in": true, "connected": connected, "region": if connected { "usa-new-york" } else { "" } } });
    answer(&engine, "vpn_apps_state", state(false));
    wait(vcx, Duration::from_secs(5));
    assert!(vcx.debug_bounds("vpn-found").is_none());

    let mut routes = sample_routes();
    routes.as_array_mut().unwrap().push(json!({ "id": "sys-expressvpn-usa-new-york", "kind": "system_vpn", "region": "USA New York", "enabled": true }));
    engine.sections.lock().unwrap().insert("routes".into(), routes.clone());
    answer(&engine, "routes_list", routes);
    wait(vcx, Duration::from_secs(5));
    forget(&engine);
    answer(&engine, "vpn_apps_state", state(true));
    wait(vcx, Duration::from_secs(5));
    assert!(vcx.debug_bounds("vpn-found").is_some());
    assert!(sent(&engine, "route_health").contains(&json!({ "profile_id": "sys-expressvpn-usa-new-york" })), "the saved location is checked again");
    assert!(sent(&engine, "vpn_connect").is_empty(), "nothing is switched without asking");

    answer(&engine, "vpn_connect", json!({ "connected": true, "already_connected": true, "active_route_id": "sys-expressvpn-usa-new-york", "health": { "healthy": true } }));
    click(vcx, "vpn-found-use");
    assert_eq!(sent(&engine, "vpn_connect"), [json!({ "profile_id": "sys-expressvpn-usa-new-york" })]);

    click(vcx, "nav-downloads");
    wait(vcx, Duration::from_secs(5));
    forget(&engine);
    wait(vcx, Duration::from_secs(20));
    assert!(sent(&engine, "vpn_apps_state").is_empty(), "nothing is asked while another page is open");
}

#[gpui_kit::test]
fn a_tailscale_exit_node_is_used_and_added(cx: &mut TestAppContext) {
    let (engine, _, vcx) = page(cx, "direct");
    let node = |name: &str, online: bool| json!({ "id": name, "name": name, "ip": "100.64.0.7", "online": online, "active": false });
    let status = json!({ "installed": true, "running": true, "exit_nodes": [node("away", false), node("home", true)] });
    answer(&engine, "tailscale_status", status.clone());
    answer(&engine, "tailscale_set_exit_node", status);
    vcx.simulate_resize(gpui_kit::size(gpui_kit::px(1280.0), gpui_kit::px(1600.0)));
    draw(vcx);
    click(vcx, "vpn-prov-tailscale");
    draw(vcx);
    click(vcx, "exit-node-0");
    assert!(sent(&engine, "tailscale_set_exit_node").is_empty(), "a node that is away cannot be used");
    click(vcx, "exit-node-1");
    assert_eq!(sent(&engine, "tailscale_set_exit_node"), [json!({ "node": "100.64.0.7", "allow_lan": true })]);
    let saved = json!({ "id": "sys-tailscale-tailscale-home", "kind": "system_vpn", "region": "Tailscale \u{b7} home", "enabled": true });
    assert_eq!(sent(&engine, "route_save"), [saved]);
}

#[gpui_kit::test]
fn tor_is_found_added_and_given_a_new_circuit(cx: &mut TestAppContext) {
    let (engine, view, vcx) = page(cx, "direct");
    let tor = json!({
        "id": "tor-local-9050", "kind": "socks5", "endpoint": "socks5://127.0.0.1:9050", "region": "Tor Daemon", "enabled": true,
    });
    answer(&engine, "tor_detect", json!({ "instances": [{ "port": 9050, "label": "Tor Daemon", "running": true }] }));
    vcx.simulate_resize(gpui_kit::size(gpui_kit::px(1280.0), gpui_kit::px(1600.0)));
    draw(vcx);
    click(vcx, "vpn-prov-tor");
    click(vcx, "tor-detect");
    let routes = json!([{ "id": "direct", "kind": "direct", "enabled": true }, tor]);
    engine.sections.lock().unwrap().insert("routes".into(), routes.clone());
    answer(&engine, "routes_list", routes);
    click(vcx, "tor-add-9050");
    assert_eq!(sent(&engine, "route_save"), [tor]);

    let health = json!({ "healthy": true, "checked_at": 3.0, "public_ip": "203.0.113.4" });
    answer(&engine, "tor_rotate_circuit", json!({ "health": health }));
    right_click(vcx, "route-loc-tor-local-9050");
    click(vcx, "rm-tor");
    assert_eq!(sent(&engine, "tor_rotate_circuit"), [json!({ "profile_id": "tor-local-9050" })]);
    assert!(toasts(&view, vcx).contains("New Tor circuit · 203.0.113.4"));
}

#[gpui_kit::test]
fn the_public_list_fills_the_box_before_anything_is_saved(cx: &mut TestAppContext) {
    let (engine, _, vcx) = page(cx, "direct");
    answer(&engine, "routes_fetch_public_proxies", json!([{ "ip": "192.0.2.50", "port": 3128, "protocols": ["http"] }]));
    click(vcx, "rtab-proxies");
    click(vcx, "proxy-add");
    click(vcx, "proxy-public");
    assert_eq!(sent(&engine, "routes_fetch_public_proxies"), [json!({ "limit": 40 })]);
    assert!(sent(&engine, "route_save").is_empty());
    click(vcx, "proxy-import");
    assert_eq!(sent(&engine, "route_save")[0]["endpoint"], "http://192.0.2.50:3128");
}

#[gpui_kit::test]
fn tunnel_facts_come_from_the_engine(cx: &mut TestAppContext) {
    let (engine, view, vcx) = page(cx, "direct");
    let tunnel = json!({ "handshake_age": 12.0, "rx_bytes": 2048, "tx_bytes": 1024 });
    answer(&engine, "tunnel_status", json!({ "wg-proton-oslo": tunnel }));
    click(vcx, "vpn-prov-proton");
    click(vcx, "route-loc-wg-proton-oslo");
    click(vcx, "route-check-now");
    view.read_with(vcx, |view, _| {
        assert_eq!(view.routes_ui.health["wg-proton-oslo"].tunnel, Some(tunnel));
        assert!(!view.routes_ui.health.contains_key("wg-proton-zurich"), "only the asked location is checked");
    });
}

#[gpui_kit::test]
fn a_narrow_window_keeps_the_actions(cx: &mut TestAppContext) {
    let (_, _, vcx) = page(cx, "direct");
    vcx.simulate_resize(gpui_kit::size(gpui_kit::px(900.0), gpui_kit::px(600.0)));
    draw(vcx);
    click(vcx, "vpn-prov-proton");
    let table = vcx.debug_bounds("routes-locations").unwrap();
    let panel = vcx.debug_bounds("routes-inspector").unwrap();
    assert!(panel.top() >= table.bottom() && panel.right() <= gpui_kit::px(900.0), "{table:?} {panel:?}");
    assert!(vcx.debug_bounds("route-connect-cta").is_some());
}

#[gpui_kit::test]
fn locations_sort_and_copy_their_address(cx: &mut TestAppContext) {
    let (_, _, vcx) = page(cx, "direct");
    click(vcx, "vpn-prov-proton");
    let top = |cx: &mut VisualTestContext, row: &'static str| cx.debug_bounds(row).unwrap().top();
    assert!(top(vcx, "route-loc-wg-proton-oslo") < top(vcx, "route-loc-wg-proton-zurich"));
    click(vcx, "routes-sort-name");
    assert!(top(vcx, "route-loc-wg-proton-oslo") > top(vcx, "route-loc-wg-proton-zurich"));
    right_click(vcx, "route-loc-wg-proton-oslo");
    click(vcx, "rm-copy");
    let copied = vcx.read_from_clipboard().and_then(|item| item.text());
    assert_eq!(copied.as_deref(), Some("192.0.2.1:51820"));
}
