//! Unpacking in the Rust modes: what Rust does itself, what the engine gets, and what stops it.

use super::handover_tests::App;
use super::torture_tests::{payload_bytes, seed_direct_task, start_loopback_server};
use rusqlite::Connection;
use serde_json::{json, Value};
use std::path::{Path, PathBuf};
use std::time::Duration;

/// `inside.txt` holding "unpacked"; `locked` marks the entry as encrypted.
fn zip(locked: bool) -> Vec<u8> {
    let flag = u8::from(locked);
    let mut local = vec![0x50, 0x4b, 3, 4, 20, 0, flag, 0, 0, 0, 0, 0, 0x21, 0x5c, 0x96, 0x62, 0x2f, 0xca, 8, 0, 0, 0, 8, 0, 0, 0, 10, 0, 0, 0];
    local.extend_from_slice(b"inside.txtunpacked");
    let mut bytes = local;
    bytes.extend_from_slice(&[0x50, 0x4b, 1, 2, 20, 0, 20, 0, flag, 0, 0, 0, 0, 0, 0x21, 0x5c, 0x96, 0x62, 0x2f, 0xca, 8, 0, 0, 0, 8, 0, 0, 0, 10]);
    bytes.extend_from_slice(&[0; 9]);
    bytes.extend_from_slice(&[0, 0, 0x80, 1, 0, 0, 0, 0]);
    bytes.extend_from_slice(b"inside.txt");
    bytes.extend_from_slice(&[0x50, 0x4b, 5, 6, 0, 0, 0, 0, 1, 0, 1, 0, 56, 0, 0, 0, 48, 0, 0, 0, 0, 0]);
    bytes
}

/// A tar of one file of `size` zero bytes, which takes a moment to unpack.
fn big_tar(path: &Path, size: u64) {
    use std::io::Write;
    let mut head = [0u8; 512];
    head[..8].copy_from_slice(b"zero.bin");
    head[100..107].copy_from_slice(b"0000644");
    head[124..136].copy_from_slice(format!("{size:011o} ").as_bytes());
    head[136..147].copy_from_slice(b"00000000000");
    head[148..156].copy_from_slice(b"        ");
    head[156] = b'0';
    head[257..265].copy_from_slice(b"ustar\x0000");
    let sum: u32 = head.iter().map(|b| u32::from(*b)).sum();
    head[148..156].copy_from_slice(format!("{sum:06o}\0 ").as_bytes());
    let mut file = std::fs::File::create(path).unwrap();
    file.write_all(&head).unwrap();
    file.set_len(512 + size.next_multiple_of(512) + 1024).unwrap();
}

fn worker() -> PathBuf {
    let path = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join(format!("../../target/debug/archive-worker{}", std::env::consts::EXE_SUFFIX));
    assert!(path.is_file(), "run `cargo build -p archive-worker` first");
    path
}

fn app(name: &str, mode: &str) -> App {
    let app = App::new(name, mode, Box::new(|method, _| (method == "native_download_completed").then(|| json!({ "queued": true }))));
    app.cp.set_archive_worker(worker());
    // As at a start of MossDL: the scheduler begins after the worker is known.
    app.cp.shutdown_orchestrator();
    app
}

fn files(app: &App) -> PathBuf {
    app.dir.join("files")
}

/// Add a download of `body`, change its row with `sql`, and start it.
fn download(app: &App, base: &str, id: &str, name: &str, size: usize, sql: &str) {
    seed_direct_task(&app.db(), id, &format!("{base}/{name}"), &files(app), name, size as u64, "default");
    if !sql.is_empty() {
        Connection::open(app.db()).unwrap().execute(&format!("UPDATE tasks SET {sql} WHERE id=?1"), [id]).unwrap();
    }
    app.ask("download_task", id).unwrap();
}

fn read(app: &App, sql: &str) -> Value {
    Connection::open(app.db()).unwrap()
        .query_row(sql, [], |r| Ok(match r.get_ref(0)? {
            rusqlite::types::ValueRef::Integer(n) => json!(n),
            rusqlite::types::ValueRef::Text(t) => json!(String::from_utf8_lossy(t)),
            _ => Value::Null,
        }))
        .unwrap()
}

fn jobs(app: &App) -> i64 {
    read(app, "SELECT count(*) FROM archive_jobs").as_i64().unwrap()
}

/// Names in the download folder that MossDL made for itself.
fn leftovers(folder: &Path) -> Vec<String> {
    let mut found = Vec::new();
    for entry in std::fs::read_dir(folder).into_iter().flatten().flatten() {
        let name = entry.file_name().to_string_lossy().into_owned();
        if entry.path().is_dir() {
            found.extend(leftovers(&entry.path()));
        }
        if name.starts_with(".transfer-archive-") {
            found.push(name);
        }
    }
    found
}

fn asked(id: &str) -> String {
    format!("native_download_completed:{id}")
}

#[test]
#[ignore = "requires cargo build -p transfer-core -p archive-worker"]
fn a_whole_archive_is_unpacked_here_and_leaves_nothing_behind() {
    let app = app("unpack-whole", "rust_direct");
    let (base, _) = start_loopback_server(vec![("pack.zip".into(), zip(false))], 0, Duration::ZERO);
    download(&app, &base, "t", "pack.zip", zip(false).len(), "");
    app.until("unpacking", || read(&app, "SELECT group_concat(state) FROM archive_jobs") == "completed");
    app.until("clean-up", || leftovers(&files(&app)).is_empty());
    assert_eq!(std::fs::read(files(&app).join("pack/inside.txt")).unwrap(), b"unpacked");
    app.until("the archive's removal", || !files(&app).join("pack.zip").exists());
    assert_eq!(app.count(&asked("t")), 0);
    app.until("the mark", || read(&app, "SELECT json_extract(browser_context_json,'$.unpack_pending') FROM tasks").is_null());
    app.done();
}

#[test]
#[ignore = "requires cargo build -p transfer-core -p archive-worker"]
fn a_downloads_own_choices_win_over_the_settings() {
    let app = app("unpack-own", "rust_direct");
    let names = ["off.zip", "keep.zip"];
    let (base, _) = start_loopback_server(names.map(|n| (n.into(), zip(false))).to_vec(), 0, Duration::ZERO);
    download(&app, &base, "off", "off.zip", zip(false).len(), "browser_context_json='{\"auto_extract\":false}'");
    let elsewhere = app.dir.join("elsewhere");
    let own = json!({ "package_subfolder": false, "extract_path": elsewhere, "delete_archives_after_extract": false }).to_string();
    download(&app, &base, "keep", "keep.zip", zip(false).len(), &format!("browser_context_json='{own}'"));
    app.until("unpacking", || elsewhere.join("inside.txt").is_file() && app.state("off") == "completed");
    app.until("the end", || read(&app, "SELECT group_concat(state) FROM archive_jobs") == "completed");
    assert!(files(&app).join("keep.zip").is_file() && files(&app).join("off.zip").is_file());
    assert_eq!(jobs(&app), 1, "unpacking was turned off for the other one");
    app.done();
}

#[test]
#[ignore = "requires cargo build -p transfer-core -p archive-worker"]
fn the_parts_of_a_set_go_to_the_engine_which_unpacks_them_once() {
    let app = app("unpack-set", "rust_authoritative");
    let whole = zip(false);
    let parts = [("pack.zip.001", &whole[..60]), ("pack.zip.002", &whole[60..])];
    let (base, _) = start_loopback_server(parts.map(|(n, b)| (n.into(), b.to_vec())).to_vec(), 0, Duration::ZERO);
    for (name, body) in parts {
        download(&app, &base, name, name, body.len(), "package_key='pack'");
        app.until("handover", || app.count(&asked(name)) == 1);
        let row = format!("SELECT integrity_state || json_extract(browser_context_json,'$.unpack_pending') FROM tasks WHERE id='{name}'");
        assert_eq!(read(&app, &row), "size_verified1", "the engine waits for parts that are not checked");
    }
    assert_eq!(jobs(&app), 0, "a part was unpacked on its own");
    app.done();
}

#[test]
#[ignore = "requires cargo build -p transfer-core -p archive-worker"]
fn the_first_volume_of_an_old_set_is_not_taken_for_a_whole_archive() {
    let app = app("unpack-old-set", "rust_direct");
    let (base, _) = start_loopback_server(vec![("old.zip".into(), zip(false))], 0, Duration::ZERO);
    seed_direct_task(&app.db(), "z01", &format!("{base}/old.z01"), &files(&app), "old.z01", 5, "default");
    download(&app, &base, "zip", "old.zip", zip(false).len(), "");
    app.until("handover", || app.count(&asked("zip")) == 1);
    assert_eq!(jobs(&app), 0);
    app.done();
}

#[test]
#[ignore = "requires cargo build -p transfer-core -p archive-worker"]
fn an_archive_with_a_password_goes_to_the_engine_which_knows_them() {
    let app = app("unpack-locked", "rust_direct");
    let (base, _) = start_loopback_server(vec![("own.zip".into(), zip(true)), ("found.zip".into(), zip(true))], 0, Duration::ZERO);
    download(&app, &base, "own", "own.zip", zip(true).len(), "password_ref='secret://own'");
    download(&app, &base, "found", "found.zip", zip(true).len(), "");
    app.until("handover", || app.count(&asked("own")) == 1 && app.count(&asked("found")) == 1);
    app.until("one job per archive", || jobs(&app) == 0);
    assert!(files(&app).join("own.zip").is_file() && files(&app).join("found.zip").is_file());
    assert!(!files(&app).join("found").exists() && leftovers(&files(&app)).is_empty());
    app.done();
}

#[test]
#[ignore = "requires cargo build -p transfer-core -p archive-worker"]
fn a_file_found_behind_a_page_is_named_for_the_engine() {
    let app = app("unpack-page", "rust_authoritative");
    let (base, _) = start_loopback_server(vec![("own.zip".into(), zip(true))], 0, Duration::ZERO);
    download(&app, &base, "t", "own.zip", zip(true).len(), "password_ref='secret://own', resolved_json='[{\"display_name\":\"own.zip\"}]'");
    app.until("handover", || app.count(&asked("t")) == 1);
    assert_eq!(read(&app, "SELECT json_extract(resolved_json,'$[0].display_name') FROM tasks"), "own.zip");
    app.done();
}

/// Starts unpacking something big, and returns once the worker writes.
fn unpacking(name: &str) -> App {
    let app = app(name, "rust_direct");
    std::fs::create_dir_all(files(&app)).unwrap();
    let served = app.dir.join("big.tar");
    big_tar(&served, 1 << 30);
    // Finished before the start: transfer-core has nothing to fetch but the last bytes.
    let small = payload_bytes(1, 10);
    let (base, _) = start_loopback_server(vec![("big.tar".into(), small)], 0, Duration::ZERO);
    let ready = files(&app).join("big.tar");
    let hold = std::thread::spawn({
        // Swap the downloaded stand-in for the big archive as soon as it has its final name.
        let (served, ready) = (served, ready);
        move || {
            while !ready.is_file() || std::fs::rename(&served, &ready).is_err() {
                std::thread::sleep(Duration::from_millis(1));
            }
        }
    });
    download(&app, &base, "t", "big.tar", 10, "");
    hold.join().unwrap();
    app
}

fn stopped(app: &App, how: &str) {
    app.until(how, || leftovers(&files(app)).is_empty());
    std::thread::sleep(Duration::from_millis(600));
    assert!(leftovers(&files(app)).is_empty(), "{how}: the worker went on");
    assert!(!files(app).join("big/zero.bin").exists(), "{how}: unpacked all the same");
}

#[test]
#[ignore = "requires cargo build -p transfer-core -p archive-worker"]
fn cancel_delete_and_closing_stop_the_worker_and_keep_the_archive() {
    for how in ["cancel_task", "cancel_archive_job", "delete_task", "close"] {
        let app = unpacking(&format!("unpack-{how}"));
        app.until("staging", || !leftovers(&files(&app)).is_empty());
        match how {
            "close" => app.cp.shutdown_orchestrator(),
            "cancel_archive_job" => {
                let job = read(&app, "SELECT id FROM archive_jobs");
                app.cp.try_handle_native(how, &json!({ "job_id": job }), false).unwrap();
            }
            _ => drop(app.cp.try_handle_native(how, &json!({ "id": "t" }), false).unwrap()),
        }
        if matches!(how, "close" | "delete_task") {
            assert!(leftovers(&files(&app)).is_empty(), "{how} returned before the worker had stopped");
        }
        stopped(&app, how);
        assert!(files(&app).join("big.tar").is_file(), "{how} removed the user's archive");
        let marked = read(&app, "SELECT json_extract(browser_context_json,'$.unpack_pending') FROM tasks WHERE id='t' UNION ALL SELECT NULL");
        match how {
            "close" => assert_eq!((marked, jobs(&app)), (json!(1), 0), "the next start has to go on with it"),
            "delete_task" => {}
            _ => assert_eq!((marked, read(&app, "SELECT state FROM archive_jobs")), (Value::Null, json!("canceled")), "{how}"),
        }
        assert_eq!(app.count(&asked("t")), 0, "{how}");
        app.done();
    }
}
