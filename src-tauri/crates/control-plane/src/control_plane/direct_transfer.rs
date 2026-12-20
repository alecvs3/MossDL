use super::{
    core_session::CoreSession,
    dev_log::DevLogSink,
    direct_url::{build_transfer_core_download_params, DirectProbeMeta},
    disk_ledger::DiskLedger,
    events::{ControlPlaneEventHub, ProgressDeltaEvent},
    router::RouteDecision,
    store::RustTaskStore,
};
use serde_json::{json, Value};
use std::{
    collections::HashMap,
    path::{Path, PathBuf},
    sync::{mpsc::Receiver, Arc, Mutex, OnceLock},
    time::{Duration, Instant, SystemTime, UNIX_EPOCH},
};

#[derive(Default)]
pub(super) struct RustDirectTransferHost {
    pub path: OnceLock<PathBuf>,
    pub dev_log: OnceLock<Arc<DevLogSink>>,
    session: Mutex<Option<CoreSession>>,
    active: Mutex<HashMap<String, Receiver<()>>>,
}

#[path = "direct_intake.rs"]
mod intake;
#[path = "direct_route.rs"]
mod route;
use intake::{candidate, file_name};
use route::{resolve_route, ResolvedRoute, RouteCheck};

impl RustDirectTransferHost {
    pub(super) fn log(&self, level: &str, subsystem: &str, msg: &str, task_id: Option<&str>, context: Option<Value>) {
        if let Some(sink) = self.dev_log.get() {
            sink.record(level, "control_plane", subsystem, msg, None, task_id.map(String::from), None, context, None);
        }
    }

    fn request(&self, method: &str, p: Value) -> Result<Receiver<Value>, String> {
        let mut slot = self.session.lock().unwrap();
        if slot.as_mut().is_none_or(CoreSession::exited) {
            *slot = Some(CoreSession::spawn(
                self.path.get().ok_or("transfer-core unavailable")?,
                self.dev_log.get().cloned(),
            )?);
        }
        slot.as_mut().unwrap().request(method, p)
    }

    fn verify_system_vpn_egress(&self, r: &ResolvedRoute) -> Result<(), String> {
        if r.kind != "system_vpn" {
            return Ok(());
        }
        let mut p = json!({});
        if let Some(url) = r.healthcheck_url.as_deref() {
            p["url"] = json!(url);
        }
        let rx = self.request("egress_ip", p)
            .map_err(|e| format!("VPN leak check unavailable: {e}"))?;
        let reply = rx.recv_timeout(Duration::from_secs(8))
            .map_err(|_| "VPN leak check timed out; refusing direct fallback.".to_string())?;
        if reply.get("error").is_some() {
            return Err("VPN adapter active but internet/leak check failed; refusing direct fallback.".into());
        }
        let egress = reply["result"]["ip"].as_str().map(str::trim).filter(|s| !s.is_empty());
        if let (Some(home), Some(seen)) = (r.verify_not_ip.as_deref(), egress) {
            if home == seen {
                return Err("ExpressVPN split-tunnel leak detected: traffic exited via home ISP IP.".into());
            }
        }
        Ok(())
    }


    pub fn control(
        &self,
        store: &Arc<RustTaskStore>,
        events: &Arc<ControlPlaneEventHub>,
        ledger: &Arc<DiskLedger>,
        method: &str,
        p: &Value,
    ) -> Result<Option<RouteDecision>, String> {
        let mut active = self.active.lock().unwrap();
        active.retain(|_, rx| matches!(rx.try_recv(), Err(std::sync::mpsc::TryRecvError::Empty)));
        if method == "delete_task" {
            for id in p["id"].as_str().into_iter().chain(
                p["ids"]
                    .as_array()
                    .into_iter()
                    .flatten()
                    .filter_map(Value::as_str),
            ) {
                if let Some(rx) = active.get(id) {
                    self.stop(id, "cancel", rx)?;
                    active.remove(id);
                }
            }
            return Ok(None);
        }
        let Some(id) = p["id"].as_str() else {
            return Ok(None);
        };
        let Some(task) = store.get_task(id)? else {
            return Ok(None);
        };
        if task["backend"] != "rust-direct"
            || (!active.contains_key(id)
                && !matches!(
                    task["state"].as_str(),
                    Some("paused" | "failed" | "canceled" | "completed")
                ))
        {
            return Ok(None);
        }
        if p["expected_revision"].is_number() && p["expected_revision"] != task["revision"] {
            return Err("task revision conflict".into());
        }
        if method == "download_task" && (active.contains_key(id) || task["state"] == "completed") {
            return Ok(Some(RouteDecision::Handled(task)));
        }
        if let Some(rx) = active.get(id) {
            match method {
                "pause_task" => self.stop(id, "pause", rx)?,
                "cancel_task" => self.stop(id, "cancel", rx)?,
                _ => return Err("direct task already active".into()),
            }
        } else if matches!(method, "pause_task" | "cancel_task") {
            store.set_idle_task_status_checked(
                id,
                if method == "pause_task" {
                    "paused"
                } else {
                    "canceled"
                },
                p["expected_revision"].as_i64(),
            )?;
        } else {
            let s = store.get_settings()?;
            if !task["scheduled_at"].is_null()
                || store
                    .list_bandwidth_profiles()?
                    .iter()
                    .any(|b| b["enabled"] == true)
                || active.len() + store.count_active_non_direct_tasks()?
                    >= s["general"]["maxConcurrent"].as_u64().unwrap_or(0) as usize
                || store.list_queues()?.iter().any(|q| {
                    q["id"] == task["queue_id"]
                        && (q["paused"] == true
                            || q["enabled"] == false
                            || !q["end_hour"].is_null()
                            || !q["start_hour"].is_null()
                            || !q["max_active"].is_null())
                })
            {
                return Ok(Some(RouteDecision::ForwardToPython {
                    reason: "direct_scheduler_policy",
                }));
            }
            let route = match resolve_route(store, &s, task["route_profile_id"].as_str())? {
                RouteCheck::Ready(r) => r,
                RouteCheck::Fallback(reason) => {
                    return Ok(Some(RouteDecision::ForwardToPython { reason }));
                }
                RouteCheck::Blocked(err) => return Err(err),
            };
            self.verify_system_vpn_egress(&route)?;
            let item = &task["resolved"][0];
            let dir = Path::new(task["destination"].as_str().ok_or("missing directory")?);
            let meta = DirectProbeMeta {
                final_url: task["source_url"].as_str().unwrap_or_default().into(),
                filename: item["relative_path"].as_str().unwrap_or_default().into(),
                size: task["size"].as_u64(),
                accept_ranges: item["metadata"]["accept_ranges"] == true,
                content_type: None,
            };
            if !candidate(&meta.final_url) || !file_name(&meta.filename) || !dir.is_absolute() {
                return Err("invalid direct transfer".into());
            }
            if [".part", ".part.ranges.json"].iter().any(|suffix| {
                dir.join(format!("{}{suffix}", meta.filename))
                    .symlink_metadata()
                    .is_ok_and(|m| !m.is_file())
            }) {
                return Err("unsafe partial file".into());
            }
            if dir.join(&meta.filename).symlink_metadata().is_ok() {
                return Err("destination already exists".into());
            }
            std::fs::create_dir_all(dir).map_err(|e| e.to_string())?;
            ledger
                .reserve(
                    id,
                    dir,
                    meta.size,
                    task["completed_bytes"].as_u64().unwrap_or(0),
                )
                .map_err(|e| e.to_string())?;
            if let Err(e) = store.start_direct(id, task["revision"].as_i64().unwrap_or_default()) {
                ledger.release(id);
                return Err(e);
            }
            let mut params = build_transfer_core_download_params(id, &meta, dir);
            params["no_clobber"] = json!(true);
            params["max_segments"] = s["network"]["connectionsPerFile"].clone();
            params["planner_route"] = json!(route.profile_id);
            if let Some(proxy) = route.proxy_url.as_deref() {
                params["proxy"] = json!(proxy);
            }
            let rx = match self.request("download", params) {
                Ok(rx) => rx,
                Err(e) => {
                    ledger.release(id);
                    self.log("ERROR", "direct:transfer", &format!("Failed to dispatch rust-direct download: {e}"), Some(id), Some(json!({ "error": e })));
                    store.update_direct(id, "failed", None, None, 0., Some(&e))?;
                    return Err(e);
                }
            };
            self.log(
                "INFO",
                "direct:transfer",
                &format!("Started rust-direct download ({})", meta.filename),
                Some(id),
                Some(json!({ "size": meta.size, "accept_ranges": meta.accept_ranges })),
            );
            let previous = task["completed_bytes"].as_u64().unwrap_or(0);
            let (tx, done) = std::sync::mpsc::channel();
            active.insert(id.to_owned(), done);
            let (store, events, ledger, log_sink, id) =
                (store.clone(), events.clone(), ledger.clone(), self.dev_log.get().cloned(), id.to_owned());
            std::thread::spawn(move || {
                if let Err(e) = observe(&store, &events, &ledger, log_sink.as_deref(), &id, rx, previous) {
                    eprintln!("[DIRECT_TRANSFER_ERROR] task={id} {e}");
                    if let Some(sink) = log_sink.as_deref() {
                        sink.record("ERROR", "control_plane", "direct:transfer", &format!("Observer error: {e}"), None, Some(id.clone()), None, None, Some(json!({ "message": e })));
                    }
                }
                ledger.release(&id);
                let _ = tx.send(());
            });
        }
        Ok(Some(RouteDecision::Handled(
            store.get_task(id)?.ok_or("task disappeared")?,
        )))
    }
    fn stop(&self, id: &str, method: &str, done: &Receiver<()>) -> Result<(), String> {
        self.request(method, json!({"transfer_id":id}))?;
        done.recv_timeout(Duration::from_secs(15))
            .map_err(|_| "core did not acknowledge stop".to_string())
    }
}

fn observe(
    store: &RustTaskStore,
    events: &ControlPlaneEventHub,
    ledger: &DiskLedger,
    log_sink: Option<&DevLogSink>,
    id: &str,
    rx: Receiver<Value>,
    mut previous: u64,
) -> Result<(), String> {
    let mut last = Instant::now();
    let started = Instant::now();

    loop {
        let msg = rx
            .recv()
            .unwrap_or_else(|_| json!({"error":{"message":"transfer-core disconnected"}}));
        let progress = msg["method"] == "progress";
        let payload = if progress {
            &msg["params"]
        } else {
            &msg["result"]
        };
        let bytes = payload["bytes"].as_u64();
        let state = if progress {
            "downloading"
        } else if bytes.is_some() {
            "completed"
        } else {
            match msg["error"]["code"].as_str() {
                Some("PAUSED") => "paused",
                Some("CANCELED") => "canceled",
                _ => "failed",
            }
        };
        let total = if state == "completed" {
            bytes
        } else {
            payload["total"].as_u64()
        };
        let elapsed = last.elapsed();
        if progress && elapsed < Duration::from_millis(100) {
            continue;
        }
        let speed = if progress {
            bytes.unwrap_or(0).saturating_sub(previous) as f64 / elapsed.as_secs_f64()
        } else {
            0.
        };
        previous = bytes.unwrap_or(previous);
        last = Instant::now();
        if let Some(size) = total {
            ledger.update_written(id, size, previous)
        }
        let error = if state == "failed" {
            msg["error"]["message"].as_str()
        } else {
            None
        };
        store.update_direct(id, state, bytes, total, speed, error)?;
        events.ingest_progress(ProgressDeltaEvent {
            task_id: id.into(),
            bytes: previous,
            total,
            speed_bps: speed,
            state: Some(state.into()),
            ts_ms: SystemTime::now()
                .duration_since(UNIX_EPOCH)
                .unwrap_or_default()
                .as_millis() as u64,
        });
        if !progress {
            if let Some(sink) = log_sink {
                let dur_ms = started.elapsed().as_secs_f64() * 1000.0;
                let lvl = if state == "failed" { "ERROR" } else { "INFO" };
                sink.record(
                    lvl,
                    "control_plane",
                    "direct:transfer",
                    &format!("rust-direct task transitioned to '{state}'"),
                    None,
                    Some(id.to_string()),
                    Some(dur_ms),
                    Some(json!({ "state": state, "bytes": previous, "total": total })),
                    error.map(|m| json!({ "type": "DirectTransferError", "message": m })),
                );
            }
            return Ok(());
        }
    }
}
