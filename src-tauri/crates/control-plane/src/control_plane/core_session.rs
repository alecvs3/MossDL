//! One long-lived transfer-core process. Replies may arrive out of order.
use crate::control_plane::dev_log::DevLogSink;
use crate::orchestrator::job_object::ChildContainment;
use serde_json::{json, Value};
use std::{
    collections::HashMap,
    io::{BufRead, BufReader, Write},
    path::Path,
    process::{Child, Command, Stdio},
    sync::{
        atomic::{AtomicBool, Ordering},
        mpsc::{self, Receiver, Sender},
        Arc, Mutex,
    },
};

type Pending = Arc<Mutex<HashMap<String, Sender<Value>>>>;
pub(crate) struct CoreSession {
    child: Child,
    _containment: Option<ChildContainment>,
    pending: Pending,
    /// Nothing reads its answers any more, though the process may still be there.
    deaf: Arc<AtomicBool>,
    next: u64,
}

impl CoreSession {
    pub fn spawn(path: &Path, dev_log: Option<Arc<DevLogSink>>) -> Result<Self, String> {
        let mut command = Command::new(path);
        command.env("MOSSDL_EXIT_ON_STDIN_EOF", "1");
        #[cfg(windows)]
        {
            use std::os::windows::process::CommandExt;
            command.creation_flags(0x08000000);
        }
        let mut child = command
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .spawn()
            .map_err(|e| e.to_string())?;
        let containment = ChildContainment::attach(&child);
        let pid = child.id();
        if let Some(ref sink) = dev_log {
            sink.record(
                "INFO",
                "transfer_core",
                "transfer_core:session",
                &format!("Spawned native transfer-core helper (pid={pid})"),
                None,
                None,
                None,
                Some(json!({ "pid": pid, "path": path.to_string_lossy() })),
                None,
            );
        }
        if let Some(stderr) = child.stderr.take() {
            let err_sink = dev_log.clone();
            std::thread::Builder::new()
                .name("transfer-core-stderr".into())
                .spawn(move || {
                    for line in BufReader::new(stderr).lines().map_while(Result::ok) {
                        eprintln!("[transfer-core:stderr] {line}");
                        if let Some(ref sink) = err_sink {
                            let lvl = if line.contains("panic") || line.contains("ERROR") || line.contains("FATAL") {
                                "ERROR"
                            } else if line.contains("WARN") || line.contains("SKIP_PROBE_FALLBACK") {
                                "WARN"
                            } else {
                                "INFO"
                            };
                            sink.record(
                                lvl,
                                "transfer_core",
                                "transfer_core:stderr",
                                &line,
                                None,
                                None,
                                None,
                                Some(json!({ "pid": pid })),
                                None,
                            );
                        }
                    }
                })
                .ok();
        }
        let reader = BufReader::new(child.stdout.take().unwrap());
        let pending: Pending = Default::default();
        let replies = pending.clone();
        let deaf: Arc<AtomicBool> = Arc::default();
        let reader_gone = Arc::clone(&deaf);
        let stdout_log = dev_log;
        std::thread::spawn(move || {
            for line in reader.lines() {
                let Ok(line) = line else { break };
                let Ok(msg) = serde_json::from_str::<Value>(&line) else {
                    eprintln!("[DIRECT_CORE_INVALID_FRAME]");
                    if let Some(ref sink) = stdout_log {
                        sink.record(
                            "ERROR",
                            "transfer_core",
                            "transfer_core:session",
                            "Invalid JSON-RPC frame from transfer-core stdout",
                            None,
                            None,
                            None,
                            Some(json!({ "pid": pid, "preview": &line[..line.len().min(200)] })),
                            None,
                        );
                    }
                    break;
                };
                let mut map = replies.lock().unwrap();
                if msg["method"] == "progress" {
                    if let Some(tx) = msg["params"]["transfer_id"]
                        .as_str()
                        .and_then(|id| map.get(id))
                    {
                        let _ = tx.send(msg);
                    }
                } else if let Some(tx) = msg["id"].as_str().and_then(|id| map.remove(id)) {
                    let _ = tx.send(msg);
                }
            }
            {
                let mut map = replies.lock().unwrap();
                reader_gone.store(true, Ordering::Release);
                map.clear();
            }
            if let Some(ref sink) = stdout_log {
                sink.record(
                    "INFO",
                    "transfer_core",
                    "transfer_core:session",
                    &format!("transfer-core stdout closed (pid={pid})"),
                    None,
                    None,
                    None,
                    Some(json!({ "pid": pid })),
                    None,
                );
            }
        });
        Ok(Self {
            child,
            _containment: containment,
            pending,
            deaf,
            next: 0,
        })
    }
    pub fn pid(&self) -> u32 {
        self.child.id()
    }
    #[allow(dead_code)]
    pub fn kill_now(&mut self) {
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
    pub fn exited(&mut self) -> bool {
        self.deaf.load(Ordering::Acquire) || !matches!(self.child.try_wait(), Ok(None))
    }
    pub fn request(&mut self, method: &str, params: Value) -> Result<Receiver<Value>, String> {
        self.next += 1;
        let id = if method == "download" {
            params["transfer_id"]
                .as_str()
                .ok_or("missing transfer id")?
                .to_owned()
        } else {
            format!("rpc-{}", self.next)
        };
        let (tx, rx) = mpsc::channel();
        let mut pending = self.pending.lock().unwrap();
        if self.deaf.load(Ordering::Acquire) {
            return Err("transfer-core has stopped".into());
        }
        if pending.contains_key(&id) {
            return Err("transfer already active".into());
        }
        pending.insert(id.clone(), tx);
        // The reader must be able to drain stdout even if the stdin pipe fills.
        drop(pending);
        let request = json!({"jsonrpc":"2.0","id":id,"method":method,"params":params});
        if let Err(e) = writeln!(self.child.stdin.as_mut().unwrap(), "{request}") {
            self.pending.lock().unwrap().remove(&id);
            return Err(e.to_string());
        }
        Ok(rx)
    }
}
impl Drop for CoreSession {
    fn drop(&mut self) {
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}
