//! Downloads view-model: buckets, multi-part package grouping, persistent
//! expansion across bucket moves, sorting, filtering, and GlobalToolbar state.

use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::collections::{BTreeMap, HashSet};

use crate::packages::{self, File};
use crate::selection::SelectionMachine;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum TransferAction {
    Pause,
    Resume,
    Stop,
    Restart,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum SortColumn {
    Name,
    Status,
    Host,
    Speed,
    Eta,
    Progress,
    Size,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum SortDir {
    Asc,
    Desc,
}

#[derive(Debug, Clone, Default, Serialize, Deserialize, PartialEq)]
pub struct DownloadItem {
    pub id: String,
    pub name: String,
    pub url: String,
    pub destination: String,
    pub state: String,
    pub size: u64,
    pub completed_bytes: u64,
    pub speed_bps: f64,
    pub revision: i64,
    pub stage: Option<String>,
    pub error: Option<String>,
    pub package_key: Option<String>,
    pub package_part_number: Option<i64>,
    pub package_part_count: Option<i64>,
    /// The package's own title, such as an album's.
    #[serde(default)]
    pub package_name: Option<String>,
    /// Which provider resolves the link, as the engine names it.
    #[serde(default)]
    pub provider: Option<String>,
    #[serde(default)]
    pub eta_seconds: Option<f64>,
    /// Unix seconds.
    #[serde(default)]
    pub created_at: Option<f64>,
}

impl DownloadItem {
    /// Read one task as the engine sends it in `ui_snapshot.tasks`. `None` without an id.
    pub fn from_task(task: &Value) -> Option<Self> {
        let text = |key: &str| task[key].as_str().filter(|s| !s.is_empty()).map(String::from);
        let url = text("source_url").unwrap_or_default();
        let state = text("state").unwrap_or_else(|| "queued".into());
        let running = matches!(state.as_str(), "downloading" | "verifying" | "postprocessing");
        Some(Self {
            id: text("id")?,
            name: text("display_name").unwrap_or_else(|| name_from_url(&url)),
            destination: text("folder_path").or_else(|| text("destination")).unwrap_or_default(),
            url,
            size: task["size"].as_u64().unwrap_or(0),
            completed_bytes: task["completed_bytes"].as_u64().unwrap_or(0),
            // A stopped task can keep the last speed it had.
            speed_bps: if running { task["speed_bytes_per_second"].as_f64().unwrap_or(0.0) } else { 0.0 },
            eta_seconds: if running { task["eta_seconds"].as_f64() } else { None },
            state,
            revision: task["revision"].as_i64().unwrap_or(0),
            stage: text("stage"),
            error: text("error"),
            package_key: text("package_key"),
            package_part_number: task["package_part_number"].as_i64(),
            package_part_count: task["package_part_count"].as_i64(),
            package_name: task["browser_context"]["package_name"].as_str().map(str::trim).filter(|s| !s.is_empty()).map(String::from),
            provider: text("provider"),
            created_at: task["created_at"].as_f64(),
        })
    }

    fn as_file(&self) -> File<'_> {
        File {
            name: &self.name,
            url: &self.url,
            provider: self.provider.as_deref().unwrap_or_default(),
            folder: &self.destination,
            key: self.package_key.as_deref(),
            title: self.package_name.as_deref(),
            number: self.package_part_number,
        }
    }

    pub fn normalized_status(&self) -> &str {
        match self.state.as_str() {
            "error" => "failed",
            "cancelled" => "canceled",
            other => other,
        }
    }

    pub fn bucket_order(&self) -> u8 {
        match self.stage.as_deref() {
            // The file arrived, but it is no use until it is unpacked.
            Some("archive_needs_user") => bucket_of("needs_user"),
            Some("archive_failed") => bucket_of("failed"),
            // It is paused only while its files are on their way, so it keeps its place in the list.
            Some("moving") if self.normalized_status() == "paused" => bucket_of("downloading"),
            _ => bucket_of(self.normalized_status()),
        }
    }

    /// 0 to 100 with its fractions, for bars: a large file would otherwise move them in steps.
    pub fn progress(&self) -> f32 {
        if self.size == 0 {
            return self.percent() as f32;
        }
        (self.completed_bytes as f64 / self.size as f64 * 100.0).min(100.0) as f32
    }

    pub fn percent(&self) -> u8 {
        if self.size == 0 {
            if self.normalized_status() == "completed" { 100 } else { 0 }
        } else {
            ((self.completed_bytes.saturating_mul(100)) / self.size).min(100) as u8
        }
    }
}

/// The group a state is listed under: 0 transferring, 1 needs you, 2 waiting, 3 completed, 4 failed.
pub fn bucket_of(status: &str) -> u8 {
    match status {
        "downloading" | "resolving" | "preflight" | "verifying" | "postprocessing" => 0,
        "needs_user" => 1,
        "queued" | "pending_probe" | "paused" | "retrying" => 2,
        "completed" => 3,
        "failed" | "canceled" => 4,
        _ => 5,
    }
}

/// The state that speaks for a whole package, as `aggregatePackageStatus` in `src/figma/types.ts`:
/// one working part makes it busy, and a failed part is never hidden behind finished ones.
pub fn package_status(parts: &[&DownloadItem]) -> &'static str {
    let any = |wanted: &[&str]| parts.iter().any(|p| wanted.contains(&p.normalized_status()));
    let stage = |wanted: &str| parts.iter().any(|p| p.stage.as_deref() == Some(wanted));
    if any(&["downloading", "resolving", "preflight", "verifying", "postprocessing", "retrying"]) {
        "downloading"
    } else if stage("archive_needs_user") || any(&["needs_user"]) {
        "needs_user"
    } else if stage("archive_failed") {
        "failed"
    } else if !parts.is_empty() && parts.iter().all(|p| p.normalized_status() == "completed") {
        "completed"
    } else if any(&["paused"]) {
        "paused"
    } else if any(&["failed", "canceled"]) {
        "failed"
    } else {
        "queued"
    }
}

fn name_from_url(url: &str) -> String {
    let path = url.split(['?', '#']).next().unwrap_or(url).trim_end_matches('/');
    path.rsplit('/').next().filter(|name| !name.is_empty()).unwrap_or(url).to_string()
}

/// Mirrors `src/figma/commands.ts::canPerformTransferAction`.
pub fn can_perform_transfer_action(status: &str, action: TransferAction) -> bool {
    let norm = match status {
        "error" => "failed",
        "cancelled" => "canceled",
        other => other,
    };
    match action {
        TransferAction::Pause => matches!(norm, "resolving" | "preflight" | "downloading" | "queued" | "retrying"),
        TransferAction::Resume => matches!(norm, "paused" | "failed" | "needs_user"),
        TransferAction::Stop => matches!(norm, "resolving" | "preflight" | "downloading" | "queued" | "retrying" | "paused"),
        TransferAction::Restart => matches!(norm, "failed" | "canceled"),
    }
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct CanonicalTaskRow {
    pub name: String,
    pub status: String,
    pub selected: bool,
    pub is_package: bool,
    pub expanded: bool,
    pub progress_text: String,
    /// The task this row acts on; `None` for a package. Names are not unique, so never look a row up by name.
    #[serde(skip)]
    pub task_id: Option<String>,
    /// Set for a package row and for the parts inside it.
    #[serde(skip)]
    pub package_key: Option<String>,
    /// Positions of a package row's parts in the list of downloads.
    #[serde(skip)]
    pub parts: Vec<usize>,
}

/// Computes `GlobalToolbar` enabled/disabled button matrix (`variant -> bool`).
pub fn compute_toolbar_buttons(
    items: &[DownloadItem],
    selection: &SelectionMachine,
) -> BTreeMap<String, bool> {
    let all_ids: Vec<String> = items.iter().map(|i| i.id.clone()).collect();
    let target_ids = selection.resolve_target_ids(&all_ids);
    let target_set: HashSet<&str> = target_ids.iter().map(String::as_str).collect();
    let selected: Vec<&DownloadItem> = items.iter().filter(|i| target_set.contains(i.id.as_str())).collect();
    let scope: Vec<&DownloadItem> = if !selected.is_empty() {
        selected.clone()
    } else {
        items.iter().collect()
    };

    let resumable = scope.iter().any(|d| can_perform_transfer_action(d.normalized_status(), TransferAction::Resume));
    let pausable = scope.iter().any(|d| can_perform_transfer_action(d.normalized_status(), TransferAction::Pause));
    let stoppable = scope.iter().any(|d| can_perform_transfer_action(d.normalized_status(), TransferAction::Stop));
    let has_failed = scope.iter().any(|d| d.normalized_status() == "failed");
    let has_completed = items.iter().any(|d| d.normalized_status() == "completed");
    let has_folder = selected.iter().copied().chain(items.iter()).any(|d| !d.destination.is_empty());

    let mut map = BTreeMap::new();
    map.insert("resume".into(), resumable);
    map.insert("pause".into(), pausable);
    map.insert("stop".into(), stoppable);
    map.insert("retry".into(), has_failed);
    map.insert("dedupe".into(), items.len() >= 2);
    map.insert("clear".into(), has_completed);
    map.insert("folder".into(), has_folder);
    map.insert("delete".into(), !target_ids.is_empty());
    map.insert("copy".into(), !selected.is_empty());
    map.insert("add-url".into(), true);
    map
}

/// Build visual rows honoring search filter, bucket grouping, sort, and
/// `expanded` package keys (so a package stays open across bucket moves!).
pub fn project_visible_rows(
    items: &[DownloadItem],
    selection: &SelectionMachine,
    expanded: impl Fn(&str) -> bool,
    search_query: &str,
    sort: Option<(SortColumn, SortDir)>,
    group_related: bool,
) -> (Vec<CanonicalTaskRow>, Vec<String>) {
    let q = search_query.trim().to_lowercase();
    let sel_set: HashSet<&str> = selection.selected_ids.iter().map(String::as_str).collect();

    let shown: Vec<usize> = (0..items.len())
        .filter(|at| q.is_empty() || items[*at].name.to_lowercase().contains(&q) || items[*at].url.to_lowercase().contains(&q))
        .collect();
    let files: Vec<File> = shown.iter().map(|at| items[*at].as_file()).collect();
    let (packages, singles) = packages::group(&files, group_related);

    // Group entries with bucket key + original index so `sort == None` preserves exact insertion order!
    enum Entry<'a> {
        Single(&'a DownloadItem),
        Package(packages::Package, Vec<&'a DownloadItem>),
    }
    struct SortKey {
        bucket: u8,
        idx: usize,
        name: String,
        status: String,
        host: String,
        speed: f64,
        eta: f64,
        progress: f64,
        size: u64,
    }
    fn host_of(url: &str) -> String {
        url.split("://")
            .nth(1)
            .unwrap_or(url)
            .split('/')
            .next()
            .unwrap_or("")
            .to_lowercase()
    }
    fn eta_of(size: u64, done: u64, speed: f64, explicit: Option<f64>) -> f64 {
        if let Some(secs) = explicit.filter(|s| s.is_finite() && *s >= 0.0) {
            return secs;
        }
        if speed > 1.0 && size > done {
            (size - done) as f64 / speed
        } else {
            f64::INFINITY
        }
    }
    let mut entries: Vec<(SortKey, Entry<'_>)> = Vec::new();
    for (idx, s) in singles.into_iter().map(|at| &items[shown[at]]).enumerate() {
        let progress = if s.size > 0 { (s.completed_bytes as f64 / s.size as f64).min(1.0) } else if s.normalized_status() == "completed" { 1.0 } else { 0.0 };
        let key = SortKey {
            bucket: s.bucket_order(),
            idx,
            name: s.name.to_lowercase(),
            status: s.normalized_status().to_string(),
            host: host_of(&s.url),
            speed: s.speed_bps,
            eta: eta_of(s.size, s.completed_bytes, s.speed_bps, s.eta_seconds),
            progress,
            size: s.size,
        };
        entries.push((key, Entry::Single(s)));
    }
    let base_idx = entries.len();
    for (pidx, mut package) in packages.into_iter().enumerate() {
        for at in &mut package.items {
            *at = shown[*at];
        }
        let parts: Vec<&DownloadItem> = package.items.iter().map(|at| &items[*at]).collect();
        let status = package_status(&parts);
        let bucket = bucket_of(status);
        let total_size: u64 = parts.iter().map(|p| p.size).sum();
        let total_done: u64 = parts.iter().map(|p| p.completed_bytes).sum();
        let total_speed: f64 = parts.iter().map(|p| p.speed_bps).sum();
        let progress = if total_size > 0 { (total_done as f64 / total_size as f64).min(1.0) } else if status == "completed" { 1.0 } else { 0.0 };
        let host = parts.first().map(|p| host_of(&p.url)).unwrap_or_default();
        let key = SortKey {
            bucket,
            idx: base_idx + pidx,
            name: package.name.to_lowercase(),
            status: status.to_string(),
            host,
            speed: total_speed,
            eta: eta_of(total_size, total_done, total_speed, None),
            progress,
            size: total_size,
        };
        entries.push((key, Entry::Package(package, parts)));
    }

    entries.sort_by(|(a, _), (b, _)| {
        a.bucket.cmp(&b.bucket).then_with(|| match sort {
            None => a.idx.cmp(&b.idx),
            Some((SortColumn::Name, SortDir::Asc)) => a.name.cmp(&b.name),
            Some((SortColumn::Name, SortDir::Desc)) => b.name.cmp(&a.name),
            Some((SortColumn::Status, SortDir::Asc)) => a.status.cmp(&b.status).then_with(|| a.name.cmp(&b.name)),
            Some((SortColumn::Status, SortDir::Desc)) => b.status.cmp(&a.status).then_with(|| a.name.cmp(&b.name)),
            Some((SortColumn::Host, SortDir::Asc)) => a.host.cmp(&b.host).then_with(|| a.name.cmp(&b.name)),
            Some((SortColumn::Host, SortDir::Desc)) => b.host.cmp(&a.host).then_with(|| a.name.cmp(&b.name)),
            Some((SortColumn::Speed, SortDir::Asc)) => a.speed.total_cmp(&b.speed),
            Some((SortColumn::Speed, SortDir::Desc)) => b.speed.total_cmp(&a.speed),
            Some((SortColumn::Eta, SortDir::Asc)) => a.eta.total_cmp(&b.eta),
            Some((SortColumn::Eta, SortDir::Desc)) => b.eta.total_cmp(&a.eta),
            Some((SortColumn::Progress, SortDir::Asc)) => a.progress.total_cmp(&b.progress),
            Some((SortColumn::Progress, SortDir::Desc)) => b.progress.total_cmp(&a.progress),
            Some((SortColumn::Size, SortDir::Asc)) => a.size.cmp(&b.size),
            Some((SortColumn::Size, SortDir::Desc)) => b.size.cmp(&a.size),
        })
    });

    let mut rows = Vec::new();
    let mut visual_order = Vec::new();
    for (_, entry) in entries {
        match entry {
            Entry::Single(d) => {
                visual_order.push(d.id.clone());
                rows.push(CanonicalTaskRow {
                    name: d.name.clone(),
                    status: String::new(),
                    selected: sel_set.contains(d.id.as_str()),
                    is_package: false,
                    expanded: false,
                    progress_text: format!("{}%", d.percent()),
                    task_id: Some(d.id.clone()),
                    package_key: None,
                    parts: Vec::new(),
                });
            }
            Entry::Package(package, parts) => {
                let pk = package.key;
                let expanded = expanded(&pk);
                let all_sel = !parts.is_empty() && parts.iter().all(|p| sel_set.contains(p.id.as_str()));
                rows.push(CanonicalTaskRow {
                    name: format!("{} ({} parts)", package.name, parts.len()),
                    status: String::new(),
                    selected: all_sel,
                    is_package: true,
                    expanded,
                    progress_text: String::new(),
                    task_id: None,
                    package_key: Some(pk.clone()),
                    parts: package.items,
                });
                if expanded {
                    for p in parts {
                        visual_order.push(p.id.clone());
                        rows.push(CanonicalTaskRow {
                            name: p.name.clone(),
                            status: String::new(),
                            selected: sel_set.contains(p.id.as_str()),
                            is_package: false,
                            expanded: false,
                            progress_text: format!("{}%", p.percent()),
                            task_id: Some(p.id.clone()),
                            package_key: Some(pk.clone()),
                            parts: Vec::new(),
                        });
                    }
                }
            }
        }
    }

    (rows, visual_order)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_failed_part_is_not_hidden_by_finished_ones() {
        let part = |state: &str| DownloadItem { state: state.into(), ..Default::default() };
        let status = |states: &[&str]| {
            let parts: Vec<DownloadItem> = states.iter().map(|s| part(s)).collect();
            package_status(&parts.iter().collect::<Vec<_>>())
        };
        assert_eq!(status(&["completed", "failed"]), "failed");
        assert_eq!(status(&["failed", "downloading"]), "downloading");
        assert_eq!(status(&["completed", "needs_user"]), "needs_user");
        assert_eq!(status(&["completed", "completed"]), "completed");
        assert_eq!(status(&["queued", "completed"]), "queued");
    }
}
