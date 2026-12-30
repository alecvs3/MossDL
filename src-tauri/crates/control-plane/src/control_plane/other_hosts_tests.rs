//! Going on from another host, with the real downloader and a server on this computer.

use super::*;
use crate::orchestrator::torture_tests::{payload_bytes, start_loopback_server, transfer_core_bin};
use std::sync::Arc;
use std::time::{Duration, Instant};

#[test]
#[ignore = "requires cargo build -p transfer-core"]
fn a_download_goes_on_from_the_chosen_host_with_nothing_of_the_old_one() {
    let dir = std::env::temp_dir().join(format!("mossdl_other_host_{}", std::process::id()));
    let _ = std::fs::remove_dir_all(&dir);
    std::fs::create_dir_all(&dir).unwrap();
    drop(RustTaskStore::open_or_bootstrap(&dir.join("downloads.sqlite3")).unwrap());
    let (base, _) = start_loopback_server(vec![("f.zip".into(), payload_bytes(7, 300_000))], 0, Duration::ZERO);
    let cp = RustControlPlane::new_with_cnl_port(dir.clone(), 0, Arc::new(|_, _| {}), Arc::new(|_| {}));
    cp.set_transfer_core(transfer_core_bin());
    let store = cp.store().unwrap().unwrap();
    let links = json!([{ "url": format!("{base}/f.zip") }, { "url": "https://unknown.test/view" }]);
    let context = json!({ "cookies": "OLD", "page_url": "https://p.test" });
    let row = [
        "INSERT INTO tasks(id,source_url,destination,display_name,state,user_action,completed_bytes,alternates_json,browser_context_json,account_ref,request_headers_json)",
        &format!(" VALUES ('t','https://stopped.test/f.zip','{}','f.zip','needs_user','captcha',9,'{links}','{context}','acc','{{\"Cookie\":\"OLD\"}}')", dir.display()),
    ].concat();
    store.change(&row, &[]).unwrap();
    std::fs::write(dir.join("f.zip.part"), b"old bytes").unwrap();
    let ask = |host: &str| cp.try_handle_native("switch_task_host", &json!({ "id": "t", "host": host }), false);
    assert!(ask("unknown.test").unwrap_err().contains("cannot be used"));
    assert!(matches!(ask("127.0.0.1").unwrap(), RouteDecision::Handled(_)));
    let until = Instant::now() + Duration::from_secs(30);
    let task = loop {
        let task = store.get_task("t").unwrap().unwrap();
        if task["state"] == "completed" {
            break task;
        }
        assert!(task["state"] != "failed" && Instant::now() < until, "{task}");
        std::thread::sleep(Duration::from_millis(30));
    };
    assert_eq!(std::fs::read(dir.join("f.zip")).unwrap(), payload_bytes(7, 300_000));
    assert_eq!((&task["account_ref"], &task["user_action"]), (&Value::Null, &Value::Null));
    let raw = store.rows("SELECT * FROM tasks WHERE id=?1", "t").unwrap().remove(0).to_string();
    assert!(!raw.contains("OLD") && raw.contains("p.test"), "{raw}");
    let tried = store.rows("SELECT * FROM provider_attempts WHERE task_id=?1 AND outcome='blocked'", "t").unwrap();
    assert_eq!(tried.len(), 1, "the old host is not offered again");
    cp.shutdown_orchestrator();
    drop((store, cp));
    let _ = std::fs::remove_dir_all(dir);
}

#[test]
fn a_refused_download_offers_its_other_hosts_until_it_starts_again() {
    let dir = std::env::temp_dir().join(format!("mossdl-offer-{}", std::process::id()));
    std::fs::create_dir_all(&dir).unwrap();
    let store = RustTaskStore::open_or_bootstrap(&dir.join("downloads.sqlite3")).unwrap();
    let links = json!([{ "url": "https://nowhere.test/page" }, { "url": "https://pixeldrain.com/u/abc" }]).to_string();
    store.change("INSERT INTO tasks(id,source_url,destination,state,backend,alternates_json) VALUES ('t','https://here.test/f.zip','d','paused','rust-direct',?1)", &[&links]).unwrap();
    let start = || {
        let revision = store.get_task("t").unwrap().unwrap()["revision"].as_i64().unwrap();
        store.start_direct("t", revision, "downloading").unwrap()
    };
    let offered = |error: &str| {
        store.update_direct("t", start(), "failed", None, None, 0., Some(error)).unwrap();
        store.get_task("t").unwrap().unwrap()["user_challenge"].clone()
    };
    assert_eq!(offered("HTTP:403:0.000"), json!({ "other_hosts": ["pixeldrain.com"] }));
    assert_eq!(offered("HTTP:503:0.000"), json!({})); // The host is only busy.
    drop(store);
    std::fs::remove_dir_all(dir).unwrap();
}
