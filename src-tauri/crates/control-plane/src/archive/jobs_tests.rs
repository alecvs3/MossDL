//! Extractions the person asks for, with the real worker and without Python.

use crate::control_plane::router::{RouteDecision, RustControlPlane};
use crate::control_plane::store::RustTaskStore;
use crate::orchestrator::torture_tests::transfer_core_bin;
use serde_json::{json, Value};
use std::fs;
use std::path::PathBuf;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::Arc;
use std::time::{Duration, Instant};

pub(crate) fn worker() -> PathBuf {
    let path = transfer_core_bin().with_file_name(format!("archive-worker{}", std::env::consts::EXE_SUFFIX));
    assert!(path.is_file(), "run `cargo build -p archive-worker` first");
    path
}

struct App {
    dir: PathBuf,
    cp: RustControlPlane,
}

impl App {
    fn new(name: &str) -> Self {
        static SEQ: AtomicU64 = AtomicU64::new(0);
        let dir = std::env::temp_dir().join(format!("mossdl_jobs_{name}_{}_{}", std::process::id(), SEQ.fetch_add(1, Ordering::Relaxed)));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        let dir = super::clean_windows_path(&dir);
        drop(RustTaskStore::open_or_bootstrap(&dir.join("downloads.sqlite3")).unwrap());
        Self { cp: Self::start(&dir), dir }
    }

    fn start(dir: &std::path::Path) -> RustControlPlane {
        let cp = RustControlPlane::new_with_cnl_port(dir.to_path_buf(), 0, Arc::new(|_, _| {}), Arc::new(|_| {}));
        cp.set_transfer_core(transfer_core_bin());
        cp.set_archive_worker(worker());
        cp
    }

    fn call_while(&self, method: &str, params: Value, python: bool) -> Result<Value, String> {
        match self.cp.try_handle_native(method, &params, python)? {
            RouteDecision::Handled(value) => Ok(value),
            RouteDecision::ForwardToPython { reason } => Err(format!("to python: {reason}")),
        }
    }

    fn call(&self, method: &str, params: Value) -> Result<Value, String> {
        self.call_while(method, params, false)
    }

    fn sql(&self, sql: &str) {
        self.cp.store().unwrap().unwrap().with_conn(|c| c.execute_batch(sql).map_err(|e| e.to_string())).unwrap();
    }

    /// A finished download of this sample archive.
    fn download(&self, id: &str, file: &str) {
        let from = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../../../tests/fixtures/archives").join(file);
        fs::copy(from, self.dir.join(file)).unwrap();
        let context = json!({ "page_url": "https://site.test/x" });
        self.sql(&format!("INSERT INTO tasks(id,source_url,destination,display_name,state,browser_context_json) VALUES ('{id}','https://h.test/{file}','{}','{file}','completed','{context}')",
            self.dir.display()));
    }

    fn job(&self, id: &Value) -> Value {
        let rows = self.cp.store().unwrap().unwrap().list_archive_jobs(None).unwrap();
        rows.into_iter().find(|r| r["id"] == *id).unwrap_or(Value::Null)
    }

    fn ended(&self, id: &Value) -> Value {
        let until = Instant::now() + Duration::from_secs(60);
        loop {
            let job = self.job(id);
            assert!(job.is_object(), "no {id} in {:?}", self.cp.store().unwrap().unwrap().list_archive_jobs(None));
            let done = matches!(job["state"].as_str(), Some("completed" | "failed" | "canceled" | "needs_user"));
            let stage = self.cp.store().unwrap().unwrap().get_task(job["task_id"].as_str().unwrap()).unwrap().unwrap()["stage"].clone();
            if done && !matches!(stage.as_str(), Some("unraring_pending" | "unraring_extracting")) {
                return job;
            }
            assert!(Instant::now() < until, "still {job}");
            std::thread::sleep(Duration::from_millis(30));
        }
    }

    fn task(&self, id: &str) -> Value {
        self.cp.store().unwrap().unwrap().get_task(id).unwrap().unwrap()
    }
}

impl Drop for App {
    fn drop(&mut self) {
        self.cp.shutdown_orchestrator();
        let _ = fs::remove_dir_all(&self.dir);
    }
}

const PASSWORD: &str = "unrar";

#[test]
#[ignore = "requires cargo build -p transfer-core -p archive-worker"]
fn a_locked_archive_asks_and_opens_with_the_password() {
    let app = App::new("password");
    app.download("t", "crypted.rar");
    let job = app.call("archive_extract_job", json!({ "path": app.dir.join("crypted.rar"), "task_id": "t", "output_directory": app.dir.join("out") })).unwrap();
    assert_eq!((&job["state"], &job["part_manifest"]), (&json!("queued"), &json!([])));
    let waiting = app.ended(&job["id"]);
    assert_eq!((&waiting["state"], &waiting["error"], &waiting["recovery_reason"]), (&json!("needs_user"), &json!("archive password is required"), &json!("password_required")));
    let task = app.task("t");
    assert_eq!((&task["stage"], &task["stage_detail"]["job_id"]), (&json!("archive_needs_user"), &job["id"]));

    let with = |password: &str| app.call("secret_put", json!({ "value": password, "kind": "archive_password" })).unwrap()["credential_ref"].clone();
    let retry = |password: &str, python: bool| {
        let revision = app.job(&job["id"])["revision"].clone();
        app.call_while("retry_archive_job", json!({ "job_id": job["id"], "password_ref": with(password), "expected_revision": revision, "remember_for_origin": true }), python)
    };
    retry("wrong", false).unwrap();
    assert_eq!(app.ended(&job["id"])["error"], "archive password is incorrect");
    assert!(app.call("retry_archive_job", json!({ "job_id": job["id"], "expected_revision": 0 })).unwrap_err().contains("revision conflict"));
    // Ours stays ours when the Python engine has started meanwhile.
    retry(PASSWORD, true).unwrap();
    assert_eq!(app.ended(&job["id"])["state"], "completed");
    let task = app.task("t");
    assert_eq!((&task["stage"], &task["stage_detail"]["event"]), (&json!("completed"), &json!("ArchiveCompleted")));
    assert_eq!(task["stage_detail"]["output_directory"], json!(app.dir.join("out")));
    assert!(fs::read_dir(app.dir.join("out")).unwrap().count() > 0);
    assert!(!app.dir.join("crypted.rar").exists(), "deleted as the settings say");
    assert_eq!(app.call("list_site_password_origins", json!({})).unwrap()["origins"][0]["origin"], "https://site.test");
    assert!(app.call("retry_archive_job", json!({ "job_id": job["id"] })).unwrap_err().contains("cannot be retried"));
}

#[test]
#[ignore = "requires cargo build -p transfer-core -p archive-worker"]
fn a_job_of_the_engine_is_taken_over_only_while_it_sleeps() {
    let app = App::new("takeover");
    app.download("t", "parts.part1.rar");
    fs::copy(PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../../../tests/fixtures/archives/parts.part2.rar"), app.dir.join("parts.part2.rar")).unwrap();
    app.sql(&format!("INSERT INTO archive_jobs(id,task_id,input_path,output_directory,policy_json,state,operation,revision,created_at,updated_at)
        VALUES ('theirs','t','{0}/parts.part1.rar','{0}/old','{{}}','failed','extract',4,1,1), ('joined','t','a','b','{{}}','failed','join_verify',1,1,1)", app.dir.display()));
    assert!(app.call_while("retry_archive_job", json!({ "job_id": "theirs" }), true).unwrap_err().starts_with("to python"));
    assert!(app.call("retry_archive_job", json!({ "job_id": "joined" })).unwrap_err().starts_with("to python"));
    let job = app.call("retry_archive_job", json!({ "job_id": "theirs", "output_directory": app.dir.join("new") })).unwrap();
    assert_eq!(job["id"], "arc-theirs");
    assert_eq!(app.ended(&job["id"])["state"], "completed");
    assert!(fs::read_dir(app.dir.join("new")).unwrap().count() > 0);
    assert!(!app.dir.join("parts.part1.rar").exists() && !app.dir.join("parts.part2.rar").exists(), "every part goes");
}

#[test]
#[ignore = "requires cargo build -p transfer-core -p archive-worker"]
fn an_archive_inside_is_unpacked_beside_itself_and_a_damaged_one_says_so() {
    let app = App::new("inner");
    app.download("t", "solid.rar");
    app.sql(&format!("UPDATE tasks SET browser_context_json='{{\"delete_archives_after_extract\":false}}';
        INSERT INTO archive_jobs(id,task_id,input_path,output_directory,policy_json,state,operation,created_at,updated_at)
        VALUES ('outer','t','x','{}','{{}}','completed','extract',1,1)", app.dir.join("got").display()));
    fs::create_dir(app.dir.join("got")).unwrap();
    fs::copy(app.dir.join("solid.rar"), app.dir.join("got/in.rar")).unwrap();
    fs::write(app.dir.join("got/bad.rar"), b"Rar!\x1a\x07\x01\x00 no").unwrap();
    let ask = |name: &str| app.call("archive_inner_extract", json!({ "task_id": "t", "path": app.dir.join("got").join(name) }));
    let bad = ask("bad.rar").unwrap();
    assert_eq!(app.ended(&bad["id"])["state"], "failed");
    assert_eq!(app.task("t")["stage"], "archive_failed");
    assert_ne!(ask("bad.rar").unwrap()["id"], bad["id"], "another try is a job of its own");
    assert!(ask("gone.rar").is_err());
    let good = ask("in.rar").unwrap();
    assert_eq!(app.ended(&good["id"])["state"], "completed");
    assert!(app.dir.join("got/in").is_dir() && app.dir.join("got/in.rar").exists(), "this download keeps its archives");
}

#[test]
#[ignore = "requires cargo build -p transfer-core -p archive-worker"]
fn an_extraction_cut_off_by_a_crash_goes_on_at_the_next_start() {
    let mut app = App::new("crash");
    app.download("t", "solid.rar");
    app.cp.shutdown_orchestrator();
    app.sql(&format!("INSERT INTO archive_jobs(id,task_id,input_path,output_directory,policy_json,state,operation,package_key,created_at,updated_at)
        VALUES ('arc-cut','t','{0}/solid.rar','{0}/out','{{}}','extracting','extract','k',1,1)", app.dir.display()));
    // The first one lets go of the data folder before the second opens it.
    let elsewhere = App::new("crash-other");
    drop(std::mem::replace(&mut app.cp, App::start(&elsewhere.dir.join("idle"))));
    app.cp = App::start(&app.dir);
    app.cp.wake_scheduler();
    assert_eq!(app.ended(&json!("arc-cut"))["state"], "completed");
}
