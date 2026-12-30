//! The app window: shared state, input boxes, and the frame every page sits in.

use std::collections::HashSet;
use std::path::PathBuf;
use std::time::Instant;

use gpui_kit::base::FocusTrapElement as _;
use gpui_kit::component::input::{InputEvent, InputState};
use gpui_kit::prelude::FluentBuilder as _;
use gpui_kit::*;
use mossdl_ui_model::actions::{ActionOutcome, UiAction, UiEffect};
use mossdl_ui_model::shell::AppUiModel;

use crate::add_actions::ADD_DIALOG;
use crate::archive_password::ARCHIVE_PASSWORD;
use crate::hotkeys::{allowed_while_typing, command_for_keystroke};
use crate::live::LiveState;
use crate::telemetry::UiTelemetry;
use crate::test_hook::ObserveExt as _;
use crate::i18n::t;
use crate::theme::UiPalette;
use crate::window_material::{apply_material, native_handle, wanted_material, Material};

pub struct MossdlAppView {
    pub model: AppUiModel,
    pub telemetry: UiTelemetry,
    /// What the engine last reported. Empty while the sample data is shown.
    pub live: LiveState,
    pub(crate) confirm_ui: crate::confirm_view::ConfirmUi,
    pub(crate) low_disk: crate::low_disk::LowDiskUi,
    pub(crate) password_ui: Option<crate::archive_password::PasswordUi>,
    pub(crate) look_ui: Option<crate::archive_look::LookUi>,
    pub(crate) look_runs: u64,
    pub(crate) choice_ui: crate::archive_choice::ChoiceUi,
    /// The download picked in the bottom bar, and whether its list is open.
    pub(crate) dock_choice: Option<String>,
    pub(crate) dock_open: bool,
    /// Whether Windows draws Mica or Acrylic behind the window.
    pub(crate) glass: bool,
    // State only one page uses lives in that page's own struct.
    pub routes_ui: crate::routes_view::RoutesUi,
    pub(crate) explore_ui: crate::explore_view::ExploreUi,
    pub(crate) downloads_ui: crate::downloads_view::DownloadsUi,
    pub(crate) settings_ui: crate::settings_view::SettingsUi,
    pub(crate) pages_ui: crate::captchas_view::PagesUi,
    pub columns_ui: crate::column_store::ColumnsUi,
    pub tour_ui: crate::tour::TourUi,
    applied_material: Option<Material>,
    /// The Win32 window, to ask whether it is minimised.
    pub(crate) hwnd: Option<isize>,
    pub(crate) tray: Option<crate::tray::Tray>,
    pub keep_awake: mossdl_platform_shell::keep_awake::KeepAwakeController,
    /// Captured links the Add window has already opened for.
    pub(crate) captures_offered: HashSet<String>,
    pub(crate) add_ui: crate::add_state::AddUi,
    pub(crate) wizard_ui: crate::wizard::WizardUi,
    pub update_ui: crate::updates::UpdateUi,
    pub(crate) toast_ui: crate::toast::ToastUi,
    pub(crate) search_input: Option<Entity<InputState>>,
    pub(crate) settings_search_input: Option<Entity<InputState>>,
    pub(crate) settings_search_query: String,
    pub(crate) collapsed_buckets: HashSet<u8>,
    _subscriptions: Vec<Subscription>,
    focus_handle: FocusHandle,
    /// Holds the keys while a dialog without a text box is open.
    dialog_focus: FocusHandle,
    initial_sync_done: bool,
    pub look: crate::window_look::WindowLook,
    /// The report of a crash in the last run, until it is dismissed.
    pub(crate) last_crash: Option<String>,
    pub(crate) boot_look: crate::boot_look::BootLook,
    pub logs_ui: crate::logs_ui::LogsUi,
    pub(crate) idle_memory: crate::idle_memory::IdleMemory,
    /// Where the menu for empty space is open.
    pub(crate) page_menu: Option<Point<Pixels>>,
    pub(crate) tells_whats_new: bool,
    pub(crate) announce_ui: crate::announce::AnnounceUi,
    /// Off-screen, for the checks: nothing may come to the front.
    pub quiet: bool,
}

impl MossdlAppView {
    pub fn new(model: AppUiModel, cx: &mut Context<Self>) -> Self {
        Self::with_log_path(model, None, cx)
    }

    pub fn with_log_path(model: AppUiModel, log_path: Option<PathBuf>, cx: &mut Context<Self>) -> Self {
        let mut telemetry = UiTelemetry::new(log_path);
        telemetry.record_startup(&model.theme, model.downloads.len());
        Self {
            model,
            telemetry,
            live: LiveState::default(),
            confirm_ui: Default::default(),
            low_disk: Default::default(),
            password_ui: None,
            look_ui: None,
            look_runs: 0,
            choice_ui: Default::default(),
            dock_choice: None,
            dock_open: false,
            glass: false,
            routes_ui: Default::default(),
            explore_ui: Default::default(),
            downloads_ui: Default::default(),
            settings_ui: Default::default(),
            pages_ui: Default::default(),
            columns_ui: Default::default(),
            tour_ui: Default::default(),
            applied_material: None,
            hwnd: None,
            tray: None,
            keep_awake: Default::default(),
            captures_offered: Default::default(),
            add_ui: Default::default(),
            wizard_ui: Default::default(),
            update_ui: Default::default(),
            toast_ui: Default::default(),
            search_input: None,
            settings_search_input: None,
            settings_search_query: String::new(),
            collapsed_buckets: HashSet::new(),
            _subscriptions: Vec::new(),
            focus_handle: cx.focus_handle(),
            dialog_focus: cx.focus_handle(),
            initial_sync_done: false,
            look: Default::default(),
            last_crash: None,
            boot_look: Default::default(),
            logs_ui: Default::default(),
            idle_memory: Default::default(),
            page_menu: None,
            tells_whats_new: false,
            announce_ui: Default::default(),
            quiet: false,
        }
    }

    /// A box keeps the hint it was made with, so empty ones are made again in the new language.
    fn renew_hints(&mut self, cx: &App) {
        let language = crate::i18n::current();
        if std::mem::replace(&mut self.look.language, language) == language {
            return;
        }
        if self.model.search_query.is_empty() {
            self.search_input = None;
        }
        if self.settings_search_query.is_empty() {
            self.settings_search_input = None;
        }
        self.settings_ui.boxes.retain(|_, text_box| !text_box.input.read(cx).value().is_empty());
        let explore = self.explore_ui.inputs.as_ref();
        if explore.is_some_and(|i| [&i.address, &i.query, &i.request, &i.hosts, &i.username, &i.password].iter().all(|input| input.read(cx).value().is_empty())) {
            self.explore_ui.inputs = None;
        }
    }

    fn ensure_inputs(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        if self.search_input.is_none() {
            let search_state = cx.new(|cx| InputState::new(window, cx).placeholder(t("downloads.searchPlaceholder")));
            let sub = cx.subscribe_in(&search_state, window, |this, state, ev: &InputEvent, _window, cx| {
                match ev {
                    InputEvent::Change => {
                        this.model.search_query = state.read(cx).value().to_string();
                        cx.notify();
                    }
                    InputEvent::Focus => this.model.search_focused = true,
                    InputEvent::Blur => this.model.search_focused = false,
                    _ => {}
                }
            });
            self.search_input = Some(search_state);
            self._subscriptions.push(sub);
        }
        if self.settings_search_input.is_none() {
            let set_state = cx.new(|cx| InputState::new(window, cx).placeholder(t("settingsExt.searchSettingsPlaceholder")));
            let sub = cx.subscribe_in(&set_state, window, |this, state, ev: &InputEvent, _window, cx| {
                if matches!(ev, InputEvent::Change) {
                    this.settings_search_query = state.read(cx).value().to_string();
                    cx.notify();
                }
            });
            self.settings_search_input = Some(set_state);
            self._subscriptions.push(sub);
        }
    }

    pub fn keep_columns_in(&mut self, dir: PathBuf) {
        self.columns_ui.load_from_dir(dir);
    }

    pub(crate) fn root_has_focus(&self, window: &Window) -> bool {
        self.focus_handle.is_focused(window)
    }

    pub fn refocus_root(&self, window: &mut Window, cx: &mut Context<Self>) {
        window.focus(&self.focus_handle, cx);
    }

    pub fn dispatch(&mut self, action: UiAction, cx: &mut Context<Self>) -> ActionOutcome {
        self.dispatch_with_window(action, None, cx)
    }

    pub fn dispatch_with_window(
        &mut self,
        action: UiAction,
        window: Option<&mut Window>,
        cx: &mut Context<Self>,
    ) -> ActionOutcome {
        let action_name = format!("{action:?}");
        let started = Instant::now();
        let outcome = self.model.dispatch(action);
        self.apply_effects(&outcome.effects, cx);
        let elapsed_us = started.elapsed().as_micros() as u64;

        self.telemetry.record_action(
            &action_name,
            &outcome.detail,
            outcome.changed,
            outcome.effects.len(),
            self.model.selection.selected_ids.len(),
            self.model.selection.focused_id.as_deref(),
            self.model.zoom_percent,
            &self.model.theme,
            elapsed_us,
        );

        if let Some(win) = window {
            self.sync_window_state(win, cx);
            self.sync_dialogs(win, cx);
            // These windows have boxes of their own to type in.
            let typing = self.model.modal_stack.last().is_some_and(|top| top == ADD_DIALOG || top == ARCHIVE_PASSWORD);
            if !typing && !self.model.search_focused {
                win.focus(&self.focus_handle, cx);
            }
        }
        cx.notify();
        outcome
    }

    fn sync_dialogs(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        self.sync_low_disk(window, cx);
        self.sync_confirm();
        self.sync_password();
        self.sync_look_inside();
        self.sync_choice();
        self.sync_add(window, cx);
        self.sync_wizard(cx);
        self.sync_tour(window, cx);
        // Tab then goes round inside the dialog, not behind it.
        if self.model.has_open_modal() && self.focus_handle.is_focused(window) {
            window.focus(&self.dialog_focus, cx);
        }
    }

    fn sync_window_state(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        self.sync_look(window, cx);
        let wanted = wanted_material(&self.model.settings, UiPalette::for_theme(&self.look.theme).is_dark);
        if self.applied_material != Some(wanted) {
            self.glass = apply_material(wanted, window);
            self.applied_material = Some(wanted);
        }
    }

    fn apply_effects(&mut self, effects: &[UiEffect], cx: &mut Context<Self>) {
        for effect in effects {
            match effect {
                // Drawn with the next frame.
                UiEffect::ThemeChanged { .. } => {}
                UiEffect::PersistSetting { section, key, value } => {
                    self.save_setting(section, key, value, cx);
                }
                UiEffect::TransferCommand { variant, target_ids } => {
                    self.run_transfer_command(variant, target_ids, cx);
                }
            }
        }
    }

    /// True when keyboard focus is inside a text box rather than on the root window or a list.
    pub(crate) fn is_typing_in_input(&self, window: &Window, cx: &App) -> bool {
        let Some(focused) = window.focused(cx) else {
            return false;
        };
        if focused == self.focus_handle {
            return false;
        }
        // Buttons, switches and lists have the focus too; only text boxes take the letters.
        window.context_stack().iter().any(|context| context.contains("Input"))
    }

    /// The keys are on a button or switch, not on the window, a list or a text box.
    fn on_a_control(&self, window: &Window, cx: &App) -> bool {
        let Some(focused) = window.focused(cx) else { return false };
        let routes = [&self.routes_ui.list_focus, &self.routes_ui.table_focus];
        let list = routes.iter().any(|handle| handle.as_ref() == Some(&focused)) || self.explore_ui.inputs.as_ref().is_some_and(|i| focused == i.list);
        !list && focused != self.focus_handle && focused != self.dialog_focus && !self.is_typing_in_input(window, cx)
    }

    fn on_key_down(&mut self, event: &KeyDownEvent, window: &mut Window, cx: &mut Context<Self>) {
        if self.capture_shortcut_key(&event.keystroke, window, cx) {
            return;
        }
        if self.menu_bar_key(&event.keystroke, cx) || self.tour_key(&event.keystroke, window, cx) {
            return;
        }
        if self.handle_column_grip_key(&event.keystroke, cx) {
            return;
        }
        let mods = event.keystroke.modifiers;
        if event.keystroke.key == "enter" && !mods.modified() && (self.focus_handle.is_focused(window) || self.dialog_focus.is_focused(window)) && self.confirm_with_enter(window, cx) {
            return;
        }
        if matches!(event.keystroke.key.as_str(), "enter" | "space") && self.on_a_control(window, cx) {
            // Pressed by GPUI when the key comes up.
            return;
        }
        if self.press_list_key(&event.keystroke, window, cx) {
            return;
        }
        let map = self.hotkey_map();
        let command = command_for_keystroke(&event.keystroke, &map).filter(|cmd| {
            // While a modal or wizard is open, only Escape should close/dismiss it.
            if self.model.has_open_modal() && *cmd != "escape" {
                return false;
            }
            // Shortcuts never eat text while typing inside an input field.
            if self.is_typing_in_input(window, cx) && !allowed_while_typing(cmd, &event.keystroke) {
                return false;
            }
            true
        });
        if let Some(command) = command {
            self.run_command(command, window, cx);
        }
        self.telemetry.record_key(&event.keystroke.key, mods.control || mods.platform, mods.shift, mods.alt, command);
    }
}

impl Render for MossdlAppView {
    fn render(&mut self, window: &mut Window, cx: &mut Context<Self>) -> impl IntoElement {
        let render_started = Instant::now();
        crate::crash::crash_if_asked("window");
        crate::i18n::use_language(self.model.settings.get_str("appearance", "language").unwrap_or_default());
        self.renew_hints(cx);
        self.ensure_inputs(window, cx);
        self.sync_window_state(window, cx);
        self.sync_tray();
        self.sync_captures(window, cx);
        self.sync_dialogs(window, cx);
        if !self.initial_sync_done {
            window.focus(&self.focus_handle, cx);
            // A text box that closes takes the focus with it, and shortcuts would then reach nothing.
            self._subscriptions.push(cx.on_focus_lost(window, |this, window, cx| this.refocus_root(window, cx)));
            self.hwnd = native_handle(window);
            self._subscriptions.push(cx.observe_window_activation(window, |this, window, cx| {
                if window.is_window_active() {
                    this.poll_now(cx);
                }
            }));
            // GPUI sets the tint to the theme of Windows right after this call, so ours goes in with the next frame.
            self._subscriptions.push(cx.observe_window_appearance(window, |_, window, cx| {
                cx.on_next_frame(window, |this, _, cx| {
                    this.applied_material = None;
                    cx.notify();
                });
                window.refresh();
            }));
            self.initial_sync_done = true;
        }

        let palette = UiPalette::for_theme(&self.look.theme).with_accent(self.look.accent).with_glass(self.glass);

        // Never leave shortcut recording dangling if the user left Settings or opened an overlay.
        let on_shortcuts_surface = self.model.active_page == "settings"
            && (self.model.settings_tab == "shortcuts" || !self.settings_search_query.trim().is_empty())
            && !self.model.has_open_modal()
            && self.model.menu_open.is_none();
        if !on_shortcuts_surface {
            self.cancel_shortcut_recording();
        }

        self.sync_pages(cx);
        let content = match self.model.active_page.as_str() {
            "settings" => self.render_settings_page(palette, window, cx),
            "history" => self.render_history_page(palette, window, cx),
            "routes" => self.render_routes_page(palette, window, cx),
            "captchas" => self.render_captchas_page(palette, window, cx),
            "explore" => self.render_explore_page(palette, window, cx),
            _ => self.render_downloads_page(palette, window, cx),
        };

        let banners = [self.render_crash_banner(palette, cx), self.render_whats_new(palette, cx), self.render_update_banner(palette, cx), self.render_capture_banner(palette, cx)];
        let content = match banners.iter().any(Option::is_some) {
            true => div().flex_1().min_w_0().min_h_0().flex().flex_col().children(banners.into_iter().flatten()).child(content),
            false => content,
        };

        let content = div()
            .flex_1()
            .min_w_0()
            .min_h_0()
            .when(self.glass, |page| page.bg(palette.bg_base))
            .flex()
            .flex_col()
            .on_mouse_down(MouseButton::Right, cx.listener(|this, event, window, cx| this.right_click_page(event, window, cx)))
            .child(content);
        let content = match self.render_log_drawer(palette, window, cx) {
            Some(drawer) => div().flex_1().min_w_0().min_h_0().flex().flex_col().child(content).child(drawer),
            None => content,
        };

        let mut root = div()
            .id("mossdl-root")
            .observe()
            .relative()
            .track_focus(&self.focus_handle)
            .on_key_down(cx.listener(Self::on_key_down))
            // The next click leaves the column edge that was used last; an edge takes it again itself.
            .capture_any_mouse_down(cx.listener(|this, _, _, _| this.columns_ui.focused_grip = None))
            .on_mouse_move(cx.listener(|this, event: &MouseMoveEvent, window, cx| {
                this.handle_column_mouse_move(event, cx);
                this.pull_logs(event, window, cx);
            }))
            .on_mouse_up(
                MouseButton::Left,
                cx.listener(|this, _, _, cx| {
                    this.handle_column_mouse_up(cx);
                    this.let_go_of_logs();
                }),
            )
            .size_full()
            .flex()
            .flex_col()
            .when(!self.glass, |root| root.bg(palette.bg_base))
            .text_color(palette.fg_primary)
            .child(self.render_title_bar(palette, window, cx))
            .child(self.render_toolbar(palette, cx))
            .child(div().flex_1().min_h_0().flex().flex_row().child(self.render_sidebar(palette, cx)).child(content))
            .child(self.render_dock(palette, cx));

        if let Some(ctx_menu) = self.render_context_menu_overlay(palette, cx) {
            root = root.child(ctx_menu);
        }
        if let Some(page_menu) = self.render_page_menu(palette, cx) {
            root = root.child(page_menu);
        }
        if let Some(col_menu) = self.render_column_menu_overlay(palette, cx) {
            root = root.child(col_menu);
        }
        if let Some(top_modal) = self.model.modal_stack.last().cloned() {
            let dialog = self.render_modal_overlay(&top_modal, palette, window, cx);
            root = root.child(div().absolute().inset_0().focus_trap("dialog-keys", &self.dialog_focus).child(dialog));
        } else if self.model.wizard_visible {
            let setup = self.render_wizard(palette, window, cx);
            root = root.child(div().absolute().inset_0().focus_trap("setup-keys", &self.dialog_focus).child(setup));
        } else if self.model.tour_visible {
            root = root.child(self.render_tour(palette, cx));
        }
        // Also over a dialog: a link that was refused is said here while the Add window stays open.
        if let Some(msg) = self.model.toasts.last().cloned().filter(|_| !self.model.tour_visible) {
            self.expire_toast(&msg, cx);
            root = root.child(self.render_toast_pill(&msg, palette, cx));
        }
        // A site is waiting for this click, so it goes over everything else.
        if let Some(dialog) = self.render_click_dialog(palette, cx) {
            root = root.child(dialog);
        }

        let elapsed_us = render_started.elapsed().as_micros() as u64;
        self.telemetry.record_render(elapsed_us, self.model.downloads.len());
        root
    }
}
