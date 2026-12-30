//! The Plugins tab: every site the engine knows, with a switch for each.

use std::collections::HashMap;

use gpui_kit::*;
use serde_json::{json, Value};

use crate::form_parts::{empty_note, error_note};
use crate::i18n::{fill, t};
use crate::icons::{ic, icon};
use crate::settings_controls::{boxed, toggle};
use crate::shell_view::MossdlAppView;
use crate::tabs::{tab_state, TabStrip, TabsLie};
use crate::test_hook::ObserveExt as _;
use crate::theme::UiPalette;
use crate::widgets::{badge, Reachable as _};

const REQUEST_URL: &str = "https://github.com/alecvs3/MossDL/issues/new?template=plugin_request.yml";

const CATEGORIES: &[(&str, &str)] = &[
    ("all", "common.all"),
    ("cloud", "settingsExt.pluginCatCloud"),
    ("file-host", "settingsExt.pluginCatFileHost"),
    ("video", "settingsExt.pluginCatVideo"),
    ("images", "settingsExt.pluginCatImages"),
    ("audio", "settingsExt.pluginCatAudio"),
    ("social", "settingsExt.pluginCatSocial"),
    ("any-site", "settingsExt.pluginCatAnySite"),
];

const FEATURES: &[(&str, &str)] = &[
    ("folders", "settingsExt.pluginFeatFolders"),
    ("ranges", "settingsExt.pluginFeatRanges"),
    ("accounts", "settingsExt.pluginFeatAccounts"),
    ("encrypted", "settingsExt.pluginFeatEncrypted"),
    ("passwords", "settingsExt.pluginFeatPasswords"),
    ("browser", "settingsExt.pluginFeatBrowser"),
];

#[derive(Default)]
pub(crate) struct PluginsUi {
    category: &'static str,
    /// What the engine answered to a switch, until the next refresh carries it.
    answered: HashMap<String, bool>,
}

/// "mega.nz", "bunkr.cr +7", or what a pattern-only plugin covers.
fn host_summary(hosts: &[&str]) -> String {
    let named: Vec<&&str> = hosts.iter().filter(|h| !h.contains('*')).collect();
    match named.as_slice() {
        [] if hosts.iter().any(|h| *h != "*") => t("settingsExt.pluginHostsSoftware").into(),
        [] => t("settingsExt.pluginHostsAny").into(),
        [one] => one.to_string(),
        [first, rest @ ..] => format!("{first} +{}", rest.len()),
    }
}

/// The capabilities that are on. The engine sends a list, the native snapshot a map.
fn features(plugin: &Value) -> Vec<&'static str> {
    let has = |name: &str| match &plugin["capabilities"] {
        Value::Array(list) => list.iter().any(|c| c == name),
        map => map[name] == true,
    };
    FEATURES.iter().filter(|(id, _)| has(id)).map(|f| t(f.1)).collect()
}

impl MossdlAppView {
    pub(crate) fn plugins_tab(&mut self, body: Div, p: UiPalette, window: &mut Window, cx: &mut Context<Self>) -> Div {
        let all = match self.settings_list("providers") {
            Ok(all) => all,
            Err(reason) => return body.child(div().pt(rems(1.0)).child(error_note(reason, p))),
        };
        let search = self.settings_box("plugin-search", "", t("settingsExt.pluginsSearchPlaceholder"), false, None, window, cx);
        let query = self.settings_typed("plugin-search", cx).to_lowercase();
        let category = match self.settings_ui.plugins.category {
            "" => "all",
            chosen => chosen,
        };
        let name = |plugin: &Value| plugin["display_name"].as_str().unwrap_or_default().to_lowercase();
        let mut shown: Vec<&Value> = all
            .iter()
            .filter(|plugin| category == "all" || plugin["category"] == category)
            .filter(|plugin| {
                query.is_empty()
                    || name(plugin).contains(&query)
                    || plugin["hosts"].as_array().into_iter().flatten().any(|h| h.as_str().is_some_and(|h| h.contains(&query)))
            })
            .collect();
        shown.sort_by_key(|plugin| name(plugin));

        let mut chips = div().flex().flex_wrap().gap(rems(0.3)).py(rems(0.6));
        for (at, &(id, label)) in CATEGORIES.iter().enumerate() {
            let label = t(label);
            let on = category == id;
            let chip = div().id(SharedString::from(format!("plcat-{id}"))).observe().debug_selector(move || format!("plcat-{id}"));
            chips = chips.child(
                tab_state(chip, at, CATEGORIES.len(), on)
                    .aria_label(label)
                    .px(rems(0.6))
                    .py(rems(0.2))
                    .rounded_full()
                    .border_1()
                    .border_color(if on { p.accent_line } else { p.border })
                    .bg(if on { p.bg_nav_active } else { rgba(0) })
                    .hover(move |s| s.border_color(p.border_strong))
                    .cursor_pointer()
                    .text_size(rems(0.7))
                    .text_color(if on { p.fg_accent } else { p.fg_secondary })
                    .child(label)
                    .on_click(cx.listener(move |this, _, _, cx| {
                        this.settings_ui.plugins.category = id;
                        cx.notify();
                    })),
            );
        }
        let mut grid = div().flex().flex_row().flex_wrap().gap(rems(0.55));
        for plugin in &shown {
            grid = grid.child(self.plugin_card(plugin, p, cx));
        }
        grid = grid.child(request_card(p));
        body.child(
            div()
                .pt(rems(0.8))
                .flex()
                .items_center()
                .gap(rems(1.0))
                .child(div().flex_1().min_w_0().text_size(rems(0.72)).text_color(p.fg_muted).child(fill("settingsExt.pluginsDescription", &[("count", &all.len().to_string())])))
                .child(boxed("plugin-search", t("settingsExt.pluginsSearchAria"), &search, 180.0, p)),
        )
        .child(TabStrip {
            id: "plugin-categories",
            label: t("settingsExt.pluginsCategoryAria").into(),
            lie: TabsLie::Across,
            tabs: chips,
            at: CATEGORIES.iter().position(|(id, _)| *id == category).unwrap_or(0),
            count: CATEGORIES.len(),
            pick: Box::new(cx.listener(|this, at: &usize, _, cx| {
                this.settings_ui.plugins.category = CATEGORIES[*at].0;
                cx.notify();
            })),
            palette: p,
        })
        .children(shown.is_empty().then(|| empty_note(None, &fill("settingsExt.pluginsNoMatches", &[("query", &query)]), None, p)))
        .child(grid)
    }

    fn plugin_card(&self, plugin: &Value, p: UiPalette, cx: &mut Context<Self>) -> impl IntoElement {
        let id = plugin["id"].as_str().unwrap_or_default().to_string();
        let title = plugin["display_name"].as_str().filter(|n| !n.is_empty()).unwrap_or(&id).to_string();
        let hosts: Vec<&str> = plugin["hosts"].as_array().into_iter().flatten().filter_map(Value::as_str).collect();
        let enabled = self.settings_ui.plugins.answered.get(&id).copied().unwrap_or(plugin["enabled"] != false);
        let selector = format!("plugin-{id}");
        let switch_id = format!("sw-plugin-{id}");
        let (chosen, name) = (id.clone(), title.clone());
        div()
            .id(SharedString::from(selector.clone()))
            .observe()
            .debug_selector(move || selector)
            .role(Role::Article)
            .aria_label(title.clone())
            .w(rems(15.0))
            .p(rems(0.6))
            .rounded(px(8.0))
            .bg(p.bg_card)
            .border_1()
            .border_color(p.border_subtle)
            .flex()
            .gap(rems(0.55))
            .child(div().flex().gap(rems(0.55)).flex_1().min_w_0().when_off(enabled).child(badge("providers", &id, &title, 24.0)).child(
                div()
                    .flex_1()
                    .min_w_0()
                    .flex()
                    .flex_col()
                    .gap(px(2.0))
                    .child(div().truncate().text_size(rems(0.78)).text_color(p.fg_primary).child(title.clone()))
                    .child(div().truncate().text_size(rems(0.68)).text_color(p.fg_muted).child(host_summary(&hosts)))
                    .child(div().flex().flex_wrap().gap(px(3.0)).children(features(plugin).into_iter().map(|feature| {
                        div().px(rems(0.3)).rounded(px(3.0)).bg(p.bg_surface_2).text_size(rems(0.62)).text_color(p.fg_secondary).child(feature)
                    }))),
            ))
            .child(toggle(&switch_id, &title, enabled, true, p).on_click(cx.listener(move |this, _, _, cx| {
                this.set_plugin(chosen.clone(), name.clone(), !enabled, cx);
            })))
    }

    fn set_plugin(&mut self, id: String, name: String, enabled: bool, cx: &mut Context<Self>) {
        let params = json!({ "plugin_id": id, "enabled": enabled });
        self.call("set_plugin_state", params, cx, move |this, answer, cx| {
            match answer {
                Ok(result) => {
                    this.settings_ui.plugins.answered.insert(id, result["enabled"].as_bool().unwrap_or(enabled));
                }
                Err(error) => this.push_toast(fill("settingsExt.pluginToggleError", &[("id", &name), ("error", &error.to_string())])),
            }
            this.refresh(cx);
        });
    }
}

/// Plugins that are off are faded.
trait FadeOff: Styled + Sized {
    fn when_off(self, enabled: bool) -> Self {
        if enabled {
            self
        } else {
            self.opacity(0.5)
        }
    }
}

impl FadeOff for Div {}

fn request_card(p: UiPalette) -> impl IntoElement {
    div()
        .id("plugin-request")
        .observe()
        .debug_selector(|| "plugin-request".into())
        .role(Role::Link)
        .reachable(p)
        .aria_label(t("settingsExt.pluginRequestTitle"))
        .w(rems(15.0))
        .p(rems(0.6))
        .rounded(px(8.0))
        .border_1()
        .border_dashed()
        .border_color(p.border_strong)
        .hover(move |s| s.bg(p.bg_surface_2))
        .cursor_pointer()
        .flex()
        .items_center()
        .gap(rems(0.55))
        .child(icon(ic::PLUS, 18.0, p.fg_muted))
        .child(
            div()
                .flex_1()
                .child(div().text_size(rems(0.78)).text_color(p.fg_primary).child(t("settingsExt.pluginRequestTitle")))
                .child(div().text_size(rems(0.68)).text_color(p.fg_muted).child(t("settingsExt.pluginRequestSub"))),
        )
        .child(icon(ic::EXTERNAL_LINK, 12.0, p.fg_muted))
        .on_click(|_, _, cx| crate::opener::browse(REQUEST_URL, cx))
}

#[cfg(test)]
mod tests {
    use super::{features, host_summary};
    use serde_json::json;

    #[test]
    fn hosts_and_features_read_both_engine_shapes() {
        assert_eq!(host_summary(&["mega.nz"]), "mega.nz");
        assert_eq!(host_summary(&["a.cr", "b.cr", "*.c"]), "a.cr +1");
        assert_eq!(host_summary(&["*"]), "Any site");
        assert_eq!(features(&json!({ "capabilities": ["ranges", "folders"] })), ["Folders", "Multi-connection"]);
        assert_eq!(features(&json!({ "capabilities": { "ranges": true, "folders": false } })), ["Multi-connection"]);
    }
}
