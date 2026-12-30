//! The calls about archives. While the Python engine runs it keeps its own extractions; ours stay here.

use super::jobs::{told, Jobs, NewJob};
use super::preview::{self, Behind, Link, NoFile};
use super::{inner, plan, remote_zip, RUST_JOB_PREFIX};
use crate::control_plane::plugin_intake::plugin_of;
use crate::control_plane::router::{RouteDecision, RustControlPlane};
use crate::control_plane::store::RustTaskStore;
use crate::control_plane::wave4_rpc::new_uuid_v4;
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::path::{Path, PathBuf};
use std::sync::Arc;
use std::time::Duration;
use url::Url;

const CALLS: &[&str] = &[
    "archive_preview", "archive_inner_list", "archive_inner_extract", "archive_extract_remote_zip", "archive_extract_job",
    "archive_enqueue_extract", "retry_archive_job",
];

type Answer = Result<Option<RouteDecision>, String>;

fn forward(reason: &'static str) -> Answer {
    Ok(Some(RouteDecision::ForwardToPython { reason }))
}

fn hash(text: &str) -> String {
    Sha256::digest(text.as_bytes()).iter().map(|b| format!("{b:02x}")).collect()
}

/// Without the `\\?\` that Windows adds, as the engine stores paths.
fn full(path: &Path) -> Result<PathBuf, String> {
    path.canonicalize().map(|_| super::clean_windows_path(path)).map_err(|e| format!("{}: {e}", path.display()))
}

struct Site<'a> {
    app: &'a RustControlPlane,
    store: &'a RustTaskStore,
    route: Option<&'a str>,
}

impl preview::Finder for Site<'_> {
    fn plugin(&self, url: &str) -> Option<String> {
        plugin_of(url)
    }

    fn find(&self, url: &str, limit: Duration) -> Result<Behind, NoFile> {
        self.app.direct.file_behind(self.store, url, self.route, limit)
    }

    fn signed_in(&self, url: &str) -> Result<bool, String> {
        let Some(host) = Url::parse(url).ok().and_then(|u| u.host_str().map(str::to_lowercase)) else { return Ok(false) };
        let belongs = |a: &str, b: &str| a == b || a.strip_suffix(b).is_some_and(|rest| rest.ends_with('.'));
        Ok(self.store.list_browser_sessions()?.iter().filter_map(|s| s["domain"].as_str()).any(|domain| {
            let domain = domain.trim().trim_start_matches('.').to_lowercase();
            belongs(&host, &domain) || belongs(&domain, &host)
        }))
    }
}

impl RustControlPlane {
    pub(crate) fn archive_jobs(&self, store: &Arc<RustTaskStore>) -> Result<Option<Jobs>, String> {
        let (Some(worker), Some(orch)) = (self.archive_worker_path(), self.ensure_orchestrator()?) else { return Ok(None) };
        Ok(Some(Jobs {
            store: Arc::clone(store),
            events: self.events(),
            dev_log: self.dev_log(),
            worker,
            keys: Arc::clone(&self.secrets),
            unpacking: orch.unpacking(),
        }))
    }

    pub(crate) fn try_handle_archive(&self, method: &str, params: &Value, python_running: bool) -> Answer {
        if !CALLS.contains(&method) {
            return Ok(None);
        }
        let Some(store) = self.store()? else { return Ok(None) };
        let Some(worker) = self.archive_worker_path() else { return forward("no_archive_worker") };
        match method {
            "archive_preview" => return self.preview(&store, params, &worker),
            "archive_extract_remote_zip" => return self.remote_zip(&store, params, &worker),
            _ => {}
        }
        let Some(jobs) = self.archive_jobs(&store)? else { return forward("scheduler_is_off") };
        let ours = |id: &Value| id.as_str().is_some_and(|id| id.starts_with(RUST_JOB_PREFIX));
        match method {
            "archive_inner_list" => self.inner_list(&jobs, params),
            "archive_inner_extract" => self.inner_extract(&jobs, params, python_running),
            "retry_archive_job" => {
                let job = jobs.row(params["job_id"].as_str().ok_or("job_id is required")?)?.ok_or("archive job not found")?;
                if python_running && !ours(&job["id"]) {
                    return forward("engine_owns_this_extraction");
                }
                self.retry(&jobs, &job, params)
            }
            _ if python_running => forward("engine_owns_new_extractions"),
            _ => self.extract_job(&jobs, params),
        }
    }

    fn may_read_passwords(&self, job: &Value) -> bool {
        self.secrets.available() || job["password_ref"].as_str().is_none_or(str::is_empty)
    }

    fn route_of(task: Option<&Value>) -> Option<&str> {
        task.and_then(|t| t["route_profile_id"].as_str()).filter(|r| !r.is_empty())
    }

    fn preview(&self, store: &Arc<RustTaskStore>, params: &Value, worker: &Path) -> Answer {
        let log = |level: &str, message: &str, context: Value| {
            self.dev_log().record(level, "archive", "archive:preview", message, None, None, None, Some(context), None);
        };
        let (mut tasks, mut links) = (Vec::new(), Vec::new());
        let text = |v: &Value| v.as_str().unwrap_or_default().to_owned();
        if let Some(ids) = params["task_ids"].as_array().filter(|ids| !ids.is_empty()) {
            for id in ids.iter().filter_map(Value::as_str) {
                tasks.extend(store.get_task(id)?);
            }
            if tasks.is_empty() {
                return Err("this download is no longer in the list".into());
            }
            if let Some(answer) = preview::finished(&tasks, worker, &log) {
                return Ok(Some(RouteDecision::Handled(answer)));
            }
            links.extend(tasks.iter().map(|t| Link { url: text(&t["source_url"]), referrer: text(&t["referrer"]) }));
        } else {
            links.extend(params["links"].as_array().into_iter().flatten().map(|l| Link { url: text(&l["url"]), referrer: text(&l["referrer"]) }));
        }
        preview::count_is_fine(links.len())?;
        let route = Self::route_of(tasks.first());
        let way = match self.direct.way_for(store, route)? {
            Ok(way) => way,
            Err(reason) => return forward(reason),
        };
        match preview::links(&links, &Site { app: self, store, route }, way, worker, &log) {
            Ok(answer) => Ok(Some(RouteDecision::Handled(answer))),
            Err(why) => {
                log("INFO", "[ARCHIVE_PREVIEW_TO_ENGINE] Only the Python engine can look into this", json!({ "reason": why }));
                forward("preview_needs_engine")
            }
        }
    }

    fn remote_zip(&self, store: &Arc<RustTaskStore>, params: &Value, worker: &Path) -> Answer {
        let url = params["url"].as_str().filter(|u| u.starts_with("http://") || u.starts_with("https://")).ok_or("a web address is required")?;
        let target = params["target_dir"].as_str().map(Path::new).filter(|p| p.is_absolute()).ok_or("a folder with its full path is required")?;
        let chosen: Vec<&str> = params["selected_paths"].as_array().into_iter().flatten().filter_map(Value::as_str).collect();
        let task = params["task_id"].as_str().map(|id| store.get_task(id)).transpose()?.flatten();
        match self.direct.way_for(store, Self::route_of(task.as_ref()))? {
            Ok(way) => remote_zip::extract(worker, way, url, target, &chosen).map(|answer| Some(RouteDecision::Handled(answer))),
            Err(reason) => forward(reason),
        }
    }

    fn inner_list(&self, jobs: &Jobs, params: &Value) -> Answer {
        let task = params["task_id"].as_str().ok_or("task_id is required")?;
        let job = jobs.finished(task)?;
        if !self.may_read_passwords(&job) {
            return forward("keychain_needs_python");
        }
        let password = match job["password_ref"].as_str().filter(|r| !r.is_empty()) {
            // Without it only the locked archives cannot be listed, and they say so.
            Some(reference) => self.secrets.resolve(reference).unwrap_or_else(|e| {
                jobs.log("WARN", "[INNER_ARCHIVE] The archive's password could not be read", &job, json!({ "error": e }));
                None
            }),
            None => None,
        };
        let archives = inner::preview(&job, password.as_deref(), &jobs.worker)?;
        Ok(Some(RouteDecision::Handled(json!({ "archives": archives, "deletes_archives": plan::deletes_archives(&jobs.store, task)? }))))
    }

    fn inner_extract(&self, jobs: &Jobs, params: &Value, python_running: bool) -> Answer {
        let task = params["task_id"].as_str().ok_or("task_id is required")?;
        let outer = jobs.finished(task)?;
        if !self.may_read_passwords(&outer) {
            return forward("keychain_needs_python");
        }
        let path = Path::new(params["path"].as_str().ok_or("path is required")?);
        let found = inner::inside(&outer)?.into_iter().find(|f| f.path == path).ok_or("this archive is no longer in the extracted folder")?;
        if let Some(part) = found.missing.first() {
            return Err(format!("missing part {part}"));
        }
        let changed = path.metadata().and_then(|m| m.modified()).ok().and_then(|t| t.duration_since(std::time::UNIX_EPOCH).ok()).map_or(0, |t| t.as_nanos());
        let output = path.parent().unwrap_or(path).join(plan::folder_name(&found.base));
        let mut new = NewJob {
            task_id: task, input: path, output: &output, format: Some(&found.format), password_ref: outer["password_ref"].as_str(),
            key: hash(&format!("inner|{task}|{}|{changed}", path.display())), files: &found.files, policy: json!({}),
        };
        let (mut job, mut made) = jobs.add(&new)?;
        if !made && matches!(job["state"].as_str(), Some("completed" | "failed" | "canceled" | "needs_user")) {
            // Asked for again after an earlier try ended.
            new.key = format!("{}:{}", new.key, new_uuid_v4()?);
            (job, made) = jobs.add(&new)?;
        }
        if !made && !job["id"].as_str().is_some_and(|id| id.starts_with(RUST_JOB_PREFIX)) {
            return if python_running { forward("engine_owns_this_extraction") } else { Ok(Some(RouteDecision::Handled(told(job)))) };
        }
        if job["state"] == "queued" {
            jobs.start(&job, false);
        }
        Ok(Some(RouteDecision::Handled(told(job))))
    }

    fn extract_job(&self, jobs: &Jobs, params: &Value) -> Answer {
        if !params["job_id"].is_null() || !params["expected_digest"].is_null() {
            return forward("unusual_extraction");
        }
        let input = full(Path::new(params["path"].as_str().ok_or("path is required")?))?;
        if !input.is_file() {
            return Err("archive input must be a file".into());
        }
        let task_id = params["task_id"].as_str().unwrap_or_default();
        let task = if task_id.is_empty() { None } else { Some(jobs.store.get_task(task_id)?.ok_or("task not found")?) };
        if let Some(task) = &task {
            let root = full(Path::new(task["destination"].as_str().unwrap_or_default()))?;
            if !input.starts_with(root) {
                return Err("archive input is outside the task destination".into());
            }
        }
        let password_ref = task.as_ref().map_or(&params["password_ref"], |t| &t["password_ref"]);
        if !self.may_read_passwords(&json!({ "password_ref": password_ref })) {
            return forward("keychain_needs_python");
        }
        let saved = jobs.store.get_setting("archive_directory")?;
        let output = params["output_directory"].as_str().filter(|o| !o.is_empty()).or(saved.as_ref().and_then(Value::as_str)).unwrap_or("archives");
        let output = self.usable_folder(output)?;
        let new = NewJob {
            task_id, input: &input, output: &output, format: None, password_ref: password_ref.as_str(),
            key: hash(&format!("extract|{task_id}|{}|{}", input.display(), output.display())), files: &[],
            policy: params["policy"].as_object().map_or_else(|| json!({}), |p| json!(p)),
        };
        let (job, _) = jobs.add(&new)?;
        if job["state"] == "queued" && job["id"].as_str().is_some_and(|id| id.starts_with(RUST_JOB_PREFIX)) {
            jobs.start(&job, false);
        }
        Ok(Some(RouteDecision::Handled(told(job))))
    }

    /// Makes the folder. A path that is not a full one is meant below the app's data folder.
    fn usable_folder(&self, folder: &str) -> Result<PathBuf, String> {
        let folder = self.data_dir().join(folder.trim());
        std::fs::create_dir_all(&folder).map_err(|e| format!("{}: {e}", folder.display()))?;
        full(&folder)
    }

    fn retry(&self, jobs: &Jobs, job: &Value, params: &Value) -> Answer {
        let state = job["state"].as_str().unwrap_or_default();
        if !matches!(state, "failed" | "canceled" | "needs_user") {
            return Err(format!("archive job in state {state} cannot be retried"));
        }
        if job["operation"] != "extract" {
            return forward("engine_joins_parts");
        }
        let password_ref = params["password_ref"].as_str();
        if !self.may_read_passwords(job) || (password_ref.is_some() && !self.secrets.available()) {
            return forward("keychain_needs_python");
        }
        if let Some(reference) = password_ref {
            if self.secrets.resolve(reference)?.is_none_or(|p| p.is_empty()) {
                return Err("archive password reference is unavailable".into());
            }
        }
        let output = params["output_directory"].as_str().filter(|o| !o.is_empty()).map(|o| self.usable_folder(o)).transpose()?;
        let revision = params["expected_revision"].as_i64().or(job["revision"].as_i64()).unwrap_or(0);
        let queued = jobs.queue_again(job, password_ref, output.as_deref(), revision)?;
        jobs.start(&queued, params["remember_for_origin"] == true);
        Ok(Some(RouteDecision::Handled(told(queued))))
    }
}
