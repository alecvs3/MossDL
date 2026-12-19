//! Pure-Rust MCP (Model Context Protocol) tool definitions & JSON-RPC handler.
//!
//! Exposes MossDL's core controls to AI assistants (Claude Desktop, Claude Code,
//! Cursor, VS Code) over stdio JSON-RPC 2.0 without needing external SDKs or
//! waking Python when serving read-only snapshots.

use serde_json::{json, Value};

pub const MCP_PROTOCOL_VERSION: &str = "2024-11-05";

/// Canonical tool catalog returned by `tools/list`.
pub fn tool_definitions() -> Value {
    json!({
        "tools": [
            {
                "name": "list_downloads",
                "description": "List MossDL downloads with status, size, progress, speed, and destination folder.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "state": { "type": "string", "description": "Optional state filter (downloading, paused, queued, completed, failed)." },
                        "query": { "type": "string", "description": "Optional case-insensitive substring filter on name or URL." }
                    }
                }
            },
            {
                "name": "add_download",
                "description": "Queue an HTTP(S)/FTP URL for download in MossDL.",
                "inputSchema": {
                    "type": "object",
                    "required": ["url"],
                    "properties": {
                        "url": { "type": "string" },
                        "destination": { "type": "string" },
                        "filename": { "type": "string" },
                        "start": { "type": "boolean", "default": true }
                    }
                }
            },
            {
                "name": "download_video",
                "description": "Submit a web page URL to MossDL's media downloader (yt-dlp).",
                "inputSchema": {
                    "type": "object",
                    "required": ["url"],
                    "properties": {
                        "url": { "type": "string" },
                        "destination": { "type": "string" }
                    }
                }
            },
            {
                "name": "explore_url",
                "description": "Crawl a web page with MossDL's Explore link/media ranker.",
                "inputSchema": {
                    "type": "object",
                    "required": ["url"],
                    "properties": {
                        "url": { "type": "string" }
                    }
                }
            },
            {
                "name": "pause_downloads",
                "description": "Pause one or more active downloads by ID.",
                "inputSchema": {
                    "type": "object",
                    "required": ["ids"],
                    "properties": { "ids": { "type": "array", "items": { "type": "string" } } }
                }
            },
            {
                "name": "resume_downloads",
                "description": "Resume one or more paused, queued, or failed downloads by ID.",
                "inputSchema": {
                    "type": "object",
                    "required": ["ids"],
                    "properties": { "ids": { "type": "array", "items": { "type": "string" } } }
                }
            },
            {
                "name": "remove_downloads",
                "description": "Remove downloads from the list (optionally deleting finished files).",
                "inputSchema": {
                    "type": "object",
                    "required": ["ids"],
                    "properties": {
                        "ids": { "type": "array", "items": { "type": "string" } },
                        "delete_files": { "type": "boolean", "default": false }
                    }
                }
            },
            {
                "name": "start_queue",
                "description": "Start a MossDL download queue.",
                "inputSchema": {
                    "type": "object",
                    "properties": { "queue": { "type": "string" } }
                }
            },
            {
                "name": "stop_queue",
                "description": "Stop a MossDL download queue.",
                "inputSchema": {
                    "type": "object",
                    "properties": { "queue": { "type": "string" } }
                }
            }
        ]
    })
}

/// Filter tasks for the `list_downloads` MCP tool without waking Python.
pub fn filter_downloads(tasks: &[Value], args: &Value) -> Value {
    let state_filter = args.get("state").and_then(Value::as_str).map(|s| s.to_ascii_lowercase());
    let query_filter = args.get("query").and_then(Value::as_str).map(|s| s.to_ascii_lowercase());
    let rows: Vec<Value> = tasks
        .iter()
        .filter(|t| {
            if let Some(ref st) = state_filter {
                let actual = t.get("state").and_then(Value::as_str).unwrap_or("").to_ascii_lowercase();
                if actual != *st {
                    return false;
                }
            }
            if let Some(ref q) = query_filter {
                let name = t.get("display_name").or_else(|| t.get("filename")).and_then(Value::as_str).unwrap_or("");
                let url = t.get("source_url").and_then(Value::as_str).unwrap_or("");
                if !name.to_ascii_lowercase().contains(q) && !url.to_ascii_lowercase().contains(q) {
                    return false;
                }
            }
            true
        })
        .map(|t| {
            json!({
                "id": t.get("id").cloned().unwrap_or(Value::Null),
                "name": t.get("display_name").or_else(|| t.get("filename")).cloned().unwrap_or(Value::Null),
                "state": t.get("state").cloned().unwrap_or(Value::Null),
                "size": t.get("size").cloned().unwrap_or(Value::Null),
                "completed_bytes": t.get("completed_bytes").or_else(|| t.get("downloaded")).cloned().unwrap_or(Value::Null),
                "speed_bytes_per_second": t.get("speed_bytes_per_second").or_else(|| t.get("speed")).cloned().unwrap_or(Value::Null),
                "destination": t.get("destination").cloned().unwrap_or(Value::Null),
            })
        })
        .collect();
    json!({
        "content": [{
            "type": "text",
            "text": serde_json::to_string_pretty(&rows).unwrap_or_else(|_| "[]".into()),
        }]
    })
}

/// Handle `initialize` and `tools/list` directly; return `None` for `tools/call`.
pub fn handle_protocol_method(method: &str) -> Option<Value> {
    match method {
        "initialize" => Some(json!({
            "protocolVersion": MCP_PROTOCOL_VERSION,
            "capabilities": { "tools": {} },
            "serverInfo": {
                "name": "mossdl-mcp",
                "version": env!("CARGO_PKG_VERSION"),
            }
        })),
        "tools/list" => Some(tool_definitions()),
        _ => None,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn mcp_protocol_and_filtering_work_without_secrets() {
        let init = handle_protocol_method("initialize").unwrap();
        assert_eq!(init["serverInfo"]["name"], "mossdl-mcp");

        let list = handle_protocol_method("tools/list").unwrap();
        let names: Vec<&str> = list["tools"]
            .as_array()
            .unwrap()
            .iter()
            .filter_map(|t| t["name"].as_str())
            .collect();
        assert!(names.contains(&"list_downloads"));
        assert!(names.contains(&"explore_url"));
        assert!(names.contains(&"download_video"));

        let tasks = vec![
            json!({ "id": "1", "display_name": "Ubuntu.iso", "source_url": "https://ubuntu.com/u.iso", "state": "downloading", "size": 100 }),
            json!({ "id": "2", "display_name": "Song.flac", "source_url": "https://music.example/s.flac", "state": "completed", "size": 50 }),
        ];
        let res = filter_downloads(&tasks, &json!({ "state": "downloading", "query": "ubuntu" }));
        let text = res["content"][0]["text"].as_str().unwrap();
        assert!(text.contains("Ubuntu.iso"));
        assert!(!text.contains("Song.flac"));
    }
}
