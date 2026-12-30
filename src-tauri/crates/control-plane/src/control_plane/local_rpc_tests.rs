//! Every call here must be answered without the Python engine.

use super::super::store::RustTaskStore;
use super::*;
use std::path::PathBuf;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::Arc;

struct App {
    dir: PathBuf,
    cp: RustControlPlane,
}

impl App {
    fn new(name: &str) -> Self {
        static SEQ: AtomicU64 = AtomicU64::new(0);
        let dir = std::env::temp_dir().join(format!("mossdl_local_{name}_{}_{}", std::process::id(), SEQ.fetch_add(1, Ordering::Relaxed)));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        drop(RustTaskStore::open_or_bootstrap(&dir.join("downloads.sqlite3")).unwrap());
        let cp = RustControlPlane::new_with_cnl_port(dir.clone(), 0, Arc::new(|_, _| {}), Arc::new(|_| {}));
        Self { dir, cp }
    }

    fn call(&self, method: &str, params: Value) -> Result<Value, String> {
        match self.cp.try_handle_native(method, &params, false)? {
            RouteDecision::Handled(value) => Ok(value),
            RouteDecision::ForwardToPython { reason } => panic!("{method} would wake Python: {reason}"),
        }
    }

    fn sql(&self, sql: &str) {
        self.cp.store().unwrap().unwrap().with_conn(|c| c.execute_batch(sql).map_err(|e| e.to_string())).unwrap();
    }

    fn task(&self, id: &str, url: &str, state: &str, done: i64, more: &str) {
        let dir = self.dir.display();
        self.sql(&format!("INSERT INTO tasks(id,source_url,destination,display_name,state,completed_bytes) VALUES ('{id}','{url}','{dir}','{id}.bin','{state}',{done}); {more}"));
    }
}

impl Drop for App {
    fn drop(&mut self) {
        let _ = std::fs::remove_dir_all(&self.dir);
    }
}

#[test]
fn site_passwords_are_suggested_and_forgotten() {
    let app = App::new("passwords");
    let store = app.cp.store().unwrap().unwrap();
    secret_rpc::remember(&store, &app.cp.secrets, "https://Site.example.com:443/page", "from the site").unwrap();
    let hint = app.call("secret_put", json!({ "value": "from the page", "kind": "archive_password_hint" })).unwrap();
    let context = json!({ "page_url": "https://site.example.com/x", "password_hint_refs": [hint["credential_ref"], hint["credential_ref"], "nonsense"] });
    app.task("a", "https://h.test/a.rar", "completed", 1, &format!("UPDATE tasks SET browser_context_json='{context}';
        INSERT INTO archive_jobs(id,task_id,input_path,output_directory,policy_json,state,created_at,updated_at) VALUES ('j','a','a','b','{{}}','needs_user',1,1);"));
    let origins = app.call("list_site_password_origins", json!({})).unwrap();
    assert_eq!(origins["origins"][0]["origin"], "https://site.example.com");
    assert!(!origins.to_string().contains("from the site") && !origins.to_string().contains("keychain"));
    let found = app.call("archive_password_suggestions", json!({ "job_id": "j" })).unwrap();
    assert_eq!(found["hints"], json!(["from the site", "from the page"]));
    assert_eq!((&found["saved_for_origin"], &found["source_origin"]), (&json!(true), &json!("https://site.example.com")));
    assert_eq!(app.call("forget_site_password", json!({ "origin": "https://site.example.com/" })).unwrap()["forgotten"], true);
    assert_eq!(app.call("archive_password_suggestions", json!({ "job_id": "j" })).unwrap()["hints"], json!(["from the page"]));
    assert_eq!(app.call("forget_site_password", json!({ "origin": "https://site.example.com" })).unwrap()["forgotten"], false);
    assert!(app.call("archive_password_suggestions", json!({ "job_id": "none" })).is_err());
}

#[test]
fn secrets_are_kept_changed_and_deleted_by_reference() {
    let app = App::new("secrets");
    let reference = app.call("secret_put", json!({ "value": "one" })).unwrap()["credential_ref"].clone();
    app.call("secret_rotate", json!({ "credential_ref": reference, "value": "two" })).unwrap();
    assert_eq!(app.cp.secrets.resolve(reference.as_str().unwrap()).unwrap().as_deref(), Some("two"));
    assert_eq!(app.call("secret_validate", json!({ "credential_ref": reference })).unwrap()["credential_ref"], reference);
    app.call("secret_delete", json!({ "credential_ref": reference })).unwrap();
    assert_eq!(app.cp.secrets.resolve(reference.as_str().unwrap()).unwrap(), None);
    assert!(app.call("secret_validate", json!({ "credential_ref": "plain text" })).is_err());
    // A running engine holds this key in memory, so it has to hear of a new one.
    let solver = json!({ "name": "captcha-2captcha", "value": "k" });
    assert!(matches!(app.cp.try_handle_native("secret_put", &solver, true).unwrap(), RouteDecision::ForwardToPython { .. }));
}

#[test]
fn a_file_is_checked_and_a_better_result_is_not_replaced() {
    let app = App::new("verify");
    let path = app.dir.join("a.bin");
    std::fs::write(&path, b"abc").unwrap();
    app.task("a", "https://h.test/a.bin", "completed", 3, "UPDATE tasks SET integrity_json='{\"expected_size\":3}';");
    let check = |more: Value| {
        let mut params = json!({ "path": path, "task_id": "a" });
        params.as_object_mut().unwrap().extend(more.as_object().unwrap().clone());
        app.call("verify_download", params).unwrap()
    };
    let abc = "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad";
    let by_size = check(json!({}));
    assert_eq!((&by_size["state"], &by_size["observed_checksum"]), (&json!("size_verified"), &json!(abc)));
    assert_eq!(check(json!({ "expected_checksum": "900150983CD24FB0D6963F7D28E17F72", "algorithm": "md5" }))["state"], "verified");
    let stored = || app.cp.store().unwrap().unwrap().get_task("a").unwrap().unwrap()["integrity"]["state"].clone();
    check(json!({}));
    assert_eq!(stored(), "verified", "a match with the site's own sum says more than the length");
    assert_eq!(check(json!({ "expected_checksum": "00" }))["reason"], "checksum mismatch");
    assert_eq!(stored(), "corrupt");
    std::fs::write(&path, b" <!DOCTYPE html><p>no").unwrap();
    assert_eq!(check(json!({ "expected_size": 21 }))["state"], "provider_rejected");
    std::fs::remove_file(&path).unwrap();
    assert_eq!(check(json!({}))["reason"], "output file is missing");
}

#[test]
fn copies_are_found_and_only_the_shown_ones_removed() {
    let app = App::new("copies");
    std::fs::write(app.dir.join("done.bin"), b"x").unwrap();
    app.task("done", "https://h.test/f.zip?utm_source=a", "completed", 1, "");
    app.task("half", "https://h.test/f.zip", "paused", 500, "");
    app.task("wanted", "https://h.test/f.zip", "paused", 0, "UPDATE tasks SET browser_context_json='{\"add_anyway\":true}' WHERE id='wanted';");
    app.task("part", "https://h.test/f.zip", "paused", 0, "UPDATE tasks SET package_part_number=2 WHERE id='part';");
    app.task("other", "https://h.test/g.zip", "paused", 0, "");
    app.task("late", "https://h.test/g.zip", "paused", 9, "");
    assert_eq!(app.call("duplicate_tasks", json!({})).unwrap()["ids"], json!(["half", "other"]));
    let removed = app.call("remove_duplicate_tasks", json!({ "ids": ["half", "wanted", "late"] })).unwrap();
    assert_eq!(removed["removed"], json!(["half"]));
    assert_eq!(app.call("duplicate_tasks", json!({})).unwrap()["ids"], json!(["other"]));
    assert!(app.dir.join("done.bin").exists());
}

#[test]
fn a_shared_partial_file_survives_its_copy() {
    let app = App::new("partials");
    app.task("a", "https://h.test/f.zip", "paused", 5, "");
    app.task("b", "https://h.test/f.zip", "paused", 1, "UPDATE tasks SET display_name='a.bin' WHERE id='b';");
    std::fs::write(app.dir.join("a.bin.part"), b"12345").unwrap();
    assert_eq!(app.call("remove_duplicate_tasks", json!({ "ids": ["b"] })).unwrap()["removed"], json!(["b"]));
    assert!(app.dir.join("a.bin.part").exists());
}

#[test]
fn the_timeline_of_a_removed_download_comes_from_history() {
    let app = App::new("timeline");
    app.sql(r#"INSERT INTO download_history VALUES ('gone', 160, '{"id":"gone","state":"failed","error":"no such file","started_at":100.0,"finished_at":160.0}')"#);
    let told = app.call("task_timeline", json!({ "id": "gone" })).unwrap();
    assert_eq!(told["events"].as_array().unwrap().len(), 2);
    assert_eq!((&told["events"][1]["detail"], &told["duration_seconds"]), (&json!("no such file"), &json!(60.0)));
    assert!(app.call("task_timeline", json!({ "id": "never" })).is_err());
}

#[test]
fn startup_and_clipboard_are_off_until_asked_for() {
    let app = App::new("watchers");
    assert_eq!(app.call("clipboard_get_status", json!({})).unwrap()["enabled"], false);
    assert_eq!(app.call("clipboard_set_enabled", json!({ "enabled": false })).unwrap()["enabled"], false);
    // Reading the startup entry changes nothing on this computer.
    assert_eq!(app.call("app_get_autostart", json!({})).unwrap()["supported"], cfg!(any(windows, target_os = "linux")));
    assert_eq!(app.call("clipboard_get_autostart", json!({})).unwrap()["consent"], false);
}

#[test]
#[ignore = "run by tests/test_rust_calls_match_python.py, which compares the answers"]
fn answers_for_python() {
    let base = PathBuf::from(std::env::var("MOSSDL_TEST_CALLS").unwrap());
    let calls: Vec<(String, Value)> = serde_json::from_str(&std::fs::read_to_string(base.join("calls.json")).unwrap()).unwrap();
    let cp = RustControlPlane::new_with_cnl_port(base.join("rust"), 0, Arc::new(|_, _| {}), Arc::new(|_| {}));
    cp.set_transfer_core(crate::orchestrator::torture_tests::transfer_core_bin());
    cp.set_archive_worker(crate::archive::jobs_tests::worker());
    let answers: Vec<Value> = calls.iter().map(|(method, params)| if method == "file_links" {
        params["urls"].as_array().unwrap().iter().map(|url| mossdl_file_types::is_file_link(url.as_str().unwrap())).collect()
    } else if method == "owners" {
        params["urls"].as_array().unwrap().iter().map(|url| crate::control_plane::intake_look::owner(url.as_str().unwrap())).collect()
    } else { match cp.try_handle_native(method, params, false) {
        Ok(RouteDecision::Handled(value)) => value,
        Ok(RouteDecision::ForwardToPython { reason }) => json!({ "forwarded": reason }),
        Err(err) => {
            eprintln!("{method}: {err}");
            json!("error")
        }
    } }).collect();
    std::fs::write(base.join("answers.json"), json!(answers).to_string()).unwrap();
}
