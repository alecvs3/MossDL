//! What both sides do alike is in `tests/test_rust_calls_match_python.py`; here is what only Rust does.

use super::super::router::{RouteDecision, RustControlPlane};
use serde_json::{json, Value};
use std::path::PathBuf;
use std::sync::Arc;
use std::time::{Duration, Instant};

fn app(name: &str) -> (RustControlPlane, PathBuf) {
    let dir = std::env::temp_dir().join(format!("mossdl_installs_{name}_{}", std::process::id()));
    let _ = std::fs::remove_dir_all(&dir);
    std::fs::create_dir_all(&dir).unwrap();
    drop(super::super::store::RustTaskStore::open_or_bootstrap(&dir.join("downloads.sqlite3")).unwrap());
    (RustControlPlane::new_with_cnl_port(dir.clone(), 0, Arc::new(|_, _| {}), Arc::new(|_| {})), dir)
}

fn ask(cp: &RustControlPlane, method: &str, params: Value, python: bool) -> Value {
    match cp.try_handle_native(method, &params, python).unwrap() {
        RouteDecision::Handled(value) => value,
        RouteDecision::ForwardToPython { reason } => panic!("{method} would go to Python: {reason}"),
    }
}

fn wait(cp: &RustControlPlane, limit: u64) -> Value {
    let until = Instant::now() + Duration::from_secs(limit);
    loop {
        let now = ask(cp, "stealth_browsers_install_progress", json!({}), true);
        if now["running"] == false {
            return now;
        }
        assert!(Instant::now() < until, "{now}");
        std::thread::sleep(Duration::from_millis(100));
    }
}

#[test]
fn a_sandbox_is_only_taken_from_the_temporary_folder() {
    let (cp, dir) = app("sandbox");
    for bad in ["C:/Windows", "/etc", dir.to_str().unwrap(), std::env::temp_dir().join("mossdl-fresh-x/../../y").to_str().unwrap()] {
        assert!(cp.try_handle_native("clearcote_status", &json!({ "sandbox_dir": bad }), false).is_err(), "{bad}");
    }
    let folder = ask(&cp, "stealth_sandbox_enter", json!({}), true)["sandbox_dir"].as_str().map(PathBuf::from).unwrap();
    assert!(folder.is_dir());
    assert_eq!(ask(&cp, "clearcote_status", json!({}), false)["installed"], false, "nothing outside counts");
    drop(cp);
    assert!(!folder.exists(), "it goes with the app");
    std::fs::remove_dir_all(dir).unwrap();
}

#[test]
fn one_failure_does_not_stop_the_others_and_is_told() {
    let (cp, dir) = app("failures");
    ask(&cp, "stealth_sandbox_enter", json!({}), false);
    // Nothing answers in tests, so every one of them fails by itself.
    ask(&cp, "stealth_browsers_install_start", json!({}), false);
    let end = wait(&cp, 60);
    for name in ["node", "clearcote", "camoufox"] {
        let item = &end["items"][name];
        assert!(item["installed"] == false && item["error"].as_str().is_some_and(|e| !e.is_empty()), "{name}: {item}");
    }
    assert_eq!(end["sandbox_cleaned"], true);
    drop(cp);
    std::fs::remove_dir_all(dir).unwrap();
}

/// `MOSSDL_LIVE_INSTALLS=1`: the real ones, about 500 MB, into a folder that is removed again.
#[test]
#[ignore = "downloads the real browsers"]
fn the_real_browsers_install_and_start() {
    if std::env::var_os("MOSSDL_LIVE_INSTALLS").is_none() {
        return;
    }
    let (cp, dir) = app("live");
    // With `MOSSDL_TEST_SOLVERS` they stay in that folder, to be tried by the Python side.
    if std::env::var_os("MOSSDL_TEST_SOLVERS").is_none() {
        ask(&cp, "stealth_sandbox_enter", json!({}), false);
    }
    let started = Instant::now();
    ask(&cp, "stealth_browsers_install_start", json!({}), false);
    let end = wait(&cp, 900);
    println!("{:.0} s\n{end:#}", started.elapsed().as_secs_f64());
    for name in ["node", "clearcote", "camoufox"] {
        assert_eq!(end["items"][name]["status"]["can_run"], true, "{name}");
    }
    drop(cp);
    std::fs::remove_dir_all(dir).unwrap();
}
