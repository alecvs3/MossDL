//! The window's own title bar: logo, menus, drag area and caption buttons.
//!
//! On Windows the buttons report themselves as the system's minimise, maximise and close areas, so
//! Snap Layouts and double-click to maximise are the system's own.

use gpui_kit::*;
use mossdl_ui_model::downloads::TransferAction;

use crate::i18n::{fill, t, tr};
use crate::icons::{ic, icon, logo};
use crate::shell_view::MossdlAppView;
use crate::test_hook::ObserveExt as _;
use crate::theme::UiPalette;
use crate::widgets::{menu_panel, menu_row, menu_separator};

pub const TITLE_BAR_REMS: f32 = 2.25;
/// Room for the macOS window buttons, which the system draws.
const LEFT_INSET: f32 = if cfg!(target_os = "macos") { 80.0 } else { 12.0 };

enum Entry {
    Separator,
    Item { command: &'static str, icon: Option<&'static str>, label: String, enabled: bool, checked: bool },
}

fn item(command: &'static str, icon: &'static str, label: &str) -> Entry {
    Entry::Item { command, icon: Some(icon), label: label.into(), enabled: true, checked: false }
}

fn item_if(enabled: bool, command: &'static str, icon: &'static str, label: &str) -> Entry {
    Entry::Item { command, icon: Some(icon), label: label.into(), enabled, checked: false }
}

fn check(checked: bool, command: &'static str, label: &str) -> Entry {
    Entry::Item { command, icon: None, label: label.into(), enabled: true, checked }
}

const MENUS: [(&str, &str); 4] = [("file", "shellExt.menuFile"), ("view", "shellExt.menuView"), ("tools", "shellExt.menuTools"), ("help", "shellExt.menuHelp")];

impl MossdlAppView {
    fn menu_entries(&self, menu: &str) -> Vec<Entry> {
        use Entry::Separator;
        match menu {
            "file" => vec![
                item("add-url", ic::PLUS, &tr("nav.addDownload")),
                item("go-explore", ic::GLOBE, t("native.exploreAPage")),
                Separator,
                item_if(self.any_accepts(TransferAction::Pause), "pause-all", ic::PAUSE, &tr("nav.pauseAll")),
                item_if(self.any_accepts(TransferAction::Resume), "resume-all", ic::PLAY, &tr("nav.resumeAll")),
                Separator,
                item("go-history", ic::HISTORY, &tr("nav.history")),
                Separator,
                item("quit", ic::CLOSE, t("nav.tray.quit")),
            ],
            "view" => vec![
                item("go-downloads", ic::DOWNLOAD, &tr("nav.downloads")),
                item("go-explore", ic::GLOBE, &tr("nav.explore")),
                item("go-captchas", ic::CAPTCHAS, &tr("nav.captchas")),
                item("go-routes", ic::ROUTES, &tr("nav.connections")),
                item("go-history", ic::HISTORY, &tr("nav.history")),
                item("go-settings", ic::SETTINGS, &tr("nav.settings")),
                Separator,
                item("zoom-in", ic::PLUS, &tr("shellExt.zoomIn")),
                item("zoom-out", ic::MINIMIZE, &tr("shellExt.zoomOut")),
                item("zoom-reset", ic::REFRESH_CW, &format!("{} ({}%)", tr("shellExt.resetZoom"), self.model.zoom_percent)),
                Separator,
                check(self.look.theme == "daylight", "toggle-theme", t("native.lightTheme")),
                check(self.logs_ui.open(), "toggle-logs", t("shellExt.devLogsConsole")),
            ],
            "tools" => {
                let watching = self.model.settings.get_bool("general", "clipboardWatcher").unwrap_or(false);
                let finished = self.model.downloads.iter().any(|d| d.normalized_status() == "completed");
                vec![
                    item("go-explore", ic::GLOBE, t("native.exploreAPage")),
                    check(watching, "clipboard-watcher", t("shellExt.clipboardWatcher")),
                    Separator,
                    item_if(finished, "clear-finished", ic::CLEAR_DONE, t("shellExt.clearCompleted")),
                    Separator,
                    item("diagnostics", ic::CPU, t("shellExt.diagnostics")),
                    item("toggle-logs", ic::TERMINAL, t("shellExt.devLogsConsole")),
                ]
            }
            _ => vec![
                item("tutorial", ic::SPARKLES, t("tours.menu.interactiveTutorial")),
                item("advanced-tour", ic::ROUTES, t("tours.menu.advancedTour")),
                item("whats-new", ic::STAR, &fill("tours.menu.whatsNew", &[("version", env!("CARGO_PKG_VERSION"))])),
                item("shortcuts", ic::CHECK_SQUARE, &tr("shellExt.keyboardShortcuts")),
                Separator,
                item("documentation", ic::EXTERNAL_LINK, &tr("shellExt.documentation")),
                item("report-bug", ic::ALERT_TRIANGLE, t("shellExt.reportBug")),
                Separator,
                item("about", ic::INFO, &tr("shellExt.aboutMossdl")),
            ],
        }
    }

    /// F10 opens the first menu, and Left and Right the one beside the open one, as in any Windows app.
    pub(crate) fn menu_bar_key(&mut self, key: &Keystroke, cx: &mut Context<Self>) -> bool {
        if key.modifiers.modified() || self.model.has_open_modal() {
            return false;
        }
        let open = self.model.menu_open.as_deref().and_then(|id| MENUS.iter().position(|(menu, _)| *menu == id));
        let next = match (key.key.as_str(), open) {
            ("f10", None) => Some(0),
            ("f10", Some(_)) => None,
            ("right", Some(at)) => Some((at + 1) % MENUS.len()),
            ("left", Some(at)) => Some((at + MENUS.len() - 1) % MENUS.len()),
            _ => return false,
        };
        self.model.context_menu_open = false;
        self.model.menu_open = next.map(|at| MENUS[at].0.into());
        cx.notify();
        true
    }

    pub(crate) fn render_title_bar(&self, p: UiPalette, window: &Window, cx: &mut Context<Self>) -> impl IntoElement {
        let open = self.model.menu_open.clone();
        let mut menus = div().flex().flex_row().items_center().px(rems(0.25));
        for (id, label) in MENUS {
            let label = tr(label);
            let is_open = open.as_deref() == Some(id);
            let any_open = open.is_some();
            let mut trigger = div()
                .id(SharedString::from(format!("menu-{id}")))
                .observe()
                .debug_selector(move || format!("menu-{id}"))
                .role(Role::MenuItem)
                .aria_label(label.clone())
                .aria_expanded(is_open)
                .relative()
                .px(rems(0.625))
                .py(rems(0.31))
                .rounded(px(4.0))
                .text_size(rems(0.72))
                .font_weight(FontWeight::MEDIUM)
                .text_color(if is_open { p.fg_primary } else { p.fg_secondary })
                .hover(move |s| s.bg(p.bg_surface_3).text_color(p.fg_primary))
                .child(label)
                // Once a menu is open, moving along the bar opens the next one, as in any Windows app.
                .on_mouse_move(cx.listener(move |this, _, _, cx| {
                    if any_open && this.model.menu_open.as_deref() != Some(id) {
                        this.model.menu_open = Some(id.into());
                        cx.notify();
                    }
                }))
                .on_mouse_down(
                    MouseButton::Left,
                    cx.listener(move |this, _, _, cx| {
                        this.model.context_menu_open = false;
                        this.model.menu_open = if is_open { None } else { Some(id.into()) };
                        cx.stop_propagation();
                        cx.notify();
                    }),
                );
            if is_open {
                trigger = trigger.bg(p.bg_surface_3).child(self.render_menu(id, p, cx));
            }
            menus = menus.child(trigger);
        }

        let mut bar = div()
            .id("menubar")
            .observe()
            .debug_selector(|| "menubar".into())
            .relative()
            .flex_none()
            .w_full()
            .h(rems(TITLE_BAR_REMS))
            .pl(px(LEFT_INSET))
            .bg(p.bg_titlebar)
            .border_b_1()
            .border_color(p.border_subtle)
            .flex()
            .flex_row()
            .items_center()
            .child(logo(16.0))
            .child(
                div()
                    .pl(rems(0.5))
                    .text_size(rems(0.72))
                    .font_weight(FontWeight::BOLD)
                    .text_color(p.fg_secondary)
                    .child("MossDL"),
            )
            .child(menus)
            .child(
                div()
                    .id("title-drag")
                    .flex_1()
                    .h_full()
                    .window_control_area(WindowControlArea::Drag)
                    .on_mouse_down(MouseButton::Left, |event, window, _| {
                        // Windows drags and maximises through the system's own caption handling.
                        if cfg!(windows) {
                        } else if event.click_count == 2 {
                            window.zoom_window();
                        } else {
                            window.start_window_move();
                        }
                    }),
            );
        bar = bar.children(self.render_log_badge(p, cx));
        if !cfg!(target_os = "macos") {
            let maximized = window.is_maximized();
            bar = bar
                .child(caption_button("window-minimize", tr("nav.minimize"), ic::MINIMIZE, WindowControlArea::Min, p))
                .child(caption_button(
                    "window-maximize",
                    if maximized { tr("nav.restore") } else { tr("nav.maximize") },
                    if maximized { ic::RESTORE } else { ic::MAXIMIZE },
                    WindowControlArea::Max,
                    p,
                ))
                .child(caption_button("window-close", tr("nav.closeWindow"), ic::CLOSE, WindowControlArea::Close, p));
        }
        bar
    }

    fn render_menu(&self, menu: &'static str, p: UiPalette, cx: &mut Context<Self>) -> impl IntoElement {
        let mut panel = menu_panel(p)
            .id("menu-dropdown")
            .observe()
            .debug_selector(|| "menu-dropdown".into())
            .role(Role::Menu)
            .absolute()
            .left_0()
            .top(rems(1.9))
            .min_w(rems(14.5))
            .occlude()
            .on_mouse_down(MouseButton::Left, |_, _, cx| cx.stop_propagation())
            .on_mouse_down_out(cx.listener(|this, _, _, cx| {
                this.model.menu_open = None;
                cx.notify();
            }));
        for entry in self.menu_entries(menu) {
            panel = match entry {
                Entry::Separator => panel.child(menu_separator(p)),
                Entry::Item { command, icon: glyph, label, enabled, checked } => {
                    let glyph = if checked { Some(ic::CHECK) } else { glyph };
                    let id = format!("mi-{menu}-{command}");
                    let row = menu_row(&id, glyph, checked, label, self.shortcut_label(command), enabled, p);
                    panel.child(if enabled {
                        row.on_click(cx.listener(move |this, _, window, cx| this.run_command(command, window, cx)))
                    } else {
                        row
                    })
                }
            };
        }
        deferred(panel).with_priority(3)
    }
}

fn caption_button(id: &'static str, label: SharedString, glyph: &'static str, area: WindowControlArea, p: UiPalette) -> impl IntoElement {
    let close = area == WindowControlArea::Close;
    let hover = if close { rgb(0xc42b1c) } else { p.bg_surface_3 };
    let group = SharedString::from(id);
    let button = div()
        .id(id)
        .observe()
        .debug_selector(move || id.into())
        .group(group.clone())
        .role(Role::Button)
        .aria_label(label)
        .w(px(46.0))
        .h_full()
        .flex()
        .items_center()
        .justify_center()
        .hover(move |s| s.bg(hover))
        .window_control_area(area)
        .child(
            icon(glyph, 11.0, p.fg_secondary)
                .group_hover(group, move |s| s.text_color(if close { rgb(0xffffff) } else { p.fg_primary })),
        );
    if cfg!(windows) {
        return button;
    }
    button.on_click(move |_, window, _| match area {
        WindowControlArea::Min => window.minimize_window(),
        WindowControlArea::Close => window.remove_window(),
        _ => window.zoom_window(),
    })
}
