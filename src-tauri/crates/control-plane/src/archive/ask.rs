//! One question to `archive-worker` and its answer. Extractions, which take long and are watched, are in `mod.rs`.

use crate::orchestrator::job_object::ChildContainment;
use serde_json::{json, Value};
use std::io::{BufRead, BufReader, Write};
use std::path::Path;
use std::process::{Command, Stdio};
use std::sync::mpsc;
use std::time::{Duration, Instant};

#[derive(Debug, Clone, PartialEq, Eq)]
pub(crate) enum Refused {
    /// The names inside are encrypted too; whether a password was given and was wrong.
    Password { wrong: bool },
    Other(String),
}

impl std::fmt::Display for Refused {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(match self {
            Self::Password { wrong: true } => "archive password is incorrect",
            Self::Password { wrong: false } => "archive password is required",
            Self::Other(why) => why,
        })
    }
}

/// The password goes through the pipe, never on a command line or into a log.
pub(crate) fn ask(worker: &Path, method: &str, params: Value, limit: Duration) -> Result<Value, Refused> {
    let other = |why: String| Refused::Other(why);
    let mut command = Command::new(worker);
    #[cfg(windows)]
    std::os::windows::process::CommandExt::creation_flags(&mut command, 0x0800_0000);
    let mut child = command
        .stdin(Stdio::piped()).stdout(Stdio::piped()).stderr(Stdio::null())
        .spawn().map_err(|e| other(format!("failed to start archive-worker: {e}")))?;
    let _contained = ChildContainment::attach(&child);
    let (mut stdin, stdout) = match (child.stdin.take(), child.stdout.take()) {
        (Some(stdin), Some(stdout)) => (stdin, stdout),
        _ => return Err(other("archive-worker has no pipes".into())),
    };
    let request = json!({ "jsonrpc": "2.0", "id": "ask", "method": method, "params": params });
    let sent = writeln!(stdin, "{request}").and_then(|()| stdin.flush());
    let (tx, rx) = mpsc::channel();
    std::thread::spawn(move || {
        let answers = BufReader::new(stdout).lines().map_while(Result::ok).filter_map(|line| serde_json::from_str::<Value>(&line).ok());
        for answer in answers.filter(|a| a["id"] == "ask") {
            let _ = tx.send(answer); // Nobody listens any more after the time limit.
        }
    });
    let until = Instant::now() + limit;
    let answer = sent.map_err(|e| e.to_string()).and_then(|()| {
        rx.recv_timeout(until.saturating_duration_since(Instant::now())).map_err(|e| match e {
            mpsc::RecvTimeoutError::Timeout => "archive-worker took too long".to_owned(),
            mpsc::RecvTimeoutError::Disconnected => "archive-worker ended without an answer".to_owned(),
        })
    });
    drop(stdin);
    if answer.is_err() {
        let _ = child.kill(); // It may have ended by itself, which is the error then.
    }
    let _ = child.wait();
    let mut answer = answer.map_err(other)?;
    if answer["error"].is_null() {
        return Ok(answer["result"].take());
    }
    Err(refusal(&answer["error"]))
}

/// The archive library's own words may come with the code for any failure.
fn refusal(error: &Value) -> Refused {
    let message = error["message"].as_str().unwrap_or("archive-worker failed");
    match error["code"].as_str() {
        Some("ARCHIVE_WRONG_PASSWORD") => Refused::Password { wrong: true },
        Some("ARCHIVE_PASSWORD_REQUIRED") => Refused::Password { wrong: false },
        _ if message.contains("wrong password") => Refused::Password { wrong: true },
        _ if message.contains("a password is needed") => Refused::Password { wrong: false },
        _ => Refused::Other(message.to_owned()),
    }
}

pub(crate) fn list(worker: &Path, archive: &Path, password: Option<&str>) -> Result<Value, Refused> {
    let mut params = json!({ "path": archive.to_string_lossy() });
    if let Some(password) = password.filter(|p| !p.is_empty()) {
        params["password"] = json!(password);
    }
    ask(worker, "list", params, Duration::from_secs(60))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_locked_archive_is_told_from_a_failed_one() {
        let told = |code: &str, message: &str| refusal(&json!({ "code": code, "message": message }));
        assert_eq!(told("ARCHIVE_WRONG_PASSWORD", "x"), Refused::Password { wrong: true });
        assert_eq!(told("ARCHIVE_FAILED", "rar: a password is needed"), Refused::Password { wrong: false });
        let other = "external fallback disabled for password probe";
        assert_eq!(told("ARCHIVE_FAILED", other), Refused::Other(other.into()));
    }
}
