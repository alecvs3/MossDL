//! The filter column beside the Explore list.

use gpui_kit::*;

use crate::explore_filter::{GroupBy, SizeBucket, View};
use crate::explore_parts::*;
use crate::file_kind::KINDS;
use crate::form_parts::{hint, switch_mark};
use crate::i18n::t;
use crate::icons::{ic, icon};
use crate::shell_view::MossdlAppView;
use crate::theme::{css, UiPalette};
use crate::widgets::{menu_panel, menu_row};

/// More hosts than this get a box to filter them.
const MANY_HOSTS: usize = 6;
const SIZES: [(SizeBucket, &str, &str); 4] = [
    (SizeBucket::Any, "any", "exploreExt.filterSizeAny"),
    (SizeBucket::Small, "small", "exploreExt.filterSizeSmall"),
    (SizeBucket::Medium, "medium", "exploreExt.filterSizeMedium"),
    (SizeBucket::Large, "large", "exploreExt.filterSizeLarge"),
];
const GROUPS: [(GroupBy, &str); 4] = [(GroupBy::Site, "exploreExt.filterGroupSite"), (GroupBy::Page, "exploreExt.filterGroupPage"), (GroupBy::Kind, "exploreExt.filterGroupFileType"), (GroupBy::Host, "explore.columns.host")];

/// A line to choose: something before the label, and a count after it.
fn choice(id: String, role: Role, label: &str, on: bool, before: impl IntoElement, count: Option<usize>, p: UiPalette) -> crate::test_hook::ObservedStatefulDiv {
    press(id, role, label.to_string())
        .aria_toggled(if on { Toggled::True } else { Toggled::False })
        .w_full()
        .h(css(26.0))
        .flex_none()
        .px(css(6.0))
        .rounded(px(4.0))
        .flex()
        .flex_row()
        .items_center()
        .gap(css(8.0))
        .bg(if on { p.bg_surface_3 } else { rgba(0) })
        .text_size(css(11.5))
        .text_color(if on { p.fg_primary } else { p.fg_secondary })
        .hover(move |s| s.bg(p.bg_surface_3))
        .child(before)
        .child(div().flex_1().min_w_0().truncate().child(label.to_string()))
        .children(count.map(|n| div().flex_none().text_size(css(10.5)).text_color(p.fg_subtle).child(n.to_string())))
}

fn radio(on: bool, p: UiPalette) -> Div {
    div()
        .flex_none()
        .size(css(12.0))
        .rounded_full()
        .border_1()
        .border_color(if on { p.accent } else { p.fg_subtle })
        .bg(if on { p.accent } else { rgba(0) })
        .flex()
        .items_center()
        .justify_center()
        .children(on.then(|| div().size(css(5.0)).rounded_full().bg(rgb(0x101014))))
}

impl MossdlAppView {
    /// Changes the view and works the list out again.
    fn explore_view_changed(&mut self, cx: &mut Context<Self>, change: impl FnOnce(&mut View)) {
        change(&mut self.explore_ui.view);
        self.explore_ui.rows_changed();
        cx.notify();
    }

    fn section(&self, title: &'static str, clear: Option<AnyElement>, body: Vec<AnyElement>, p: UiPalette, cx: &mut Context<Self>) -> Div {
        let open = !self.explore_ui.closed_sections.contains(title);
        // `title` names the section; the words shown follow the language.
        let shown = t(match title {
            "FILE TYPE" => "exploreExt.filterGroupFileType",
            "SIZE" => "exploreExt.filtersSize",
            "GROUP BY" => "exploreExt.filtersGroupBy",
            _ => "explore.columns.host",
        })
        .to_uppercase();
        let head = press(format!("explore-section-{}", title.to_lowercase().replace(' ', "-")), Role::Button, shown.clone())
            .aria_expanded(open)
            .h(css(24.0))
            .flex_1()
            .px(css(6.0))
            .flex()
            .flex_row()
            .items_center()
            .gap(css(6.0))
            .text_size(css(10.0))
            .font_weight(FontWeight::BOLD)
            .text_color(p.fg_subtle)
            .hover(move |s| s.text_color(p.fg_secondary))
            .child(shown)
            .child(crate::motion::arrow(format!("explore-arrow-{title}"), open, 11.0, p.fg_faint))
            .on_click(cx.listener(move |this, _, _, cx| {
                let closed = &mut this.explore_ui.closed_sections;
                if !closed.remove(title) {
                    closed.insert(title);
                }
                cx.notify();
            }));
        div()
            .flex_none()
            .flex()
            .flex_col()
            .child(div().flex().flex_row().items_center().child(head).children(clear))
            .children(open.then_some(body).into_iter().flatten())
    }

    pub(crate) fn render_explore_filters(&self, width: f32, p: UiPalette, window: &Window, cx: &mut Context<Self>) -> impl IntoElement {
        let view = &self.explore_ui.view;
        let counts = &self.explore_ui.listing.counts;
        let changed = view.faceted() || view.group_by != GroupBy::Site || !view.show_low;
        let reset = press("explore-filters-reset", Role::Button, t("common.reset"))
            .text_size(css(10.5))
            .font_weight(FontWeight::SEMIBOLD)
            .text_color(if changed { p.fg_accent } else { p.fg_faint })
            .child(t("common.reset"))
            .on_click(cx.listener(|this, _, _, cx| {
                this.explore_view_changed(cx, |view| {
                    view.clear_filters();
                    (view.group_by, view.show_low) = (GroupBy::Site, true);
                })
            }));
        let head = div()
            .flex_none()
            .h(css(34.0))
            .px(css(6.0))
            .flex()
            .flex_row()
            .items_center()
            .gap(css(7.0))
            .text_size(css(12.0))
            .font_weight(FontWeight::SEMIBOLD)
            .child(icon(ic::SLIDERS, 14.0, p.fg_strong))
            .child(div().flex_1().child(t("exploreExt.filtersLabel")))
            .child(reset);

        let tile = |path, ink: Rgba| div().flex_none().size(css(16.0)).rounded(px(4.0)).bg(Rgba { a: 0.14, ..ink }).flex().items_center().justify_center().child(icon(path, 12.0, ink));
        let mut kinds = vec![choice("explore-kind-all".into(), Role::RadioButton, t("exploreExt.filtersAllFiles"), view.kind.is_empty(), tile(ic::LAYERS, p.fg_secondary), Some(counts.files), p)
            .on_click(cx.listener(|this, _, _, cx| this.explore_view_changed(cx, |view| view.kind.clear())))
            .into_any_element()];
        for kind in KINDS.iter().filter(|k| counts.kinds.contains_key(k.id)) {
            let id = kind.id;
            let row = choice(format!("explore-kind-{id}"), Role::RadioButton, kind.name(), view.kind == id, tile(kind.icon, kind.tint()), counts.kinds.get(id).copied(), p);
            kinds.push(row.on_click(cx.listener(move |this, _, _, cx| this.explore_view_changed(cx, |view| view.kind = id.into()))).into_any_element());
        }
        let mut column = div()
            .id("explore-filters")
            .debug_selector(|| "explore-filters".into())
            .w(css(width))
            .flex_none()
            .h_full()
            .overflow_y_scroll()
            .border_l_1()
            .border_color(p.border_subtle)
            .px(css(9.0))
            .py(css(4.0))
            .flex()
            .flex_col()
            .gap(css(8.0))
            .child(head)
            .child(self.section("FILE TYPE", None, kinds, p, cx));
        if !counts.hosts.is_empty() {
            column = column.child(self.host_section(p, window, cx));
        }
        let sizes = SIZES.map(|(bucket, id, label)| {
            let on = view.size == bucket;
            choice(format!("explore-size-{id}"), Role::RadioButton, t(label), on, radio(on, p), None, p)
                .on_click(cx.listener(move |this, _, _, cx| this.explore_view_changed(cx, |view| view.size = bucket)))
                .into_any_element()
        });
        let describe = self.model.settings.get_bool("general", "exploreRequest") == Some(true);
        let switch = |id: &str, label: &'static str, on: bool| {
            press(id, Role::Switch, label)
                .aria_toggled(if on { Toggled::True } else { Toggled::False })
                .min_h(css(27.0))
                .px(css(6.0))
                .flex()
                .flex_row()
                .items_center()
                .gap(css(8.0))
                .rounded(px(4.0))
                .text_size(css(11.5))
                .text_color(p.fg_secondary)
                .hover(move |s| s.bg(p.bg_surface_3))
                .child(div().flex_1().min_w_0().child(label))
                .child(switch_mark(id, on, p))
        };
        let group = vec![
            self.group_select(p, cx).into_any_element(),
            switch("explore-low", t("exploreExt.filtersShowLowConfidence"), view.show_low)
                .on_click(cx.listener(|this, _, _, cx| this.explore_view_changed(cx, |view| view.show_low = !view.show_low)))
                .into_any_element(),
            switch("explore-describe", t("exploreExt.requestSwitch"), describe)
                .tooltip(hint(t("exploreExt.requestTitle")))
                .on_click(cx.listener(move |this, _, _, cx| {
                    this.explore_describe(!describe, cx);
                    cx.notify();
                }))
                .into_any_element(),
        ];
        column.child(self.section("SIZE", None, sizes.into(), p, cx)).child(self.section("GROUP BY", None, group, p, cx))
    }

    fn host_section(&self, p: UiPalette, window: &Window, cx: &mut Context<Self>) -> Div {
        let view = &self.explore_ui.view;
        let hosts = &self.explore_ui.listing.counts.hosts;
        let inputs = self.explore_ui.inputs.as_ref();
        let wanted = inputs.map(|i| i.hosts.read(cx).value().trim().to_lowercase()).unwrap_or_default();
        let many = hosts.len() > MANY_HOSTS;
        let mut order: Vec<(&String, usize)> = hosts.iter().map(|(host, n)| (host, *n)).filter(|(host, _)| !many || host.contains(&wanted)).collect();
        order.sort_by(|a, b| b.1.cmp(&a.1).then(a.0.cmp(b.0)));
        let mut rows = Vec::new();
        if let Some(inputs) = inputs.filter(|_| many) {
            let focused = inputs.hosts.focus_handle(cx).is_focused(window);
            rows.push(div().pb(css(4.0)).child(field("explore-host-filter", t("exploreExt.filtersFilterHosts"), None, &inputs.hosts, focused, p).h(css(26.0))).into_any_element());
        }
        for (host, count) in order.into_iter().take(200) {
            let (on, name) = (view.hosts.contains(host), host.clone());
            let before = div().flex_none().flex().flex_row().items_center().gap(css(7.0)).child(tick(on_off(on), 13.0, p)).child(site_icon(host, 14.0));
            rows.push(
                choice(format!("explore-host-{host}"), Role::CheckBox, host, on, before, Some(count), p)
                    .on_click(cx.listener(move |this, _, _, cx| {
                        let name = name.clone();
                        this.explore_view_changed(cx, |view| match view.hosts.iter().position(|h| *h == name) {
                            Some(at) => drop(view.hosts.remove(at)),
                            None => view.hosts.push(name),
                        })
                    }))
                    .into_any_element(),
            );
        }
        let clear = (!view.hosts.is_empty()).then(|| {
            bar_button("explore-hosts-clear", t("exploreExt.filtersClear"), None, p).h(css(20.0)).on_click(cx.listener(|this, _, _, cx| this.explore_view_changed(cx, |view| view.hosts.clear()))).into_any_element()
        });
        self.section("HOST", clear, rows, p, cx)
    }

    fn group_select(&self, p: UiPalette, cx: &mut Context<Self>) -> Div {
        let now = GROUPS.iter().find(|(by, _)| *by == self.explore_ui.view.group_by).map_or("exploreExt.filterGroupSite", |(_, label)| label);
        let now = t(now);
        let select = press("explore-group", Role::ComboBox, format!("{}: {now}", t("exploreExt.filtersGroupBy")))
            .aria_expanded(self.explore_ui.group_menu)
            .h(css(26.0))
            .my(css(3.0))
            .px(css(9.0))
            .rounded(px(5.0))
            .border_1()
            .border_color(p.border)
            .bg(p.bg_surface_2)
            .flex()
            .flex_row()
            .items_center()
            .text_size(css(12.0))
            .hover(move |s| s.border_color(p.border_strong))
            .child(div().flex_1().child(now))
            .child(icon(ic::CHEVRON_DOWN, 13.0, p.fg_muted))
            .on_click(cx.listener(|this, _, _, cx| {
                this.explore_ui.group_menu = !this.explore_ui.group_menu;
                cx.notify();
            }));
        let menu = self.explore_ui.group_menu.then(|| {
            let mut panel = menu_panel(p).w_full().occlude().on_mouse_down_out(cx.listener(|this, _, _, cx| {
                this.explore_ui.group_menu = false;
                cx.notify();
            }));
            for (by, label) in GROUPS {
                let on = by == self.explore_ui.view.group_by;
                let id = match by {
                    GroupBy::Site => "explore-group-site",
                    GroupBy::Page => "explore-group-page",
                    GroupBy::Kind => "explore-group-file-type",
                    GroupBy::Host => "explore-group-host",
                };
                panel = panel.child(menu_row(id, on.then_some(ic::CHECK), on, t(label).into(), None, true, p).on_click(cx.listener(move |this, _, _, cx| {
                    this.explore_ui.group_menu = false;
                    this.explore_view_changed(cx, |view| view.group_by = by);
                })));
            }
            deferred(div().absolute().top(css(32.0)).left_0().right_0().child(panel)).with_priority(3)
        });
        div().relative().child(select).children(menu)
    }
}

