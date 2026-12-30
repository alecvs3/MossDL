//! Sending Explore rows to Downloads, each through the engine path that owns it: pasted links via
//! the link grabber, browser captures via capture import, everything else via `add_task`.

use std::collections::VecDeque;
use std::sync::Arc;

use gpui_kit::*;
use serde_json::{json, Map, Value};

use crate::explore_elements::{is_package, part_rows};
use crate::explore_node::*;
use crate::explore_requests::*;
use crate::i18n::{fill, t};
use crate::live::EngineApi;
use crate::shell_view::MossdlAppView;

#[derive(Clone, Copy, Default)]
pub struct How {
    pub pick_folder: bool,
    /// Also add links whose file is not known yet.
    pub links_too: bool,
}

/// A button that was followed on the way, so the list can show where it led.
struct Step {
    node: Arc<Node>,
    plan: FollowPlan,
    answer: Result<Value, String>,
}

#[derive(Default)]
struct Report {
    added: usize,
    again: Vec<String>,
    failed: Vec<String>,
    notes: Vec<String>,
    steps: Vec<Step>,
}

struct Job {
    nodes: VecDeque<Arc<Node>>,
    crawls: Vec<Crawl>,
    folder: Option<String>,
    archive: ArchiveSettings,
    auth: Option<Value>,
    /// Ids for follow requests, handed out before the job runs so their progress can be shown.
    requests: Vec<(String, String)>,
}

impl Job {
    fn run(mut self, engine: &dyn EngineApi) -> Result<Report, String> {
        let mut report = Report::default();
        let entries: Vec<String> = self.nodes.iter().filter_map(|n| match &n.origin {
            Origin::Entry { id } => Some(id.clone()),
            _ => None,
        }).collect();
        if !entries.is_empty() {
            let mut params = Map::from_iter([("ids".to_string(), json!(entries))]);
            if let Some(folder) = &self.folder {
                params.insert("destination".into(), json!(folder));
            }
            match engine.request("linkgrabber_enqueue", Value::Object(params)) {
                Ok(tasks) => report.added += tasks.as_array().map_or(entries.len(), Vec::len),
                Err(error) => report.failed.push(error),
            }
            self.nodes.retain(|n| !matches!(n.origin, Origin::Entry { .. }));
        }
        if self.nodes.is_empty() {
            return Ok(report);
        }
        let folder = match &self.folder {
            Some(folder) => folder.clone(),
            None => {
                let answer = engine.request("get_download_directory", json!({}))?;
                answer["path"].as_str().ok_or_else(|| t("native.noDownloadFolder"))?.to_string()
            }
        };
        while let Some(n) = self.nodes.pop_front() {
            if let Err(error) = self.add(engine, &n, &folder, &mut report) {
                report.failed.push(error);
            }
        }
        Ok(report)
    }

    fn add(&mut self, engine: &dyn EngineApi, n: &Arc<Node>, folder: &str, report: &mut Report) -> Result<(), String> {
        if let Origin::Capture { batch, candidate, index } = &n.origin {
            let mut params = json!({ "idempotency_key": new_id(), "batch_id": batch, "candidate_index": index, "destination": folder, "queue_id": "default" });
            if !candidate.candidate_id.is_empty() {
                params["candidate_id"] = json!(candidate.candidate_id);
            }
            let answer = engine.request("capture_import", params)?;
            if answer["status"] == "duplicate" { report.again.push(n.label.clone()) } else { report.added += 1 }
            return Ok(());
        }
        let resolved = n.children.iter().any(|c| c.id.ends_with("/final"));
        let mut reached = None;
        if n.is(NodeType::Button) && !resolved && n.element().is_some() {
            match self.follow(engine, n, report)? {
                Some(found) => reached = Some(found),
                None => return Ok(()),
            }
        }
        let crawl = match &n.origin {
            Origin::Matrix { crawl, .. } => self.crawls.iter().find(|c| c.id == *crawl),
            _ => None,
        };
        let task = engine.request("add_task", add_params(n, crawl, reached.as_ref(), folder, self.archive, false))?;
        if task["duplicate"].as_bool() == Some(true) || task["duplicate"].is_object() {
            report.again.push(n.label.clone());
            return Ok(());
        }
        engine.request("download_task", json!({ "id": task["id"] }))?;
        report.added += 1;
        Ok(())
    }

    /// Where a button leads. None when it led to nothing to add here; the list says why.
    fn follow(&mut self, engine: &dyn EngineApi, n: &Arc<Node>, report: &mut Report) -> Result<Option<Reached>, String> {
        let request = self.requests.iter().find(|(row, _)| *row == n.id).map_or_else(new_id, |(_, id)| id.clone());
        let Follow::Ask(plan) = plan_follow(n, &self.crawls, false, self.auth.as_ref(), false, &request) else {
            return Err(fill("native.noAddress", &[("name", &n.label)]));
        };
        let answer = engine.request(plan.method, plan.params.clone());
        report.steps.push(Step { node: n.clone(), plan: plan.clone(), answer: answer.clone() });
        let Ok(result) = answer.and_then(|a| serde_json::from_value::<Followed>(a).map_err(|e| e.to_string())) else { return Ok(None) };
        if outcome(&plan, &result) != Outcome::Found {
            return Ok(None);
        }
        if !result.parts.is_empty() {
            if let (true, Origin::Matrix { element, crawl }) = (is_package(&result.parts), &n.origin) {
                self.nodes.extend(part_rows(&n.id, &element.found_on, crawl, &result.parts, n.score));
            } else {
                report.notes.push(fill("native.leadsToLinks", &[("name", &n.label), ("count", &result.parts.len().to_string())]));
            }
            return Ok(None);
        }
        let url = if result.direct_url.is_empty() { result.final_url } else { result.direct_url };
        let last = result.hops.last().map(|h| h.input_url.clone()).filter(|u| !u.is_empty());
        let referrer = last.unwrap_or(if plan.via_browser { plan.started_on } else { String::new() });
        Ok(Some(Reached { url, filename: result.filename, referrer }))
    }
}

impl MossdlAppView {
    pub(crate) fn explore_download(&mut self, nodes: Vec<Arc<Node>>, how: How, cx: &mut Context<Self>) {
        let wanted: Vec<Arc<Node>> = nodes.into_iter().filter(|n| n.is_downloadable() || (how.links_too && n.is_follow_target())).collect();
        if wanted.is_empty() {
            return;
        }
        if !how.pick_folder {
            return self.explore_send(wanted, None, cx);
        }
        let current = self.model.settings.get_str("general", "savePath").filter(|p| !p.is_empty()).map(Into::into);
        self.work(
            cx,
            move |_| Ok(crate::folder_picker::pick_directory(current)),
            move |this, answer, cx| match answer {
                Ok(Some(folder)) => this.explore_send(wanted, Some(folder.to_string_lossy().into_owned()), cx),
                Ok(None) => {}
                Err(error) => this.push_toast(error),
            },
        );
    }

    fn explore_send(&mut self, mut nodes: Vec<Arc<Node>>, folder: Option<String>, cx: &mut Context<Self>) {
        // Part 1 goes first: the engine lets it lead the package.
        nodes.sort_by_key(|n| n.element().and_then(|e| e.multipart_part).unwrap_or(u32::MAX));
        let archive = self.archive_settings();
        let single = (nodes.len() == 1).then(|| nodes[0].label.clone());
        let mut requests = Vec::new();
        let connected = self.live.connected();
        for n in nodes.iter().filter(|n| connected && n.is(NodeType::Button) && n.children.is_empty()) {
            let request = new_id();
            self.explore_started(&request, &n.id, cx);
            self.explore_ui.facts.following.insert(n.id.clone());
            requests.push((n.id.clone(), request));
        }
        let job = Job { nodes: nodes.into(), crawls: self.explore_ui.facts.crawls.clone(), folder, archive, auth: self.explore_ui.auth.payload(), requests: requests.clone() };
        self.work(
            cx,
            move |engine| job.run(engine),
            move |this, answer, cx| {
                for (row, request) in requests {
                    this.explore_ended(&request);
                    this.explore_ui.facts.following.remove(&row);
                }
                this.explore_ui.tree_changed();
                match answer {
                    Ok(report) => this.explore_sent(report, single, cx),
                    Err(error) => this.push_toast(error),
                }
                this.refresh(cx);
            },
        );
    }

    fn explore_sent(&mut self, report: Report, single: Option<String>, cx: &mut Context<Self>) {
        for step in report.steps {
            self.settle_follow(&step.node, &step.plan, step.answer, None, false, cx);
        }
        let mut said = Vec::new();
        if report.added > 0 {
            let what = single.filter(|_| report.added == 1).map_or_else(|| plural(report.added, "file"), |name| format!("“{name}”"));
            said.push(fill("native.addedToDownloads", &[("what", &what)]));
        }
        match report.again.as_slice() {
            [] => {}
            [one] => said.push(fill("shellExt.dupAlready", &[("name", one)])),
            more => said.push(fill("shellExt.dupAlready", &[("name", &plural(more.len(), "file"))])),
        }
        said.extend(report.notes);
        if let Some(first) = report.failed.first() {
            said.push(format!("{}: {} · {first}", t("downloads.status.failed"), report.failed.len()));
        }
        if !said.is_empty() {
            self.push_toast(said.join(". "));
        }
    }
}
