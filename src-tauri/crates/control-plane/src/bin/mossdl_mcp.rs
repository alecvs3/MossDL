//! Standalone MCP (Model Context Protocol) stdio server for MossDL (`mossdl-mcp`).
//!
//! Connects AI assistants (Claude Desktop, Claude Code, Cursor, VS Code) to
//! MossDL's local SQLite task store over JSON-RPC 2.0 stdio without waking Python.

use mossdl_control_plane::control_plane::mcp_tools;
use mossdl_control_plane::control_plane::store::RustTaskStore;
use serde_json::{json, Value};
use std::io::{self, BufRead, Write};
use std::path::PathBuf;

fn resolve_data_dir() -> PathBuf {
    if let Ok(custom) = std::env::var("MOSSDL_DATA_DIR") {
        let trimmed = custom.trim();
        if !trimmed.is_empty() {
            return PathBuf::from(trimmed);
        }
    }
    #[cfg(windows)]
    if let Ok(appdata) = std::env::var("APPDATA") {
        return PathBuf::from(appdata).join("com.transfermanager.desktop");
    }
    #[cfg(target_os = "macos")]
    if let Ok(home) = std::env::var("HOME") {
        return PathBuf::from(home)
            .join("Library")
            .join("Application Support")
            .join("com.transfermanager.desktop");
    }
    if let Ok(xdg) = std::env::var("XDG_DATA_HOME") {
        return PathBuf::from(xdg).join("com.transfermanager.desktop");
    }
    if let Ok(home) = std::env::var("HOME") {
        return PathBuf::from(home)
            .join(".local")
            .join("share")
            .join("com.transfermanager.desktop");
    }
    PathBuf::from(".")
}

fn load_tasks(data_dir: &std::path::Path) -> Result<Vec<Value>, String> {
    let db = data_dir.join("downloads.sqlite3");
    if !db.is_file() {
        return Ok(Vec::new());
    }
    let store = RustTaskStore::open(&db)?;
    store.list_tasks()
}

fn handle_request(req: &Value, data_dir: &std::path::Path) -> Option<Value> {
    let id = req.get("id").cloned();
    let method = req.get("method").and_then(Value::as_str).unwrap_or("");

    // JSON-RPC notifications have no id and expect no reply.
    if id.is_none() || method.starts_with("notifications/") {
        return None;
    }
    let id = id.unwrap();

    if method == "ping" {
        return Some(json!({ "jsonrpc": "2.0", "id": id, "result": {} }));
    }
    if let Some(result) = mcp_tools::handle_protocol_method(method) {
        return Some(json!({ "jsonrpc": "2.0", "id": id, "result": result }));
    }
    if method == "tools/call" {
        let params = req.get("params").cloned().unwrap_or_else(|| json!({}));
        let name = params.get("name").and_then(Value::as_str).unwrap_or("");
        let args = params.get("arguments").cloned().unwrap_or_else(|| json!({}));
        return Some(match name {
            "list_downloads" => match load_tasks(data_dir) {
                Ok(tasks) => json!({
                    "jsonrpc": "2.0",
                    "id": id,
                    "result": mcp_tools::filter_downloads(&tasks, &args),
                }),
                Err(err) => json!({
                    "jsonrpc": "2.0",
                    "id": id,
                    "result": {
                        "isError": true,
                        "content": [{ "type": "text", "text": format!("failed to read MossDL store: {err}") }],
                    }
                }),
            },
            "add_download" | "download_video" | "explore_url" | "pause_downloads"
            | "resume_downloads" | "remove_downloads" | "start_queue" | "stop_queue" => json!({
                "jsonrpc": "2.0",
                "id": id,
                "result": {
                    "isError": true,
                    "content": [{
                        "type": "text",
                        "text": format!("tool '{name}' requires the running MossDL desktop app (IPC bridge not attached in standalone read mode)"),
                    }],
                }
            }),
            other => json!({
                "jsonrpc": "2.0",
                "id": id,
                "error": { "code": -32601, "message": format!("unknown MCP tool: {other}") }
            }),
        });
    }

    Some(json!({
        "jsonrpc": "2.0",
        "id": id,
        "error": { "code": -32601, "message": format!("method not found: {method}") }
    }))
}

fn main() {
    if std::env::args().any(|a| a == "--help" || a == "-h") {
        println!(
            "mossdl-mcp {} — Model Context Protocol stdio server for MossDL",
            env!("CARGO_PKG_VERSION")
        );
        return;
    }
    let data_dir = resolve_data_dir();
    let stdin = io::stdin();
    let mut stdout = io::stdout();
    for line in stdin.lock().lines() {
        let Ok(raw) = line else { break };
        let trimmed = raw.trim();
        if trimmed.is_empty() {
            continue;
        }
        let req: Value = match serde_json::from_str(trimmed) {
            Ok(v) => v,
            Err(err) => {
                let err_resp = json!({
                    "jsonrpc": "2.0",
                    "id": Value::Null,
                    "error": { "code": -32700, "message": format!("parse error: {err}") }
                });
                let _ = writeln!(stdout, "{err_resp}");
                let _ = stdout.flush();
                continue;
            }
        };
        if let Some(resp) = handle_request(&req, &data_dir) {
            let _ = writeln!(stdout, "{resp}");
            let _ = stdout.flush();
        }
    }
}
