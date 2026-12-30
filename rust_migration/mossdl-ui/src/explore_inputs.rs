//! The boxes of the Explore page, and where its keys go.

use gpui_kit::component::input::{InputEvent, InputState, TextareaState};
use gpui_kit::*;

use crate::explore_search::as_url;
use crate::explore_state::ExploreUi;
use crate::i18n::t;
use crate::shell_view::MossdlAppView;

pub struct Inputs {
    pub address: Entity<InputState>,
    pub query: Entity<InputState>,
    pub request: Entity<InputState>,
    pub hosts: Entity<InputState>,
    pub username: Entity<InputState>,
    pub password: Entity<InputState>,
    pub cookies: Entity<TextareaState>,
    /// Holds the focus while the user works with the list.
    pub list: FocusHandle,
    /// Text the search box should show, set by a button instead of typing.
    pub pending_query: Option<String>,
    _subscriptions: Vec<Subscription>,
}

impl Inputs {
    /// Whether the user is typing in one of the boxes, so single keys belong to it.
    pub fn typing(&self, window: &Window, cx: &App) -> bool {
        [&self.address, &self.query, &self.request, &self.hosts, &self.username, &self.password].iter().any(|i| i.focus_handle(cx).is_focused(window))
            || self.cookies.focus_handle(cx).is_focused(window)
    }
}

impl ExploreUi {
    pub fn set_query(&mut self, query: String) {
        self.view.query = query;
        self.view.open.retain(|key, _| !key.starts_with("search:"));
        self.rows_changed();
    }

    /// Shows the current search in its box at the next frame.
    pub fn sync_query(&mut self) {
        let query = self.view.query.clone();
        if let Some(inputs) = &mut self.inputs {
            inputs.pending_query = Some(query);
        }
    }
}

impl MossdlAppView {
    pub(crate) fn focus_explore_list(&self, window: &mut Window, cx: &mut Context<Self>) {
        if let Some(inputs) = &self.explore_ui.inputs {
            window.focus(&inputs.list, cx);
        }
    }

    pub(crate) fn ensure_explore_inputs(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        if let Some(inputs) = &mut self.explore_ui.inputs {
            let query = inputs.query.clone();
            let shown = query.read(cx).value().to_string();
            if let Some(text) = inputs.pending_query.take().filter(|text| *text != shown) {
                query.update(cx, |state, cx| state.set_value(text, window, cx));
            }
            return;
        }
        let mut line = |hint: &'static str| cx.new(|cx| InputState::new(window, cx).placeholder(hint));
        let address = line(t("exploreExt.exploreAddressPlaceholder"));
        let query = line(t("exploreExt.searchBarPlaceholder"));
        let request = line(t("exploreExt.requestPlaceholder"));
        let hosts = line(t("exploreExt.filtersFilterHosts"));
        let username = line(t("exploreExt.authUsernamePlaceholder"));
        let password = cx.new(|cx| InputState::new(window, cx).placeholder(t("exploreExt.authPasswordPlaceholder")).masked(true));
        let cookies = cx.new(|cx| TextareaState::new(window, cx).placeholder(t("exploreExt.authCookiesPlaceholder")).rows(3));
        let entered = |ev: &InputEvent| matches!(ev, InputEvent::PressEnter { .. });
        let changed = |ev: &InputEvent| matches!(ev, InputEvent::Change);
        let mut subs = Vec::new();
        for input in [&address, &request] {
            subs.push(cx.subscribe_in(input, window, move |this, _, ev: &InputEvent, window, cx| {
                if entered(ev) {
                    this.explore_submit(window, cx);
                }
                cx.notify();
            }));
        }
        subs.push(cx.subscribe_in(&query, window, move |this, state, ev: &InputEvent, window, cx| {
            let text = state.read(cx).value().to_string();
            if changed(ev) && text != this.explore_ui.view.query {
                this.explore_ui.set_query(text);
            } else if let Some(url) = as_url(&text).filter(|_| entered(ev)) {
                // An address in the search box is explored, not searched for.
                let url = url.to_string();
                state.update(cx, |state, cx| state.set_value("", window, cx));
                this.explore_ui.set_query(String::new());
                this.explore_address(&url, cx);
            }
            cx.notify();
        }));
        subs.push(cx.subscribe_in(&hosts, window, |_, _, _: &InputEvent, _, cx| cx.notify()));
        subs.push(cx.subscribe_in(&username, window, move |this, state, ev: &InputEvent, _, cx| {
            if changed(ev) {
                this.explore_ui.auth.username = state.read(cx).value().to_string();
            }
            cx.notify();
        }));
        subs.push(cx.subscribe_in(&password, window, move |this, state, ev: &InputEvent, _, cx| {
            if changed(ev) {
                this.explore_ui.auth.password = state.read(cx).value().to_string();
            }
            cx.notify();
        }));
        subs.push(cx.subscribe_in(&cookies, window, move |this, state, ev: &InputEvent, _, cx| {
            if changed(ev) {
                this.explore_ui.auth.cookies = state.read(cx).value().to_string();
            }
            cx.notify();
        }));
        let list = cx.focus_handle();
        self.explore_ui.inputs = Some(Inputs { address, query, request, hosts, username, password, cookies, list, pending_query: None, _subscriptions: subs });
    }

    pub(crate) fn clear_explore_auth(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        self.explore_ui.auth = Default::default();
        if let Some(inputs) = &self.explore_ui.inputs {
            for input in [inputs.username.clone(), inputs.password.clone()] {
                input.update(cx, |state, cx| state.set_value("", window, cx));
            }
            inputs.cookies.clone().update(cx, |state, cx| state.set_value("", window, cx));
        }
    }
}
