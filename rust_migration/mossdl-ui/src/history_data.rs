//! What the History page knows: the engine's records, and how they are filtered and grouped.

use std::collections::{HashMap, HashSet};
use std::hash::{DefaultHasher, Hash, Hasher};

use gpui_kit::component::input::InputState;
use gpui_kit::*;
use mossdl_ui_model::packages::{self, File};
use mossdl_ui_model::selection::SelectionMachine;
use serde_json::{json, Map, Value};

use crate::file_kind::{kind_named, kind_of, Kind};
use crate::shell_view::MossdlAppView;

/// More than the current app asks for (2000); the list only draws what is on screen.
const LIMIT: usize = 5000;
/// The engine counts captchas and shortlinks for at most this many downloads at once.
const COUNT_BATCH: usize = 2000;

pub(crate) struct Entry {
    pub id: String,
    pub name: String,
    pub url: String,
    pub size: u64,
    pub status: &'static str,
    pub error: Option<String>,
    pub folder: String,
    /// Where the archive was unpacked, if it was.
    pub extracted: Option<String>,
    pub finished_at: Option<f64>,
    pub duration: Option<f64>,
    pub provider: String,
    pub kind: Kind,
    package_key: Option<String>,
    package_name: Option<String>,
    part: Option<i64>,
    pub recorded: bool,
    /// Revision of the download while it is still in the Downloads list.
    pub live: Option<i64>,
}

pub(crate) enum Row {
    Package { key: String, name: String, items: Vec<usize>, archive: bool },
    Item { ix: usize, nested: bool },
}

pub(crate) struct HistoryUi {
    pub filter: &'static str,
    pub sort: Option<(&'static str, bool)>,
    pub search: Option<Entity<InputState>>,
    pub query: String,
    pub entries: Vec<Entry>,
    pub rows: Vec<Row>,
    pub list: ListState,
    pub counts: Map<String, Value>,
    pub timelines: HashMap<String, Result<Value, String>>,
    pub expanded: HashSet<String>,
    pub open_packages: HashSet<String>,
    pub selection: SelectionMachine,
    pub menu: Option<(String, Point<Pixels>)>,
    pub error: Option<String>,
    pub loaded: bool,
    /// Files beside archive parts join their package.
    related: bool,
    records: Vec<Value>,
    loading: bool,
    again: bool,
    seen: u64,
    pub rem: Pixels,
}

impl Default for HistoryUi {
    fn default() -> Self {
        Self {
            filter: "all",
            sort: None,
            search: None,
            query: String::new(),
            entries: Vec::new(),
            rows: Vec::new(),
            list: ListState::new(0, ListAlignment::Top, px(300.0)),
            counts: Map::new(),
            timelines: HashMap::new(),
            expanded: HashSet::new(),
            open_packages: HashSet::new(),
            selection: SelectionMachine::default(),
            menu: None,
            error: None,
            loaded: false,
            related: true,
            records: Vec::new(),
            loading: false,
            again: false,
            seen: 0,
            rem: px(0.0),
        }
    }
}

fn status_of(task: &Value) -> Option<&'static str> {
    match task["state"].as_str()? {
        "completed" => Some("completed"),
        "failed" | "error" => Some("failed"),
        "canceled" | "cancelled" => Some("cancelled"),
        _ => None,
    }
}

fn entry(task: &Value, recorded: bool, live: bool) -> Option<Entry> {
    let text = |key: &str| task[key].as_str().filter(|s| !s.is_empty());
    let url = text("source_url").unwrap_or_default();
    let name = text("display_name").unwrap_or(url);
    let finished_at = task["finished_at"].as_f64().or(task["telemetry_updated_at"].as_f64()).filter(|at| *at > 0.0);
    let detail = &task["stage_detail"];
    let unpacked = task["state"] == "completed" && detail["source"] == "archive" && detail["operation"] == "extract";
    let provider = text("provider").unwrap_or_default();
    Some(Entry {
        id: text("id")?.into(),
        name: name.into(),
        url: url.into(),
        size: task["size"].as_u64().unwrap_or(0),
        status: status_of(task)?,
        error: text("error").map(Into::into),
        folder: text("folder_path").or(text("destination")).unwrap_or_default().into(),
        extracted: detail["output_directory"].as_str().filter(|dir| unpacked && !dir.is_empty()).map(Into::into),
        finished_at,
        duration: finished_at.zip(task["started_at"].as_f64()).map(|(end, start)| end - start).filter(|s| *s >= 0.0),
        provider: provider.into(),
        kind: text("category").map_or_else(|| kind_of(name, None), kind_named),
        package_key: text("package_key").map(Into::into),
        package_name: task["browser_context"]["package_name"].as_str().map(Into::into),
        part: task["package_part_number"].as_i64(),
        recorded,
        live: live.then(|| task["revision"].as_i64().unwrap_or(0)),
    })
}

impl HistoryUi {
    pub fn entry(&self, id: &str) -> Option<&Entry> {
        self.entries.iter().find(|e| e.id == id)
    }

    /// Ids in the order they are drawn, closed packages included.
    pub fn order(&self) -> Vec<String> {
        let mut order = Vec::new();
        for row in &self.rows {
            match row {
                Row::Package { items, .. } => order.extend(items.iter().map(|ix| self.entries[*ix].id.clone())),
                Row::Item { ix, nested: false } => order.push(self.entries[*ix].id.clone()),
                Row::Item { .. } => {}
            }
        }
        order
    }

    pub fn arrange(&mut self) {
        let query = self.query.trim().to_lowercase();
        let shown: Vec<usize> = (0..self.entries.len())
            .filter(|ix| {
                let e = &self.entries[*ix];
                (self.filter == "all" || e.status == self.filter) && e.name.to_lowercase().contains(&query)
            })
            .collect();
        let files: Vec<File> = shown
            .iter()
            .map(|ix| {
                let e = &self.entries[*ix];
                File {
                    name: &e.name,
                    url: &e.url,
                    provider: &e.provider,
                    folder: &e.folder,
                    key: e.package_key.as_deref(),
                    title: e.package_name.as_deref(),
                    number: e.part,
                }
            })
            .collect();
        let (mut packages, singles) = packages::group(&files, self.related);
        let mut singles: Vec<usize> = singles.into_iter().map(|at| shown[at]).collect();
        for package in &mut packages {
            for at in &mut package.items {
                *at = shown[*at];
            }
        }
        let cmp_entry = |a: &Entry, b: &Entry, key: &str| -> std::cmp::Ordering {
            match key {
                "name" => a.name.to_lowercase().cmp(&b.name.to_lowercase()),
                "size" => a.size.cmp(&b.size),
                "took" => a.duration.unwrap_or(0.0).total_cmp(&b.duration.unwrap_or(0.0)),
                "status" => a.status.cmp(b.status).then_with(|| a.name.to_lowercase().cmp(&b.name.to_lowercase())),
                "host" => a.url.to_lowercase().cmp(&b.url.to_lowercase()),
                "finished" => a.finished_at.unwrap_or(0.0).total_cmp(&b.finished_at.unwrap_or(0.0)),
                _ => std::cmp::Ordering::Equal,
            }
        };
        if let Some((key, desc)) = self.sort {
            packages.sort_by(|a, b| {
                let (items_a, items_b) = (&a.items, &b.items);
                let ord = match key {
                    "name" => a.name.to_lowercase().cmp(&b.name.to_lowercase()),
                    "size" => {
                        let sa: u64 = items_a.iter().map(|ix| self.entries[*ix].size).sum();
                        let sb: u64 = items_b.iter().map(|ix| self.entries[*ix].size).sum();
                        sa.cmp(&sb)
                    }
                    _ => cmp_entry(&self.entries[items_a[0]], &self.entries[items_b[0]], key),
                };
                if desc { ord.reverse() } else { ord }
            });
        }
        let mut rows = Vec::new();
        for packages::Package { key, name, archive, items } in packages {
            let open = self.open_packages.contains(&key);
            rows.push(Row::Package { key, name, items: items.clone(), archive });
            if open {
                rows.extend(items.into_iter().map(|ix| Row::Item { ix, nested: true }));
            }
        }
        if let Some((key, desc)) = self.sort {
            singles.sort_by(|&a, &b| {
                let ord = cmp_entry(&self.entries[a], &self.entries[b], key).then_with(|| a.cmp(&b));
                if desc { ord.reverse() } else { ord }
            });
        } else {
            singles.sort_unstable();
        }
        rows.extend(singles.into_iter().map(|ix| Row::Item { ix, nested: false }));
        self.rows = rows;
        let top = self.list.logical_scroll_top();
        self.list.reset(self.rows.len());
        self.list.scroll_to(top);
        let order = self.order();
        self.selection.prune(&order);
    }
}

impl MossdlAppView {
    /// Load when the page opens and again when a download finishes.
    pub(crate) fn sync_history(&mut self, opened: bool, cx: &mut Context<Self>) {
        if !self.live.connected() {
            if opened && !self.pages_ui.history.loaded {
                let sample = self.live.section("history").clone();
                let ui = &mut self.pages_ui.history;
                ui.loaded = true;
                ui.records = sample["history_list"].as_array().cloned().unwrap_or_default();
                ui.counts = sample["task_activity_counts"].as_object().cloned().unwrap_or_default();
                for (id, timeline) in sample["task_timeline"].as_object().into_iter().flatten() {
                    ui.timelines.insert(id.clone(), Ok(timeline.clone()));
                }
                self.rebuild_history();
            }
            return;
        }
        let seen = self.live.tasks.values().filter(|task| status_of(task).is_some()).fold(1, |sum: u64, task| {
            let mut hash = DefaultHasher::new();
            (task["id"].as_str(), task["state"].as_str(), task["revision"].as_i64()).hash(&mut hash);
            sum.wrapping_add(hash.finish())
        });
        if opened || seen != self.pages_ui.history.seen {
            self.pages_ui.history.seen = seen;
            self.rebuild_history();
            self.load_history(cx);
        }
    }

    pub(crate) fn load_history(&mut self, cx: &mut Context<Self>) {
        if std::mem::replace(&mut self.pages_ui.history.loading, true) {
            self.pages_ui.history.again = true;
            return;
        }
        self.call("history_list", json!({ "limit": LIMIT }), cx, |this, answer, cx| {
            let ui = &mut this.pages_ui.history;
            ui.loading = false;
            ui.loaded = true;
            match answer {
                Ok(Value::Array(records)) => {
                    ui.records = records;
                    ui.error = None;
                    this.rebuild_history();
                    this.load_activity_counts(cx);
                }
                Ok(other) => ui.error = Some(crate::i18n::fill("native.unexpectedAnswer", &[("value", &other.to_string())])),
                Err(error) => ui.error = Some(error),
            }
            if std::mem::take(&mut this.pages_ui.history.again) {
                this.load_history(cx);
            }
        });
    }

    fn load_activity_counts(&mut self, cx: &mut Context<Self>) {
        let ids: Vec<String> = self.pages_ui.history.entries.iter().map(|e| e.id.clone()).collect();
        if ids.is_empty() {
            return;
        }
        self.work(
            cx,
            move |engine| {
                let mut counts = Map::new();
                for batch in ids.chunks(COUNT_BATCH) {
                    if let Value::Object(part) = engine.request("task_activity_counts", json!({ "ids": batch }))? {
                        counts.extend(part);
                    }
                }
                Ok(counts)
            },
            |this, answer, _| match answer {
                Ok(counts) => this.pages_ui.history.counts = counts,
                // The column then shows "—"; the list itself is fine.
                Err(error) => eprintln!("[mossdl-ui] activity counts not loaded: {error}"),
            },
        );
    }

    /// Records, with the fresher download for those still in the Downloads list.
    fn rebuild_history(&mut self) {
        let tasks = &self.live.tasks;
        let ui = &mut self.pages_ui.history;
        ui.related = self.model.settings.get_bool("general", "packageSubfolder").unwrap_or(true);
        let mut recorded = HashSet::new();
        let mut entries = Vec::with_capacity(ui.records.len());
        for record in &ui.records {
            let id = record["id"].as_str().unwrap_or_default();
            recorded.insert(id);
            let task = tasks.get(id);
            // Running again: it belongs to Downloads until it finishes.
            entries.extend(entry(task.unwrap_or(record), true, task.is_some()));
        }
        // Failed native downloads get no record. A completed one always does, so one without was cleared.
        let missing = tasks.iter().filter(|(id, task)| !recorded.contains(id.as_str()) && task["state"] != "completed");
        entries.extend(missing.filter_map(|(_, task)| entry(task, false, true)));
        entries.sort_by(|a, b| {
            b.finished_at.unwrap_or(0.0).total_cmp(&a.finished_at.unwrap_or(0.0)).then_with(|| a.id.cmp(&b.id))
        });
        ui.entries = entries;
        ui.arrange();
    }
}
