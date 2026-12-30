//! One row of the Explore list. Levels are told apart by shape:
//! sites and pages are bands, groups are small headings, files carry a tile with their kind.

use std::sync::Arc;

use gpui_kit::prelude::FluentBuilder as _;
use gpui_kit::*;

use crate::activity_view::short_time;
use crate::column_header::column_cell;
use crate::column_layout::ResolvedColumn;
use crate::explore_checks::Check;
use crate::explore_events::is_mirror;
use crate::explore_columns::{row_height, CHECK_WIDTH};
use crate::explore_node::*;
use crate::explore_parts::*;
use crate::explore_search::via_key;
use crate::explore_state::RowInfo;
use crate::explore_rows::Row;
use crate::file_kind::kind_named;
use crate::form_parts::hint;
use crate::i18n::{fill, t};
use crate::icons::{ic, icon};
use crate::page_window::page_to_show;
use crate::shell_view::MossdlAppView;
use crate::test_hook::ObserveExt as _;
use crate::theme::{css, format_bytes, UiPalette, MONO_FONT};

const INDENT: f32 = 18.0;
const NO_SIZE: &str = "—";

fn reason_words(code: &str) -> Option<&'static str> {
    Some(match code {
        "version_match" => t("exploreExt.why_version_match"),
        "version_other" => t("exploreExt.why_version_other"),
        "system_match" => t("exploreExt.why_system_match"),
        "system_other" => t("exploreExt.why_system_other"),
        "chip_match" => t("exploreExt.why_chip_match"),
        "chip_other" => t("exploreExt.why_chip_other"),
        "form_match" => t("exploreExt.why_form_match"),
        "form_other" => t("exploreExt.why_form_other"),
        "newest_version" => t("exploreExt.why_newest_version"),
        "older_version" => t("exploreExt.why_older_version"),
        "test_version" => t("exploreExt.why_test_version"),
        "excluded_word" => t("exploreExt.why_excluded_word"),
        "name_match" => t("exploreExt.why_name_match"),
        "same_site" => t("exploreExt.why_same_site"),
        _ => return None,
    })
}

fn refusing_words(why: &str) -> Option<&'static str> {
    Some(match why {
        "captcha" => t("downloads.status.captcha"),
        "browser" => t("downloads.status.needsYou"),
        "sign_in" => t("errors.failure.login.title"),
        "cooldown" => t("errors.queueWait.host_cooldown"),
        _ => return None,
    })
}

/// A page's title when it has one, else its path.
fn title_of(row: &Row) -> &str {
    let n = &row.node;
    let label = n.label.trim().to_lowercase();
    let titled = !label.is_empty() && label.trim_start_matches("www.") != n.host.to_lowercase() && n.label != n.url;
    if titled || !n.is(NodeType::Source) || row.depth == 0 {
        return &n.label;
    }
    n.sub.find('/').map_or(&n.label, |at| &n.sub[at..])
}

/// Why a page has nothing to list.
fn failure(n: &Node) -> Option<&str> {
    match &n.tag {
        Some((Tone::Danger, why)) if n.is_header() && n.children.is_empty() => Some(why.trim_start_matches("Failed to fetch page: ")),
        _ => None,
    }
}

impl MossdlAppView {
    pub(crate) fn explore_row(
        &self,
        at: usize,
        columns: &[ResolvedColumn<'static>],
        p: UiPalette,
        cx: &mut Context<Self>,
    ) -> AnyElement {
        let list = &self.explore_ui.listing;
        let (Some(row), Some(info)) = (list.rows.get(at), list.info.get(at)) else { return div().into_any_element() };
        let n = row.node.clone();
        let header = n.is_header();
        let (height, above) = row_height(row);
        let selected = info.summary.check == Check::On && self.explore_ui.selection.selected_ids.contains(&n.id);
        let focused = self.explore_ui.selection.focused_id.as_deref() == Some(n.id.as_str());
        let probe = self.explore_ui.checked.get(&n.url).filter(|_| !n.url.is_empty());
        let bytes = n.size.or(probe.and_then(|c| c.size)).or((header && info.summary.size > 0).then_some(info.summary.size));
        let size = match bytes {
            Some(bytes) => format_bytes(bytes),
            None if !n.size_text.is_empty() => n.size_text.clone(),
            None if n.is_downloadable() => NO_SIZE.into(),
            None => String::new(),
        };
        let score = n.score.or(header.then_some(info.summary.best)).filter(|s| *s > 0);
        let refusing = self.explore_ui.refusing.get(&n.host).filter(|_| is_mirror(&n)).and_then(|why| refusing_words(why));
        let label = [
            Some(match n.kind_of_row {
                NodeType::Site => t("exploreExt.rowTypeSite"), NodeType::Source => t("exploreExt.rowTypePage"), NodeType::Group => t("exploreExt.rowTypeGroup"), NodeType::Button => t("exploreExt.rowTypeButton"),
                NodeType::Step => t("exploreExt.rowTypeStep"), NodeType::Folder => t("exploreExt.rowTypeFolder"), NodeType::Link => t("exploreExt.rowTypeLink"), NodeType::File => t("exploreExt.rowTypeFile"),
            }.to_string()),
            Some(n.label.clone()),
            Some(size.clone()),
            Some(n.host.clone()),
            score.map(|s| fill("exploreExt.rowMatchPercent", &[("match", &s.to_string())])),
            info.queued.then(|| t("exploreExt.rowInDownloadsLower").into()),
            refusing.map(str::to_string),
            failure(&n).map(str::to_string),
            probe.map(|c| if c.trap { "trap .exe" } else if c.alive { "live" } else { "dead" }.into()),
        ].into_iter().flatten().filter(|t| !t.is_empty()).collect::<Vec<_>>().join(", ");

        let group = SharedString::from(format!("xr-{at}"));
        let band = if header { p.bg_surface } else { rgba(0) };
        let mut line = div()
            .id(SharedString::from(format!("xr-{}", n.id)))
            .observe()
            .debug_selector(move || format!("explore-row-{at}"))
            .group(group.clone())
            .role(Role::TreeItem)
            .aria_label(label)
            .aria_level(row.depth + 1)
            .aria_selected(selected)
            .h(css(height))
            .w_full()
            .rounded(px(5.0))
            .border_1()
            .border_color(if focused { p.fg_accent } else if header { p.border_subtle } else { rgba(0) })
            .bg(if selected { p.accent_soft } else { band })
            .opacity(if n.low { 0.62 } else { 1.0 })
            .flex()
            .flex_row()
            .items_center()
            .text_color(p.fg_secondary);
        if !selected {
            line = line.hover(move |s| s.bg(p.bg_surface_2));
        }
        if !n.children.is_empty() {
            line = line.aria_expanded(row.open);
        }
        let last_ix = columns.len().saturating_sub(1);
        for (ix, col) in columns.iter().enumerate() {
            let is_last = ix == last_ix;
            if col.def.id == "select" {
                line = line.child(self.row_check(at, &n, info, p, cx));
                continue;
            }
            if col.def.id == "actions" {
                line = line.child(self.row_actions(at, &n, info, col.width, group.clone(), p, cx));
                continue;
            }
            let content: AnyElement = match col.def.id {
                "name" => self.row_name(at, row, info, refusing, p, cx).into_any_element(),
                "kind" => div()
                    .w_full()
                    .min_w_0()
                    .truncate()
                    .text_size(css(11.0))
                    .text_color(p.fg_muted)
                    .child(n.ext.clone())
                    .into_any_element(),
                "size" => div()
                    .font_family(MONO_FONT)
                    .text_size(css(11.0))
                    .whitespace_nowrap()
                    .child(size.clone())
                    .into_any_element(),
                "host" => {
                    let host = (!n.host.is_empty() && !n.is(NodeType::Group)).then(|| {
                        div()
                            .w_full()
                            .min_w_0()
                            .flex()
                            .flex_row()
                            .items_center()
                            .gap(css(6.0))
                            .text_size(css(11.0))
                            .child(site_icon(&n.host, 14.0))
                            .child(div().min_w_0().truncate().child(n.host.clone()))
                    });
                    div().w_full().min_w_0().children(host).into_any_element()
                }
                "match" => div()
                    .w_full()
                    .min_w_0()
                    .text_size(css(11.0))
                    .children(score.map(|score| self.row_score(at, &n, score, p)))
                    .into_any_element(),
                "added" => div()
                    .font_family(MONO_FONT)
                    .text_size(css(10.5))
                    .text_color(p.fg_subtle)
                    .whitespace_nowrap()
                    .child(n.added_at.map(|ts| short_time(ts / 1000.0)).unwrap_or_else(|| "—".into()))
                    .into_any_element(),
                "url" => div()
                    .w_full()
                    .min_w_0()
                    .truncate()
                    .font_family(MONO_FONT)
                    .text_size(css(10.5))
                    .text_color(p.fg_subtle)
                    .child(if n.url.is_empty() { "—".into() } else { n.url.clone() })
                    .into_any_element(),
                _ => div().into_any_element(),
            };
            line = line.child(column_cell(col, is_last, p, content));
        }
        let line = line
            .on_mouse_down(MouseButton::Left, cx.listener({
                let n = n.clone();
                move |this, event: &MouseDownEvent, window, cx| {
                    this.explore_ui.menu = None;
                    this.focus_explore_list(window, cx);
                    this.press_explore_row(&n, event.modifiers);
                    cx.stop_propagation();
                    cx.notify();
                }
            }))
            .on_mouse_down(MouseButton::Right, cx.listener({
                let n = n.clone();
                move |this, event: &MouseDownEvent, window, cx| {
                    this.focus_explore_list(window, cx);
                    this.open_explore_menu(&n, event.position);
                    cx.notify();
                }
            }))
            .on_click(cx.listener(move |this, event: &ClickEvent, _, cx| {
                if event.click_count() == 2 {
                    this.explore_primary(&n, cx);
                    cx.notify();
                }
            }));
        div().w_full().pt(css(above)).px(css(4.0)).child(line).into_any_element()
    }

    fn press_explore_row(&mut self, n: &Arc<Node>, mods: Modifiers) {
        let ui = &mut self.explore_ui;
        if mods.shift && ui.selection.anchor_id.is_some() {
            let span = ui.span_to(&n.id);
            ui.set_checked(&span, true);
        } else if mods.control || mods.platform {
            let on = !ui.selected().contains(&n.id);
            ui.set_checked(std::slice::from_ref(n), on);
        } else {
            ui.selection.anchor_id = Some(n.id.clone());
        }
        ui.selection.focused_id = Some(n.id.clone());
    }

    fn row_check(&self, at: usize, n: &Arc<Node>, info: &RowInfo, p: UiPalette, cx: &mut Context<Self>) -> impl IntoElement {
        let (check, n) = (info.summary.check, n.clone());
        press(format!("explore-check-{at}"), Role::CheckBox, if check == Check::On { t("exploreExt.rowUnselect") } else { t("exploreExt.rowSelect") })
            .aria_toggled(toggled(check))
            .flex_none()
            .w(css(CHECK_WIDTH))
            .h_full()
            .flex()
            .items_center()
            .justify_center()
            .child(tick(check, 14.0, p))
            .on_mouse_down(MouseButton::Left, |_, _, cx| cx.stop_propagation())
            .on_click(cx.listener(move |this, event: &ClickEvent, window, cx| {
                cx.stop_propagation();
                this.focus_explore_list(window, cx);
                let ui = &mut this.explore_ui;
                let span = if event.modifiers().shift { ui.span_to(&n.id) } else { vec![n.clone()] };
                ui.set_checked(&span, check != Check::On);
                ui.focus_row(&n.id);
                cx.notify();
            }))
    }

    #[allow(clippy::too_many_arguments)]
    fn row_name(&self, at: usize, row: &Row, info: &RowInfo, refusing: Option<&'static str>, p: UiPalette, cx: &mut Context<Self>) -> Div {
        let n = &row.node;
        let (header, title) = (n.is_header(), title_of(row).to_string());
        let kids = !n.children.is_empty();
        let chevron = kids.then(|| {
            let (n, open) = (n.clone(), row.open);
            press(format!("explore-open-{at}"), Role::Button, if open { t("exploreExt.rowCollapse") } else { t("exploreExt.rowExpand") })
                .flex_none()
                .size(css(16.0))
                .rounded(px(3.0))
                .flex()
                .items_center()
                .justify_center()
                .hover(move |s| s.bg(p.bg_surface_3))
                .child(crate::motion::arrow(format!("explore-arrow-{}", n.id), open, 12.0, p.fg_muted))
                .on_mouse_down(MouseButton::Left, |_, _, cx| cx.stop_propagation())
                .on_click(cx.listener(move |this, _, _, cx| {
                    cx.stop_propagation();
                    this.explore_ui.set_open(std::slice::from_ref(&n), !open);
                    cx.notify();
                }))
                .into_any_element()
        });
        let tile = |ink: Rgba, inner: AnyElement| {
            div().flex_none().size(css(18.0)).rounded(px(4.0)).bg(Rgba { a: 0.13, ..ink }).flex().items_center().justify_center().child(inner)
        };
        let kind = kind_named(&n.kind);
        let picture = match n.kind_of_row {
            NodeType::Group => None,
            _ if header && !n.host.is_empty() => Some(site_icon(&n.host, 16.0)),
            NodeType::File => Some(tile(kind.tint(), icon(kind.icon, 13.0, kind.tint()).into_any_element())),
            _ => {
                let path = match n.kind_of_row {
                    NodeType::Button => ic::CURSOR,
                    NodeType::Step => ic::STEP,
                    NodeType::Folder => ic::FOLDER,
                    _ => ic::LINK,
                };
                Some(div().flex_none().size(css(18.0)).flex().items_center().justify_center().child(icon(path, 15.0, p.fg_muted)))
            }
        };
        let step = match () {
            _ if n.is(NodeType::File) && !info.queued => t("exploreExt.rowDoubleClickDownload"),
            _ if n.followable => t("exploreExt.rowDoubleClickFollow"),
            _ => "",
        };
        let failed = failure(n);
        let tips = [title.as_str(), n.host_name.as_str(), n.url.as_str(), failed.unwrap_or_default(), step].into_iter().filter(|t| !t.is_empty()).collect::<Vec<_>>().join("\n");
        let text = div()
            .id(SharedString::from(format!("explore-name-{at}")))
            .min_w(css(if header { 36.0 } else { 60.0 }))
            .truncate()
            .when(n.is(NodeType::File), |s| s.text_ellipsis_middle())
            .tooltip(hint(tips))
            .text_color(if n.is(NodeType::Group) { p.fg_muted } else { p.fg_primary })
            .text_size(css(if header { 13.0 } else if n.is(NodeType::Group) { 10.5 } else { 12.0 }))
            .font_weight(match n.kind_of_row {
                NodeType::Site | NodeType::Source => FontWeight::SEMIBOLD,
                NodeType::Group => FontWeight::BOLD,
                _ => FontWeight::NORMAL,
            })
            .child(if n.is(NodeType::Group) { title.to_uppercase() } else { title.clone() });
        let count = match () {
            // Why it failed needs the room, and there is nothing to count.
            _ if failed.is_some() => None,
            _ if header => Some(plural(info.summary.files, "file")),
            _ if n.is(NodeType::Group) => Some(n.children.len().to_string()),
            _ => None,
        };
        let mut name = div()
            .flex_1()
            .min_w_0()
            .h_full()
            .pl(css(row.depth as f32 * INDENT))
            .overflow_hidden()
            .flex()
            .flex_row()
            .items_center()
            .gap(css(7.0))
            .child(chevron.unwrap_or_else(|| div().flex_none().size(css(16.0)).into_any_element()))
            .children(picture)
            .child(text);
        if info.fresh && failed.is_none() {
            name = name.child(tag(t("exploreExt.rowNew"), Tone::Info, None, p));
        }
        if n.best {
            name = name.child(div().id(SharedString::from(format!("explore-star-{at}"))).flex_none().role(Role::Image).aria_label(t("exploreExt.rowBestMatch")).tooltip(hint(t("exploreExt.rowBestMatch"))).child(icon(ic::STAR, 13.0, p.warning)));
        }
        name = name.children(count.map(|count| {
            div().flex_none().px(css(6.0)).rounded_full().bg(p.bg_surface_3).text_size(css(10.0)).text_color(p.fg_muted).child(count)
        }));
        if n.is(NodeType::Source) && !n.via.is_empty() && failed.is_none() {
            name = name.child(tag(t(via_key(n.via)), if n.via == "Captured" { Tone::Info } else { Tone::Muted }, None, p));
        }
        if info.queued {
            name = name.child(tag(t("exploreExt.rowInDownloads"), Tone::Ok, Some(ic::CHECK), p));
        }
        if let Some(probe) = self.explore_ui.checked.get(&n.url).filter(|_| !n.url.is_empty()) {
            name = name.child(match () {
                _ if probe.trap => tag(t("native.trapExe"), Tone::Danger, None, p),
                _ if !probe.alive => tag(t("native.dead"), Tone::Danger, None, p),
                _ => tag(fill("native.liveLatency", &[("latency", &probe.latency_ms.to_string())]), Tone::Ok, None, p),
            });
        }
        name = name.children(refusing.map(|why| tag(why, Tone::Muted, None, p)));
        if failed.is_none() {
            name = name.children(n.tag.as_ref().map(|(tone, text)| tag(text.clone(), *tone, None, p)));
        }
        // The name comes first; this takes what is left.
        let quiet = |text: String| div().flex_1().min_w_0().truncate().text_size(css(11.0)).text_color(p.fg_subtle).child(text);
        name = name.children(failed.map(|why| quiet(why.to_string()).text_color(p.danger)));
        if !n.sub.is_empty() && !n.sub.ends_with(&title) && failed.is_none() {
            name = name.child(quiet(n.sub.clone()));
        }
        name.children(match (&n.busy, &n.terminal_reason) {
            (Some(busy), _) => Some(quiet(busy.clone()).text_color(p.fg_accent)),
            (_, Some(reason)) if !header && !n.followable && !n.is(NodeType::File) => Some(quiet(crate::explore_actions::reason_text(reason))),
            _ => None,
        })
    }

    fn row_score(&self, at: usize, n: &Node, score: i64, p: UiPalette) -> impl IntoElement {
        let ink = if score >= 85 { p.success } else { p.fg_accent };
        let mut why = vec![if n.chance.is_some() { fill("exploreExt.requestChance", &[("match", &score.to_string())]) } else { fill("exploreExt.rowMatchPercent", &[("match", &score.to_string())]) }];
        why.extend(n.reasons.iter().filter_map(|r| reason_words(r)).map(str::to_string));
        div()
            .id(SharedString::from(format!("explore-score-{at}")))
            .tooltip(hint(why.join("\n")))
            .flex()
            .flex_row()
            .items_center()
            .gap(css(7.0))
            // The bar gives way in a narrow column, the number does not.
            .child(div().w(css(44.0)).min_w_0().overflow_hidden().h(px(3.0)).rounded_full().bg(p.bg_surface_3).child(div().h_full().rounded_full().w(relative(score as f32 / 100.0)).bg(ink)))
            .child(div().flex_none().text_color(if score >= 85 { p.success } else { p.fg_secondary }).child(format!("{score}%")))
    }

    fn row_actions(
        &self,
        at: usize,
        n: &Arc<Node>,
        info: &RowInfo,
        width_css: f32,
        group: SharedString,
        p: UiPalette,
        cx: &mut Context<Self>,
    ) -> Div {
        let follows = n.followable && !n.is(NodeType::File);
        let word = match n.kind_of_row {
            _ if follows => t("exploreExt.rowFollow"),
            NodeType::Site | NodeType::Source => t("exploreExt.rowDownloadBestMatch"),
            NodeType::Folder => t("exploreExt.rowDownloadAllParts"),
            _ => t("exploreExt.rowAddToDownloads"),
        };
        let act = |id: String, word: &str, path, ink: Rgba| {
            press(id, Role::Button, word.to_string())
                .size(css(24.0))
                .rounded(px(4.0))
                .flex()
                .items_center()
                .justify_center()
                .hover(move |s| s.bg(p.bg_surface_3))
                .tooltip(hint(word.to_string()))
                .on_mouse_down(MouseButton::Left, |_, _, cx| cx.stop_propagation())
                .child(icon(path, 14.0, ink))
        };
        let main = (follows || info.downloads).then(|| {
            let n = n.clone();
            let path = if follows { ic::PLAY } else { ic::DOWNLOAD };
            act(format!("explore-primary-{at}"), word, path, p.fg_accent).invisible().group_hover(group, |s| s.visible()).on_click(cx.listener(move |this, _, _, cx| {
                cx.stop_propagation();
                this.explore_primary(&n, cx);
                cx.notify();
            }))
        });
        // A row that led nowhere: the user can press the page's button themselves.
        let page = (n.stuck && n.busy.is_none()).then(|| page_to_show(n, &self.explore_ui.facts.crawls)).flatten().map(|page| {
            act(format!("explore-page-{at}"), t("exploreExt.pageShow"), ic::EYE, p.fg_muted).on_click(cx.listener(move |this, _, _, cx| {
                cx.stop_propagation();
                this.show_page(page.clone(), cx);
            }))
        });
        let more = (!n.is(NodeType::Group)).then(|| {
            let n = n.clone();
            act(format!("explore-more-{at}"), t("exploreExt.rowMoreActionsAria"), ic::DOTS, p.fg_muted).on_click(cx.listener(move |this, event: &ClickEvent, _, cx| {
                cx.stop_propagation();
                this.open_explore_menu(&n, event.position());
                cx.notify();
            }))
        });
        div().flex_none().w(css(width_css)).pr(css(6.0)).flex().flex_row().items_center().justify_end().gap(css(2.0)).children(main).children(page).children(more)
    }
}

#[cfg(test)]
mod tests {
    use super::{failure, Node, NodeType, Tone};
    use crate::explore_node::Origin;

    #[test]
    fn a_page_that_could_not_be_read_says_why() {
        let page = Node::new("x1".to_string(), NodeType::Source, "host.test", Origin::None);
        assert_eq!(failure(&page), None);
        let failed = Node { tag: Some((Tone::Danger, "Failed to fetch page: HTTP 404: Not Found".into())), ..page };
        assert_eq!(failure(&failed), Some("HTTP 404: Not Found"));
        assert_eq!(failure(&Node { kind_of_row: NodeType::File, ..failed }), None);
    }
}
