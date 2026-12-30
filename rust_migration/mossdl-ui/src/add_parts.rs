//! The cards and lists of the Add window: hints, one file, a web page, several links, a folder's files.

use gpui_kit::component::input::{Input, InputState};
use gpui_kit::prelude::FluentBuilder as _;
use gpui_kit::*;

use crate::add_state::{Answer, Found};
use crate::add_tree::Tree;
use crate::add_view::{add_field, entry_text, site_id};
use crate::dialog::{dlg, notice, spinner, Tone};
use crate::explore_checks::Check;
use crate::explore_parts::{on_off, press, tick, toggled};
use crate::explore_url::host_of;
use crate::form_parts::hint;
use crate::i18n::{fill, t};
use crate::icons::{ic, icon};
use crate::shell_view::MossdlAppView;
use crate::test_hook::ObservedStatefulDiv;
use crate::theme::{format_bytes, UiPalette, MONO_FONT};
use crate::widgets::badge;

const HINTS: [(&str, &str, &str); 4] = [
    (ic::DOWNLOAD, "shellExt.addUrlHintHostsTitle", "shellExt.addUrlHintHostsBody"),
    (ic::GLOBE, "shellExt.addUrlHintMediaTitle", "shellExt.addUrlHintMediaBody"),
    (ic::LINK, "shellExt.addUrlHintDirectTitle", "shellExt.addUrlHintDirectBody"),
    (ic::CLIPBOARD_LIST, "shellExt.addUrlHintBatchTitle", "shellExt.addUrlHintBatchBody"),
];
const LINK_ROW: f32 = 40.0;
const TREE_ROW: f32 = 28.0;
/// Longer lists scroll by themselves.
const SHOWN_LINKS: usize = 6;
const SHOWN_FILES: usize = 9;

pub fn card(p: UiPalette) -> Div {
    div().w_full().flex_none().rounded(px(8.0)).bg(p.bg_surface).border_1().border_color(p.border_subtle)
}

/// What can be pasted, while nothing is.
pub fn hints(p: UiPalette) -> Div {
    let mut list = card(p).flex().flex_col();
    for (n, (glyph, title, text)) in HINTS.into_iter().enumerate() {
        let row = div()
            .px(dlg(12.0))
            .py(dlg(9.0))
            .flex()
            .flex_row()
            .items_start()
            .gap(dlg(10.0))
            .child(div().flex_none().pt(px(2.0)).child(icon(glyph, 14.0, p.fg_muted)))
            .child(
                div()
                    .flex_1()
                    .min_w_0()
                    .child(div().text_size(dlg(11.5)).font_weight(FontWeight::SEMIBOLD).text_color(p.fg_strong).child(t(title)))
                    .child(div().text_size(dlg(10.5)).text_color(p.fg_muted).child(t(text))),
            );
        list = list.child(if n + 1 < HINTS.len() { row.border_b_1().border_color(p.border_subtle) } else { row });
    }
    list
}

pub fn file_card(found: &Found, name: &Entity<InputState>, focused: bool, p: UiPalette) -> Div {
    let (id, site) = site_id(Some(found), &found.url);
    let mut about = vec![found.kind_label()];
    about.extend(found.size.map(format_bytes));
    about.extend(Some(found.mime.clone()).filter(|m| !m.is_empty()));
    about.extend(Some(host_of(&found.url)).filter(|h| !h.is_empty()));
    card(p)
        .debug_selector(|| "add-file".into())
        .p(dlg(12.0))
        .flex()
        .flex_row()
        .items_center()
        .gap(dlg(12.0))
        .child(badge("providers", &id, &site, 28.0))
        .child(
            div()
                .flex_1()
                .min_w_0()
                .child(add_field("add-name", focused, p).child(Input::new(name).appearance(false).aria_label(t("shellExt.addUrlFileNameAria")).text_size(dlg(12.0))))
                .child(div().mt(dlg(4.0)).truncate().text_size(dlg(10.0)).text_color(p.fg_muted).child(about.join(" · "))),
        )
}

pub fn page_card((url, title, save_as): &(String, String, String), p: UiPalette) -> Div {
    let (id, site) = site_id(None, url);
    let title = if title.is_empty() { url.clone() } else { title.clone() };
    div()
        .flex()
        .flex_col()
        .gap(dlg(12.0))
        .child(
            card(p)
                .debug_selector(|| "add-page".into())
                .p(dlg(12.0))
                .flex()
                .flex_row()
                .items_center()
                .gap(dlg(12.0))
                .child(badge("providers", &id, &site, 28.0))
                .child(
                    div()
                        .flex_1()
                        .min_w_0()
                        .child(div().truncate().text_size(dlg(12.0)).font_weight(FontWeight::SEMIBOLD).text_color(p.fg_primary).child(title))
                        .child(div().truncate().text_size(dlg(10.0)).text_color(p.fg_subtle).child(fill("shellExt.addUrlWebPageHost", &[("host", &host_of(url))]))),
                ),
        )
        .child(notice(
            "add-page-note",
            Tone::Info,
            format!(
                "{} {} {} {save_as}.",
                t("shellExt.addUrlPageExplorePrefix"),
                t("nav.explore"),
                t("shellExt.addUrlPageExploreSuffix")
            ),
            p,
        ))
}

/// A tick box with its words, all of it clickable.
pub fn tick_line(id: &'static str, label: String, on: bool, p: UiPalette) -> ObservedStatefulDiv {
    press(id, Role::CheckBox, label.clone())
        .aria_toggled(toggled(on_off(on)))
        .cursor_pointer()
        .flex()
        .flex_row()
        .items_center()
        .gap(dlg(8.0))
        .text_size(dlg(11.0))
        .text_color(p.fg_secondary)
        .child(tick(on_off(on), 15.0, p))
        .child(div().flex_1().min_w_0().child(label))
}

fn heading(text: String, p: UiPalette) -> Div {
    div().text_size(dlg(10.0)).font_weight(FontWeight::BOLD).text_color(p.fg_subtle).child(text.to_uppercase())
}

pub fn duration(seconds: f64) -> String {
    let total = seconds.round() as u64;
    let (h, m, s) = (total / 3600, total % 3600 / 60, total % 60);
    if h > 0 { format!("{h}:{m:02}:{s:02}") } else { format!("{m}:{s:02}") }
}

impl MossdlAppView {
    pub(crate) fn render_add_list(&self, p: UiPalette, cx: &mut Context<Self>) -> Div {
        let count = self.add_ui.entries.len();
        let rows = uniform_list(
            "add-list",
            count,
            cx.processor(move |this, range: std::ops::Range<usize>, _, cx| {
                range.filter(|n| *n < this.add_ui.entries.len()).map(|n| this.add_link_row(n, p, cx)).collect::<Vec<_>>()
            }),
        )
        .h(dlg(LINK_ROW * count.min(SHOWN_LINKS) as f32));
        div().flex().flex_col().gap(dlg(6.0)).child(heading(fill("shellExt.addUrlBatchLinksCount", &[("count", &count.to_string())]), p)).child(card(p).overflow_hidden().child(rows))
    }

    fn add_link_row(&self, n: usize, p: UiPalette, cx: &mut Context<Self>) -> Div {
        let entry = &self.add_ui.entries[n];
        let can = entry.addable();
        let on = can && !self.add_ui.skipped.contains(&entry.url);
        let (id, site) = site_id(entry.found(), entry.found().map_or(&entry.url, |f| &f.url));
        let (about, bad) = entry_text(entry);
        let page = entry.found().is_some_and(|f| f.kind == "page");
        let (url, review) = (entry.url.clone(), entry.url.clone());
        let mark = press(format!("add-tick-{n}"), Role::CheckBox, entry.url.clone()).aria_toggled(toggled(on_off(on))).p(px(2.0)).child(tick(on_off(on), 15.0, p));
        let mark = if can {
            mark.cursor_pointer().on_click(cx.listener(move |this, _, _, cx| {
                if !this.add_ui.skipped.remove(&url) {
                    this.add_ui.skipped.insert(url.clone());
                }
                cx.notify();
            }))
        } else {
            mark.opacity(0.4)
        };
        div()
            .w_full()
            .h(dlg(LINK_ROW))
            .px(dlg(10.0))
            // The frame closes the last row.
            .when(n + 1 < self.add_ui.entries.len(), |row| row.border_b_1())
            .border_color(p.border_subtle)
            .flex()
            .flex_row()
            .items_center()
            .gap(dlg(8.0))
            .child(mark)
            .child(if entry.answer == Answer::Waiting {
                div().w(rems(1.0)).child(spinner(("add-row-checking", n), 12.0, p.fg_muted))
            } else {
                badge("providers", &id, &site, 16.0)
            })
            .child(
                div()
                    .flex_1()
                    .min_w_0()
                    .child(div().truncate().text_ellipsis_middle().text_size(dlg(11.0)).text_color(p.fg_strong).child(entry.name()))
                    .child(div().truncate().text_size(dlg(9.5)).text_color(if bad { p.danger } else { p.fg_subtle }).child(about)),
            )
            .children(page.then(|| {
                press(format!("add-review-{n}"), Role::Button, t("native.reviewPage"))
                    .flex_none()
                    .px(dlg(8.0))
                    .py(px(2.0))
                    .rounded(px(5.0))
                    .cursor_pointer()
                    .hover(move |s| s.bg(p.bg_surface_3))
                    .text_size(dlg(10.5))
                    .text_color(p.fg_accent)
                    .child(t("shellExt.addUrlReviewArrow"))
                    .on_click(cx.listener(move |this, _, window, cx| this.set_links(review.clone(), window, cx)))
            }))
    }

    pub(crate) fn render_add_tree(&self, found: &Found, p: UiPalette, cx: &mut Context<Self>) -> Div {
        let (id, site) = site_id(Some(found), &found.url);
        let name = if found.provider_name.is_empty() { site.clone() } else { found.provider_name.clone() };
        let body = div().flex().flex_col().gap(dlg(8.0)).child(
            div()
                .flex()
                .flex_row()
                .items_center()
                .gap(dlg(8.0))
                .child(badge("providers", &id, &site, 20.0))
                .child(div().text_size(dlg(12.0)).font_weight(FontWeight::SEMIBOLD).text_color(p.fg_primary).child(fill("shellExt.addUrlProviderFolder", &[("provider", &name)]))),
        );
        match &self.add_ui.tree {
            None => body.child(
                div()
                    .debug_selector(|| "add-listing".into())
                    .flex()
                    .items_center()
                    .gap(dlg(6.0))
                    .text_size(dlg(10.5))
                    .text_color(p.fg_secondary)
                    .child(spinner("add-listing", 11.0, p.fg_muted))
                    .child(t("shellExt.addUrlLoadingFiles")),
            ),
            Some(Err(error)) => {
                let error = error.trim_end_matches('.');
                let text = fill("shellExt.addUrlFolderListError", &[("error", error)]);
                body.child(notice("add-tree-failed", Tone::Warn, text, p))
            }
            Some(Ok(tree)) if tree.items.is_empty() => body,
            Some(Ok(tree)) => body.child(card(p).px(dlg(12.0)).py(dlg(10.0)).child(self.tree_picker(tree, t("shellExt.filesAndFolders").into(), "files", p, cx))),
        }
    }

    pub(crate) fn tree_picker(&self, tree: &Tree, title: String, noun: &str, p: UiPalette, cx: &mut Context<Self>) -> Div {
        let rows = tree.rows();
        let count = rows.len();
        let files = tree.all_files();
        let all = tree.check(&files) == Check::On;
        let ticked = files.iter().filter(|n| tree.ticked.contains(n)).count();
        let locked = tree.items.iter().filter(|i| i.locked && !i.folder).count();
        let mut summary = fill("shellExt.providerSelectionSummary", &[("selected", &ticked.to_string()), ("total", &files.len().to_string()), ("noun", noun)]);
        if tree.ticked_size() > 0 {
            summary += &format!(" · {}", format_bytes(tree.ticked_size()));
        }
        if locked > 0 {
            summary += &format!(" · {}", fill("shellExt.providerDrmSkipped", &[("count", &locked.to_string())]));
        }
        let list = uniform_list(
            "add-tree",
            count,
            cx.processor(move |this, range: std::ops::Range<usize>, _, cx| {
                range.filter_map(|at| rows.get(at)).map(|(n, depth)| this.tree_row(*n, *depth, p, cx)).collect::<Vec<_>>()
            }),
        )
        .h(dlg(TREE_ROW * count.min(SHOWN_FILES) as f32));
        div()
            .flex()
            .flex_col()
            .gap(dlg(7.0))
            .child(
                div().flex().flex_row().items_center().justify_between().child(heading(title, p)).child(
                    press("add-tick-all", Role::Button, if all { t("shellExt.deselectAll") } else { t("shellExt.selectAll") })
                        .cursor_pointer()
                        .text_size(dlg(10.0))
                        .font_weight(FontWeight::SEMIBOLD)
                        .text_color(p.fg_accent)
                        .child(if all { t("shellExt.deselectAll") } else { t("shellExt.selectAll") })
                        .on_click(cx.listener(|this, _, _, cx| this.change_tree(cx, |tree| tree.toggle(&tree.all_files())))),
                ),
            )
            .child(div().rounded(px(6.0)).border_1().border_color(p.border_subtle).overflow_hidden().child(list))
            .child(
                div().debug_selector(|| "add-tree-summary".into()).font_family(MONO_FONT).text_size(dlg(10.0)).text_color(p.fg_muted).child(summary),
            )
    }

    fn change_tree(&mut self, cx: &mut Context<Self>, change: impl FnOnce(&mut Tree)) {
        if let Some(Ok(tree)) = &mut self.add_ui.tree {
            change(tree);
            cx.notify();
        }
    }

    fn tree_row(&self, n: usize, depth: usize, p: UiPalette, cx: &mut Context<Self>) -> AnyElement {
        let Some(Ok(tree)) = &self.add_ui.tree else { return div().into_any_element() };
        let Some(item) = tree.items.get(n) else { return div().into_any_element() };
        let files = tree.files(n);
        let state = if files.is_empty() { Check::Off } else { tree.check(&files) };
        let can = !files.is_empty();
        let open = tree.open.contains(&n);
        let folder = item.folder;
        let locked = item.locked;
        let toggle = move |this: &mut Self, cx: &mut Context<Self>| {
            this.change_tree(cx, |tree| tree.toggle(&tree.files(n)));
        };
        let mark = press(format!("add-file-{n}"), Role::CheckBox, item.name.clone()).aria_toggled(toggled(state)).p(px(2.0)).child(tick(state, 15.0, p));
        let mark = if can { mark.cursor_pointer().on_click(cx.listener(move |this, _, _, cx| toggle(this, cx))) } else { mark.opacity(0.4) };
        let arrow = div().flex_none().w(dlg(18.0)).children(folder.then(|| {
            press(format!("add-open-{n}"), Role::Button, fill(if open { "shellExt.collapseItem" } else { "shellExt.expandItem" }, &[("name", &item.name)]))
                .size(dlg(18.0))
                .flex()
                .items_center()
                .justify_center()
                .cursor_pointer()
                .child(crate::motion::arrow(format!("add-arrow-{n}"), open, 11.0, p.fg_muted))
                .on_click(cx.listener(move |this, _, _, cx| this.change_tree(cx, |tree| tree.toggle_open(n))))
        }));
        let right = match (folder, item.duration.filter(|d| *d > 0.0), item.size) {
            (true, ..) => files.len().to_string(),
            (_, Some(length), _) => duration(length),
            (_, None, Some(size)) => format_bytes(size),
            _ => String::new(),
        };
        let small = item.badge.clone().or(locked.then(|| "DRM".into())).filter(|_| !folder);
        let ink = if locked { p.warning } else { p.fg_accent };
        let name = press(format!("add-name-{n}"), Role::Button, item.name.clone())
            .flex_1()
            .min_w_0()
            .h_full()
            .flex()
            .flex_row()
            .items_center()
            .gap(dlg(6.0))
            .text_size(dlg(11.0))
            .text_color(p.fg_secondary)
            .child(icon(if folder { ic::FOLDER } else { ic::FILE_DOWN }, 12.5, p.fg_muted))
            .children(item.track.filter(|_| !folder).map(|t| div().flex_none().font_family(MONO_FONT).text_size(dlg(10.0)).text_color(p.fg_muted).child(format!("{t:02}"))))
            .child(div().min_w_0().truncate().text_ellipsis_middle().child(item.name.clone()))
            .children(small.map(|text| {
                div().flex_none().px(dlg(5.0)).rounded(px(3.0)).bg(Rgba { a: 0.14, ..ink }).text_size(dlg(9.0)).text_color(ink).child(text)
            }))
            .child(div().flex_1())
            .child(div().flex_none().font_family(MONO_FONT).text_size(dlg(10.0)).text_color(p.fg_muted).child(right));
        let name = match (folder, can) {
            (true, _) => name.cursor_pointer().on_click(cx.listener(move |this, _, _, cx| this.change_tree(cx, |tree| tree.toggle_open(n)))),
            (false, true) => name.cursor_pointer().on_click(cx.listener(move |this, _, _, cx| toggle(this, cx))),
            (false, false) => name,
        };
        let row = div()
            .id(("add-tree-row", n))
            .w_full()
            .h(dlg(TREE_ROW))
            .pl(dlg(6.0 + 16.0 * depth as f32))
            .pr(dlg(8.0))
            .border_b_1()
            .border_color(p.border_subtle)
            .hover(move |s| s.bg(p.bg_surface_2))
            .flex()
            .flex_row()
            .items_center()
            .gap(dlg(3.0))
            .child(arrow)
            .child(mark)
            .child(name);
        let why = item.refused.clone().or(locked.then(|| t("shellExt.drmProtectedTitle").into()));
        match why {
            Some(why) => row.opacity(0.55).tooltip(hint(why)).into_any_element(),
            None => row.into_any_element(),
        }
    }
}
