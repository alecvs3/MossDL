//! The toolbar under the title bar and the page rail on the left.

use gpui_kit::prelude::FluentBuilder as _;
use gpui_kit::*;
use mossdl_ui_model::actions::UiAction;
use mossdl_ui_model::downloads::compute_toolbar_buttons;

use crate::i18n::{fill, tr};
use crate::icons::{ic, icon};
use crate::shell_view::MossdlAppView;
use crate::test_hook::ObserveExt as _;
use crate::theme::UiPalette;
use crate::widgets::Reachable as _;

/// Button, icon, key of its text, colour on dark themes, colour on the light theme, divider after it.
const TOOLBAR: &[(&str, &str, &str, u32, u32, bool)] = &[
    ("resume", ic::PLAY_ALL, "shellExt.toolbarResume", 0x34d399, 0x0f7a55, false),
    ("pause", ic::PAUSE_ALL, "shellExt.toolbarPause", 0xf59e0b, 0x9a6700, false),
    ("stop", ic::STOP_ALL, "shellExt.toolbarStop", 0xf87171, 0xc42b1c, true),
    ("retry", ic::REFRESH_CW, "shellExt.toolbarRetry", 0xa78bfa, 0x6d4fd6, false),
    ("dedupe", ic::DEDUPE, "shellExt.toolbarDedupe", 0xf59e0b, 0xb45309, false),
    ("clear", ic::CLEAR_DONE, "shellExt.toolbarClear", 0x94a3b8, 0x4b5b70, false),
    ("folder", ic::FOLDER, "shellExt.toolbarFolder", 0x60a5fa, 0x1d64c8, true),
    ("delete", ic::TRASH, "shellExt.toolbarDelete", 0xfb7185, 0xc2264a, false),
    ("copy", ic::CLIPBOARD_LIST, "shellExt.toolbarCopy", 0x38bdf8, 0x0b72a6, false),
    ("add-url", ic::PLUS, "shellExt.toolbarAddUrl", 0x22d3ee, 0x0a7f95, false),
];

const PAGES: &[(&str, &str, &str)] = &[
    ("downloads", ic::DOWNLOAD, "nav.downloads"),
    ("explore", ic::GLOBE, "nav.explore"),
    ("captchas", ic::CAPTCHAS, "nav.captchas"),
    ("routes", ic::ROUTES, "nav.connections"),
    ("history", ic::HISTORY, "nav.history"),
    ("settings", ic::SETTINGS, "nav.settings"),
];

fn alpha(color: Rgba, a: f32) -> Rgba {
    Rgba { a, ..color }
}

impl MossdlAppView {
    pub(crate) fn render_toolbar(&mut self, p: UiPalette, cx: &mut Context<Self>) -> impl IntoElement {
        let enabled = compute_toolbar_buttons(&self.model.downloads, &self.model.selection);
        let mark = self.tour_mark("toolbar");
        let mut toolbar = div()
            .id("toolbar")
            .observe()
            .debug_selector(|| "toolbar".into())
            .relative()
            .child(mark)
            .role(Role::Toolbar)
            .flex_none()
            .w_full()
            .h(rems(3.25))
            .px(rems(0.75))
            .bg(p.bg_toolbar)
            .border_b_1()
            .border_color(p.border_subtle)
            .flex()
            .flex_row()
            .items_center()
            .gap(rems(0.125));

        for &(variant, glyph, label, dark, light, divider) in TOOLBAR {
            let label = SharedString::from(tr(label).to_uppercase());
            let on = enabled.get(variant).copied().unwrap_or(false);
            let tint = rgb(if p.is_dark { dark } else { light });
            let group = SharedString::from(format!("tb-{variant}"));
            let mut tile = div()
                .id(group.clone())
                .observe()
                .debug_selector(move || format!("tb-{variant}"))
                .group(group.clone())
                .role(Role::Button)
                .when(on, |tile| tile.reachable(p))
                .aria_label(label.clone())
                .h(rems(2.875))
                .min_w(rems(3.5))
                .px(rems(0.4))
                .rounded(px(6.0))
                .flex()
                .flex_col()
                .items_center()
                .justify_center()
                .gap(rems(0.25))
                .child({
                    let glyph = icon(glyph, 16.0, if on { tint } else { alpha(tint, 0.4) });
                    if on { glyph.group_hover(group, move |s| s.text_color(p.fg_primary)) } else { glyph }
                })
                .child(
                    div()
                        .text_size(rems(0.61))
                        .line_height(rems(0.65))
                        .font_weight(FontWeight::SEMIBOLD)
                        .text_color(if on { p.fg_strong } else { p.fg_disabled })
                        .child(label),
                );
            if on {
                tile = tile
                    .hover(move |s| s.bg(alpha(tint, 0.18)))
                    .active(move |s| s.bg(alpha(tint, 0.28)))
                    .on_click(cx.listener(move |this, _, window, cx| {
                        this.dispatch_with_window(UiAction::ClickToolbar(variant.into()), Some(window), cx);
                    }));
            }
            toolbar = toolbar.child(tile);
            if divider {
                toolbar = toolbar.child(div().mx(rems(0.5)).w(px(1.0)).h(rems(1.375)).bg(p.border));
            }
        }
        toolbar
    }

    pub(crate) fn render_sidebar(&mut self, p: UiPalette, cx: &mut Context<Self>) -> impl IntoElement {
        let mut rail = div()
            .id("sidebar")
            .observe()
            .debug_selector(|| "sidebar".into())
            .flex_none()
            .w(rems(5.5))
            .py(rems(0.5))
            .bg(p.bg_sidebar)
            .border_r_1()
            .border_color(p.border_subtle)
            .flex()
            .flex_col()
            .items_center()
            .gap(rems(0.25));

        for &(id, glyph, label) in PAGES {
            let label = tr(label);
            let active = self.model.active_page == id;
            let waiting = self.model.sidebar_badges.get(id).copied().unwrap_or(0);
            // Captchas is amber so it never reads as the connections page.
            let (tint, tint_bg) =
                if id == "captchas" { (p.warning, p.bg_nav_amber) } else { (p.fg_accent, p.bg_nav_active) };
            let ink = if active || (id == "captchas" && waiting > 0) { tint } else { p.fg_muted };
            let hover_ink = if id == "captchas" { p.warning } else if active { tint } else { p.fg_primary };
            let group = SharedString::from(format!("nav-{id}"));
            let name = if waiting > 0 { fill("native.navWaiting", &[("label", &label), ("count", &waiting.to_string())]) } else { label.to_string() };
            let mut tile = div()
                .id(group.clone())
                .observe()
                .debug_selector(move || format!("nav-{id}"))
                .group(group.clone())
                .role(Role::Button)
                .reachable(p)
                .aria_label(name)
                .relative()
                .children(matches!(id, "routes" | "captchas" | "settings").then(|| self.tour_mark(match id {
                    "routes" => "nav-routes",
                    "captchas" => "nav-captchas",
                    _ => "nav-settings",
                })))
                .w(rems(4.7))
                .h(rems(3.72))
                .rounded(px(6.0))
                .flex()
                .flex_col()
                .items_center()
                .justify_center()
                .gap(rems(0.32))
                .hover(move |s| s.bg(if active { tint_bg } else { p.bg_surface_3 }))
                .on_click(cx.listener(move |this, _, window, cx| {
                    this.dispatch_with_window(UiAction::Navigate(id.into()), Some(window), cx);
                }))
                .child(icon(glyph, 17.0, ink).group_hover(group.clone(), move |s| s.text_color(hover_ink)))
                .child(
                    div()
                        .text_size(rems(0.69))
                        .line_height(rems(0.8))
                        .font_weight(if active { FontWeight::SEMIBOLD } else { FontWeight::MEDIUM })
                        .text_color(ink)
                        .group_hover(group, move |s| s.text_color(hover_ink))
                        .child(label),
                );
            if active {
                tile = tile.bg(tint_bg);
            }
            if waiting > 0 {
                tile = tile.child(
                    div()
                        .absolute()
                        .top(rems(0.35))
                        .right(rems(1.05))
                        .min_w(rems(0.95))
                        .h(rems(0.95))
                        .px(rems(0.22))
                        .rounded_full()
                        .bg(tint)
                        .flex()
                        .items_center()
                        .justify_center()
                        .text_size(rems(0.56))
                        .font_weight(FontWeight::BOLD)
                        .text_color(if p.is_dark { rgb(0x14141e) } else { rgb(0xffffff) })
                        .child(if waiting > 99 { "99+".to_string() } else { waiting.to_string() }),
                );
            }
            rail = rail.child(tile);
        }
        rail
    }
}
