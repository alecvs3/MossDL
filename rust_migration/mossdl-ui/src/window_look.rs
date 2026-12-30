//! The theme, size and font actually drawn: the settings, the window and Windows decide together.

use std::path::{Path, PathBuf};

use gpui_kit::base::LayoutDirection;
use gpui_kit::*;
use mossdl_platform_shell::taskbar::{set_taskbar_progress, TaskbarProgress};
use mossdl_ui_model::downloads::DownloadItem;
use mossdl_ui_model::settings::SettingsState;
use mossdl_ui_model::shell::{DEFAULT_ZOOM, MAX_ZOOM, MIN_ZOOM};
use serde_json::{json, Value};

use crate::shell_view::MossdlAppView;
use crate::theme::{sync_gpui_font, sync_gpui_theme, sync_gpui_zoom};

/// The theme id for "like Windows".
pub const MATCH_WINDOWS: &str = "system";
const ZOOM_FILE: &str = "zoom.json";
/// The size the current app draws at in a normal window; 100% zoom here is the same size.
const NORMAL_SCALE: f32 = 112.0;

/// What is drawn now.
#[derive(Default)]
pub struct WindowLook {
    pub theme: String,
    pub accent: Option<u32>,
    /// In percent of the normal size.
    pub scale: i32,
    pub(crate) language: &'static str,
    font: Option<String>,
    zoom_file: Option<PathBuf>,
    kept_zoom: i32,
    taskbar: TaskbarProgress,
    was_active: Option<bool>,
}

pub fn drawn_theme(chosen: &str, windows_is_dark: bool) -> &str {
    match (chosen, windows_is_dark) {
        (MATCH_WINDOWS, true) => "midnight",
        (MATCH_WINDOWS, false) => "daylight",
        (chosen, _) => chosen,
    }
}

/// Same steps as `calculateAutoWideScale` in `src/lib/zoom.ts`; the user's zoom comes on top.
pub fn drawn_scale(settings: &SettingsState, zoom: i32, width: f32, large: bool) -> i32 {
    let fixed = settings.get_str("appearance", "uiScale").and_then(|s| s.trim_end_matches('%').parse::<f32>().ok()).filter(|s| *s >= 75.0);
    let scale = fixed.unwrap_or_else(|| {
        let by_width = match width {
            w if w >= 3400.0 => 140.0,
            w if w >= 2560.0 => 130.0,
            w if w >= 1920.0 => 122.0,
            w if w >= 1600.0 => 118.0,
            _ => NORMAL_SCALE,
        };
        let enlarge = large && settings.get_bool("appearance", "autoFullscreenScale") != Some(false);
        by_width + if enlarge { 6.0 } else { 0.0 }
    });
    (zoom as f32 * scale / NORMAL_SCALE).round() as i32
}

/// The first of these that is installed is drawn, as in the current app's `index.css`.
fn fonts_for(setting: &str) -> &'static [&'static str] {
    match setting {
        "Inter" => &["Inter", "Segoe UI Variable Text", "Segoe UI"],
        "Segoe UI" => &["Segoe UI"],
        "Roboto" => &["Roboto"],
        "JetBrains Mono" => &["JetBrains Mono", "Cascadia Mono", "Consolas"],
        _ => &[],
    }
}

fn installed_font(setting: &str, cx: &App) -> Option<&'static str> {
    let wanted = fonts_for(setting);
    if wanted.is_empty() {
        return None;
    }
    let installed = cx.text_system().all_font_names();
    wanted.iter().copied().find(|font| installed.iter().any(|name| name == font))
}

/// Everything that runs, as one bar.
fn total_progress(downloads: &[DownloadItem]) -> TaskbarProgress {
    let running: Vec<_> = downloads.iter().filter(|d| d.bucket_order() == 0).collect();
    if running.is_empty() {
        return TaskbarProgress::None;
    }
    let size: u64 = running.iter().map(|d| d.size).sum();
    if running.iter().any(|d| d.size == 0) {
        return TaskbarProgress::Busy;
    }
    let done: u64 = running.iter().map(|d| d.completed_bytes.min(d.size)).sum();
    TaskbarProgress::Percent((u128::from(done) * 100 / u128::from(size)) as u8)
}

fn read_zoom(file: &Path) -> Result<Option<i32>, String> {
    let text = match std::fs::read_to_string(file) {
        Ok(text) => text,
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => return Ok(None),
        Err(error) => return Err(error.to_string()),
    };
    let kept: Value = serde_json::from_str(&text).map_err(|e| e.to_string())?;
    let zoom = kept["zoom"].as_i64().ok_or("no zoom in it")?;
    Ok(Some(zoom.clamp(MIN_ZOOM.into(), MAX_ZOOM.into()) as i32))
}

impl MossdlAppView {
    pub fn keep_zoom_in(&mut self, folder: PathBuf) {
        let file = folder.join(ZOOM_FILE);
        match read_zoom(&file) {
            Ok(zoom) => self.model.zoom_percent = zoom.unwrap_or(DEFAULT_ZOOM),
            Err(error) => eprintln!("[mossdl-ui] {} not read: {error}", file.display()),
        }
        self.look.kept_zoom = self.model.zoom_percent;
        self.look.zoom_file = Some(file);
    }

    pub(crate) fn sync_look(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        crate::motion::follow_windows(&mut self.look.was_active, window, cx);
        // The rows here are not mirrored, so the toolkit must not mirror its half when Windows speaks Arabic or Hebrew.
        LayoutDirection::Ltr.set_global(cx);
        self.restore_sort();
        self.serve_site_icons(self.look.zoom_file.as_deref().and_then(Path::parent), cx);
        let windows_is_dark = matches!(window.appearance(), WindowAppearance::Dark | WindowAppearance::VibrantDark);
        let theme = drawn_theme(&self.model.theme, windows_is_dark);
        let large = window.is_maximized() || window.is_fullscreen();
        let scale = drawn_scale(&self.model.settings, self.model.zoom_percent, window.viewport_size().width.into(), large);
        let font = self.model.settings.get_str("appearance", "fontFamily").unwrap_or_default();
        let accent = crate::theme::chosen_accent(self.model.settings.get_str("appearance", "colorAccent").unwrap_or_default());
        let new_font = self.look.font.as_deref() != Some(font);
        if self.look.theme != theme || self.look.accent != accent || new_font {
            sync_gpui_theme(theme, accent, scale, Some(window), cx);
            sync_gpui_font(installed_font(font, cx), cx);
            self.look.theme = theme.to_string();
            self.look.accent = accent;
            self.look.font = Some(font.to_string());
        } else if self.look.scale != scale {
            sync_gpui_zoom(scale, Some(window), cx);
        }
        self.look.scale = scale;
        self.save_zoom();
    }

    fn save_zoom(&mut self) {
        let zoom = self.model.zoom_percent;
        let Some(file) = self.look.zoom_file.as_ref().filter(|_| self.look.kept_zoom != zoom) else { return };
        if let Err(error) = std::fs::write(file, json!({ "zoom": zoom }).to_string()) {
            eprintln!("[mossdl-ui] {} not saved: {error}", file.display());
        }
        self.look.kept_zoom = zoom;
    }

    /// Called with the engine's news, because a minimised window is not drawn.
    pub(crate) fn sync_taskbar(&mut self) {
        let Some(hwnd) = self.hwnd else { return };
        let progress = total_progress(&self.model.downloads);
        if self.look.taskbar == progress {
            return;
        }
        self.look.taskbar = progress;
        if let Err(error) = set_taskbar_progress(hwnd, progress) {
            eprintln!("[mossdl-ui] [TASKBAR] {error}");
        }
    }

    pub(crate) fn warn_about_missing_font(&mut self, font: &str, cx: &App) {
        if !fonts_for(font).is_empty() && installed_font(font, cx).is_none() {
            self.push_toast(crate::i18n::fill("native.fontMissing", &[("font", &font.to_string())]));
        }
    }
}

#[cfg(test)]
mod tests {
    use super::{drawn_scale, drawn_theme, total_progress, DownloadItem, SettingsState, TaskbarProgress};
    use serde_json::json;

    #[test]
    fn the_scale_follows_the_window_the_setting_and_the_zoom() {
        let mut settings = SettingsState::default();
        assert_eq!(drawn_scale(&settings, 100, 1280.0, false), 100);
        assert_eq!(drawn_scale(&settings, 120, 1280.0, false), 120);
        assert_eq!(drawn_scale(&settings, 100, 1920.0, false), 109);
        assert_eq!(drawn_scale(&settings, 100, 1920.0, true), 114);
        settings.set("appearance", "autoFullscreenScale", json!(false)).unwrap();
        assert_eq!(drawn_scale(&settings, 100, 1920.0, true), 109);
        settings.set("appearance", "uiScale", json!("125%")).unwrap();
        assert_eq!(drawn_scale(&settings, 100, 1280.0, false), drawn_scale(&settings, 100, 3840.0, true));
        assert_eq!(drawn_scale(&settings, 100, 1280.0, false), 112);
    }

    #[test]
    fn only_the_windows_theme_asks_windows() {
        assert_eq!([drawn_theme("system", true), drawn_theme("system", false), drawn_theme("indigo", false)], ["midnight", "daylight", "indigo"]);
    }

    #[test]
    fn the_taskbar_shows_what_runs() {
        let item = |status: &str, size: u64, done: u64| {
            DownloadItem::from_task(&json!({ "id": size.to_string(), "state": status, "size": size, "completed_bytes": done })).unwrap()
        };
        assert_eq!(total_progress(&[item("completed", 10, 10), item("paused", 10, 5)]), TaskbarProgress::None);
        assert_eq!(total_progress(&[item("downloading", 300, 60), item("downloading", 100, 40)]), TaskbarProgress::Percent(25));
        assert_eq!(total_progress(&[item("downloading", 300, 60), item("downloading", 0, 40)]), TaskbarProgress::Busy);
    }
}
