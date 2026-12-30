//! The Settings page: the list of tabs, the search box and the open tab.

use gpui_kit::component::scroll::ScrollableElement as _;
use gpui_kit::prelude::FluentBuilder as _;
use gpui_kit::*;
use mossdl_ui_model::actions::UiAction;
use serde_json::json;

use crate::form_parts::{empty_note, error_note, text_field};
use crate::i18n::t;
use crate::icons::{ic, icon};
use crate::settings_catalog::{rows_of, search, tab_label, words, Row, TABS};
use crate::settings_controls::{frame, heading, status};
use crate::shell_view::MossdlAppView;
use crate::tabs::{tab_state, TabStrip, TabsLie};
use crate::test_hook::ObserveExt as _;
use crate::theme::{css, UiPalette};
use crate::widgets::{button, ButtonKind};

pub use crate::settings_state::SettingsUi;

impl MossdlAppView {
    pub(crate) fn render_settings_page(&mut self, p: UiPalette, window: &mut Window, cx: &mut Context<Self>) -> Div {
        let query = self.settings_search_query.trim().to_string();
        let tab = self.model.settings_tab.clone();
        if self.settings_ui.shown_tab != tab {
            self.settings_ui.shown_tab = tab.clone();
            self.settings_ui.menu = None;
            self.cancel_shortcut_recording();
            self.settings_ui.scroll.set_offset(Default::default());
            self.load_settings_tab(&tab, cx);
        }
        self.follow_media_install(cx);

        let content = div().flex().flex_col().px(rems(1.65)).pt(rems(0.4)).pb(rems(1.6));
        let content = if query.is_empty() {
            self.tab_content(content, &tab, p, window, cx)
        } else {
            self.search_content(content, &query, p, window, cx)
        };
        let scroll = &self.settings_ui.scroll;
        let area = div().id("settings-scroll-body").observe().debug_selector(|| "settings-scroll-body".into()).size_full().overflow_y_scroll().track_scroll(scroll).child(content);
        div()
            .flex_1()
            .min_w_0()
            .min_h_0()
            .flex()
            .flex_row()
            .child(self.settings_nav(&tab, !query.is_empty(), p, cx))
            .child(div().relative().flex_1().min_w_0().min_h_0().child(area).vertical_scrollbar(scroll))
            .children(self.render_select_menu(p, cx))
    }

    /// What a tab has to ask the engine when it opens.
    fn load_settings_tab(&mut self, tab: &str, cx: &mut Context<Self>) {
        match tab {
            "general" => self.settings_ask("browser_sessions_list", json!({}), cx),
            "media" => self.load_media(cx),
            "network" => self.settings_ask("adblock_status", json!({}), cx),
            "accounts" => self.load_accounts(cx),
            _ => {}
        }
    }

    fn settings_nav(&self, tab: &str, searching: bool, p: UiPalette, cx: &mut Context<Self>) -> impl IntoElement {
        let list = div()
            .id("settings-nav")
            .flex_none()
            .w(css(176.0))
            .h_full()
            .overflow_y_scroll()
            .border_r_1()
            .border_color(p.border_subtle)
            .px(rems(0.65))
            .py(rems(0.75))
            .flex()
            .flex_col()
            .gap(px(2.0))
            .child(div().px(rems(0.3)).pb(rems(0.4)).text_size(css(12.5)).font_weight(FontWeight::BOLD).text_color(p.fg_primary).child(t("settings.title")))
            .children(self.settings_search_input.as_ref().map(|input| {
                let hint = self.settings_search_query.is_empty().then(|| crate::explore_parts::key_cap("Ctrl F", p).flex_none().ml(css(-10.0)));
                div().w_full().pb(rems(0.4)).child(text_field("settings-search", t("settingsExt.searchSettingsPlaceholder"), input, Some(ic::SEARCH), p).w_full().pr(css(6.0)).children(hint))
            }));
        let mut tabs = div().flex().flex_col().gap(px(2.0));
        for (at, &(id, key, glyph)) in TABS.iter().enumerate() {
            let label = words(key);
            let on = !searching && tab == id;
            let ink = if on { p.fg_accent } else { p.fg_secondary };
            tabs = tabs.child(
                div()
                    .id(SharedString::from(format!("stab-{id}")))
                    .observe()
                    .debug_selector(move || format!("stab-{id}"))
                    .map(|tile| tab_state(tile, at, TABS.len(), on))
                    .aria_label(label)
                    .flex_none()
                    .px(rems(0.6))
                    .py(css(8.0))
                    .rounded(px(6.0))
                    .border_1()
                    .border_color(if on { p.accent_line } else { rgba(0) })
                    .bg(if on { p.bg_nav_active } else { rgba(0) })
                    .hover(move |s| s.bg(if on { p.bg_nav_active } else { p.bg_surface_2 }))
                    .cursor_pointer()
                    .flex()
                    .items_center()
                    .gap(rems(0.55))
                    .text_size(css(11.0))
                    .font_weight(FontWeight::MEDIUM)
                    .text_color(ink)
                    .child(icon(glyph, 13.0, ink))
                    .child(div().flex_1().min_w_0().truncate().child(label))
                    .on_click(cx.listener(move |this, _, window, cx| this.open_settings_tab(id, None, window, cx))),
            );
        }
        list.child(TabStrip {
            id: "settings-tabs",
            label: t("settings.title").into(),
            lie: TabsLie::Down,
            tabs,
            at: TABS.iter().position(|(id, _, _)| *id == tab).unwrap_or(0),
            count: TABS.len(),
            pick: Box::new(cx.listener(|this, at: &usize, window, cx| this.open_settings_tab(TABS[*at].0, None, window, cx))),
            palette: p,
        })
    }

    /// Opens a tab of Settings, from any page. With `row` it goes to that setting and marks it.
    pub(crate) fn open_settings_tab(&mut self, tab: &'static str, row: Option<&'static str>, window: &mut Window, cx: &mut Context<Self>) {
        self.clear_settings_search(window, cx);
        // Read again even when the tab was already open.
        self.settings_ui.shown_tab.clear();
        self.settings_ui.wanted = row.map(|key| (key, Default::default()));
        self.dispatch_with_window(UiAction::Navigate("settings".into()), Some(window), cx);
        self.dispatch_with_window(UiAction::SwitchSettingsTab(tab.into()), Some(window), cx);
    }

    /// Marks the setting somebody was sent to, and scrolls to it once.
    fn mark_wanted(&self, key: &str, line: AnyElement, p: UiPalette) -> AnyElement {
        let Some((_, done)) = self.settings_ui.wanted.as_ref().filter(|(wanted, _)| *wanted == key) else { return line };
        let (done, scroll) = (done.clone(), self.settings_ui.scroll.clone());
        let go = move |bounds: Bounds<Pixels>, window: &mut Window, _: &mut App| {
            let view = scroll.bounds();
            if done.get() || view.size.height <= px(0.0) {
                return;
            }
            done.set(true);
            let mut offset = scroll.offset();
            offset.y = (offset.y - (bounds.top() - view.top() - view.size.height * 0.3)).clamp(-scroll.max_offset().y, px(0.0));
            scroll.set_offset(offset);
            window.refresh();
        };
        div()
            .id("settings-wanted")
            .observe()
            .debug_selector(|| "settings-wanted".into())
            .relative()
            .rounded(px(6.0))
            .bg(p.accent_soft)
            .child(line)
            .child(canvas(go, |_, _, _, _| {}).absolute().inset_0())
            .into_any_element()
    }

    fn clear_settings_search(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        self.settings_search_query.clear();
        if let Some(input) = &self.settings_search_input {
            input.update(cx, |state, cx| state.set_value("", window, cx));
        }
    }

    fn tab_content(&mut self, body: Div, tab: &str, p: UiPalette, window: &mut Window, cx: &mut Context<Self>) -> Div {
        match tab {
            "accounts" => self.accounts_tab(body, p, window, cx),
            "plugins" => self.plugins_tab(body, p, window, cx),
            "shortcuts" => self.shortcuts_tab(body, p, cx),
            _ => {
                let mut ix = 0;
                let mut body = body;
                if tab == "appearance" {
                    body = self.theme_gallery(body, p, cx);
                }
                if tab == "general" {
                    // Also under Appearance, as in the current app.
                    for row in rows_of("appearance").filter(|row| row.key == "language") {
                        body = body.child(heading(words(row.group).to_uppercase(), p)).child(self.catalog_row(&mut ix, row, None, p, window, cx));
                    }
                }
                if tab == "captcha" {
                    body = body.child(self.captcha_waiting(&mut ix, p, cx));
                }
                if tab == "routes" {
                    body = body.child(self.current_connection(&mut ix, p, cx));
                }
                let mut group = "";
                for row in rows_of(tab) {
                    if !self.row_shown(row) {
                        continue;
                    }
                    if row.group != group {
                        group = row.group;
                        body = body.child(heading(words(group).to_uppercase(), p));
                    }
                    let line = self.catalog_row(&mut ix, row, None, p, window, cx).into_any_element();
                    body = body.child(self.mark_wanted(row.key, line, p));
                    body = self.after_row(body, &mut ix, row.key, p, window, cx);
                }
                match tab {
                    "general" => self.general_extras(body, &mut ix, p, cx),
                    "media" => self.media_extras(body, &mut ix, p, cx),
                    _ => body,
                }
            }
        }
    }

    /// Rows that only make sense while another setting is on.
    fn row_shown(&self, row: &Row) -> bool {
        let on = |key| self.setting_on(row.section, key);
        let text = |key| self.model.settings.get_str("media", key).unwrap_or_default();
        match row.key {
            "retryCount" => on("retryFailed"),
            "speedLimitVal" => on("speedLimit"),
            "proxyAddr" => on("proxy") || self.settings_ui.proxy_entering,
            "adblockFullLists" => on("adblock"),
            "mediaMaxResolution" | "mediaContainer" => text("mediaMode") != "audio_only",
            "mediaAudioFormat" => text("mediaMode") == "audio_only",
            "mediaAudioBitrate" => text("mediaMode") == "audio_only" && ["mp3", "m4a", "opus"].contains(&text("mediaAudioFormat")),
            "mediaSubtitleLang" => text("mediaSubtitles") != "off",
            "soundPreset" => on("notifSound"),
            "captchaAutoSkipSecs" => on("captchaAutoSkip"),
            "captchaFlareEndpoint" => on("captchaFlare"),
            _ => true,
        }
    }

    fn catalog_row(
        &mut self,
        ix: &mut usize,
        row: &'static Row,
        place: Option<&'static str>,
        p: UiPalette,
        window: &mut Window,
        cx: &mut Context<Self>,
    ) -> AnyElement {
        let control = self.row_control(row, p, window, cx);
        let bad_proxy = row.key == "proxyAddr" && {
            let typed = self.settings_typed("proxyAddr", cx);
            !typed.is_empty() && !crate::settings_save::is_proxy_address(&typed)
        };
        let about = if bad_proxy { t("settingsExt.proxyAddressSub") } else { words(row.about) };
        frame(ix, words(row.title), about, p)
            .when(bad_proxy, |d| d.border_color(p.danger))
            .children(place.map(|place| status(place, p.fg_accent)))
            .child(control)
            .into_any_element()
    }

    /// Extra lines that belong right under one row.
    fn after_row(&mut self, body: Div, ix: &mut usize, key: &str, p: UiPalette, window: &mut Window, cx: &mut Context<Self>) -> Div {
        match key {
            "colorMode" => body.child(self.accent_row(ix, p, cx)),
            "clickNLoad" => body.children(self.click_n_load_status(ix, p, cx)),
            "adblockFullLists" => body.child(self.filter_lists(ix, p, cx)),
            "captchaMaster" if self.settings_ui.captcha_confirm => body.child(self.captcha_confirm(p, cx)),
            "captcha2captcha" if self.setting_on("captcha", "captcha2captcha") => body.child(self.captcha_key(ix, p, window, cx)),
            _ => body,
        }
    }

    fn search_content(&mut self, mut body: Div, query: &str, p: UiPalette, window: &mut Window, cx: &mut Context<Self>) -> Div {
        let found = search(query);
        let map = self.hotkey_map();
        let found_shortcuts = crate::hotkeys::search_commands(query, &map);
        let total = found.len() + found_shortcuts.len();
        body = body.child(
            div()
                .flex()
                .items_center()
                .justify_between()
                .child(heading(format!("{total} · \"{query}\""), p))
                .child(
                    button("settings-search-clear", t("common.clear"), None, ButtonKind::Secondary, true, p).on_click(cx.listener(|this, _, window, cx| {
                        this.clear_settings_search(window, cx);
                        this.refocus_root(window, cx);
                        cx.notify();
                    })),
                ),
        );
        if total == 0 {
            return body.child(empty_note(None, t("exploreExt.historyEmptyFiltered"), None, p));
        }
        let mut ix = 0;
        for row in found {
            body = body.child(self.catalog_row(&mut ix, row, Some(tab_label(row.section)), p, window, cx));
            // For example the question that turning on captcha solving asks first.
            body = self.after_row(body, &mut ix, row.key, p, window, cx);
        }
        if !found_shortcuts.is_empty() {
            let conflicts = crate::hotkeys::find_conflicts(&map);
            let last_ix = found_shortcuts.len().saturating_sub(1);
            let mut card = div()
                .w_full()
                .rounded(px(8.0))
                .bg(p.bg_surface)
                .border_1()
                .border_color(p.border_subtle)
                .overflow_hidden()
                .flex()
                .flex_col();
            for (s_ix, cmd) in found_shortcuts.into_iter().enumerate() {
                card = card.child(self.shortcut_command_row(cmd, &map, &conflicts, s_ix == last_ix, p, cx));
            }
            body = body.child(heading(words("settings.tabs.shortcuts").to_uppercase(), p)).child(card);
        }
        body
    }

    /// The reason an engine question failed, as a line under a heading.
    pub(crate) fn settings_failure(&self, method: &str, what: &str, p: UiPalette) -> Option<Div> {
        self.settings_error(method).map(|error| div().py(rems(0.4)).child(error_note(format!("{what}: {error}"), p)))
    }
}
