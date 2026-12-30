//! The window for `page_window`.

use gpui_kit::*;

use crate::captcha_click::click_share;
use crate::dialog::dlg;
use crate::explore_view::NAVIGATION;
use crate::i18n::t;
use crate::shell_view::MossdlAppView;
use crate::test_hook::ObserveExt as _;
use crate::theme::{css, UiPalette};
use crate::widgets::{button, ButtonKind};

/// The size of the engine's page.
const SHAPE: (f32, f32) = (1100.0, 720.0);

impl MossdlAppView {
    /// Every key belongs to the window while it is open. Returns whether there is one.
    pub(crate) fn page_window_key(&mut self, key: &str, cx: &mut Context<Self>) -> bool {
        if self.explore_ui.page_window.is_none() {
            return false;
        }
        let by = match key {
            "escape" => {
                self.close_page_window(cx);
                return true;
            }
            "down" => 80.0,
            "up" => -80.0,
            "pagedown" => 600.0,
            "pageup" => -600.0,
            _ => return true,
        };
        self.scroll_page(0.5, 0.5, by, cx);
        true
    }

    pub(crate) fn render_page_window(&self, p: UiPalette, window: &Window, cx: &mut Context<Self>) -> Option<impl IntoElement> {
        let ui = self.explore_ui.page_window.as_ref()?;
        let (open, title, ended) = (ui.is_open(), ui.title(), ui.ended());
        let notice = match ui.view["notice"].as_str() {
            Some("changed") => t("exploreExt.pageChanged"),
            Some("advert_closed") => t("exploreExt.pageAdvertClosed"),
            _ => t("exploreExt.pageHint"),
        };
        let says = ended.clone().unwrap_or_else(|| notice.into());
        // As large as the Explore page allows, in the shape of the page, so that a share of it is a share of the page.
        let room = window.viewport_size() - size(window.rem_size() * NAVIGATION + px(60.0), css(130.0).to_pixels(window.rem_size()) + px(150.0));
        let width = room.width.min(room.height * (SHAPE.0 / SHAPE.1)).min(px(SHAPE.0)).max(px(280.0));
        let area = div().relative().flex_none().w(width).h(width * (SHAPE.1 / SHAPE.0)).bg(p.bg_surface).flex().items_center().justify_center().overflow_hidden();
        let area = match &ui.picture {
            Some(picture) => {
                let (measure, clicked, turned) = (ui.bounds.clone(), ui.bounds.clone(), ui.bounds.clone());
                area.child(
                    div()
                        .id("page-window-picture")
                        .observe()
                        .debug_selector(|| "page-window-picture".into())
                        .role(Role::Image)
                        .aria_label(title.clone())
                        .absolute()
                        .inset_0()
                        .opacity(if open { 1.0 } else { 0.45 })
                        .cursor(if open { CursorStyle::PointingHand } else { CursorStyle::Arrow })
                        .child(img(picture.clone()).size_full())
                        .child(canvas(move |area, _, _| measure.set(area), |_, _, _, _| {}).absolute().inset_0())
                        .on_click(cx.listener(move |this, event: &ClickEvent, _, cx| {
                            if let Some((x, y)) = click_share(event.position(), clicked.get()) {
                                this.act_on_page("press", x, y, 0.0, cx);
                            }
                        }))
                        .on_scroll(cx.listener(move |this, event: &ScrollEvent, _, cx| {
                            cx.stop_propagation();
                            let by = -f32::from(event.delta.pixel_delta(px(32.0)).y);
                            if let Some((x, y)) = click_share(event.position, turned.get()) {
                                this.scroll_page(x, y, by, cx);
                            }
                        })),
                )
            }
            None if ended.is_none() => area.child(t("exploreExt.pageOpening")),
            None => area,
        };
        let url = ui.page.url.clone();
        let small = |id: &str, label: &str, on: bool| button(id, label, None, ButtonKind::Secondary, on, p);
        let foot = div()
            .flex()
            .flex_row()
            .items_center()
            .gap(dlg(8.0))
            .child(small("page-window-back", t("common.back"), open && ui.view["can_go_back"] == true).on_click(cx.listener(|this, _, _, cx| this.act_on_page("back", 0.0, 0.0, 0.0, cx))))
            .child(div().flex_1())
            .child(small("page-window-browser", t("routesExt.openInBrowser"), true).on_click(cx.listener(move |this, _, _, cx| {
                this.explore_open_external(url.clone(), cx);
                this.close_page_window(cx);
            })))
            .child(small("page-window-close", t("common.close"), true).on_click(cx.listener(|this, _, _, cx| this.close_page_window(cx))));
        let panel = div()
            .id("page-window")
            .observe()
            .debug_selector(|| "page-window".into())
            .role(Role::Dialog)
            .aria_label(title.clone())
            .px(px(18.0))
            .py(px(14.0))
            .rounded(px(8.0))
            .bg(p.bg_modal)
            .border_1()
            .border_color(p.border_strong)
            .shadow_xl()
            .flex()
            .flex_col()
            .gap(dlg(10.0))
            .text_size(dlg(11.5))
            .text_color(p.fg_secondary)
            .child(div().text_size(dlg(13.5)).font_weight(FontWeight::SEMIBOLD).text_color(p.fg_primary).child(title))
            .child(div().id("page-window-says").observe().role(Role::Status).aria_label(says.clone()).max_w(width).child(says))
            .child(area)
            .child(foot);
        Some(deferred(div().absolute().inset_0().occlude().bg(p.bg_backdrop).flex().items_center().justify_center().child(panel)).with_priority(6))
    }
}
