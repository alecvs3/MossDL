//! The Explore page: address bar, list, filters and the bar below. Laid out as ExplorePage.tsx.

use std::rc::Rc;

use gpui_kit::component::v_virtual_list;
use gpui_kit::*;

pub use crate::explore_state::ExploreUi;

use crate::column_layout::ResolvedColumn;
use crate::column_store::TableId;
use crate::explore_columns::{row_height, ExploreLayout};
use crate::explore_parts::*;
use crate::form_parts::{empty_note, hint};
use crate::i18n::{fill, t};
use crate::icons::ic;
use crate::shell_view::MossdlAppView;
use crate::test_hook::ObserveExt as _;
use crate::theme::{css, UiPalette};

/// Width of the app's own navigation, in rems.
pub(crate) const NAVIGATION: f32 = 5.5;

impl MossdlAppView {
    pub(crate) fn render_explore_page(&mut self, p: UiPalette, window: &mut Window, cx: &mut Context<Self>) -> Div {
        self.ensure_explore_inputs(window, cx);
        self.sync_explore(cx);
        self.explore_update();
        // Keys belong to the list while nothing else holds them.
        if self.root_has_focus(window) {
            self.focus_explore_list(window, cx);
        }
        let scale: f32 = css(1.0).to_pixels(window.rem_size()).into();
        let page = f32::from(window.viewport_size().width - window.rem_size() * NAVIGATION) / scale;
        let filters = !self.explore_ui.filters_closed;
        let layout = ExploreLayout::fit(page, filters);
        self.update_explore_fit_cache();
        let avail_css = self.columns_ui.measured_width_css(TableId::Explore, scale, layout.list_width);
        let columns = Rc::new(self.columns_ui.resolve(TableId::Explore, avail_css));
        let handle = self.explore_ui.inputs.as_ref().map(|i| i.list.clone());

        let list = div()
            .flex_1()
            .min_w_0()
            .h_full()
            .flex()
            .flex_col()
            .child(self.render_explore_titles(&columns, p, window, cx))
            .child(self.render_explore_list(columns, scale, p, cx));
        let mut root = div()
            .debug_selector(|| "explore-page".into())
            .relative()
            .flex_1()
            .min_w_0()
            .h_full()
            .flex()
            .flex_col()
            .on_key_down(cx.listener(Self::on_explore_key))
            .child(self.explore_head(layout, p, window, cx))
            .children(self.render_explore_banner(p, cx))
            .child(
                div()
                    .flex_1()
                    .min_h_0()
                    .flex()
                    .flex_row()
                    .child(list)
                    .children(filters.then(|| self.render_explore_filters(layout.side, p, window, cx))),
            )
            .child(self.render_explore_status(layout.narrow, p, cx))
            .children(self.render_explore_menu(p, cx))
            .children(self.render_explore_verify(p, cx))
            .children(self.render_page_window(p, window, cx))
            .children(self.render_stream_window(p, cx));
        if let Some(handle) = handle {
            root = root.track_focus(&handle);
        }
        root
    }

    fn render_explore_list(
        &mut self,
        columns: Rc<Vec<ResolvedColumn<'static>>>,
        scale: f32,
        p: UiPalette,
        cx: &mut Context<Self>,
    ) -> AnyElement {
        let rows = self.explore_ui.listing.rows.clone();
        if rows.is_empty() {
            return self.explore_empty(p, cx).into_any_element();
        }
        let sizes: Rc<Vec<Size<Pixels>>> = Rc::new(
            rows.iter()
                .map(|row| {
                    let (height, above) = row_height(row);
                    size(px(0.0), px((height + above) * scale))
                })
                .collect(),
        );
        self.explore_ui.row_heights = sizes.clone();
        div()
            .id("explore-list")
            .observe()
            .debug_selector(|| "explore-list".into())
            .role(Role::Tree)
            .aria_label(t("exploreExt.exploreLinksGridAria"))
            .aria_row_count(rows.len())
            .flex_1()
            .min_h_0()
            .child(
                v_virtual_list(cx.entity(), "explore-rows", sizes, move |this, range, _, cx| {
                    range.map(|at| this.explore_row(at, &columns, p, cx)).collect::<Vec<_>>()
                })
                .track_scroll(&self.explore_ui.scroll),
            )
            .into_any_element()
    }

    fn explore_empty(&self, p: UiPalette, cx: &mut Context<Self>) -> Div {
        let empty = div().debug_selector(|| "explore-empty".into()).flex_1().min_h_0();
        if self.explore_ui.listing.tree.is_empty() {
            let detail = t("exploreExt.exploreEmptySubtitle");
            return empty.child(empty_note(Some(ic::GLOBE), t("exploreExt.exploreEmptyTitle"), Some(detail), p));
        }
        let (query, faceted) = (self.explore_ui.view.query.trim(), self.explore_ui.view.faceted());
        let text = if query.is_empty() { t("exploreExt.exploreNoMatchFilters").to_string() } else { fill("exploreExt.exploreNoMatchQuery", &[("query", query)]) };
        let clear = match (query.is_empty(), faceted) {
            (false, true) => t("exploreExt.exploreClearSearchAndFilters"),
            (false, false) => t("exploreExt.exploreClearSearch"),
            _ => t("exploreExt.exploreClearFilters"),
        };
        let button = press("explore-clear-filters", Role::Button, clear).text_color(p.fg_accent).child(clear).on_click(cx.listener(|this, _, _, cx| {
            this.explore_ui.view.clear_filters();
            this.explore_ui.view.show_low = true;
            this.explore_ui.set_query(String::new());
            this.explore_ui.sync_query();
            cx.notify();
        }));
        empty.child(empty_note(None, &text, None, p).child(button))
    }

    fn explore_head(&self, columns: ExploreLayout, p: UiPalette, window: &Window, cx: &mut Context<Self>) -> Div {
        let head = div().flex_none().w_full().border_b_1().border_color(p.border_subtle).flex().flex_row();
        let Some(inputs) = self.explore_ui.inputs.as_ref() else { return head };
        let focused = |input: &Entity<_>| input.focus_handle(cx).is_focused(window);
        let recent = !self.explore_ui.recent.is_empty();
        let mut address = field("explore-address", t("exploreExt.exploreAddressAria"), Some(ic::GLOBE), &inputs.address, focused(&inputs.address), p).flex_1();
        if !columns.narrow {
            address = address.child(key_cap("Ctrl+L", p));
        }
        address = address.child(small_button("explore-recent", t("exploreExt.exploreRecentlyExplored"), ic::CHEVRON_DOWN, 14.0, p).opacity(if recent { 1.0 } else { 0.4 }).on_click(cx.listener(
            move |this, event: &ClickEvent, _, cx| {
                if recent {
                    this.open_recent(event.position());
                    cx.notify();
                }
            },
        )));
        let describe = self.model.settings.get_bool("general", "exploreRequest") == Some(true);
        let request = describe.then(|| field("explore-request", t("exploreExt.requestLabel"), None, &inputs.request, focused(&inputs.request), p).flex_1());
        let on = self.explore_ui.use_browser;
        let browser = press("explore-use-browser", Role::CheckBox, t("exploreExt.exploreUseBrowser"))
            .aria_toggled(toggled(on_off(on)))
            .flex_none()
            .flex()
            .flex_row()
            .items_center()
            .gap(css(7.0))
            .text_size(css(11.5))
            .text_color(p.fg_secondary)
            .tooltip(hint(t("exploreExt.exploreUseBrowserTitle")))
            .child(tick(on_off(on), 13.0, p))
            .child(t("exploreExt.exploreUseBrowser"))
            .on_click(cx.listener(|this, _, _, cx| {
                this.explore_ui.use_browser = !this.explore_ui.use_browser;
                cx.notify();
            }));
        let running = self.explore_ui.facts.crawls.iter().any(|c| c.loading);
        let stop = running.then(|| {
            crate::widgets::button("explore-stop", t("shellExt.toolbarStop"), None, crate::widgets::ButtonKind::Secondary, true, p).flex_none().on_click(cx.listener(|this, _, _, cx| {
                this.explore_stop(cx);
                cx.notify();
            }))
        });
        let ready = !inputs.address.read(cx).value().trim().is_empty();
        let go = main_button("explore-go", t("nav.explore"), None, 30.0, ready, p).on_click(cx.listener(|this, _, window, cx| {
            this.explore_submit(window, cx);
            cx.notify();
        }));
        let searching = !self.explore_ui.view.query.is_empty();
        let mut search = field("explore-search", t("exploreExt.searchBarAriaLabel"), Some(ic::SEARCH), &inputs.query, focused(&inputs.query), p).flex_1();
        search = search.child(if searching {
            small_button("explore-search-clear", t("exploreExt.exploreClearSearch"), ic::CLOSE, 13.0, p).on_click(cx.listener(|this, _, _, cx| {
                this.explore_ui.set_query(String::new());
                this.explore_ui.sync_query();
                cx.notify();
            }))
        } else {
            small_button("explore-search-help", t("exploreExt.searchBarFilters"), ic::INFO, 14.0, p).on_click(cx.listener(|this, event: &ClickEvent, _, cx| {
                this.open_search_help(event.position());
                cx.notify();
            }))
        });
        let (checking, shown) = (self.explore_ui.checking, !self.explore_ui.filters_closed);
        let any = !self.explore_ui.listing.rows.is_empty();
        head.child(
            div()
                .flex_1()
                .min_w_0()
                .px(css(12.0))
                .py(css(10.0))
                .flex()
                .flex_row()
                .items_center()
                .gap(css(8.0))
                .child(address)
                .children(request)
                .child(browser)
                .child(self.render_explore_auth(p, window, cx))
                .children(stop)
                .child(go),
        )
        .child(
            div()
                .flex_none()
                .w(css(columns.side))
                .border_l_1()
                .border_color(p.border_subtle)
                .px(css(9.0))
                .py(css(10.0))
                .flex()
                .flex_row()
                .items_center()
                .gap(css(6.0))
                .child(search)
                .child(tool_button("explore-check-links", t("native.checkVisibleLinks"), ic::CHECK, checking, p).opacity(if any && !checking { 1.0 } else { 0.6 }).on_click(cx.listener(|this, _, _, cx| {
                    this.explore_check_links(cx);
                    cx.notify();
                })))
                .child(tool_button("explore-toggle-filters", t("exploreExt.exploreShowFiltersAria"), ic::SLIDERS, shown, p).aria_toggled(toggled(on_off(shown))).on_click(cx.listener(|this, _, _, cx| {
                    this.explore_ui.filters_closed = !this.explore_ui.filters_closed;
                    cx.notify();
                }))),
        )
    }
}
