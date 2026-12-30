//! The notice above the list, and the dialog that sends the user to the site for its own check.

use gpui_kit::*;

use crate::explore_node::is_http;
use crate::explore_parts::*;
use crate::explore_state::Banner;
use crate::i18n::{fill, t, tn};
use crate::icons::{ic, icon};
use crate::shell_view::MossdlAppView;
use crate::test_hook::ObserveExt as _;
use crate::theme::{css, UiPalette};
use crate::widgets::{button, ButtonKind};

const OPEN_GATES: &[&str] = &["login_gate", "monetized_ad_gate", "countdown_gate"];

struct Steps {
    action: &'static str,
    lines: [&'static str; 3],
}

/// What the user does on the site, by the kind of block.
fn steps(gate: &str) -> Steps {
    let (trust, no_capture) = (t("exploreExt.verifyTrustCapture"), t("exploreExt.verifyNoCaptureHelp"));
    let on_site = t("exploreExt.verifySiteStepInstruction");
    match gate {
        "login_gate" => Steps { action: t("exploreExt.verifySignIn"), lines: [t("exploreExt.verifyLoginInstruction"), trust, no_capture] },
        "monetized_ad_gate" | "countdown_gate" => Steps {
            action: t("exploreExt.verifyContinueOnSite"),
            lines: [on_site, t("exploreExt.verifySiteStepCapture"), t("exploreExt.verifySiteStepHelp")],
        },
        _ => Steps { action: t("exploreExt.verifyInBrowser"), lines: [on_site, trust, no_capture] },
    }
}

/// The site's origin, or None for an address that must not be opened.
fn origin(url: &str) -> Option<String> {
    let site = url::Url::parse(url).ok()?;
    (is_http(url) && site.username().is_empty() && site.password().is_none()).then(|| site.origin().ascii_serialization())
}

impl MossdlAppView {
    pub(crate) fn render_explore_banner(&self, p: UiPalette, cx: &mut Context<Self>) -> Option<Div> {
        let banner = self.explore_ui.banner.as_ref()?;
        let install = &self.explore_ui.install;
        let text = match (install.running, install.error.is_empty()) {
            (true, _) => {
                let message = if install.message.is_empty() { t("exploreExt.exploreCamoufoxDownloading") } else { &install.message };
                fill("exploreExt.exploreCamoufoxInstallingBanner", &[("percent", &install.percent.to_string()), ("message", message)])
            }
            (false, false) => fill("exploreExt.exploreCamoufoxInstallFailed", &[("text", &banner.text), ("error", &install.error)]),
            _ => banner.text.clone(),
        };
        let ink = if banner.warn { p.warning } else { p.fg_accent };
        let small = |id: &str, label: &str, enabled: bool| button(id, label, None, ButtonKind::Secondary, enabled, p).flex_none();
        let can_install = !banner.url.is_empty() && !OPEN_GATES.contains(&banner.gate.as_str()) && self.explore_ui.solver_ready == Some(false);
        let mut row = div()
            .debug_selector(|| "explore-banner".into())
            .flex_none()
            .w_full()
            .px(css(12.0))
            .py(css(7.0))
            .border_b_1()
            .border_color(p.border_subtle)
            .bg(Rgba { a: 0.10, ..ink })
            .flex()
            .flex_row()
            .items_center()
            .gap(css(8.0))
            .text_size(css(12.0))
            .text_color(p.fg_strong)
            .child(icon(ic::INFO, 15.0, ink))
            .child(div().id("explore-banner-text").observe().role(Role::Status).aria_label(text.clone()).flex_1().min_w_0().child(text));
        if can_install {
            let label = if install.running { fill("native.installingPercent", &[("percent", &install.percent.to_string())]) } else { t("exploreExt.exploreInstallCamoufoxFallback").into() };
            row = row.child(small("explore-install", &label, !install.running).on_click(cx.listener(|this, _, _, cx| {
                if !this.explore_ui.install.running {
                    this.install_solver(cx);
                }
            })));
        }
        if banner.gate == "adblock_locked" && banner.retry.is_some() {
            row = row.child(small("explore-no-adblock", t("native.retryNoAdblock"), true).on_click(cx.listener(|this, _, _, cx| {
                this.explore_retry(cx);
                cx.notify();
            })));
        }
        if origin(&banner.url).is_some() {
            row = row.child(small("explore-verify", steps(&banner.gate).action, true).on_click(cx.listener(|this, _, _, cx| {
                this.explore_ui.verify_open = true;
                cx.notify();
            })));
        }
        Some(row.child(small_button("explore-banner-close", t("exploreExt.exploreDismissNoticeAria"), ic::CLOSE, 12.0, p).on_click(cx.listener(|this, _, _, cx| {
            this.explore_ui.banner = None;
            cx.notify();
        }))))
    }

    pub(crate) fn render_explore_verify(&self, p: UiPalette, cx: &mut Context<Self>) -> Option<impl IntoElement> {
        let banner: &Banner = self.explore_ui.banner.as_ref().filter(|_| self.explore_ui.verify_open)?;
        let (site, url) = (origin(&banner.url)?, banner.url.clone());
        let Steps { action, lines } = steps(&banner.gate);
        let foot = div()
            .pt(css(6.0))
            .flex()
            .flex_row()
            .justify_end()
            .gap(css(8.0))
            .child(button("explore-verify-cancel", t("exploreExt.verifyCancel"), None, ButtonKind::Secondary, true, p).on_click(cx.listener(|this, _, _, cx| {
                this.explore_ui.verify_open = false;
                cx.notify();
            })))
            .child(button("explore-verify-retry", t("exploreExt.verifyRetryExplore"), None, ButtonKind::Secondary, true, p).on_click(cx.listener(|this, _, _, cx| {
                this.explore_ui.verify_open = false;
                this.explore_retry(cx);
                cx.notify();
            })))
            .child(button("explore-verify-open", t("exploreExt.verifyOpenSite"), None, ButtonKind::Primary, true, p).on_click(cx.listener(move |this, _, _, cx| this.explore_open_external(url.clone(), cx))));
        let panel = div()
            .id("explore-verify-dialog")
            .observe()
            .debug_selector(|| "explore-verify-dialog".into())
            .role(Role::Dialog)
            .aria_label(action)
            .w(css(420.0))
            .max_w_full()
            .p(css(18.0))
            .rounded(px(9.0))
            .bg(p.bg_menu)
            .border_1()
            .border_color(p.border_strong)
            .shadow_xl()
            .flex()
            .flex_col()
            .gap(css(9.0))
            .text_size(css(12.0))
            .text_color(p.fg_secondary)
            .child(div().text_size(css(15.0)).font_weight(FontWeight::SEMIBOLD).text_color(p.fg_primary).child(action))
            .child(div().font_weight(FontWeight::SEMIBOLD).text_color(p.fg_strong).child(site))
            .children(lines)
            .child(foot);
        let cover = div().absolute().inset_0().occlude().bg(rgba(0x00000080)).flex().items_center().justify_center().p(css(16.0)).child(panel);
        Some(deferred(cover).with_priority(5))
    }

    /// Bottom bar: what is selected and what can be done with it, or how much was found.
    pub(crate) fn render_explore_status(&self, narrow: bool, p: UiPalette, cx: &mut Context<Self>) -> Div {
        let bar = div()
            .debug_selector(|| "explore-status".into())
            .flex_none()
            .h(css(38.0))
            .w_full()
            .px(css(12.0))
            .border_t_1()
            .border_color(p.border_subtle)
            .flex()
            .flex_row()
            .items_center()
            .gap(css(6.0))
            .overflow_hidden()
            .text_size(css(11.0))
            .text_color(p.fg_muted);
        let bar = match &self.explore_ui.undo {
            Some(undo) => bar.child(div().min_w_0().truncate().child(undo.text.clone())).child(bar_button("explore-undo", t("native.undo"), None, p).text_color(p.fg_accent).on_click(cx.listener(|this, _, _, cx| {
                this.explore_undo();
                cx.notify();
            }))),
            None => bar,
        };
        if self.explore_ui.listing.files.is_empty() && self.explore_ui.listing.links.is_empty() {
            self.status_found(bar, narrow, p, cx)
        } else {
            self.status_chosen(bar, narrow, p, cx)
        }
    }

    fn status_found(&self, bar: Div, narrow: bool, p: UiPalette, cx: &mut Context<Self>) -> Div {
        use crate::explore_node::plural;
        let list = &self.explore_ui.listing;
        let matched = |(found, total): (usize, usize)| fill("exploreExt.exploreMatchCount", &[("found", &found.to_string()), ("total", &total.to_string())]) + " · ";
        let found = list.found.map(matched).unwrap_or_default();
        let text = format!("{found}{} · {}", plural(list.sites, "site"), plural(list.counts.files, "file"));
        let missed = list.missed.as_ref().map(|n| {
            let id = n.id.clone();
            bar_button("explore-missed", fill("exploreExt.exploreBestHidden", &[("name", &n.label)]), Some(ic::STAR), p).min_w_0().overflow_hidden().on_click(cx.listener(move |this, _, _, cx| {
                this.explore_show_missed(&id);
                cx.notify();
            }))
        });
        let legend = [("Ctrl+A", "exploreExt.exploreLegendSelectAll"), ("Ctrl+D", "exploreExt.exploreLegendDeselect"), ("Enter", "exploreExt.exploreLegendDownload"), ("Shift+F10", "exploreExt.exploreLegendMenu")];
        bar.child(div().id("explore-counts").observe().role(Role::Status).aria_label(text.clone()).flex_none().child(text))
            .children(missed)
            .children((list.fresh > 0).then(|| div().flex_none().text_color(p.fg_accent).child(format!("· {}", fill("exploreExt.exploreNewCount", &[("count", &list.fresh.to_string())])))))
            .child(div().flex_1())
            .children((!narrow).then_some(legend).into_iter().flatten().map(|(key, what)| {
                div().flex_none().flex().flex_row().items_center().gap(css(5.0)).pl(css(7.0)).text_color(p.fg_subtle).child(key_cap(key, p)).child(t(what))
            }))
    }

    fn status_chosen(&self, bar: Div, narrow: bool, p: UiPalette, cx: &mut Context<Self>) -> Div {
        use crate::explore_download::How;
        let list = &self.explore_ui.listing;
        let count = list.files.len() + list.links.len();
        let bytes: u64 = list.files.iter().filter_map(|n| n.size).sum();
        let sizes = if bytes > 0 { format!(" · {}", crate::theme::format_bytes(bytes)) } else { String::new() };
        let noun = if list.files.is_empty() { "part" } else { "file" };
        let links = list.links.len();
        let follow = if links > 1 { tn("exploreExt.exploreFollowLinks", links) } else { t("exploreExt.exploreFollowSingleLink").into() };
        let text = |words: &str| if narrow { String::new() } else { words.to_string() };
        bar.child(div().id("explore-selected").observe().debug_selector(|| "explore-selected".into()).role(Role::Status).aria_label(fill("common.selectedCount", &[("count", &count.to_string())])).flex_none().text_color(p.fg_strong).child(format!("{}{sizes}", fill("common.selectedCount", &[("count", &count.to_string())]))))
            .child(bar_button("explore-clear", t("exploreExt.exploreClear"), None, p).on_click(cx.listener(|this, _, _, cx| {
                this.explore_ui.clear_selection();
                cx.notify();
            })))
            .child(div().flex_1())
            .child(bar_button("explore-copy", text(t("exploreExt.exploreCopyAddresses")), Some(ic::COPY), p).aria_label(t("exploreExt.exploreCopyAddresses")).on_click(cx.listener(|this, _, _, cx| {
                let urls = this.explore_ui.listing.chosen().iter().map(|n| n.url.clone()).collect();
                this.explore_copy(urls, "native.copiedAddresses", cx);
                cx.notify();
            })))
            .children((links > 0).then(|| bar_button("explore-follow", follow, Some(ic::PLAY), p).on_click(cx.listener(|this, _, _, cx| {
                let links = this.explore_ui.listing.links.clone();
                this.explore_follow_all(links, false, cx);
                cx.notify();
            }))))
            .child(bar_button("explore-download-to", t("exploreExt.exploreDownloadTo"), Some(ic::FOLDER), p).on_click(cx.listener(|this, _, _, cx| {
                let chosen = this.explore_ui.listing.chosen();
                this.explore_download(chosen, How { pick_folder: true, links_too: true }, cx);
            })))
            .child(main_button("explore-download", tn(if noun == "file" { "exploreExt.exploreAddFilesToDownloads" } else { "exploreExt.exploreAddPartsToDownloads" }, count), Some(ic::DOWNLOAD), 26.0, true, p).on_click(cx.listener(|this, _, _, cx| {
                let chosen = this.explore_ui.listing.chosen();
                this.explore_download(chosen, How { links_too: true, ..Default::default() }, cx);
                this.explore_ui.clear_selection();
                cx.notify();
            })))
    }
}

