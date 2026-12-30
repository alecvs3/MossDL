//! A host's test download gives its slot back however it ends, and a refused host widens again.
//! Served on 127.0.0.2, because the scheduler puts no limits on 127.0.0.1.

use super::handover_tests::App;
use super::pump::RustOrchestrator;
use super::runner::now_ms;
use super::torture_tests::{payload_bytes, seed_direct_task, start_server_at};
use mossdl_scheduler_core::host_control::{CircuitState, HostController};
use serde_json::json;
use std::sync::Arc;
use std::time::Duration;

const HOST: &str = "127.0.0.2";
const SIZE: usize = 512 * 1024;

fn host(orch: &RustOrchestrator) -> HostController {
    orch.engine_for_test().lock().unwrap().hosts.get(&(HOST.into(), "direct".into())).cloned().unwrap_or_default()
}

/// The host refused some time ago and its wait is over: the next download is the test.
fn refused(app: &App) -> Arc<RustOrchestrator> {
    app.cp.store().unwrap().unwrap().update_settings(&json!({ "general": { "retryFailed": false } })).unwrap();
    let orch = app.cp.ensure_orchestrator().unwrap().unwrap();
    orch.engine_for_test().lock().unwrap().record_host_refusal(HOST, "direct", now_ms() - 60_000, None, 0.0);
    orch
}

#[test]
#[ignore = "requires cargo build -p transfer-core"]
fn a_test_download_frees_the_host_however_it_ends() {
    for how in ["not found", "file exists", "pause_task", "cancel_task", "delete_task", "crash"] {
        let app = App::new(&format!("canary-{}", how.replace(' ', "-")), "rust_direct", Box::new(|_, _| None));
        let body = payload_bytes(9, SIZE);
        let slow = Duration::from_millis(60);
        let (base, _) = start_server_at(HOST, vec![("slow.bin".into(), body.clone())], 0, slow);
        let (quick, _) = start_server_at(HOST, vec![("next.bin".into(), body)], 0, Duration::ZERO);
        let files = app.dir.join("files");
        std::fs::create_dir_all(&files).unwrap();
        let orch = refused(&app);
        let name = if how == "not found" { "missing.bin" } else { "slow.bin" };
        if how == "file exists" {
            std::fs::write(files.join(name), b"mine").unwrap();
        }
        seed_direct_task(&app.db(), "test", &format!("{base}/{name}"), &files, name, SIZE as u64, "default");
        app.ask("download_task", "test").unwrap();
        match how {
            "not found" | "file exists" => app.until(how, || app.state("test") == "failed"),
            _ => {
                app.until("the test download", || orch.active_count() == 1 && files.join("slow.bin.part").exists());
                assert!(host(&orch).data_cb.canary_in_flight, "{how}: not a test download");
                if how == "crash" {
                    // Tried again by itself; as a test once more.
                    assert!(orch.kill_core_for_test());
                    app.until("another try", || app.state("test") == "completed");
                } else {
                    app.cp.try_handle_native(how, &json!({ "id": "test" }), false).unwrap();
                }
            }
        }
        app.until("the slot", || !host(&orch).data_cb.canary_in_flight);
        seed_direct_task(&app.db(), "next", &format!("{quick}/next.bin"), &files, "next.bin", SIZE as u64, "default");
        app.ask("download_task", "next").unwrap();
        app.until("the next download", || app.state("next") == "completed");
        app.until("an open host", || host(&orch).data_cb.state == CircuitState::Closed);
        app.done();
    }
}

#[test]
#[ignore = "requires cargo build -p transfer-core"]
fn a_refused_host_gets_its_width_back_from_downloads_that_finish() {
    let app = App::new("host-width", "rust_direct", Box::new(|_, _| None));
    let names: Vec<String> = (0..12).map(|i| format!("f{i}.bin")).collect();
    let served = names.iter().map(|n| (n.clone(), payload_bytes(2, SIZE))).collect();
    let (base, _) = start_server_at(HOST, served, 0, Duration::from_millis(3));
    let orch = refused(&app);
    let refused_width = host(&orch).data_ctrl.effective_width();
    for name in &names {
        seed_direct_task(&app.db(), name, &format!("{base}/{name}"), &app.dir.join("files"), name, SIZE as u64, "default");
        app.ask("download_task", name).unwrap();
    }
    app.until("all of them", || names.iter().all(|n| app.state(n) == "completed"));
    let width = host(&orch).data_ctrl.effective_width();
    assert!(width > refused_width, "still {width} wide");
    app.done();
}
