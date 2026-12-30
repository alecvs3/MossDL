//! A profile from 0.5.1 on Linux: the switch is on, but no start-up entry was ever written.
#![cfg(target_os = "linux")]

use mossdl_engine_host::{EngineHost, HostConfig};
use serde_json::json;
use std::path::Path;
use std::sync::Arc;

fn start(data_dir: &Path) -> Arc<EngineHost> {
    let config = HostConfig { data_dir: data_dir.into(), resource_dir: None, workspace: None, cnl_port: Some(0), native_only: true, rust_starts_all: false };
    EngineHost::start(config, Arc::new(|_, _| {})).unwrap()
}

#[test]
fn the_next_start_writes_the_missing_entry() {
    let dir = std::env::temp_dir().join(format!("mossdl-host-autostart-{}", std::process::id()));
    let _ = std::fs::remove_dir_all(&dir);
    // The only test in this program, so nothing else reads the environment meanwhile.
    std::env::set_var("XDG_CONFIG_HOME", dir.join("config"));
    std::env::remove_var("APPIMAGE");
    let (data, entry) = (dir.join("data"), dir.join("config/autostart/transfermanager.desktop"));

    let host = start(&data);
    host.request("ui_settings_update", json!({ "settings": { "general": { "startWithWindows": true } } })).unwrap();
    assert!(!entry.exists());
    host.shutdown();
    drop(host);

    let host = start(&data);
    let program = std::env::current_exe().unwrap();
    assert!(std::fs::read_to_string(&entry).unwrap().contains(&format!("Exec=\"{}\"\n", program.display())));
    assert_eq!(host.request("app_get_autostart", json!({})).unwrap()["enabled"], true);
    host.shutdown();
    let _ = std::fs::remove_dir_all(&dir);
}
