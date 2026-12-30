//! Real offscreen D3D11 GPUI frame-draw benchmark and release `.exe` smoke check (`--bench-draw`).
//!
//! Unlike `--bench` (which only times `AppUiModel`), this opens an offscreen GPUI window, renders
//! every page, exercises compressed `flate2` locales and `icons::Assets`, and measures real GPUI
//! layout + paint + present frame times over 60 live 250-row updates.

use std::time::Instant;

use gpui_kit::*;
use mossdl_platform_shell::win_capture::sample_process_memory_mb;
use mossdl_ui_model::downloads::DownloadItem;
use mossdl_ui_model::events::EngineEvent;
use mossdl_ui_model::shell::AppUiModel;
use serde::Serialize;
use serde_json::json;

use crate::i18n::{tr, use_language};
use crate::icons::{ic, Assets};
use crate::offscreen::{place_out_of_sight, starts_shown};
use crate::seed::demo_model;
use crate::shell_view::MossdlAppView;
use crate::theme::sync_gpui_theme;

const PAGES: &[&str] = &["downloads", "explore", "captchas", "connections", "history", "settings"];
const DRAW_FRAMES: usize = 60;

#[derive(Debug, Serialize)]
pub struct DrawBenchReport {
    pub rows: usize,
    pub draw_frames: usize,
    pub smoke_ok: bool,
    pub pages_rendered: usize,
    pub languages_checked: usize,
    pub icons_ok: bool,
    pub render_p50_ms: f64,
    pub render_p95_ms: f64,
    pub render_max_ms: f64,
    pub frame_p50_ms: f64,
    pub frame_p95_ms: f64,
    pub frame_max_ms: f64,
    pub rss_ws_mb: f64,
    pub rss_priv_mb: f64,
}

fn bench_items(rows: usize) -> Vec<DownloadItem> {
    (0..rows)
        .map(|i| DownloadItem {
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
            ..Default::default()
        })
        .collect()
}

fn check_icons() -> bool {
    let required = [
        "moss/logo.png",
        ic::DOWNLOAD,
        ic::SEARCH,
        "icons/close.svg",
        "icons/eye.svg",
        "icons/eye-off.svg",
        "moss/vpn/mullvad.png",
    ];
    required.iter().all(|path| matches!(Assets.load(path), Ok(Some(bytes)) if !bytes.is_empty()))
}

fn check_locales() -> usize {
    use_language("en");
    let en = tr("nav.settings").to_string();
    let mut checked = 1usize;
    for code in ["de", "ja", "ar"] {
        use_language(code);
        let text = tr("nav.settings").to_string();
        if !text.is_empty() && text != en {
            checked += 1;
        }
    }
    use_language("en");
    checked
}

fn round3(v: f64) -> f64 {
    (v * 1000.0).round() / 1000.0
}

fn round2(v: f64) -> f64 {
    (v * 100.0).round() / 100.0
}

struct BenchDriver {
    view: Entity<MossdlAppView>,
    rows: usize,
    step: usize,
    last_tick: Option<Instant>,
    frame_us: Vec<u64>,
    icons_ok: bool,
    languages_checked: usize,
}

impl BenchDriver {
    fn schedule_next(self, window: &mut Window) {
        window.on_next_frame(move |window, cx| {
            self.on_frame(window, cx);
        });
    }

    fn on_frame(mut self, window: &mut Window, cx: &mut App) {
        let now = Instant::now();
        // Phase A: smoke-render every page, then return to Downloads with 250 rows.
        if self.step < PAGES.len() {
            let page = PAGES[self.step];
            self.view.update(cx, |v, cx| {
                v.model.active_page = page.to_string();
                cx.notify();
            });
            self.step += 1;
            self.schedule_next(window);
            return;
        }
        if self.step == PAGES.len() {
            let items = bench_items(self.rows);
            self.view.update(cx, |v, cx| {
                v.model.active_page = "downloads".into();
                v.model.set_downloads(items);
                cx.notify();
            });
            self.step += 1;
            self.last_tick = Some(Instant::now());
            self.schedule_next(window);
            return;
        }

        // Phase B: real GPUI draw loop over DRAW_FRAMES live progress ticks.
        let frame_idx = self.step - (PAGES.len() + 1);
        if let Some(prev) = self.last_tick {
            if frame_idx > 0 {
                self.frame_us.push(now.duration_since(prev).as_micros() as u64);
            }
        }
        self.last_tick = Some(now);

        if frame_idx < DRAW_FRAMES {
            let rows = self.rows;
            let events: Vec<EngineEvent> = (0..10)
                .map(|k| {
                    let idx = (frame_idx * 10 + k) % rows;
                    EngineEvent {
                        id: (frame_idx * 10 + k) as i64 + 1,
                        event_type: "TaskProgress".into(),
                        task_id: Some(format!("bench-{idx}")),
                        payload: json!({
                            "completed_bytes": ((frame_idx as u64 + 1) * 4_000_000) % 1_000_000_000,
                            "speed_bps": 41_500_000.0,
                            "revision": frame_idx as i64 + 2,
                        }),
                    }
                })
                .collect();
            self.view.update(cx, |v, cx| {
                v.model.apply_events(&events);
                cx.notify();
            });
            self.step += 1;
            self.schedule_next(window);
            return;
        }

        // Done: print structured report and quit cleanly.
        self.frame_us.sort_unstable();
        let flen = self.frame_us.len().max(1);
        let f_p50 = *self.frame_us.get(flen / 2).unwrap_or(&0) as f64 / 1000.0;
        let f_p95 = *self.frame_us.get(((flen * 95) / 100).min(flen - 1)).unwrap_or(&0) as f64 / 1000.0;
        let f_max = *self.frame_us.last().unwrap_or(&0) as f64 / 1000.0;

        let stats = self.view.read(cx).telemetry.stats.clone();
        let (rss_ws_mb, rss_priv_mb) = sample_process_memory_mb().unwrap_or((0.0, 0.0));
        let report = DrawBenchReport {
            rows: self.rows,
            draw_frames: self.frame_us.len(),
            smoke_ok: self.icons_ok && self.languages_checked >= 4 && self.frame_us.len() >= DRAW_FRAMES - 1,
            pages_rendered: PAGES.len(),
            languages_checked: self.languages_checked,
            icons_ok: self.icons_ok,
            render_p50_ms: round3(stats.p50_frame_ms),
            render_p95_ms: round3(stats.p95_frame_ms),
            render_max_ms: round3(stats.max_frame_ms),
            frame_p50_ms: round3(f_p50),
            frame_p95_ms: round3(f_p95),
            frame_max_ms: round3(f_max),
            rss_ws_mb: round2(rss_ws_mb),
            rss_priv_mb: round2(rss_priv_mb),
        };
        println!("{}", serde_json::to_string_pretty(&report).unwrap());
        cx.quit();
    }
}

pub fn run_draw_bench(rows: usize) {
    let icons_ok = check_icons();
    let languages_checked = check_locales();
    gpui_kit::application().with_assets(Assets).run(move |cx: &mut App| {
        gpui_kit::init(cx);
        let initial_model: AppUiModel = demo_model(false);
        sync_gpui_theme(&initial_model.theme, None, initial_model.zoom_percent, None, cx);

        let win_size = size(px(1280.0), px(820.0));
        let bounds = Bounds::centered(None, win_size, cx);
        let options = WindowOptions {
            window_bounds: Some(WindowBounds::Windowed(bounds)),
            show: starts_shown(true),
            focus: false,
            titlebar: Some(TitlebarOptions {
                title: Some("MossDL".into()),
                appears_transparent: true,
                ..Default::default()
            }),
            ..Default::default()
        };
        gpui_kit::open_window(options, cx, move |window, cx| {
            place_out_of_sight(win_size, window, cx);
            let view = cx.new(|cx| {
                let mut v = MossdlAppView::with_log_path(initial_model, None, cx);
                v.quiet = true;
                v.load_samples();
                v
            });
            let driver = BenchDriver {
                view: view.clone(),
                rows,
                step: 0,
                last_tick: None,
                frame_us: Vec::with_capacity(DRAW_FRAMES),
                icons_ok,
                languages_checked,
            };
            driver.schedule_next(window);
            view
        })
        .detach_and_log_err(cx);
    });
}
