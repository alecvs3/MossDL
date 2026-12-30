//! Files behind a page: what the list learns about them, and what happens when an address ends.

use super::handover_tests::App;
use super::link_cache::EphemeralResolvedLink;
use super::torture_tests::{payload_bytes, start_loopback_server};
use rusqlite::{params, Connection};
use serde_json::{json, Value};
use std::time::{Duration, Instant};

const SIZE: usize = 64 * 1024;

/// A download of a page whose file the engine finds at `address`, under the name `movie.bin`.
fn app(name: &str, address: String) -> App {
    App::new(name, "rust_direct", Box::new(move |method, _| (method == "resolve_task_for_rust").then(|| json!({
        "outcome": "resolved", "provider": "demo_locker",
        "items": [{ "direct_url": address, "relative_path": "movie.bin", "size": SIZE, "accept_ranges": true }]
    }))))
}

/// As a new page is added: no file name and no size yet.
fn add(app: &App, shown: &str) {
    app.add("t", "rust-direct");
    Connection::open(app.db()).unwrap()
        .execute("UPDATE tasks SET resolved_json='[]', size=NULL, display_name=?1 WHERE id='t'", params![shown]).unwrap();
}

fn task(app: &App) -> Value {
    app.cp.store().unwrap().unwrap().get_task("t").unwrap().unwrap()
}

fn server() -> String {
    start_loopback_server(vec![("get?sig=SECRET".into(), payload_bytes(5, SIZE))], 0, Duration::ZERO).0
}

#[test]
#[ignore = "requires cargo build -p transfer-core"]
fn the_list_learns_the_files_name_and_size() {
    for (shown, saved) in [("view", "movie.bin"), ("My film.bin", "My film.bin")] {
        let app = app(&format!("found-{}", shown.len()), format!("{}/get?sig=SECRET", server()));
        add(&app, shown);
        app.ask("download_task", "t").unwrap();
        app.until("the download", || app.state("t") == "completed");
        let task = task(&app);
        assert_eq!((task["display_name"].as_str(), task["size"].as_u64()), (Some(saved), Some(SIZE as u64)));
        assert_eq!(task["resolved"][0]["relative_path"], saved);
        assert!(!task.to_string().contains("SECRET"), "{task}");
        assert_eq!(task["stage"], Value::Null);
        let kept = app.cp.store().unwrap().unwrap().list_history(5).unwrap();
        assert_eq!((kept[0]["display_name"].as_str(), kept[0]["source_url"].as_str()), (Some(saved), Some(app.url.as_str())));
        assert_eq!(std::fs::read(app.dir.join("files").join(saved)).unwrap(), payload_bytes(5, SIZE));
        app.done();
    }
}

#[test]
#[ignore = "requires cargo build -p transfer-core"]
fn a_taken_name_and_a_full_drive_go_to_the_engine() {
    for why in ["name", "drive"] {
        let app = app(&format!("found-taken-{why}"), format!("{}/get?sig=SECRET", server()));
        add(&app, "view");
        std::fs::create_dir_all(app.dir.join("files")).unwrap();
        if why == "name" {
            std::fs::write(app.dir.join("files/movie.bin"), b"mine").unwrap();
        } else {
            app.cp.ensure_orchestrator().unwrap().unwrap().link_cache_for_test().put("t", "direct", EphemeralResolvedLink {
                direct_url: "http://127.0.0.1:9/huge".into(), filename: "huge.bin".into(), size: Some(1 << 60), accept_ranges: true,
                headers: Default::default(), cookies: Default::default(), provider: "demo_locker".into(), checksum: None, cached_at: Instant::now(),
            });
        }
        app.ask("download_task", "t").unwrap();
        app.until(why, || app.count("download_task:t") == 1);
        if why == "name" {
            assert_eq!(std::fs::read(app.dir.join("files/movie.bin")).unwrap(), b"mine");
        }
        app.done();
    }
}

#[test]
#[ignore = "requires cargo build -p transfer-core"]
fn an_ended_address_is_found_again() {
    let base = server();
    let app = app("found-ended", format!("{base}/get?sig=SECRET"));
    add(&app, "view");
    app.cp.ensure_orchestrator().unwrap().unwrap().link_cache_for_test().put("t", "direct", EphemeralResolvedLink {
        direct_url: format!("{base}/ended"), filename: "movie.bin".into(), size: Some(SIZE as u64), accept_ranges: true,
        headers: Default::default(), cookies: Default::default(), provider: "demo_locker".into(), checksum: None, cached_at: Instant::now(),
    });
    app.ask("download_task", "t").unwrap();
    app.until("the download", || app.state("t") == "completed");
    assert_eq!((app.count("resolve_task_for_rust:t"), app.count("download_task:t")), (1, 0));
    app.done();
}

#[test]
#[ignore = "requires cargo build -p transfer-core"]
fn a_new_address_that_is_refused_goes_to_the_engine() {
    let app = app("found-refused", format!("{}/gone", server()));
    add(&app, "view");
    app.ask("download_task", "t").unwrap();
    app.until("the engine", || app.count("download_task:t") == 1);
    assert_eq!(app.count("resolve_task_for_rust:t"), 1);
    app.done();
}

#[test]
#[ignore = "requires cargo build -p transfer-core"]
fn a_failure_says_why() {
    let app = app("found-why", String::new());
    app.add("t", "rust-direct");
    let page = app.url.replace("page.html", "gone.bin");
    Connection::open(app.db()).unwrap().execute("UPDATE tasks SET provider='generic', source_url=?1 WHERE id='t'", [page]).unwrap();
    app.ask("download_task", "t").unwrap();
    app.until("the failure", || app.state("t") == "failed");
    assert_eq!(task(&app)["stage_detail"]["failure_code"], crate::control_plane::failure_reason::classify("HTTP:404:0.000"));
    app.done();
}

#[test]
#[ignore = "requires cargo build -p transfer-core"]
fn a_pause_is_done_when_it_answers_and_resume_works_at_once() {
    let (base, _) = start_loopback_server(vec![("get?sig=SECRET".into(), payload_bytes(5, 512 * 1024))], 0, Duration::from_millis(40));
    let app = App::new("found-pause", "rust_direct", Box::new(move |method, _| (method == "resolve_task_for_rust").then(|| json!({
        "outcome": "resolved", "provider": "demo_locker",
        "items": [{ "direct_url": format!("{base}/get?sig=SECRET"), "relative_path": "movie.bin", "size": 512 * 1024, "accept_ranges": true }]
    }))));
    add(&app, "view");
    app.ask("download_task", "t").unwrap();
    for _ in 0..3 {
        app.until("bytes", || app.dir.join("files/movie.bin.part").exists());
        assert_eq!(app.ask("pause_task", "t").unwrap()["state"], "paused");
        assert_eq!(app.ask("resume_task", "t").unwrap()["state"], "queued");
    }
    app.until("the download", || app.state("t") == "completed");
    assert_eq!(std::fs::read(app.dir.join("files/movie.bin")).unwrap(), payload_bytes(5, 512 * 1024));
    app.done();
}

#[test]
#[ignore = "requires cargo build -p transfer-core"]
fn what_waits_in_the_queue_starts_without_a_click() {
    let app = app("found-waiting", format!("{}/get?sig=SECRET", server()));
    app.cp.shutdown_orchestrator();
    add(&app, "view");
    Connection::open(app.db()).unwrap().execute("UPDATE tasks SET state='queued' WHERE id='t'", []).unwrap();
    app.cp.wake_scheduler();
    app.until("the download", || app.state("t") == "completed");
    app.done();
}

#[test]
#[ignore = "requires cargo build -p transfer-core"]
fn a_playlist_goes_to_the_engine_without_a_lookup() {
    let app = app("found-playlist", String::new());
    app.add("t", "rust-direct");
    let list = app.url.replace("page.html", "film.m3u8?sig=1");
    Connection::open(app.db()).unwrap().execute("UPDATE tasks SET provider='generic', source_url=?1 WHERE id='t'", [list]).unwrap();
    app.ask("download_task", "t").unwrap();
    app.until("the engine", || app.count("download_task:t") == 1);
    assert_eq!(app.count("resolve_task_for_rust:t"), 0);
    app.done();
}

#[test]
#[ignore = "requires cargo build -p transfer-core"]
fn a_page_is_saved_under_the_name_it_was_given() {
    let (base, _) = start_loopback_server(vec![("site/".into(), b"<html><title>My page</title></html>".to_vec())], 0, Duration::ZERO);
    let page = format!("{base}/site/");
    let found = page.clone();
    let app = App::new("found-page", "rust_direct", Box::new(move |method, _| (method == "resolve_task_for_rust").then(|| json!({
        "outcome": "resolved", "provider": "generic", "items": [{ "direct_url": found, "relative_path": "site", "accept_ranges": false }]
    }))));
    app.add("t", "rust-direct");
    Connection::open(app.db()).unwrap()
        .execute("UPDATE tasks SET provider='generic', source_url=?1, display_name='My page.html', resolved_json='[]' WHERE id='t'", [page]).unwrap();
    app.ask("download_task", "t").unwrap();
    app.until("the page", || app.state("t") == "completed");
    assert!(app.dir.join("files/My page.html").exists());
    app.done();
}

#[test]
#[ignore = "requires cargo build -p transfer-core"]
fn chosen_files_of_a_folder_go_to_the_engine() {
    let app = app("found-chosen", String::new());
    app.add("t", "rust-direct");
    Connection::open(app.db()).unwrap().execute("UPDATE tasks SET selection_json='[\"2\"]' WHERE id='t'", []).unwrap();
    app.ask("download_task", "t").unwrap();
    app.until("the engine", || app.count("download_task:t") == 1);
    app.done();
}
