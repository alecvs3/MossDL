//! Empirical JSONL telemetry logger & headless 60 Hz benchmark runner for `mossdl-ui`.
//!
//! Writes structured JSONL records (actions, keystrokes, frame durations, RSS MB)
//! so UI responsiveness and interaction behavior can be analyzed empirically.

use std::collections::VecDeque;
use std::fs::{File, OpenOptions};
use std::io::{BufWriter, Write};
use std::path::{Path, PathBuf};
use std::time::{Instant, SystemTime, UNIX_EPOCH};

use mossdl_platform_shell::win_capture::sample_process_memory_mb;
use mossdl_ui_model::downloads::{compute_toolbar_buttons, DownloadItem};
use mossdl_ui_model::events::EngineEvent;
use mossdl_ui_model::shell::AppUiModel;
use serde::Serialize;
use serde_json::json;

const MAX_FRAME_SAMPLES: usize = 120;

#[derive(Debug, Clone, Serialize)]
pub struct TelemetryStats {
    pub frame_count: u64,
    pub last_frame_ms: f64,
    pub p50_frame_ms: f64,
    pub p95_frame_ms: f64,
    pub max_frame_ms: f64,
    pub rss_working_set_mb: f64,
    pub rss_private_mb: f64,
    pub last_action: String,
}

impl Default for TelemetryStats {
    fn default() -> Self {
        Self {
            frame_count: 0,
            last_frame_ms: 0.0,
            p50_frame_ms: 0.0,
            p95_frame_ms: 0.0,
            max_frame_ms: 0.0,
            rss_working_set_mb: 0.0,
            rss_private_mb: 0.0,
            last_action: "ready".into(),
        }
    }
}

pub struct UiTelemetry {
    log_path: PathBuf,
    writer: Option<BufWriter<File>>,
    frame_us: VecDeque<u64>,
    pub stats: TelemetryStats,
    last_rss_sample: Instant,
}

impl UiTelemetry {
    pub fn default_log_path() -> PathBuf {
        std::env::temp_dir().join("mossdl-ui-telemetry.jsonl")
    }

    pub fn new(path: Option<PathBuf>) -> Self {
        let log_path = path.unwrap_or_else(Self::default_log_path);
        let writer = OpenOptions::new()
            .create(true)
            .append(true)
            .open(&log_path)
            .ok()
            .map(BufWriter::new);
        let mut this = Self {
            log_path,
            writer,
            frame_us: VecDeque::with_capacity(MAX_FRAME_SAMPLES),
            stats: TelemetryStats::default(),
            last_rss_sample: Instant::now(),
        };
        this.refresh_rss();
        this
    }

    pub fn log_path(&self) -> &Path {
        &self.log_path
    }

    fn ts_ms() -> u128 {
        SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map(|d| d.as_millis())
            .unwrap_or(0)
    }

    fn emit(&mut self, value: serde_json::Value) {
        if let Some(ref mut w) = self.writer {
            if let Ok(line) = serde_json::to_string(&value) {
                let _ = writeln!(w, "{line}");
                let _ = w.flush();
            }
        }
    }

    pub fn refresh_rss(&mut self) {
        if let Some((ws, priv_mb)) = sample_process_memory_mb() {
            self.stats.rss_working_set_mb = ws;
            self.stats.rss_private_mb = priv_mb;
        }
        self.last_rss_sample = Instant::now();
    }

    pub fn record_startup(&mut self, theme: &str, rows: usize) {
        self.refresh_rss();
        let path_str = self.log_path.to_string_lossy().to_string();
        let ws = self.stats.rss_working_set_mb;
        let priv_mb = self.stats.rss_private_mb;
        self.emit(json!({
            "ts_ms": Self::ts_ms(),
            "event": "app_start",
            "theme": theme,
            "rows": rows,
            "rss_ws_mb": (ws * 100.0).round() / 100.0,
            "rss_priv_mb": (priv_mb * 100.0).round() / 100.0,
            "log_path": path_str,
        }));
    }

    pub fn record_key(
        &mut self,
        key: &str,
        ctrl: bool,
        shift: bool,
        alt: bool,
        matched: Option<&str>,
    ) {
        self.emit(json!({
            "ts_ms": Self::ts_ms(),
            "event": "key_down",
            "key": key,
            "ctrl": ctrl,
            "shift": shift,
            "alt": alt,
            "matched": matched,
        }));
    }

    pub fn record_action(
        &mut self,
        action_name: &str,
        detail: &str,
        changed: bool,
        effects: usize,
        selected: usize,
        focused: Option<&str>,
        zoom_percent: i32,
        theme: &str,
        elapsed_us: u64,
    ) {
        self.stats.last_action = format!("{detail} ({elapsed_us}us)");
        self.emit(json!({
            "ts_ms": Self::ts_ms(),
            "event": "action",
            "action": action_name,
            "detail": detail,
            "changed": changed,
            "effects": effects,
            "selected": selected,
            "focused": focused,
            "zoom_percent": zoom_percent,
            "theme": theme,
            "elapsed_us": elapsed_us,
        }));
    }

    pub fn record_render(&mut self, elapsed_us: u64, visible_rows: usize) {
        self.stats.frame_count += 1;
        if self.frame_us.len() == MAX_FRAME_SAMPLES {
            self.frame_us.pop_front();
        }
        self.frame_us.push_back(elapsed_us);

        let mut sorted: Vec<u64> = self.frame_us.iter().copied().collect();
        sorted.sort_unstable();
        let len = sorted.len();
        let p50 = sorted[len / 2] as f64 / 1000.0;
        let p95 = sorted[((len * 95) / 100).min(len - 1)] as f64 / 1000.0;
        let max = sorted[len - 1] as f64 / 1000.0;

        self.stats.last_frame_ms = elapsed_us as f64 / 1000.0;
        self.stats.p50_frame_ms = p50;
        self.stats.p95_frame_ms = p95;
        self.stats.max_frame_ms = max;

        if self.last_rss_sample.elapsed().as_secs() >= 2 {
            self.refresh_rss();
        }

        if self.stats.frame_count == 1 || self.stats.frame_count % 20 == 0 || elapsed_us >= 8_000 {
            let fc = self.stats.frame_count;
            let ws = self.stats.rss_working_set_mb;
            let priv_mb = self.stats.rss_private_mb;
            self.emit(json!({
                "ts_ms": Self::ts_ms(),
                "event": "render_sample",
                "frame": fc,
                "render_ms": (self.stats.last_frame_ms * 1000.0).round() / 1000.0,
                "p50_ms": (p50 * 1000.0).round() / 1000.0,
                "p95_ms": (p95 * 1000.0).round() / 1000.0,
                "max_ms": (max * 1000.0).round() / 1000.0,
                "rss_ws_mb": (ws * 100.0).round() / 100.0,
                "rss_priv_mb": (priv_mb * 100.0).round() / 100.0,
                "visible_rows": visible_rows,
            }));
        }
    }
}

#[derive(Debug, Clone, Serialize)]
pub struct BenchReport {
    pub rows: usize,
    pub ticks: usize,
    pub p50_ms: f64,
    pub p95_ms: f64,
    pub max_ms: f64,
    pub rss_ws_mb: f64,
    pub rss_priv_mb: f64,
}

/// Runs a deterministic 250-row x 120-tick 60 Hz UI-model benchmark for CI / empirical tracking.
pub fn run_headless_bench(rows: usize, ticks: usize) -> BenchReport {
    let mut model = AppUiModel::default();
    let mut items = Vec::with_capacity(rows);
    for i in 0..rows {
        items.push(DownloadItem {
            id: format!("bench-{i}"),
            name: format!("Archive-Dataset-{i:04}.tar.zst"),
            url: format!("https://cdn.example.test/dataset-{i:04}.tar.zst"),
            destination: format!("/downloads/Archive-Dataset-{i:04}.tar.zst"),
            state: if i % 5 == 0 { "paused" } else { "downloading" }.into(),
            size: 1_000_000_000,
            completed_bytes: ((i as u64) * 3_500_000) % 900_000_000,
            speed_bps: if i % 5 == 0 { 0.0 } else { 32_000_000.0 },
            revision: 1,
            stage: Some("downloading".into()),
            error: None,
            package_key: None,
            package_part_number: None,
            package_part_count: None,
            package_name: None,
            ..Default::default()
        });
    }
    model.set_downloads(items);

    let mut samples_us = Vec::with_capacity(ticks);
    for t in 0..ticks {
        let started = Instant::now();
        let events: Vec<EngineEvent> = (0..10)
            .map(|k| {
                let idx = (t * 10 + k) % rows;
                EngineEvent {
                    id: (t * 10 + k) as i64 + 1,
                    event_type: "TaskProgress".into(),
                    task_id: Some(format!("bench-{idx}")),
                    payload: json!({
                        "completed_bytes": ((t as u64 + 1) * 4_000_000) % 1_000_000_000,
                        "speed_bps": 41_500_000.0,
                        "revision": t as i64 + 2,
                    }),
                }
            })
            .collect();
        model.apply_events(&events);
        let (_rows, _order) = model.download_rows();
        let _btns = compute_toolbar_buttons(&model.downloads, &model.selection);
        samples_us.push(started.elapsed().as_micros() as u64);
    }
    samples_us.sort_unstable();
    let p50_ms = samples_us[samples_us.len() / 2] as f64 / 1000.0;
    let p95_ms = samples_us[((samples_us.len() * 95) / 100).min(samples_us.len() - 1)] as f64 / 1000.0;
    let max_ms = *samples_us.last().unwrap_or(&0) as f64 / 1000.0;
    let (rss_ws_mb, rss_priv_mb) = sample_process_memory_mb().unwrap_or((0.0, 0.0));

    BenchReport {
        rows,
        ticks,
        p50_ms: (p50_ms * 1000.0).round() / 1000.0,
        p95_ms: (p95_ms * 1000.0).round() / 1000.0,
        max_ms: (max_ms * 1000.0).round() / 1000.0,
        rss_ws_mb: (rss_ws_mb * 100.0).round() / 100.0,
        rss_priv_mb: (rss_priv_mb * 100.0).round() / 100.0,
    }
}
