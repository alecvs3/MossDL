use super::super::router::RustControlPlane;
use super::*;
use std::sync::Arc;

fn folder(label: &str) -> PathBuf {
    let dir = std::env::temp_dir().join(format!("mossdl-rescue-{label}-{}", std::process::id()));
    let _ = std::fs::remove_dir_all(&dir);
    std::fs::create_dir_all(&dir).unwrap();
    dir
}

fn open(dir: &Path) -> RustControlPlane {
    RustControlPlane::new_with_cnl_port(dir.into(), 0, Arc::new(|_, _| {}), Arc::new(|_| {}))
}

fn seed(db: &Path, tasks: usize) {
    drop(RustTaskStore::open_or_bootstrap(db).unwrap());
    let conn = Connection::open(db).unwrap();
    for n in 0..tasks {
        conn.execute(
            "INSERT INTO tasks(id,source_url,destination,state,backend) VALUES (?1,?2,'tmp','downloading','rust')",
            [format!("t{n}"), format!("https://example.com/{}", "x".repeat(900))],
        )
        .unwrap();
    }
    conn.execute_batch("PRAGMA wal_checkpoint(TRUNCATE); PRAGMA journal_mode=DELETE;").unwrap();
}

#[test]
fn a_file_that_is_no_database_is_kept_and_replaced() {
    let dir = folder("garbage");
    let db = dir.join("downloads.sqlite3");
    std::fs::write(&db, vec![7u8; 9000]).unwrap();
    let cp = open(&dir);
    assert!(cp.is_store_ready());
    let kept = std::fs::read_dir(&dir).unwrap().flatten()
        .find(|e| e.file_name().to_string_lossy().starts_with("downloads.damaged-")).unwrap();
    assert_eq!(std::fs::read(kept.path()).unwrap(), vec![7u8; 9000]);
}

#[test]
fn readable_rows_survive_a_damaged_page() {
    let dir = folder("page");
    let db = dir.join("downloads.sqlite3");
    seed(&db, 200);
    let root: i64 = Connection::open(&db).unwrap()
        .query_row("SELECT pageno FROM (SELECT max(rowid) r FROM tasks), (SELECT rootpage pageno FROM sqlite_schema WHERE name='tasks')", [], |r| r.get(0))
        .unwrap();
    let mut data = std::fs::read(&db).unwrap();
    let page = 4096;
    // Break one leaf in the middle of the file, not the table's root.
    let at = (data.len() / page / 2).max(root as usize + 1) * page;
    data[at..at + page].fill(0xAA);
    std::fs::write(&db, data).unwrap();
    let rescue = rescue(&db).unwrap();
    let left: i64 = Connection::open(&db).unwrap().query_row("SELECT count(*) FROM tasks", [], |r| r.get(0)).unwrap();
    assert!((150..=200).contains(&left), "{left} {rescue:?}");
}

#[test]
fn newer_data_is_left_alone_with_a_reason() {
    let dir = folder("newer");
    let db = dir.join("downloads.sqlite3");
    seed(&db, 1);
    Connection::open(&db).unwrap().pragma_update(None, "user_version", 99).unwrap();
    let before = std::fs::read(&db).unwrap();
    let cp = open(&dir);
    let error = cp.try_handle_native("ui_snapshot", &json!({}), false).unwrap_err();
    assert!(error.contains("newer version"), "{error}");
    assert!(!cp.needs_eager_python());
    assert_eq!(std::fs::read(&db).unwrap(), before);
}

#[test]
fn a_dead_engine_leaves_nothing_active_except_native_downloads() {
    let dir = folder("dead");
    let db = dir.join("downloads.sqlite3");
    let cp = open(&dir);
    let conn = Connection::open(&db).unwrap();
    conn.execute_batch(
        "INSERT INTO tasks(id,source_url,destination,state,backend) VALUES
           ('py','u','tmp','downloading','rust'),('new','u2','tmp','resolving',NULL),
           ('native','u3','tmp','downloading','rust-direct'),('done','u4','tmp','completed','rust');",
    )
    .unwrap();
    cp.engine_stopped(true);
    let state = |id: &str| conn.query_row("SELECT state FROM tasks WHERE id=?1", [id], |r| r.get::<_, String>(0)).unwrap();
    assert_eq!(["py", "new", "native", "done"].map(state), ["paused", "paused", "downloading", "completed"]);
}
