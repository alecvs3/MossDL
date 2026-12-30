//! The History and Shortlinks tabs of the Captchas page.

use std::collections::BTreeMap;

use gpui_kit::component::scroll::ScrollableElement as _;
use gpui_kit::*;
use mossdl_ui_model::actions::UiAction;
use serde_json::{json, Value};

use crate::activity_view::{fmt_duration, fmt_when, now, open_page_button, outcome_look, vendor_mark};
use crate::captchas_data::text_of;
use crate::clipboard::copy_text;
use crate::column_header::{column_cell, css_scale, HeaderSpec, SortBadge};
use crate::column_layout::ResolvedColumn;
use crate::column_store::{compute_fit_widths, record_fit, TableId};
use crate::form_parts::{chip, empty_note, error_note, mono, text_field};
use crate::i18n::{fill, in_sentence, t, tn};
use crate::icons::{ic, icon};
use crate::page_table::{card, card_row, page_width};
use crate::shell_view::MossdlAppView;
use crate::test_hook::ObserveExt as _;
use crate::theme::{css, host_from_url, UiPalette};
use crate::widgets::{button, host_chip, pill, ButtonKind, Reachable as _};

const FILTERS: [(&str, &str); 5] =
    [("all", "common.all"), ("solved", "routesExt.filterSolved"), ("failed", "downloads.status.failed"), ("stalled", "exploreExt.activityStalledBadge"), ("skipped", "exploreExt.activityOutcomeSkipped")];
pub(crate) const LINK_BOX: &str = ":shortlink";

pub(crate) fn section_title(title: &str, sub: &str, p: UiPalette) -> Div {
    div()
        .mb(css(10.0))
        .child(div().text_size(css(13.0)).font_weight(FontWeight::SEMIBOLD).text_color(p.fg_primary).child(title.to_string()))
        .child(div().text_size(css(11.5)).text_color(p.fg_subtle).child(sub.to_string()))
}

impl MossdlAppView {
    pub(crate) fn captcha_history_tab(&mut self, p: UiPalette, window: &mut Window, cx: &mut Context<Self>) -> Div {
        let ui = &self.pages_ui.captchas;
        let entries = ui.answers.get("captcha_history").and_then(Value::as_array).map_or(&[][..], Vec::as_slice);
        let mut filters = div().flex_none().px(css(16.0)).pt(css(12.0)).pb(css(8.0)).flex().flex_row().gap(css(4.0));
        for (id, label) in FILTERS {
            // The words are written for the middle of a sentence.
            let label = t(label);
            let label: String = label.chars().take(1).flat_map(char::to_uppercase).chain(label.chars().skip(1)).collect();
            let on = ui.filter == id;
            let count = entries.iter().filter(|e| e["outcome"] == id).count();
            filters = filters.child(
                div()
                    .id(SharedString::from(format!("capfilt-{id}")))
                    .observe()
                    .debug_selector(move || format!("capfilt-{id}"))
                    .role(Role::Button)
                    .reachable(p)
                    .aria_label(if id == "all" { label.to_string() } else { format!("{label}, {count}") })
                    .aria_selected(on)
                    .h(css(24.0))
                    .px(css(9.0))
                    .rounded(px(5.0))
                    .border_1()
                    .border_color(if on { p.border_strong } else { rgba(0) })
                    .bg(if on { p.bg_surface_3 } else { rgba(0) })
                    .hover(move |s| s.bg(p.bg_surface_2))
                    .flex()
                    .flex_row()
                    .items_center()
                    .gap(css(6.0))
                    .text_size(css(11.0))
                    .font_weight(FontWeight::SEMIBOLD)
                    .text_color(if on { p.fg_primary } else { p.fg_muted })
                    .on_click(cx.listener(move |this, _, _, cx| {
                        this.pages_ui.captchas.filter = id;
                        cx.notify();
                    }))
                    .child(label)
                    .children((id != "all").then(|| mono(count.to_string(), 11.0, outcome_look(id, p).1))),
            );
        }
        let entries_owned: Vec<Value> = self
            .pages_ui
            .captchas
            .answers
            .get("captcha_history")
            .and_then(Value::as_array)
            .cloned()
            .unwrap_or_default();
        // Update Explorer auto-fit cache from captcha history entries.
        let mut max_w = BTreeMap::new();
        let now_ts = now();
        for e in entries_owned.iter().take(120) {
            record_fit(&mut max_w, "type", text_of(e, "type_label").unwrap_or("—"), 12.0, false, 28.0);
            record_fit(&mut max_w, "site", text_of(e, "host").unwrap_or("—"), 11.5, false, 44.0);
            record_fit(&mut max_w, "outcome", e["outcome"].as_str().unwrap_or("—"), 10.5, false, 24.0);
            record_fit(&mut max_w, "solver", text_of(e, "solver_label").unwrap_or("—"), 11.5, false, 6.0);
            record_fit(&mut max_w, "took", &fmt_duration(e["duration_seconds"].as_f64()), 11.0, false, 4.0);
            record_fit(&mut max_w, "task", text_of(e, "task_name").or(text_of(e, "task_id")).unwrap_or("—"), 11.0, false, 4.0);
            record_fit(&mut max_w, "when", &fmt_when(e["created_at"].as_f64(), now_ts), 11.0, false, 4.0);
        }
        let fit = compute_fit_widths(TableId::CaptchasHistory.defs(), &max_w);
        self.columns_ui.set_fit_widths(TableId::CaptchasHistory, fit);

        let scale = css_scale(window);
        let avail_css = self
            .columns_ui
            .measured_width_css(TableId::CaptchasHistory, scale, (page_width(window) - 50.0).max(260.0));
        let columns = self.columns_ui.resolve(TableId::CaptchasHistory, avail_css);
        let sort = self.pages_ui.captchas.sort.map(|(key, desc)| SortBadge { key, desc });
        let col_header = self.render_explorer_header(
            HeaderSpec {
                table: TableId::CaptchasHistory,
                columns: &columns,
                sort,
                sort_prefix: "captchas-sort",
                header_selector: "captchas-header",
                leading: None,
                trailing: None,
                pad_left_css: 27.0,
                pad_right_css: 23.0,
                border_top: true,
            },
            p,
            window,
            cx,
            |this, col_id, _, cx| {
                let ui = &mut this.pages_ui.captchas;
                ui.sort = match ui.sort {
                    Some((cur, desc)) if cur == col_id => Some((col_id, !desc)),
                    _ => Some((col_id, matches!(col_id, "when" | "took"))),
                };
                cx.notify();
            },
        );

        let ui = &self.pages_ui.captchas;
        let mut shown: Vec<&Value> = entries_owned.iter().filter(|e| ui.filter == "all" || e["outcome"] == ui.filter).collect();
        if let Some((key, desc)) = ui.sort {
            shown.sort_by(|a, b| {
                let ord = match key {
                    "type" => text_of(a, "type_label").unwrap_or("").to_lowercase().cmp(&text_of(b, "type_label").unwrap_or("").to_lowercase()),
                    "site" => text_of(a, "host").unwrap_or("").to_lowercase().cmp(&text_of(b, "host").unwrap_or("").to_lowercase()),
                    "outcome" => a["outcome"].as_str().unwrap_or("").cmp(b["outcome"].as_str().unwrap_or("")),
                    "solver" => text_of(a, "solver_label").unwrap_or("").to_lowercase().cmp(&text_of(b, "solver_label").unwrap_or("").to_lowercase()),
                    "took" => a["duration_seconds"].as_f64().unwrap_or(0.0).total_cmp(&b["duration_seconds"].as_f64().unwrap_or(0.0)),
                    "when" => a["created_at"].as_f64().unwrap_or(0.0).total_cmp(&b["created_at"].as_f64().unwrap_or(0.0)),
                    _ => std::cmp::Ordering::Equal,
                };
                if desc { ord.reverse() } else { ord }
            });
        }
        let mut rows = div().id("captcha-history").size_full().overflow_y_scroll().track_scroll(&ui.scroll).px(css(12.0)).pt(css(4.0));
        let error = ui.failed.get("captcha_history");
        if shown.is_empty() && error.is_none() {
            let text = match (ui.answers.contains_key("captcha_history") || !self.live.connected(), ui.filter) {
                (false, _) => t("exploreExt.historyLoading").to_string(),
                (true, "all") => t("routesExt.noCaptchasYet").to_string(),
                (true, filter) => fill("captchas.noFilteredCaptchas", &[("filter", &in_sentence(t(FILTERS.iter().find(|(id, _)| *id == filter).map_or("common.all", |(_, key)| key))))]),
            };
            rows = rows.child(empty_note(None, &text, None, p));
        }
        for (ix, e) in shown.into_iter().enumerate() {
            rows = rows.child(history_row(ix, e, &columns, p));
        }
        div()
            .flex_1()
            .min_h_0()
            .flex()
            .flex_col()
            .child(filters)
            .children(error.map(|e| div().px(css(16.0)).pb(css(8.0)).child(error_note(fill("routesExt.couldNotLoadHistory", &[("error", &e.to_string())]), p))))
            .child(col_header)
            .child(div().relative().flex_1().min_h_0().child(rows).vertical_scrollbar(&ui.scroll))
    }

    pub(crate) fn shortlinks_tab(&mut self, p: UiPalette, window: &mut Window, cx: &mut Context<Self>) -> Div {
        let input = self.kept_input(LINK_BOX, t("routesExt.shortlinkPlaceholder"), false, window, cx, |this, cx| this.unravel(cx));
        let ui = &self.pages_ui.captchas;
        let ready = !ui.resolving && !input.read(cx).value().trim().is_empty();
        let chains = ui.answers.get("shortlink_history").and_then(Value::as_array).map_or(&[][..], Vec::as_slice);
        let mut recent = div().w_full().rounded(px(10.0)).border_1().border_color(p.border_subtle).overflow_hidden();
        for chain in chains {
            recent = recent.child(chain_row(chain, p));
        }
        if chains.is_empty() {
            let text = ui.failed.get("shortlink_history").map_or(t("exploreExt.activityNoShortlinks"), String::as_str);
            recent = div().py(css(16.0)).text_center().text_size(css(11.0)).text_color(p.fg_subtle).child(text.to_string());
        }
        let result = ui.answers.get("shortlink_resolve").filter(|_| !ui.resolving && ui.resolve_error.is_none()).cloned();
        div()
            .child(section_title(t("routesExt.unravelShortlink"), t("routesExt.unravelShortlinkDesc"), p))
            .child(
                div()
                    .flex()
                    .flex_row()
                    .items_center()
                    .gap(css(8.0))
                    .child(text_field("shortlink-box", t("routesExt.shortlink"), &input, None, p).h(css(28.0)).flex_1())
                    .child(
                        button("shortlink-go", if ui.resolving { t("routesExt.unravelling") } else { t("routesExt.unravel") }, Some(ic::ZAP), ButtonKind::Primary, ready, p)
                            .on_click(cx.listener(|this, _, _, cx| this.unravel(cx))),
                    ),
            )
            .children(ui.resolve_error.clone().map(|e| div().mt(css(10.0)).child(error_note(e, p))))
            .children(result.map(|r| self.resolved_chain(&r, p, cx)))
            .child(div().mt(css(22.0)).child(section_title(t("routesExt.recentChains"), t("routesExt.recentChainsDesc"), p)))
            .child(recent)
    }

    pub(crate) fn unravel(&mut self, cx: &mut Context<Self>) {
        let url = self.typed(LINK_BOX, cx);
        if url.is_empty() || self.pages_ui.captchas.resolving {
            return;
        }
        self.pages_ui.captchas.resolving = true;
        self.pages_ui.captchas.resolve_error = None;
        let params = json!({ "url": url, "method": "GET", "form_data": null, "explore": true });
        self.call("shortlink_resolve", params, cx, |this, answer, cx| {
            let ui = &mut this.pages_ui.captchas;
            ui.resolving = false;
            match answer {
                Ok(result) => {
                    ui.answers.insert("shortlink_resolve", result);
                    this.ask("shortlink_history", json!({ "limit": 30 }), cx);
                }
                Err(error) => ui.resolve_error = Some(error),
            }
        });
        cx.notify();
    }

    fn resolved_chain(&self, result: &Value, p: UiPalette, cx: &mut Context<Self>) -> Div {
        let hops = result["hops"].as_array().map_or(&[][..], Vec::as_slice);
        let url = text_of(result, "final_url").unwrap_or_default().to_string();
        let error = text_of(result, "error");
        let good = error.is_none() && result["captcha"] != true && !url.is_empty();
        let verdict = match error {
            Some(error) => error.to_string(),
            None if result["captcha"] == true => "captcha".into(),
            None => fill(if hops.len() == 1 { "routesExt.reachedAfterHopsOne" } else { "routesExt.reachedAfterHopsOther" }, &[("count", &hops.len().to_string())]),
        };
        let (copied, added) = (url.clone(), url.clone());
        let mut chain = div().mt(css(12.0)).rounded(px(8.0)).border_1().border_color(p.border).overflow_hidden().child(
            div()
                .px(css(12.0))
                .py(css(9.0))
                .bg(Rgba { a: 0.08, ..if good { p.success } else { p.danger } })
                .flex()
                .flex_row()
                .items_center()
                .gap(css(10.0))
                .child(
                    div()
                        .flex_1()
                        .min_w_0()
                        .flex()
                        .flex_col()
                        .items_start()
                        .gap(css(4.0))
                        .child(chip(verdict, if good { p.success } else { p.danger }, p).max_w_full())
                        .child(mono(url, 11.5, p.fg_strong).max_w_full().truncate()),
                )
                .child(button("shortlink-copy", t("common.copy"), Some(ic::COPY), ButtonKind::Secondary, true, p).on_click(cx.listener(move |this, _, _, cx| {
                    copy_text(copied.clone(), cx);
                    this.push_toast(t("common.copied"));
                    cx.notify();
                })))
                .children(good.then(|| {
                    button("shortlink-download", t("shellExt.addUrlDownload"), Some(ic::PLUS), ButtonKind::Primary, true, p).on_click(cx.listener(move |this, _, window, cx| {
                        this.add_links(vec![added.clone()], window, cx);
                        this.dispatch_with_window(UiAction::Navigate("downloads".into()), Some(window), cx);
                    }))
                })),
        );
        for hop in hops {
            chain = chain.child(hop_row(hop, p));
        }
        chain
    }
}

fn hop_row(hop: &Value, p: UiPalette) -> Div {
    let link = |key: &str, ink| mono(text_of(hop, key).unwrap_or("—").to_string(), 11.5, ink).min_w_0().truncate();
    let wait = hop["delay_seconds"].as_f64().filter(|s| *s > 0.0).map(|s| fill("routesExt.waitedSecondsSuffix", &[("seconds", &s.to_string())])).unwrap_or_default();
    let captcha = if hop["captcha_encountered"] == true { t("routesExt.captchaSuffix") } else { "" };
    div()
        .px(css(12.0))
        .py(css(8.0))
        .border_t_1()
        .border_color(p.border_subtle)
        .flex()
        .flex_row()
        .gap(css(10.0))
        .child(
            div()
                .flex_none()
                .size(css(20.0))
                .rounded_full()
                .bg(p.bg_surface_3)
                .flex()
                .items_center()
                .justify_center()
                .text_size(css(10.5))
                .text_color(p.fg_secondary)
                .child(hop["hop_number"].as_u64().map_or("—".into(), |n| n.to_string())),
        )
        .child(
            div()
                .flex_1()
                .min_w_0()
                .text_size(css(11.0))
                .text_color(p.fg_subtle)
                .child(
                    div()
                        .flex()
                        .flex_row()
                        .child(chip(text_of(hop, "strategy").unwrap_or("—").replace('_', " "), p.fg_secondary, p))
                        .child(format!("{wait}{captcha}")),
                )
                .child(link("input_url", p.fg_muted))
                .child(div().flex().flex_row().items_center().gap(css(4.0)).child(icon(ic::STEP, 11.0, p.fg_muted)).child(link("output_url", p.fg_strong)))
                .children(text_of(hop, "error").map(|e| div().text_color(p.danger).child(e.to_string()))),
        )
}

fn chain_row(chain: &Value, p: UiPalette) -> Div {
    let failed = chain["failed"] == true;
    let hops = chain["hops"].as_array().map_or(&[][..], Vec::as_slice);
    let mut steps = div().flex().flex_row().flex_wrap().items_center().gap(css(4.0));
    for (ix, hop) in hops.iter().enumerate() {
        let bad = text_of(hop, "error").is_some() || hop["state"] == "failed";
        let ink = if bad { p.danger } else { p.fg_secondary };
        steps = steps.children((ix > 0).then(|| icon(ic::CHEVRON_RIGHT, 12.0, p.fg_faint))).child(
            div()
                .px(css(6.0))
                .py(css(2.0))
                .rounded(px(4.0))
                .bg(if bad { Rgba { a: 0.12, ..p.danger } } else { p.bg_surface_2 })
                .child(mono(format!("{} {}", ix + 1, text_of(hop, "host").unwrap_or("unknown")), 10.0, ink)),
        );
    }
    let name = text_of(chain, "task_name").or(text_of(chain, "task_id")).unwrap_or("—").to_string();
    let count = format!("{} · {}", tn("exploreExt.activityShortlinkSteps", hops.len()), fmt_when(chain["updated_at"].as_f64(), now()));
    div()
        .relative()
        .px(css(12.0))
        .py(css(8.0))
        .bg(p.bg_card)
        .border_b_1()
        .border_color(p.border_subtle)
        .flex()
        .flex_col()
        .gap(css(4.0))
        .child(div().absolute().left_0().top_0().bottom_0().w(px(3.0)).bg(if failed { p.danger } else { p.success }))
        .child(
            div()
                .flex()
                .flex_row()
                .items_center()
                .gap(css(8.0))
                .child(div().flex_1().min_w_0().truncate().text_size(css(11.0)).text_color(p.fg_strong).child(name))
                .child(div().flex_none().text_size(css(10.0)).text_color(p.fg_subtle).child(count)),
        )
        .child(steps)
}

fn history_row(ix: usize, e: &Value, columns: &[ResolvedColumn<'static>], p: UiPalette) -> Div {
    let outcome = e["outcome"].as_str().unwrap_or_default();
    let (label, ink) = outcome_look(outcome, p);
    let muted = |text: String| div().min_w_0().truncate().text_size(css(11.5)).text_color(p.fg_muted).child(text);
    let last_ix = columns.len().saturating_sub(1);
    let mut line = card_row();
    for (ci, col) in columns.iter().enumerate() {
        let content = match col.def.id {
            "type" => div()
                .w_full()
                .min_w_0()
                .flex()
                .flex_row()
                .items_center()
                .gap(css(8.0))
                .child(vendor_mark(e["vendor"].as_str().unwrap_or_default(), 18.0))
                .child(div().flex_none().text_size(css(12.0)).font_weight(FontWeight::SEMIBOLD).text_color(p.fg_primary).child(text_of(e, "type_label").unwrap_or("—").to_string()))
                .children(
                    text_of(e, "error")
                        .filter(|_| outcome != "solved")
                        .map(|error| div().min_w_0().truncate().text_size(css(10.5)).text_color(ink).child(error.to_string())),
                ),
            "site" => match text_of(e, "host") {
                Some(host) => div()
                    .w_full()
                    .min_w_0()
                    .flex()
                    .flex_row()
                    .items_center()
                    .gap(css(6.0))
                    .child(host_chip(&host_from_url(host), p))
                    .child(muted(host.into()))
                    .children(open_page_button(format!("captcha-page-{ix}"), e["page_url"].as_str().unwrap_or_default(), t("routesExt.openThePage"), p)),
                None => muted("—".into()),
            },
            "outcome" => pill(label, ink),
            "solver" => muted(text_of(e, "solver_label").filter(|_| outcome == "solved").unwrap_or("—").into()),
            "took" => muted(fmt_duration(e["duration_seconds"].as_f64())),
            "task" => muted(text_of(e, "task_name").or(text_of(e, "task_id")).unwrap_or("—").into()),
            _ => muted(fmt_when(e["created_at"].as_f64(), now())),
        };
        line = line.child(column_cell(col, ci == last_ix, p, content));
    }
    let group = SharedString::from(format!("captcha-row-{ix}"));
    div().pb(px(4.0)).group(group.clone()).child(card(ink, false, group, p, line))
}
