//! Explore list layout: sidebar sizing, row heights, auto-fit measurement, and
//! Explorer column header integration (`TableId::Explore`).

use std::collections::BTreeMap;

use gpui_kit::*;

use crate::activity_view::short_time;
use crate::column_header::{HeaderSpec, SortBadge};
use crate::column_layout::ResolvedColumn;
use crate::column_store::{compute_fit_widths, record_fit, TableId};
use crate::explore_checks::Check;
use crate::explore_filter::SortKey;
use crate::explore_node::NodeType;
use crate::explore_parts::*;
use crate::explore_rows::Row;
use crate::i18n::t;
use crate::shell_view::MossdlAppView;
use crate::theme::{format_bytes, UiPalette};

pub const CHECK_WIDTH: f32 = 40.0;

/// Sidebar and compact-layout breakpoints for Explore in CSS pixels.
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct ExploreLayout {
    pub list_width: f32,
    pub side: f32,
    pub narrow: bool,
}

impl ExploreLayout {
    pub fn fit(page: f32, filters: bool) -> Self {
        let narrow = page < 700.0;
        let side = if narrow { 190.0 } else { 248.0 };
        let list_width = (page - if filters { side } else { 0.0 } - 10.0).max(260.0);
        Self { list_width, side, narrow }
    }
}

/// Height of a row and the space above it, in the current app's pixels.
pub fn row_height(row: &Row) -> (f32, f32) {
    match row.node.kind_of_row {
        NodeType::Site => (38.0, 8.0),
        NodeType::Source if row.depth == 0 => (38.0, 8.0),
        NodeType::Source => (34.0, 2.0),
        NodeType::Group => (26.0, 0.0),
        _ => (30.0, 0.0),
    }
}

fn sort_key_name(key: SortKey) -> &'static str {
    match key {
        SortKey::Name => "name",
        SortKey::Kind => "kind",
        SortKey::Size => "size",
        SortKey::Host => "host",
        SortKey::Match => "match",
    }
}

fn sort_key_from_id(id: &str) -> Option<SortKey> {
    Some(match id {
        "name" => SortKey::Name,
        "kind" => SortKey::Kind,
        "size" => SortKey::Size,
        "host" => SortKey::Host,
        "match" => SortKey::Match,
        _ => return None,
    })
}

impl MossdlAppView {
    pub(crate) fn update_explore_fit_cache(&mut self) {
        let mut max_w = BTreeMap::new();
        for row in self.explore_ui.listing.rows.iter().take(120) {
            let n = &row.node;
            record_fit(&mut max_w, "name", &n.label, 12.0, false, (row.depth as f32) * 18.0 + 48.0);
            record_fit(&mut max_w, "kind", &n.ext, 11.0, false, 4.0);
            let sz = n.size.map(format_bytes).unwrap_or_else(|| n.size_text.clone());
            record_fit(&mut max_w, "size", &sz, 11.0, true, 4.0);
            record_fit(&mut max_w, "host", &n.host, 11.0, false, 22.0);
            if let Some(score) = n.score {
                record_fit(&mut max_w, "match", &format!("{score}%"), 11.0, false, 52.0);
            }
            if let Some(ts) = n.added_at {
                record_fit(&mut max_w, "added", &short_time(ts / 1000.0), 10.5, false, 4.0);
            }
            record_fit(&mut max_w, "url", &n.url, 10.5, true, 4.0);
        }
        let fit = compute_fit_widths(TableId::Explore.defs(), &max_w);
        self.columns_ui.set_fit_widths(TableId::Explore, fit);
    }

    pub(crate) fn render_explore_titles(
        &mut self,
        columns: &[ResolvedColumn<'static>],
        p: UiPalette,
        window: &Window,
        cx: &mut Context<Self>,
    ) -> crate::test_hook::ObservedStatefulDiv {
        let targets = self.explore_ui.header_targets();
        let picked = targets.iter().filter(|n| self.explore_ui.selection.selected_ids.contains(&n.id)).count();
        let check = match picked {
            0 => Check::Off,
            some if some == targets.len() => Check::On,
            _ => Check::Mixed,
        };
        let check_all = press("explore-check-all", Role::CheckBox, t("native.selectAllShown"))
            .aria_toggled(toggled(check))
            .size_full()
            .flex()
            .items_center()
            .justify_center()
            .child(tick(check, 14.0, p))
            .on_click(cx.listener(move |this, _, _, cx| {
                let targets = this.explore_ui.header_targets();
                this.explore_ui.set_checked(&targets, check != Check::On);
                cx.notify();
            }))
            .into_any_element();

        let sort = self.explore_ui.view.sort.map(|(by, up)| SortBadge { key: sort_key_name(by), desc: !up });
        self.render_explorer_header(
            HeaderSpec {
                table: TableId::Explore,
                columns,
                sort,
                sort_prefix: "explore-sort",
                header_selector: "explore-titles",
                leading: Some(check_all),
                trailing: None,
                pad_left_css: 5.0,
                pad_right_css: 5.0,
                border_top: false,
            },
            p,
            window,
            cx,
            |this, col_id, _, cx| {
                if let Some(key) = sort_key_from_id(col_id) {
                    let up = match this.explore_ui.view.sort {
                        Some((by, up)) if by == key => !up,
                        _ => matches!(key, SortKey::Name | SortKey::Host | SortKey::Kind),
                    };
                    this.explore_ui.view.sort = Some((key, up));
                    this.explore_ui.rows_changed();
                    cx.notify();
                }
            },
        )
    }
}

#[cfg(test)]
mod tests {
    use super::ExploreLayout;
    use crate::column_layout::{default_state, fit_layout};
    use crate::column_store::TableId;

    #[test]
    fn narrow_windows_drop_columns_instead_of_the_name() {
        let wide = ExploreLayout::fit(1014.0, true);
        assert!(!wide.narrow);
        let wide_cols = fit_layout(TableId::Explore.defs(), &default_state(TableId::Explore.defs()), wide.list_width, None, None);
        assert!(wide_cols.iter().any(|c| c.def.id == "host") && wide_cols.iter().any(|c| c.def.id == "match"));

        let small = ExploreLayout::fit(691.0, true);
        assert!(small.narrow);
        let small_cols = fit_layout(TableId::Explore.defs(), &default_state(TableId::Explore.defs()), small.list_width, None, None);
        let sum: f32 = small_cols.iter().map(|c| c.width).sum();
        assert!(sum <= small.list_width + 1.0);
        assert!(small_cols.iter().any(|c| c.def.id == "name"));
        assert!(!small_cols.iter().any(|c| c.def.id == "host"));
    }
}
