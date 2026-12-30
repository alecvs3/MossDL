//! Another folder for a download that waits, runs, or is complete, with the real helper.

use super::handover_tests::App;
use super::torture_tests::{payload_bytes, seed_direct_task, start_loopback_server};
use crate::control_plane::router::RouteDecision;
use rusqlite::Connection;
use serde_json::{json, Value};
use std::path::PathBuf;
use std::sync::atomic::Ordering;
use std::time::Duration;

const SIZE: usize = 24 * 1024 * 1024;

struct Case {
    app: App,
    body: Vec<u8>,
}

impl Case {
    /// A download that takes about two seconds on its eight connections.
    fn new(name: &str) -> Self {
        let app = App::new(name, "rust_direct", Box::new(|_, _| None));
        let body = payload_bytes(9, SIZE);
        let (base, _) = start_loopback_server(vec![("big.bin".into(), body.clone())], 0, Duration::from_millis(12));
        seed_direct_task(&app.db(), "t", &format!("{base}/big.bin"), &app.dir.join("a"), "big.bin", SIZE as u64, "default");
        Self { app, body }
    }

    fn b(&self) -> PathBuf {
        self.app.dir.join("b")
    }

    fn slowly(&self) {
        self.app.cp.ensure_orchestrator().unwrap().unwrap().moves.other_drive.store(true, Ordering::Release);
    }

    fn move_to(&self, folder: &PathBuf) -> Result<Value, String> {
        match self.app.cp.try_handle_native("move_task", &json!({ "id": "t", "destination": folder }), true)? {
            RouteDecision::Handled(answer) => Ok(answer),
            other => panic!("{other:?}"),
        }
    }

    fn get(&self, column: &str) -> String {
        let sql = format!("SELECT CAST(coalesce({column},'') AS TEXT) FROM tasks WHERE id='t'");
        Connection::open(self.app.db()).unwrap().query_row(&sql, [], |r| r.get(0)).unwrap()
    }

    fn started(&self) {
        self.app.ask("download_task", "t").unwrap();
        self.app.until("bytes", || self.app.dir.join("a/big.bin.part.ranges.json").is_file() && self.get("completed_bytes").parse::<u64>().unwrap() > 2_000_000);
    }

    fn names(&self, folder: &str) -> Vec<String> {
        let mut names: Vec<_> = std::fs::read_dir(self.app.dir.join(folder)).into_iter().flatten().map(|e| e.unwrap().file_name().into_string().unwrap()).collect();
        names.sort();
        names
    }

    fn saved_in_b(&self) {
        self.app.until("complete", || self.app.state("t") == "completed" && !self.app.cp.ensure_orchestrator().unwrap().unwrap().is_active("t") && self.get("stage") != "moving");
        assert!(std::fs::read(self.b().join("big.bin")).unwrap() == self.body, "the file is not the one of the server");
        assert_eq!((self.names("a"), self.names("b")), (vec![], vec!["big.bin".to_string()]));
        assert_eq!(self.get("destination"), self.b().to_string_lossy());
    }
}

#[test]
#[ignore = "requires cargo build -p transfer-core"]
fn a_running_download_goes_on_in_the_other_folder() {
    for other_drive in [false, true] {
        let case = Case::new(if other_drive { "move-copy" } else { "move-rename" });
        case.started();
        if other_drive {
            case.slowly();
        }
        let before = case.get("completed_bytes").parse::<u64>().unwrap();
        assert_eq!(case.move_to(&case.b()).unwrap()["move"], if other_drive { "copying" } else { "done" });
        case.app.until("goes on", || case.app.state("t") == "downloading");
        let journal: Value = serde_json::from_slice(&std::fs::read(case.b().join("big.bin.part.ranges.json")).unwrap()).unwrap();
        let saved: u64 = journal["ranges"].as_array().unwrap().iter().map(|r| r[1].as_u64().unwrap() - r[0].as_u64().unwrap()).sum();
        assert!(saved >= before, "it began again: {saved} of {before} bytes");
        case.saved_in_b();
        case.app.done();
    }
}

#[test]
#[ignore = "requires cargo build -p transfer-core"]
fn a_copy_can_be_stopped_paused_and_ended_by_closing() {
    let case = Case::new("move-stop");
    case.started();
    case.slowly();
    case.move_to(&case.b()).unwrap();
    assert_eq!(case.get("stage"), "moving");
    assert!(case.move_to(&case.b()).unwrap_err().contains("already"));
    // Pause while it is copied: it stays paused afterwards.
    case.app.ask("pause_task", "t").unwrap();
    let RouteDecision::Handled(answer) = case.app.cp.try_handle_native("cancel_move", &json!({ "id": "t" }), true).unwrap() else { panic!() };
    assert_eq!(answer["canceled"], true);
    assert_eq!((case.app.state("t").as_str(), case.get("stage").as_str(), case.names("b").len()), ("paused", "", 0));
    assert_eq!(case.names("a"), ["big.bin.part", "big.bin.part.ranges.json"]);

    // Closing MossDL in the middle: the next start copies again, and nothing downloads by itself.
    case.move_to(&case.b()).unwrap();
    case.app.cp.shutdown_orchestrator();
    assert_eq!(case.names("b").len(), 0);
    let store = case.app.cp.store().unwrap().unwrap();
    store.recover_on_startup().unwrap();
    assert_eq!(case.get("stage"), "");
    case.app.cp.ensure_orchestrator().unwrap();
    case.app.until("moved after the start", || case.names("b") == ["big.bin.part", "big.bin.part.ranges.json"] && case.get("stage").is_empty());
    assert_eq!((case.app.state("t").as_str(), case.names("a").len()), ("paused", 0));
    case.app.ask("resume_task", "t").unwrap();
    case.saved_in_b();
    case.app.done();
}

#[test]
#[ignore = "requires cargo build -p transfer-core"]
fn a_crash_after_the_list_was_changed_is_ended_at_the_next_start() {
    let case = Case::new("move-crash");
    case.started();
    case.app.ask("pause_task", "t").unwrap();
    case.app.cp.shutdown_orchestrator();
    let store = case.app.cp.store().unwrap().unwrap();
    std::fs::create_dir_all(case.b()).unwrap();
    let task = store.get_task("t").unwrap().unwrap();
    let mut moving = crate::control_plane::move_store::plan(&store, &task, &case.b()).unwrap();
    moving.copied = true;
    assert!(store.begin_move("t", &moving).unwrap());
    moving.copy(&mut |_| true).unwrap();
    assert!(store.switch_folder("t", &moving, true).unwrap());
    // Here the power goes.
    let bytes = case.get("completed_bytes");
    store.recover_on_startup().unwrap();
    assert_eq!((case.names("a").len(), case.names("b").len(), case.get("completed_bytes")), (0, 2, bytes));
    case.app.ask("resume_task", "t").unwrap();
    case.saved_in_b();
    case.app.done();
}

#[test]
#[ignore = "requires cargo build -p transfer-core"]
fn without_resume_it_moves_when_complete_and_a_finished_one_moves_too() {
    let case = Case::new("move-after");
    Connection::open(case.app.db()).unwrap().execute("UPDATE tasks SET resolved_json=json_set(resolved_json,'$[0].metadata.accept_ranges',json('false'))", []).unwrap();
    case.app.ask("download_task", "t").unwrap();
    case.app.until("runs", || case.app.state("t") == "downloading");
    assert_eq!(case.move_to(&case.b()).unwrap()["move"], "after_download");
    assert_eq!(case.app.state("t"), "downloading");
    // Not at the speed of eight connections.
    let start = std::time::Instant::now();
    while case.app.state("t") != "completed" && start.elapsed() < Duration::from_secs(40) {
        std::thread::sleep(Duration::from_millis(50));
    }
    case.saved_in_b();

    let c = case.app.dir.join("c");
    std::fs::create_dir_all(&c).unwrap();
    std::fs::write(c.join("big.bin"), "theirs").unwrap();
    assert!(case.move_to(&c).unwrap_err().contains("already exists"));
    std::fs::remove_file(c.join("big.bin")).unwrap();
    case.slowly();
    assert_eq!(case.move_to(&c).unwrap()["move"], "copying");
    case.app.until("moved", || case.get("stage").is_empty());
    assert_eq!((case.names("b").len(), case.names("c"), case.app.state("t")), (0, vec!["big.bin".to_string()], "completed".to_string()));
    let history: String = Connection::open(case.app.db()).unwrap().query_row("SELECT json_extract(record_json,'$.destination') FROM download_history", [], |r| r.get(0)).unwrap();
    assert_eq!(history, c.to_string_lossy());
    case.app.done();
}

#[test]
#[ignore = "requires cargo build -p transfer-core"]
fn delete_and_a_taken_name_leave_nothing_half_done() {
    let case = Case::new("move-delete");
    case.started();
    std::fs::create_dir_all(case.b()).unwrap();
    std::fs::write(case.b().join("big.bin"), "theirs").unwrap();
    assert!(case.move_to(&case.b()).unwrap_err().contains("already exists"));
    assert_eq!(case.app.state("t"), "downloading", "a refused move does not stop it");
    std::fs::remove_file(case.b().join("big.bin")).unwrap();
    case.slowly();
    case.move_to(&case.b()).unwrap();
    let delete = json!({ "id": "t", "delete_files": true });
    case.app.cp.try_handle_native("delete_task", &delete, true).unwrap();
    assert_eq!(case.names("b").len(), 0);
    case.app.done();
}
