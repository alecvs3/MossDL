//! The Downloads page: Explorer column header, grouped virtual rows, selection bar and totals.
//! Only rows on screen are built, so a long list costs no more than a short one.

use std::collections::{BTreeMap, HashMap};
use std::rc::Rc;

use gpui_kit::component::scroll::ScrollableElement as _;
use gpui_kit::component::{v_virtual_list, VirtualListScrollHandle};
use gpui_kit::*;
use mossdl_ui_model::actions::UiAction;
use mossdl_ui_model::downloads::{bucket_of, package_status, SortColumn, SortDir};

use crate::activity_view::short_time;
use crate::column_header::{css_scale, render_header_find, HeaderSpec, SortBadge};
use crate::column_store::{compute_fit_widths, record_fit, KeptSort, TableId};
use crate::download_menu::{Rename, RowMenu};
use crate::download_sheet::Check;
use crate::file_kind::kind_of;
use crate::i18n::{in_sentence, t, tn};
use crate::icons::{ic, icon};
use crate::shell_view::MossdlAppView;
use crate::test_hook::ObserveExt as _;
use crate::task_status::status_key;
use crate::theme::{css, format_bytes, format_eta, format_speed, host_from_url, UiPalette, MONO_FONT};
use crate::widgets::{button, ButtonKind, Reachable as _};

/// State only the Downloads page uses.
pub struct DownloadsUi {
    pub(crate) scroll: VirtualListScrollHandle,
    pub(crate) menu: Option<RowMenu>,
    pub(crate) rename: Option<Rename>,
    /// Results of "Verify SHA-512" by download.
    pub(crate) checks: HashMap<String, Check>,
    /// The download that is moving to another connection.
    pub(crate) switching: Option<String>,
    /// Where the speed chart of the details is, and the moment under the pointer.
    pub(crate) chart_area: std::rc::Rc<std::cell::Cell<Bounds<Pixels>>>,
    pub(crate) chart_marked: Option<usize>,
}

impl Default for DownloadsUi {
    fn default() -> Self {
        Self { scroll: VirtualListScrollHandle::new(), menu: None, rename: None, checks: HashMap::new(), switching: None, chart_area: Default::default(), chart_marked: None }
    }
}

/// One line of the list. `row` counts rows as the user sees them, `item` indexes `model.downloads`.
#[derive(Clone, PartialEq, Debug)]
pub(crate) enum Entry {
    Group { bucket: u8, count: usize, speed: f64, first: bool },
    Task { row: usize, item: usize, part: bool },
    Package { row: usize, key: String, name: String, parts: Vec<usize>, expanded: bool },
}

/// Where a line stands, for screen readers.
#[derive(Clone, Copy)]
pub(crate) struct Place {
    /// Counts rows without group headers.
    pub row: usize,
    pub rows: usize,
    /// The keys are on it.
    pub current: bool,
}

/// The provider as people know it; plain file links have none.
pub(crate) fn provider_label(provider: Option<&str>) -> String {
    match provider.unwrap_or("") {
        "" | "generic" | "direct" => t("routes.routeTypes.direct").into(),
        name => name.replace(['_', '-'], " "),
    }
}

fn sort_key_for(col: SortColumn) -> &'static str {
    match col {
        SortColumn::Name => "name",
        SortColumn::Status => "status",
        SortColumn::Host => "host",
        SortColumn::Speed => "speed",
        SortColumn::Eta => "eta",
        SortColumn::Progress => "progress",
        SortColumn::Size => "size",
    }
}

fn sort_column_for(id: &str) -> Option<SortColumn> {
    Some(match id {
        "name" => SortColumn::Name,
        "status" => SortColumn::Status,
        "host" => SortColumn::Host,
        "speed" => SortColumn::Speed,
        "eta" => SortColumn::Eta,
        "progress" => SortColumn::Progress,
        "size" => SortColumn::Size,
        _ => return None,
    })
}

impl MossdlAppView {
    /// Sorts the list as in the last run. Call on each draw; it does something once.
    pub(crate) fn restore_sort(&mut self) {
        let Some(kept) = self.columns_ui.restored_sort() else { return };
        match sort_column_for(&kept.column) {
            Some(col) => self.model.sort = Some((col, if kept.descending { SortDir::Desc } else { SortDir::Asc })),
            None => eprintln!("[mossdl-ui] columns: cannot sort by {}", kept.column),
        }
    }

    /// The list as it is shown, with group headers and without what is folded away.
    pub(crate) fn download_entries(&self) -> Vec<Entry> {
        let model = &self.model;
        let (rows, _) = model.download_rows();
        let mut index: HashMap<&str, usize> = HashMap::new();
        for (at, item) in model.downloads.iter().enumerate() {
            index.insert(&item.id, at);
        }
        let mut entries = Vec::with_capacity(rows.len() + 5);
        let mut group: Option<(u8, usize)> = None;
        for (row, shown) in rows.into_iter().enumerate() {
            let part = !shown.is_package && shown.package_key.is_some();
            let parts = shown.parts;
            let item = shown.task_id.as_deref().and_then(|id| index.get(id)).copied();
            if !part {
                let (bucket, speed) = if shown.is_package {
                    let parts: Vec<_> = parts.iter().map(|at| &model.downloads[*at]).collect();
                    (bucket_of(package_status(&parts)), parts.iter().map(|p| p.speed_bps).sum())
                } else {
                    let item = item.map(|at| &model.downloads[at]);
                    (item.map_or(2, |d| d.bucket_order()), item.map_or(0.0, |d| d.speed_bps))
                };
                if group.map(|(open, _)| open) != Some(bucket) {
                    group = Some((bucket, entries.len()));
                    entries.push(Entry::Group { bucket, count: 0, speed: 0.0, first: entries.is_empty() });
                }
                if let Some(Entry::Group { count, speed: total, .. }) = group.and_then(|(_, at)| entries.get_mut(at)) {
                    // Every part counts, as in the current app.
                    *count += if shown.is_package { parts.len() } else { 1 };
                    *total += speed;
                }
            }
            if group.is_some_and(|(bucket, _)| self.collapsed_buckets.contains(&bucket)) {
                continue;
            }
            if let Some(item) = item {
                entries.push(Entry::Task { row, item, part });
            } else if let Some(key) = shown.package_key {
                entries.push(Entry::Package { row, key, name: shown.name, parts, expanded: shown.expanded });
            }
        }
        entries
    }

    /// Measure natural content widths across up to 120 downloads for Explorer auto-fit.
    fn update_downloads_fit_cache(&mut self) {
        let mut max_w = BTreeMap::new();
        for item in self.model.downloads.iter().take(120) {
            record_fit(&mut max_w, "name", &item.name, 12.0, false, 16.0);
            record_fit(&mut max_w, "status", t(status_key(item.normalized_status())), 10.5, false, 30.0);
            record_fit(&mut max_w, "host", &host_from_url(&item.url), 11.0, false, 24.0);
            record_fit(&mut max_w, "speed", &format_speed(item.speed_bps), 10.5, true, 4.0);
            record_fit(&mut max_w, "eta", &format_eta(item.size, item.completed_bytes, item.speed_bps), 10.5, true, 4.0);
            record_fit(&mut max_w, "progress", "100%", 10.5, true, 56.0);
            let size_label = if item.size > 0 && item.normalized_status() != "completed" {
                format!("{} / {}", format_bytes(item.completed_bytes), format_bytes(item.size))
            } else {
                format_bytes(item.size.max(item.completed_bytes))
            };
            record_fit(&mut max_w, "size", &size_label, 10.5, true, 4.0);
            record_fit(&mut max_w, "type", kind_of(&item.name, None).name(), 10.5, false, 12.0);
            if let Some(ts) = item.created_at {
                record_fit(&mut max_w, "added", &short_time(ts), 10.5, false, 4.0);
            }
            record_fit(&mut max_w, "folder", &item.destination, 11.0, false, 8.0);
        }
        let fit = compute_fit_widths(TableId::Downloads.defs(), &max_w);
        self.columns_ui.set_fit_widths(TableId::Downloads, fit);
    }

    /// Height in rems, as `appearance.rowSize` asks. Parts of a package are always compact.
    pub(crate) fn entry_height(&self, entry: &Entry) -> f32 {
        match entry {
            Entry::Group { first, .. } => if *first { 2.2 } else { 2.65 },
            Entry::Task { part: true, .. } => 2.2,
            _ => match self.model.settings.get_str("appearance", "rowSize") {
                Some("small") => 2.2,
                Some("large") => 4.4,
                _ => 3.35,
            },
        }
    }

    pub(crate) fn render_downloads_page(&mut self, p: UiPalette, window: &mut Window, cx: &mut Context<Self>) -> Div {
        self.update_downloads_fit_cache();
        let rem = window.rem_size();
        let scale = css_scale(window);
        let entries = Rc::new(self.download_entries());
        let sizes = entries.iter().map(|entry| size(px(0.0), rem * self.entry_height(entry))).collect::<Vec<_>>();
        // Available table width in CSS px: viewport - 5.5rem sidebar - 24 CSS px outer horizontal padding - 2px card borders.
        let sidebar_px = f32::from(rem * 5.5);
        let fallback_css = ((f32::from(window.viewport_size().width) - sidebar_px) / scale - 26.0).max(280.0);
        let avail_css = self.columns_ui.measured_width_css(TableId::Downloads, scale, fallback_css);
        let resolved = Rc::new(self.columns_ui.resolve(TableId::Downloads, avail_css));

        let empty = entries.is_empty();
        let list_entries = entries.clone();
        let current = self.current_entry(&entries);
        // How many rows stand above each line.
        let above: Rc<Vec<usize>> = Rc::new(
            entries
                .iter()
                .scan(0, |rows, entry| {
                    let above = *rows;
                    *rows += usize::from(!matches!(entry, Entry::Group { .. }));
                    Some(above)
                })
                .collect(),
        );
        let rows = entries.iter().filter(|entry| !matches!(entry, Entry::Group { .. })).count();
        let list_cols = resolved.clone();
        let list = v_virtual_list(cx.entity(), "downloads-list", Rc::new(sizes), move |this, range, _, cx| {
            range
                .filter_map(|at| Some((list_entries.get(at)?, Place { row: *above.get(at)?, rows, current: current == Some(at) })))
                .map(|(entry, place)| this.render_entry(entry, place, &list_cols, p, cx))
                .collect::<Vec<_>>()
        })
        .track_scroll(&self.downloads_ui.scroll);

        let mut body = div().relative().flex_1().min_h_0().flex().flex_col();
        body = if empty {
            body.child(self.render_no_downloads(p, cx))
        } else {
            let list = div()
                .id("downloads-table")
                .observe()
                .debug_selector(|| "downloads-table".into())
                .role(Role::Tree)
                .aria_label(t("nav.downloads"))
                .aria_size_of_set(rows)
                .size_full()
                .px(css(12.0)).pt(rems(0.1)).child(list);
            body.child(list).vertical_scrollbar(&self.downloads_ui.scroll)
        };

        let filtering = self.model.search_focused || !self.model.search_query.is_empty();
        let trailing = render_header_find(filtering, avail_css, self.search_input.as_ref(), self.shortcut_label("search"), p, cx);
        let sort = self.model.sort.map(|(col, dir)| SortBadge { key: sort_key_for(col), desc: dir == SortDir::Desc });
        let header = self.render_explorer_header(
            HeaderSpec {
                table: TableId::Downloads,
                columns: &resolved,
                sort,
                sort_prefix: "sort",
                header_selector: "downloads-header",
                leading: None,
                trailing: Some(trailing),
                pad_left_css: 13.0,
                pad_right_css: 13.0,
                border_top: false,
            },
            p,
            window,
            cx,
            |this, col_id, window, cx| {
                if let Some(col) = sort_column_for(col_id) {
                    this.dispatch_with_window(UiAction::ToggleSort(col), Some(window), cx);
                    let sort = this.model.sort.map(|(col, dir)| KeptSort { column: sort_key_for(col).into(), descending: dir == SortDir::Desc });
                    this.columns_ui.keep_sort(sort);
                }
            },
        );

        div()
            .flex_1()
            .min_w_0()
            .min_h_0()
            .relative()
            .flex()
            .flex_col()
            .children(self.render_attention_banner(p, cx))
            .child(header)
            .child(body.children(self.render_selection_bar(p, cx)))
            .child(self.render_totals(p))
            .children(self.render_details_sheet(p, window, cx))
    }

    fn render_entry(
        &self,
        entry: &Entry,
        place: Place,
        columns: &[crate::column_layout::ResolvedColumn<'static>],
        p: UiPalette,
        cx: &mut Context<Self>,
    ) -> AnyElement {
        match entry {
            Entry::Group { bucket, count, speed, first } => self.render_group(*bucket, *count, *speed, *first, p, cx),
            Entry::Task { .. } | Entry::Package { .. } => self.render_download_row(entry, place, columns, p, cx),
        }
    }

    fn render_group(&self, bucket: u8, count: usize, speed: f64, first: bool, p: UiPalette, cx: &mut Context<Self>) -> AnyElement {
        let (glyph, label, ink) = match bucket {
            0 => (ic::ZAP, "downloads.status.downloading", p.fg_accent),
            1 => (ic::ALERT_TRIANGLE, "downloads.status.needsYou", p.warning),
            2 => (ic::PAUSE, "downloads.status.waiting", p.fg_subtle),
            3 => (ic::CHECK, "downloads.status.completed", p.fg_subtle),
            _ => (ic::ALERT_TRIANGLE, "downloads.status.failed", p.danger),
        };
        let label = t(label).to_uppercase();
        let folded = self.collapsed_buckets.contains(&bucket);
        let selector = format!("bucket-{bucket}");
        let speeds = self.model.settings.get_bool("appearance", "showSpeeds").unwrap_or(true);
        div()
            .size_full()
            .pt(rems(if first { 0.1 } else { 0.55 }))
            .pb(rems(0.15))
            .child(
                div()
                    .id(SharedString::from(selector.clone()))
                    .observe()
                    .debug_selector(move || selector)
                    .role(Role::Button)
                    .reachable(p)
                    .aria_label(format!("{label}, {count}"))
                    .aria_expanded(!folded)
                    .size_full()
                    .px(rems(0.75))
                    .rounded(px(6.0))
                    .flex()
                    .flex_row()
                    .items_center()
                    .gap(rems(0.5))
                    .hover(move |s| s.bg(p.bg_surface_2))
                    .on_click(cx.listener(move |this, _, window, cx| {
                        if !this.collapsed_buckets.remove(&bucket) {
                            this.collapsed_buckets.insert(bucket);
                        }
                        this.refocus_root(window, cx);
                        cx.notify();
                    }))
                    .child(icon(glyph, 12.0, ink))
                    .child(div().text_size(rems(0.7)).font_weight(FontWeight::BOLD).text_color(ink).child(label))
                    .child(div().font_family(MONO_FONT).text_size(rems(0.68)).text_color(p.fg_subtle).child(count.to_string()))
                    .children((speeds && speed > 1.0).then(|| {
                        let speed = format!("↓ {}", format_speed(speed));
                        div().font_family(MONO_FONT).text_size(rems(0.68)).text_color(p.success).child(speed)
                    }))
                    .child(div().flex_1())
                    .child(crate::motion::arrow(format!("bucket-arrow-{bucket}"), !folded, 11.0, p.fg_disabled)),
            )
            .into_any_element()
    }

    /// What the page says when it has no rows, and what to do about it.
    fn render_no_downloads(&self, p: UiPalette, cx: &mut Context<Self>) -> Div {
        let filtering = !self.model.search_query.trim().is_empty();
        let loading = self.live.connected() && !self.live.loaded;
        let text = match &self.live.error {
            Some(error) if loading => format!("{}: {error}", t("native.engineSilent")),
            _ if loading => t("common.loading").into(),
            _ if filtering => t("shellExt.noDownloadsMatchFilter").into(),
            _ => t("downloads.emptyTitle").into(),
        };
        let mut page = div()
            .size_full()
            .flex()
            .flex_col()
            .items_center()
            .justify_center()
            .gap(rems(0.75))
            .child(icon(if filtering { ic::SEARCH } else { ic::DOWNLOAD }, 34.0, p.fg_disabled))
            .child(div().text_size(rems(0.86)).font_weight(FontWeight::MEDIUM).text_color(p.fg_muted).child(text));
        if !loading && !filtering {
            page = page
                .child(div().text_size(rems(0.75)).text_color(p.fg_subtle).child(t("downloads.emptyBody")))
                .child(
                    button("empty-add", t("nav.addDownload"), Some(ic::PLUS), ButtonKind::Primary, true, p)
                        .on_click(cx.listener(|this, _, window, cx| this.run_command("add-url", window, cx))),
                );
        }
        page
    }

    /// Counts and total speed under the list.
    fn render_totals(&self, p: UiPalette) -> Div {
        let items = &self.model.downloads;
        let count = |bucket: u8| items.iter().filter(|d| d.bucket_order() == bucket).count();
        let status = |wanted: &str| items.iter().filter(|d| d.normalized_status() == wanted).count();
        let speed: f64 = items.iter().map(|d| d.speed_bps).sum();
        let mut cells = vec![(tn("common.itemCount", items.len()), p.fg_muted)];
        for (count, label, ink) in [
            (count(0), "downloads.status.downloading", p.fg_accent),
            (count(1), "downloads.status.needsYou", p.warning),
            (count(2) - status("paused").min(count(2)), "downloads.status.queued", p.fg_muted),
            (status("paused"), "downloads.status.paused", p.fg_muted),
            (count(3), "downloads.status.completed", p.fg_muted),
            (count(4), "downloads.status.failed", p.danger),
        ] {
            if count > 0 {
                cells.push((format!("{count} {}", in_sentence(t(label))), ink));
            }
        }
        cells.push((format_bytes(items.iter().map(|d| d.size).sum()), p.fg_muted));
        let mut left = div().flex_1().min_w_0().overflow_hidden().flex().flex_row().items_center();
        for (at, (text, ink)) in cells.into_iter().enumerate() {
            let cell = div().flex_none().text_color(ink).child(text);
            left = left.child(if at == 0 { cell } else { cell.ml(rems(1.05)).pl(rems(1.05)).border_l_1().border_color(p.border) });
        }
        div()
            .flex_none()
            .w_full()
            .h(rems(2.05))
            .px(rems(1.2))
            .border_t_1()
            .border_color(p.border_subtle)
            .flex()
            .flex_row()
            .items_center()
            .text_size(rems(0.78))
            .child(left)
            .child(
                div()
                    .flex_none()
                    .flex()
                    .items_center()
                    .gap(rems(0.35))
                    .font_family(MONO_FONT)
                    .text_color(p.fg_secondary)
                    .child(icon(ic::DOWNLOAD, 12.0, p.fg_muted))
                    .child(if speed > 1.0 { format_speed(speed) } else { t("native.idle").into() }),
            )
    }
}
