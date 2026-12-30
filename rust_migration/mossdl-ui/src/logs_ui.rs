//! The logs in the main window: the drawer under the page, the count in the title bar, and their own window.

use std::path::PathBuf;
use std::time::Duration;

use gpui_kit::*;
use mossdl_platform_shell::win_dwm::is_out_of_sight;
use serde_json::{json, Value};

use crate::i18n::{fill, t, tr};
use crate::icons::{ic, icon};
use crate::form_parts::hint;
use crate::kept_file::KeptFile;
use crate::log_console::LogConsole;
use crate::log_lines::Level;
use crate::report::{is_error, is_warning};
use crate::shell_view::MossdlAppView;
use crate::test_hook::ObserveExt as _;
use crate::theme::{css, UiPalette, MONO_FONT};
use crate::widgets::Reachable as _;

const FILE: &str = "logs.json";
const READ_EVERY: Duration = Duration::from_secs(1);
const COUNT_EVERY: Duration = Duration::from_secs(2);
/// Heights in the current app's CSS pixels.
const HEIGHT: f32 = 280.0;
const LOWEST: f32 = 160.0;
/// The part of the window the drawer may take.
const HIGHEST: f32 = 0.75;

pub struct LogsUi {
    drawer: Option<Entity<LogConsole>>,
    window: Option<(AnyWindowHandle, WeakEntity<LogConsole>)>,
    height: f32,
    /// Where the pull on the edge began, and the height then.
    pull: Option<(Pixels, f32)>,
    file: Option<KeptFile>,
    /// Errors and warnings among the newest events. `None` where they are not counted.
    counts: Option<(usize, usize)>,
    _reader: Option<Task<()>>,
    _counter: Option<Task<()>>,
}

impl Default for LogsUi {
    fn default() -> Self {
        Self { drawer: None, window: None, height: HEIGHT, pull: None, file: None, counts: None, _reader: None, _counter: None }
    }
}

impl LogsUi {
    pub(crate) fn open(&self) -> bool {
        self.drawer.is_some()
    }
}

impl MossdlAppView {
    pub fn keep_logs_in(&mut self, folder: PathBuf) {
        let file = KeptFile::new(folder, FILE);
        let height = file.read().and_then(|kept| kept["height"].as_f64()).unwrap_or(HEIGHT.into());
        self.logs_ui.height = (height as f32).max(LOWEST);
        self.logs_ui.file = Some(file);
    }

    /// Ctrl+` and the menus.
    pub(crate) fn toggle_logs(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        match self.logs_ui.drawer {
            Some(_) => self.close_logs(window, cx),
            None => self.open_logs(None, window, cx),
        }
    }

    /// The count in the title bar: the same click again closes the drawer.
    fn show_logs_at(&mut self, level: Option<Level>, window: &mut Window, cx: &mut Context<Self>) {
        match &self.logs_ui.drawer {
            Some(drawer) if drawer.read(cx).filter.level == level => self.close_logs(window, cx),
            Some(drawer) => drawer.clone().update(cx, |console, cx| console.show_level(level, cx)),
            None => self.open_logs(level, window, cx),
        }
    }

    fn open_logs(&mut self, level: Option<Level>, window: &mut Window, cx: &mut Context<Self>) {
        let app = cx.weak_entity();
        self.logs_ui.drawer = Some(cx.new(|cx| {
            let mut console = LogConsole::new(app, false, window, cx);
            console.filter.level = level;
            console
        }));
        self.read_logs_while_open(cx);
        cx.notify();
    }

    pub(crate) fn close_logs(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        self.logs_ui.drawer = None;
        self.logs_ui.pull = None;
        self.refocus_root(window, cx);
        cx.notify();
    }

    fn read_logs_while_open(&mut self, cx: &mut Context<Self>) {
        self.logs_ui._reader = Some(cx.spawn(async move |this, cx| {
            while this.update(cx, |this, cx| this.read_logs(cx)).unwrap_or(false) {
                cx.background_executor().timer(READ_EVERY).await;
            }
        }));
    }

    /// Returns whether anyone still looks at them.
    fn read_logs(&mut self, cx: &mut Context<Self>) -> bool {
        let own_window = self.logs_ui.window.as_ref().and_then(|(_, console)| console.upgrade());
        if own_window.is_none() {
            self.logs_ui.window = None;
        }
        let open: Vec<_> = self.logs_ui.drawer.iter().cloned().chain(own_window).collect();
        for console in &open {
            let mut params = json!({ "limit": 250 });
            let (shell, engine) = console.read(cx).read_to;
            for (name, since) in [("shell_since_id", shell), ("engine_since_id", engine)] {
                if since > 0 {
                    params[name] = since.into();
                }
            }
            let console = console.clone();
            self.call("logs_query", params, cx, move |_, answer, cx| console.update(cx, |console, cx| console.take(answer, cx)));
        }
        !open.is_empty()
    }

    /// Moves the logs out of the drawer, or brings their window forward.
    pub(crate) fn pop_out_logs(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        self.close_logs(window, cx);
        if let Some((handle, console)) = &self.logs_ui.window {
            let quiet = self.quiet;
            let forward = |window: &mut Window| if !quiet { window.activate_window() };
            if console.upgrade().is_some() && handle.update(cx, |_, window, _| forward(window)).is_ok() {
                return;
            }
        }
        let wanted = size(px(960.0), px(600.0));
        let (bounds, quiet) = (Bounds::centered(None, wanted, cx), self.quiet);
        let options = WindowOptions {
            window_bounds: Some(WindowBounds::Windowed(bounds)),
            window_min_size: Some(size(px(640.0), px(400.0))),
            show: crate::offscreen::starts_shown(quiet),
            focus: !quiet,
            titlebar: Some(TitlebarOptions { title: Some(tr("nav.devLogs")), ..Default::default() }),
            ..Default::default()
        };
        let app = cx.weak_entity();
        let opening = gpui_kit::open_window(options, cx, move |window, cx| {
            if quiet {
                crate::offscreen::place_out_of_sight(wanted, window, cx);
            }
            if let Some(hwnd) = crate::window_material::native_handle(window) {
                mossdl_platform_shell::win_dwm::set_immersive_dark_mode(hwnd, true);
            }
            cx.new(|cx| LogConsole::new(app, true, window, cx))
        });
        cx.spawn(async move |this, cx| {
            let opened = opening.await;
            let told = this.update(cx, |this, cx| match opened {
                Ok((handle, console)) => {
                    this.logs_ui.window = Some((handle, console.downgrade()));
                    this.read_logs_while_open(cx);
                }
                Err(error) => this.push_toast(error.to_string()),
            });
            if told.is_err() {
                eprintln!("[mossdl-ui] [LOGS] the main window closed before the log window was open");
            }
        })
        .detach();
    }

    /// The app ends with its main window, not with the logs.
    pub fn close_log_window(&mut self, cx: &mut Context<Self>) {
        if let Some((handle, _)) = self.logs_ui.window.take() {
            if handle.update(cx, |_, window, _| window.remove_window()).is_err() {
                eprintln!("[mossdl-ui] [LOGS] their window was closed already");
            }
        }
    }

    /// Only in builds for developers, as in the current app.
    pub fn count_log_problems(&mut self, cx: &mut Context<Self>) {
        self.logs_ui.counts = Some((0, 0));
        self.logs_ui._counter = Some(cx.spawn(async move |this, cx| loop {
            let alive = this.update(cx, |this, cx| {
                if this.hwnd.is_some_and(is_out_of_sight) {
                    return;
                }
                this.call("logs_query", json!({ "limit": 500 }), cx, |this, answer, _| match answer {
                    Ok(answer) => {
                        let events = answer["events"].as_array().map_or(&[][..], Vec::as_slice);
                        let count = |wanted: fn(&Value) -> bool| events.iter().filter(|event| wanted(event)).count();
                        this.logs_ui.counts = Some((count(is_error), count(is_warning)));
                    }
                    Err(error) => eprintln!("[mossdl-ui] [LOGS] not counted: {error}"),
                });
            });
            if alive.is_err() {
                return;
            }
            cx.background_executor().timer(COUNT_EVERY).await;
        }));
    }

    pub(crate) fn render_log_badge(&self, p: UiPalette, cx: &mut Context<Self>) -> Option<impl IntoElement> {
        let (errors, warnings) = self.logs_ui.counts?;
        let (error_text, warning_text) = (errors.to_string(), warnings.to_string());
        let (about, ink) = match (errors, warnings) {
            (0, 0) => (t("shellExt.titlebarDiagClean").to_string(), p.fg_muted),
            (0, _) => (fill("shellExt.titlebarDiagWarns", &[("warnCount", &warning_text)]), p.warning),
            _ => (fill("shellExt.titlebarDiagErrors", &[("errorCount", &error_text), ("warnCount", &warning_text)]), p.danger),
        };
        let open = self.logs_ui.drawer.is_some();
        let mut badge = div()
            .id("log-badge")
            .observe()
            .debug_selector(|| "log-badge".into())
            .role(Role::Button)
            .reachable(p)
            .aria_label(about.clone())
            .flex_none()
            .mr(css(8.0))
            .px(css(7.0))
            .py(css(2.0))
            .rounded(px(4.0))
            .border_1()
            .border_color(if errors + warnings > 0 { Rgba { a: 0.4, ..ink } } else { p.border })
            .bg(if open { p.accent_soft } else if errors + warnings > 0 { Rgba { a: 0.13, ..ink } } else { p.bg_surface_2 })
            .flex()
            .items_center()
            .gap(css(5.0))
            .font_family(MONO_FONT)
            .text_size(css(10.0))
            .text_color(ink)
            .tooltip(hint(about))
            .on_click(cx.listener(move |this, _, window, cx| this.show_logs_at((errors > 0).then_some(Level::Error), window, cx)));
        if errors > 0 {
            badge = badge.child(div().size(css(6.0)).rounded_full().bg(p.danger)).child(error_text);
        }
        if warnings > 0 {
            badge = badge.child(icon(ic::ALERT_TRIANGLE, 11.0, p.warning)).child(div().text_color(p.warning).child(warning_text));
        }
        if errors + warnings == 0 {
            badge = badge.child(div().size(css(5.0)).rounded_full().bg(p.success)).child(t("shellExt.titlebarLogs"));
        }
        Some(badge)
    }

    pub(crate) fn render_log_drawer(&self, p: UiPalette, window: &Window, cx: &mut Context<Self>) -> Option<Div> {
        let console = self.logs_ui.drawer.clone()?;
        let height = self.logs_ui.height.min(highest(window));
        let edge = div()
            .id("log-edge")
            .observe()
            .debug_selector(|| "log-edge".into())
            .flex_none()
            .h(css(6.0))
            .w_full()
            .bg(p.border)
            .hover(move |s| s.bg(p.fg_accent))
            .cursor(CursorStyle::ResizeUpDown)
            .flex()
            .items_center()
            .justify_center()
            .child(div().w(css(36.0)).h(px(2.0)).rounded_full().bg(p.fg_faint))
            .on_mouse_down(
                MouseButton::Left,
                cx.listener(|this, event: &MouseDownEvent, _, cx| {
                    this.logs_ui.pull = Some((event.position.y, this.logs_ui.height));
                    cx.stop_propagation();
                }),
            );
        Some(div().flex_none().w_full().h(css(height)).flex().flex_col().child(edge).child(div().flex_1().min_h_0().child(console)))
    }

    pub(crate) fn pull_logs(&mut self, event: &MouseMoveEvent, window: &Window, cx: &mut Context<Self>) {
        let Some((from, height)) = self.logs_ui.pull else { return };
        if event.pressed_button != Some(MouseButton::Left) {
            // Let go outside the window.
            return self.let_go_of_logs();
        }
        let moved = css_pixels(from - event.position.y, window);
        self.logs_ui.height = (height + moved).min(highest(window)).max(LOWEST);
        cx.notify();
    }

    pub(crate) fn let_go_of_logs(&mut self) {
        if self.logs_ui.pull.take().is_some() {
            if let Some(file) = &self.logs_ui.file {
                file.write(&json!({ "height": self.logs_ui.height }));
            }
        }
    }
}

fn css_pixels(length: Pixels, window: &Window) -> f32 {
    length / window.rem_size() * 16.0 / 1.175
}

fn highest(window: &Window) -> f32 {
    css_pixels(window.viewport_size().height, window) * HIGHEST
}
