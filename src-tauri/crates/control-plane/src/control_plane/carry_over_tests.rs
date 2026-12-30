use super::*;
use std::collections::BTreeMap;
use std::path::PathBuf;

fn folder(label: &str) -> PathBuf {
    let dir = std::env::temp_dir().join(format!("mossdl-carry-{label}-{}", std::process::id()));
    let _ = std::fs::remove_dir_all(&dir);
    std::fs::create_dir_all(dir.join("old")).unwrap();
    dir
}

/// A used folder. The connection stays open, as in a running MossDL, so the newest rows are only in the -wal file.
fn used(dir: &Path) -> Connection {
    let db = dir.join("old").join(DATABASE);
    drop(RustTaskStore::open_or_bootstrap(&db).unwrap());
    let conn = Connection::open(&db).unwrap();
    conn.execute_batch(
        "INSERT INTO settings(key,value_json,updated_at) VALUES ('ui_settings','{\"general\":{\"savePath\":\"D:/x\"}}',1),('engine_paused','true',1);
         INSERT INTO tasks(id,source_url,destination,state,backend) VALUES ('t','https://e.test/a','tmp','paused','rust');
         INSERT INTO route_profiles(id,kind,endpoint,credential_ref,enabled,config_json) VALUES ('p','http_proxy','http://h:1','keychain:proxy/1',1,'{}');",
    )
    .unwrap();
    conn
}

fn files(dir: &Path) -> BTreeMap<String, Vec<u8>> {
    std::fs::read_dir(dir).unwrap().flatten().map(|f| (f.file_name().to_string_lossy().into_owned(), std::fs::read(f.path()).unwrap_or_default())).collect()
}

fn count(db: &Connection, sql: &str) -> i64 {
    db.query_row(sql, [], |r| r.get(0)).unwrap()
}

#[test]
fn settings_come_along_and_downloads_stay() {
    let dir = folder("running");
    let running = used(&dir);
    assert_eq!(carry_settings(&dir.join("old"), &dir.join("new")), Ok(true));
    let new = Connection::open(dir.join("new").join(DATABASE)).unwrap();
    assert_eq!(count(&new, "SELECT count(*) FROM settings WHERE key='ui_settings' AND value_json LIKE '%D:/x%'"), 1);
    assert_eq!(count(&new, "SELECT count(*) FROM route_profiles WHERE id='p' AND credential_ref='keychain:proxy/1'"), 1);
    assert_eq!(count(&new, "SELECT count(*) FROM tasks"), 0);
    assert_eq!(count(&new, "SELECT count(*) FROM settings WHERE key='engine_paused'"), 0);
    assert_eq!(count(&new, "SELECT count(*) FROM queues WHERE id='default'"), 1);
    assert_eq!(count(&new, "SELECT count(*) FROM event_outbox WHERE event_type='SettingsCarriedOver' AND published_at IS NULL"), 1);
    assert_eq!(count(&running, "SELECT count(*) FROM tasks"), 1);
    drop(new);
    assert_eq!(carry_settings(&dir.join("old"), &dir.join("new")), Ok(false), "only into a new folder");
}

#[test]
fn a_closed_folder_is_not_changed_at_all() {
    let dir = folder("closed");
    drop(used(&dir));
    let before = files(&dir.join("old"));
    assert_eq!(before.len(), 1, "closing merged the -wal file");
    assert_eq!(carry_settings(&dir.join("old"), &dir.join("new")), Ok(true));
    assert_eq!(files(&dir.join("old")), before);
    assert_eq!(files(&dir.join("new")).keys().collect::<Vec<_>>(), [DATABASE]);
}

#[test]
fn an_unreadable_folder_starts_fresh_and_says_so() {
    let dir = folder("damaged");
    std::fs::write(dir.join("old").join(DATABASE), [7u8; 9000]).unwrap();
    assert!(carry_settings(&dir.join("old"), &dir.join("new")).is_err());
    let new = Connection::open(dir.join("new").join(DATABASE)).unwrap();
    assert_eq!(count(&new, "SELECT count(*) FROM event_outbox WHERE event_type='SettingsNotCarriedOver'"), 1);
    assert!(!dir.join("new/downloads.carrying.sqlite3").exists());
}

#[test]
fn nothing_happens_without_another_folder() {
    let dir = folder("none");
    assert_eq!(carry_settings(&dir.join("old"), &dir.join("new")), Ok(false));
    assert!(!dir.join("new").exists());
}
