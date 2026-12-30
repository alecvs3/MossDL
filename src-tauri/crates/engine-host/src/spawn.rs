//! Starts the Python engine and records what it writes to stderr.

use crate::rpc_bridge::{EngineProcess, HostCalls};
use mossdl_control_plane::control_plane::dev_log::DevLogSink;
use serde_json::{json, Value};
use std::io::{BufRead, BufReader};
use std::process::{Command, Stdio};
use std::sync::Arc;

#[cfg(windows)]
const CREATE_NO_WINDOW: u32 = 0x0800_0000;

/// Prevent Windows from allocating a visible console window when this GUI app
/// spawns a console-subsystem child process (Python, transfer-engine, etc.).
pub fn apply_no_window(command: &mut Command) -> &mut Command {
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        command.creation_flags(CREATE_NO_WINDOW);
    }
    command
}

/// Run a prepared engine command with piped stdio. `details` is a JSON object for the start-up log line.
pub fn spawn_engine(
    mut command: Command,
    dev_log_sink: Option<Arc<DevLogSink>>,
    mut details: Value,
    host_calls: HostCalls,
) -> Result<Arc<EngineProcess>, String> {
    let mut child = apply_no_window(&mut command)
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .map_err(|e| format!("could not start Python engine: {e}"))?;
    let spawned_pid = child.id();
    details["pid"] = json!(spawned_pid);
    if let Some(sink) = &dev_log_sink {
        let message = format!("Spawned Python engine process (pid={spawned_pid})");
        sink.record("INFO", "shell", "shell:engine", &message, None, None, None, Some(details), None);
    }
    let stdin = child.stdin.take().ok_or("engine stdin unavailable")?;
    let stdout = child.stdout.take().ok_or("engine stdout unavailable")?;
    if let Some(stderr) = child.stderr.take() {
        let stderr_sink = dev_log_sink.clone();
        std::thread::Builder::new()
            .name("engine-stderr-reader".into())
            .spawn(move || {
                let reader = BufReader::new(stderr);
                let mut tb_lines: Vec<String> = Vec::new();
                let flush_tb = |buf: &mut Vec<String>, sink: &Option<Arc<DevLogSink>>| {
                    if buf.is_empty() {
                        return;
                    }
                    let summary = buf.last().cloned().unwrap_or_default();
                    let full = buf.join("\n");
                    if let Some(ref s) = sink {
                        s.record(
                            "ERROR",
                            "engine_stderr",
                            "engine:stderr",
                            &summary,
                            None,
                            None,
                            None,
                            Some(json!({ "multiline_traceback": true, "lines": buf.len() })),
                            Some(json!({ "type": "PythonTraceback", "message": summary, "traceback": full })),
                        );
                    }
                    buf.clear();
                };
                for line in reader.lines().flatten() {
                    eprintln!("[engine:stderr] {}", line);
                    if line.starts_with("Traceback (most recent call last):") {
                        flush_tb(&mut tb_lines, &stderr_sink);
                        tb_lines.push(line);
                        continue;
                    }
                    if !tb_lines.is_empty() {
                        tb_lines.push(line.clone());
                        let is_indented = line.starts_with(' ') || line.starts_with('\t');
                        if (!is_indented && !line.trim().is_empty()) || tb_lines.len() >= 48 {
                            flush_tb(&mut tb_lines, &stderr_sink);
                        }
                        continue;
                    }
                    if let Some(ref sink) = stderr_sink {
                        let lvl = if line.contains("ERROR") || line.contains("FATAL") {
                            "ERROR"
                        } else if line.contains("WARN") {
                            "WARN"
                        } else {
                            "INFO"
                        };
                        sink.record(lvl, "engine_stderr", "engine:stderr", &line, None, None, None, None, None);
                    }
                }
                flush_tb(&mut tb_lines, &stderr_sink);
            })
            .ok();
    }
    Ok(EngineProcess::new(child, stdin, stdout, dev_log_sink, host_calls))
}
