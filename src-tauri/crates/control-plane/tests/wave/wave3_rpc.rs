//! Integration tests for Wave 3 native Rust control-plane RPCs against a fresh schema-v8 SQLite DB.

use mossdl_control_plane::control_plane::events::EventEmitter;
use mossdl_control_plane::control_plane::router::{RouteDecision, RustControlPlane};
use mossdl_control_plane::control_plane::store::CURRENT_SCHEMA_VERSION;
use rusqlite::{params, Connection};
use serde_json::{json, Value};
use std::fs;
use std::path::PathBuf;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::Arc;
use std::time::{SystemTime, UNIX_EPOCH};

const SCHEMA_SQL: &str = include_str!("../../../../../engine/schema.sql");
static SEQ: AtomicU64 = AtomicU64::new(1);

struct TestEnv {
    dir: PathBuf,
    db_path: PathBuf,
    cp: RustControlPlane,
}

impl TestEnv {
    fn new(label: &str) -> Self {
        let seq = SEQ.fetch_add(1, Ordering::Relaxed);
        let dir = std::env::temp_dir().join(format!("mossdl_wave3_{label}_{}_{seq}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).expect("create temp dir");
        let db_path = dir.join("downloads.sqlite3");
        {
            let conn = Connection::open(&db_path).expect("open db");
            conn.execute_batch(SCHEMA_SQL).expect("apply schema.sql");
            conn.pragma_update(None, "user_version", CURRENT_SCHEMA_VERSION).expect("set user_version=8");
            conn.execute(
                "INSERT INTO queues(id,name,created_at,updated_at) VALUES ('default','Default',1000.0,1000.0)",
                [],
            )
            .expect("insert default queue");
        }
        let emitter: EventEmitter = Arc::new(|_, _| {});
        let on_cnl = Arc::new(|_| {});
        let cp = RustControlPlane::new_with_cnl_port(dir.clone(), 0, emitter, on_cnl);
        assert!(cp.is_store_ready(), "store should attach on schema-v8 DB");
        Self { dir, db_path, cp }
    }

    fn conn(&self) -> Connection {
        Connection::open(&self.db_path).expect("open db for seeding")
    }

    fn call(&self, method: &str, params: Value) -> Result<Value, String> {
        match self.cp.try_handle_native(method, &params, false)? {
            RouteDecision::Handled(v) => Ok(v),
            RouteDecision::ForwardToPython { reason } => panic!("expected native handling for {method}, got ForwardToPython({reason})"),
        }
    }
}

impl Drop for TestEnv {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.dir);
    }
}

fn now_secs() -> f64 {
    SystemTime::now().duration_since(UNIX_EPOCH).unwrap().as_secs_f64()
}

#[test]
fn accounts_list_redaction_and_delete() {
    let env = TestEnv::new("accounts");
    let conn = env.conn();
    conn.execute(
        "INSERT INTO provider_accounts(id,provider_id,label,credential_ref,enabled,state,used_bytes,updated_at,config_json,health_json,scope_json)
         VALUES (?1,?2,?3,?4,?5,?6,?7,?8,?9,?10,?11)",
        params![
            "acc-1", "realdebrid", "RD Main", "keychain://rd/1", 1, "healthy", 1024, 1700.0,
            r#"{"tier":"premium"}"#, r#"{"ok":true}"#, r#"["download"]"#
        ],
    ).unwrap();
    conn.execute(
        "INSERT INTO provider_accounts(id,provider_id,label,credential_ref,enabled,state,used_bytes,updated_at,config_json,health_json,scope_json)
         VALUES (?1,?2,?3,?4,?5,?6,?7,?8,?9,?10,?11)",
        params!["acc-2", "alldebrid", "AD Backup", "keychain://ad/2", 0, "disabled", 0, 1701.0, "{}", "{}", "[]"],
    ).unwrap();

    let all = env.call("list_accounts", json!({})).unwrap();
    let arr = all.as_array().unwrap();
    assert_eq!(arr.len(), 2);
    assert_eq!(arr[0]["id"], "acc-2"); // ordered by provider_id, id
    assert_eq!(arr[0]["enabled"], false);
    assert_eq!(arr[1]["id"], "acc-1");
    assert_eq!(arr[1]["enabled"], true);
    assert_eq!(arr[1]["config"]["tier"], "premium");
    assert_eq!(arr[1]["health"]["ok"], true);
    assert_eq!(arr[1]["scope"][0], "download");
    assert!(arr[1].get("config_json").is_none());
    for secret in ["secret", "secrets", "password", "token", "cookies", "oauth", "access_token", "refresh_token"] {
        assert!(arr[1].get(secret).is_none(), "secret key {secret} must not be present");
    }

    let filtered = env.call("list_accounts", json!({ "provider_id": "realdebrid" })).unwrap();
    assert_eq!(filtered.as_array().unwrap().len(), 1);
    assert_eq!(filtered[0]["id"], "acc-1");

    let del = env.call("account_delete", json!({ "account_id": "acc-1" })).unwrap();
    assert_eq!(del, json!({ "deleted": "acc-1" }));
    let ev_count: i64 = conn
        .query_row("SELECT COUNT(*) FROM event_outbox WHERE event_type='AccountChanged'", [], |r| r.get(0))
        .unwrap();
    assert_eq!(ev_count, 1);

    let del_missing = env.call("account_delete", json!({ "account_id": "acc-1" })).unwrap();
    assert_eq!(del_missing, json!({ "deleted": Value::Null }));

    let remaining = env.call("list_accounts", json!({})).unwrap();
    assert_eq!(remaining.as_array().unwrap().len(), 1);
}

#[test]
fn notification_sinks_list_and_delete() {
    let env = TestEnv::new("sinks");
    let conn = env.conn();
    conn.execute(
        "INSERT INTO notification_sinks(id,kind,endpoint,credential_ref,enabled,event_types_json,updated_at)
         VALUES (?1,?2,?3,?4,?5,?6,?7)",
        params!["sink-1", "webhook", "https://hooks.example.com/notify?token=secret123", Value::Null.as_str(), 1, r#"["TaskCompleted"]"#, 1700.0],
    ).unwrap();

    let list = env.call("list_notification_sinks", json!({})).unwrap();
    let arr = list.as_array().unwrap();
    assert_eq!(arr.len(), 1);
    assert_eq!(arr[0]["id"], "sink-1");
    assert_eq!(arr[0]["enabled"], true);
    assert_eq!(arr[0]["event_types"], json!(["TaskCompleted"]));
    assert_eq!(arr[0]["endpoint"], "https://hooks.example.com/notify");

    let del = env.call("delete_notification_sink", json!({ "id": "sink-1" })).unwrap();
    assert_eq!(del, json!({ "deleted": "sink-1" }));

    let err = env.call("delete_notification_sink", json!({ "id": "sink-1" })).unwrap_err();
    assert_eq!(err, "notification sink not found");
}

#[test]
fn bandwidth_profiles_list_and_filters() {
    let env = TestEnv::new("bw");
    let conn = env.conn();
    conn.execute(
        "INSERT INTO bandwidth_profiles(id,name,scope,scope_key,rate_bytes_per_second,windows_json,enabled,updated_at)
         VALUES ('bw-g','Global Cap','global',NULL,5000000,'[]',1,1700.0),
                ('bw-q','Night Queue','queue','q1',1000000,'[{\"start\":0,\"end\":360}]',0,1701.0)",
        [],
    ).unwrap();

    let all = env.call("list_bandwidth_profiles", json!({})).unwrap();
    assert_eq!(all.as_array().unwrap().len(), 2);
    assert_eq!(all[0]["id"], "bw-g");
    assert_eq!(all[0]["enabled"], true);
    assert_eq!(all[1]["id"], "bw-q");
    assert_eq!(all[1]["enabled"], false);
    assert_eq!(all[1]["windows"][0]["end"], 360);

    let by_scope = env.call("list_bandwidth_profiles", json!({ "scope": "queue", "scope_key": "q1" })).unwrap();
    assert_eq!(by_scope.as_array().unwrap().len(), 1);
    assert_eq!(by_scope[0]["id"], "bw-q");

    let none = env.call("list_bandwidth_profiles", json!({ "scope": "queue", "scope_key": "other" })).unwrap();
    assert!(none.as_array().unwrap().is_empty());
}

#[test]
fn linkgrabber_list_delete_and_clear() {
    let env = TestEnv::new("links");
    let conn = env.conn();
    let cnl_ctx = json!({ "package": "GamePack", "origin": "site.test", "passwords": ["topsecret"] }).to_string();
    conn.execute(
        "INSERT INTO link_grabber(id,url,normalized_url,source,source_context,state,provider_id,title,selected,created_at,updated_at)
         VALUES ('l1','https://host.test/archive.rar','https://host.test/archive.rar','clicknload',?1,'pending','hoster','archive.rar',1,100.0,100.0),
                ('l2','https://cdn.test/video.mp4','https://cdn.test/video.mp4','manual',NULL,'failed','direct','Clip',0,200.0,200.0),
                ('l3','https://cdn.test/doc.pdf','https://cdn.test/doc.pdf','clipboard',NULL,'pending','direct','Manual',1,300.0,300.0)",
        params![cnl_ctx],
    ).unwrap();

    let all = env.call("list_linkgrabber", json!({})).unwrap();
    let arr = all.as_array().unwrap();
    assert_eq!(arr.len(), 3);
    assert_eq!(arr[0]["id"], "l3"); // newest first
    let l1 = arr.iter().find(|v| v["id"] == "l1").unwrap();
    assert_eq!(l1["source_context"], "GamePack (site.test)");
    assert!(!l1["source_context"].as_str().unwrap().contains("topsecret"));
    assert_eq!(l1["selected"], true);
    assert!(l1["file_kind"].as_str().is_some());

    let by_state = env.call("list_linkgrabber", json!({ "state": "failed" })).unwrap();
    assert_eq!(by_state.as_array().unwrap().len(), 1);
    assert_eq!(by_state[0]["id"], "l2");

    let by_query = env.call("list_linkgrabber", json!({ "query": "CLIP" })).unwrap();
    assert_eq!(by_query.as_array().unwrap().len(), 1);
    assert_eq!(by_query[0]["id"], "l2");

    let del = env.call("linkgrabber_delete", json!({ "id": "l3" })).unwrap();
    assert_eq!(del, json!({ "deleted": "l3" }));
    assert_eq!(env.call("list_linkgrabber", json!({})).unwrap().as_array().unwrap().len(), 2);

    let cleared_state = env.call("linkgrabber_clear", json!({ "state": "failed" })).unwrap();
    assert_eq!(cleared_state, json!({ "cleared": true }));
    let left = env.call("list_linkgrabber", json!({})).unwrap();
    assert_eq!(left.as_array().unwrap().len(), 1);
    assert_eq!(left[0]["id"], "l1");

    let cleared_all = env.call("linkgrabber_clear", json!({})).unwrap();
    assert_eq!(cleared_all, json!({ "cleared": true }));
    assert!(env.call("list_linkgrabber", json!({})).unwrap().as_array().unwrap().is_empty());
}

#[test]
fn capture_dismiss_and_collection_plans() {
    let env = TestEnv::new("capture_plans");
    let conn = env.conn();
    conn.execute(
        "INSERT INTO capture_batches(batch_id,request_id,protocol_version,extension_origin,page_origin,page_url,candidates_json,state,acknowledged,created_at,updated_at)
         VALUES ('b1','r1','1','chrome-extension://abc','https://ex.com','https://ex.com/p','[]','pending',0,100.0,100.0),
                ('b2','r2','1','chrome-extension://abc','https://ex.com','https://ex.com/q','[]','pending',0,101.0,101.0)",
        [],
    ).unwrap();

    let res = env.call("capture_dismiss", json!({ "batch_ids": ["b1"] })).unwrap();
    assert_eq!(res, json!({ "dismissed": ["b1"] }));
    let (st, ack): (String, i64) = conn
        .query_row("SELECT state, acknowledged FROM capture_batches WHERE batch_id='b1'", [], |r| Ok((r.get(0)?, r.get(1)?)))
        .unwrap();
    assert_eq!(st, "dismissed");
    assert_eq!(ack, 1);

    let inbox = env.call("capture_inbox_list", json!({})).unwrap();
    assert_eq!(inbox["batches"].as_array().unwrap().len(), 1);
    assert_eq!(inbox["batches"][0]["batch_id"], "b2");

    conn.execute(
        "INSERT INTO collection_plans(id,source_url,provider_id,plan_json,updated_at)
         VALUES ('p1','https://ex.com/col1','generic',?1,100.0),
                ('p2','https://ex.com/col2','generic',?2,200.0)",
        params![r#"{"id":"p1","state":"active","items":[]}"#, r#"{"id":"p2","state":"complete","items":[{"stable_id":"i1"}]}"#],
    ).unwrap();
    let plans = env.call("list_collection_plans", json!({})).unwrap();
    let arr = plans.as_array().unwrap();
    assert_eq!(arr.len(), 2);
    assert_eq!(arr[0]["id"], "p2"); // updated_at DESC
    assert_eq!(arr[1]["id"], "p1");
}

#[test]
fn captcha_shortlink_history_and_activity_counts() {
    let env = TestEnv::new("activity");
    let conn = env.conn();
    let now = now_secs();
    conn.execute(
        "INSERT INTO tasks(id,source_url,destination,display_name,state)
         VALUES ('t1','https://ex.com/file1.zip','/tmp/file1.zip','File One','completed'),
                ('t2','https://ex.com/file2.zip','/tmp/file2.zip',NULL,'failed')",
        [],
    ).unwrap();
    conn.execute(
        "INSERT INTO captcha_challenges(id,task_id,provider_id,captcha_type,status,params_json,solution_json,solver_id,error,created_at,expires_at,resolved_at,retry_count)
         VALUES ('c1','t1','rapidgator','CaptchaType.TURNSTILE','solved',?1,'{\"token\":\"SECRET\"}','clearcote',NULL,?2,?3,?4,1),
                ('c2','t1','rapidgator','recaptcha_v2','pending',?5,NULL,NULL,'timed out',?6,?7,NULL,2),
                ('c3','t2','mega','hcaptcha','failed','{}',NULL,'custom_ocr','bad code',?8,?9,NULL,0)",
        params![
            r#"{"origin_host":"rg.to","page_url":"https://rg.to/file?id=42&token=LEAK&sig=NO#frag","group_id":"grp-1"}"#,
            now - 20.0, now + 60.0, now - 15.0,
            r#"{"host":"rg.to","browser_engine":"camoufox"}"#,
            now - 100.0, now - 10.0, // overdue pending -> stalled
            now - 5.0, now + 60.0,
        ],
    ).unwrap();

    let hist = env.call("captcha_history", json!({ "limit": 50 })).unwrap();
    let arr = hist.as_array().unwrap();
    assert_eq!(arr.len(), 3);
    assert_eq!(arr[0]["id"], "c3"); // newest created_at first
    assert_eq!(arr[0]["task_name"], "https://ex.com/file2.zip"); // fallback to task_url
    assert_eq!(arr[0]["vendor"], "hcaptcha");
    assert_eq!(arr[0]["type_label"], "hCaptcha");
    assert_eq!(arr[0]["outcome"], "failed");
    assert_eq!(arr[0]["solver_label"], "Custom Ocr");

    let c1 = arr.iter().find(|v| v["id"] == "c1").unwrap();
    assert_eq!(c1["captcha_type"], "turnstile");
    assert_eq!(c1["vendor"], "cloudflare");
    assert_eq!(c1["type_label"], "Cloudflare Turnstile");
    assert_eq!(c1["outcome"], "solved");
    assert_eq!(c1["solver_label"], "Clearcote");
    assert_eq!(c1["host"], "rg.to");
    assert_eq!(c1["group_id"], "grp-1");
    assert_eq!(c1["page_url"], "https://rg.to/file?id=42");
    assert!((c1["duration_seconds"].as_f64().unwrap() - 5.0).abs() < 1e-6);
    assert!(c1.get("solution").is_none());
    assert!(c1.get("params").is_none());

    let c2 = arr.iter().find(|v| v["id"] == "c2").unwrap();
    assert_eq!(c2["outcome"], "stalled"); // overdue pending
    assert_eq!(c2["vendor"], "google");
    assert_eq!(c2["solver_label"], "Camoufox");

    conn.execute(
        "INSERT INTO shortlink_chains(task_id,hop,url_hash,host,provider,state,error,updated_at)
         VALUES ('t1',1,'h1','ouo.io','ouo','resolved',NULL,500.0),
                ('t1',0,'h0','bit.ly','generic','resolved',NULL,490.0),
                ('t2',0,'h2','bad.link','generic','failed','403',600.0)",
        [],
    ).unwrap();

    let sl = env.call("shortlink_history", json!({ "limit": 10 })).unwrap();
    let sl_arr = sl.as_array().unwrap();
    assert_eq!(sl_arr.len(), 2);
    assert_eq!(sl_arr[0]["task_id"], "t2"); // updated_at 600 > 500
    assert_eq!(sl_arr[0]["failed"], true);
    assert_eq!(sl_arr[0]["task_name"], "https://ex.com/file2.zip");
    assert_eq!(sl_arr[1]["task_id"], "t1");
    assert_eq!(sl_arr[1]["failed"], false);
    assert_eq!(sl_arr[1]["hops"][0]["hop"], 0);
    assert_eq!(sl_arr[1]["hops"][1]["hop"], 1);

    let counts = env.call("task_activity_counts", json!({ "ids": ["t1", "t2", "t3"] })).unwrap();
    assert_eq!(counts["t1"], json!({ "captchas": 2, "captchas_failed": 0, "hops": 2 }));
    assert_eq!(counts["t2"], json!({ "captchas": 1, "captchas_failed": 1, "hops": 1 }));
    assert!(counts.get("t3").is_none());
    assert_eq!(env.call("task_activity_counts", json!({ "ids": [] })).unwrap(), json!({}));
}

#[test]
fn validate_download_directory_and_browser_session_clear() {
    let env = TestEnv::new("dir_sessions");

    let empty = env.call("validate_download_directory", json!({ "directory": "   " })).unwrap();
    assert_eq!(empty["valid"], false);
    assert_eq!(empty["error"], "directory is empty");

    let file_path = env.dir.join("not_a_dir.txt");
    fs::write(&file_path, b"hi").unwrap();
    let not_dir = env.call("validate_download_directory", json!({ "directory": file_path.to_string_lossy() })).unwrap();
    assert_eq!(not_dir["valid"], false);
    assert_eq!(not_dir["error"], "path is not a directory");

    let deep_missing = env.dir.join("no_parent").join("child");
    let no_parent = env.call("validate_download_directory", json!({ "directory": deep_missing.to_string_lossy(), "create": false })).unwrap();
    assert_eq!(no_parent["valid"], false);
    assert_eq!(no_parent["error"], "directory and parent do not exist");

    let missing_child = env.dir.join("will_create");
    let no_create = env.call("validate_download_directory", json!({ "directory": missing_child.to_string_lossy(), "create": false })).unwrap();
    assert_eq!(no_create["valid"], false);

    let created = env.call("validate_download_directory", json!({ "directory": missing_child.to_string_lossy(), "create": true })).unwrap();
    assert_eq!(created["valid"], true);
    assert!(created["free_bytes"].as_u64().is_some_and(|b| b > 0));
    assert!(missing_child.is_dir());

    // browser_session_clear
    let conn = env.conn();
    conn.execute(
        "INSERT INTO settings(key,value_json,updated_at) VALUES ('browser_shared_sessions',?1,1700.0)",
        params![r#"{"example.com":{"domain":"example.com","updated_at":100.0},"keep.org":{"domain":"keep.org","updated_at":200.0}}"#],
    ).unwrap();

    let empty_clear = env.call("browser_session_clear", json!({ "domain": "  " })).unwrap();
    assert_eq!(empty_clear, json!({ "cleared": false, "domain": "" }));

    let cleared = env.call("browser_session_clear", json!({ "domain": " Example.COM " })).unwrap();
    assert_eq!(cleared, json!({ "cleared": true, "domain": "example.com" }));

    let listed = env.call("browser_sessions_list", json!({})).unwrap();
    let sessions = listed["sessions"].as_array().unwrap();
    assert_eq!(sessions.len(), 1);
    assert_eq!(sessions[0]["domain"], "keep.org");
}

#[test]
fn router_forwards_wave3_methods_when_python_is_running() {
    let env = TestEnv::new("py_running");
    for method in [
        "list_accounts", "account_delete", "list_notification_sinks", "delete_notification_sink",
        "list_bandwidth_profiles", "list_linkgrabber", "linkgrabber_clear", "linkgrabber_delete",
        "capture_dismiss", "list_collection_plans", "captcha_history", "shortlink_history",
        "task_activity_counts", "validate_download_directory", "browser_session_clear",
    ] {
        let decision = env.cp.try_handle_native(method, &json!({}), true).unwrap();
        assert_eq!(decision, RouteDecision::ForwardToPython { reason: "python_running" }, "method {method}");
    }
    let unknown = env.cp.try_handle_native("not_a_native_rpc", &json!({}), false).unwrap();
    assert_eq!(unknown, RouteDecision::ForwardToPython { reason: "requires_python_engine" });
}
