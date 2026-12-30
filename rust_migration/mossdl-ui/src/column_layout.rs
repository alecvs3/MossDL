//! Pure column layout model and viewport fitting solver.
//!
//! Ported from `src/lib/columnLayout.ts` and upgraded to eliminate right-edge
//! clipping, header/row pixel drift, and stuck dead gutters after resizes:
//! - Every visible column gets an exact resolved width in CSS pixels so header
//!   and row cells share identical geometry.
//! - Low-priority columns (`drop_order > 0`) drop transiently when minimums
//!   exceed available width without mutating user-hidden state.
//! - Five-tier shrink absorbs pressure gracefully (flex comfort -> default
//!   fixed -> user fixed -> flex min -> extreme narrow proportional clamp).
//! - Positive slack is absorbed by the primary flex column (unless held during
//!   an active drag), preventing dead empty gutters when widening windows.

use crate::i18n::t;
use std::collections::{BTreeMap, HashSet};

use serde::{Deserialize, Serialize};

pub const DEFAULT_MIN_SIZE: f32 = 48.0;
pub const DEFAULT_MAX_SIZE: f32 = 960.0;
pub const FLEX_COMFORT: f32 = 220.0;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Align {
    Left,
    Right,
    Center,
}

#[derive(Clone, Copy, Debug)]
pub struct ColumnDef {
    pub id: &'static str,
    pub title: &'static str,
    pub size: f32,
    pub min_size: f32,
    pub max_size: f32,
    pub flex: bool,
    pub align: Align,
    pub locked: bool,
    pub pin_end: bool,
    pub resizable: bool,
    pub hideable: bool,
    pub sortable: bool,
    /// Priority for temporary responsive dropping: 0 = never dropped,
    /// 1 = dropped first, 2 = dropped second, etc.
    pub drop_order: u8,
    pub hidden_by_default: bool,
    pub description: &'static str,
}

impl ColumnDef {
    pub const fn fixed(id: &'static str, title: &'static str, size: f32, min_size: f32, max_size: f32) -> Self {
        Self {
            id,
            title,
            size,
            min_size,
            max_size,
            flex: false,
            align: Align::Left,
            locked: false,
            pin_end: false,
            resizable: true,
            hideable: true,
            sortable: false,
            drop_order: 0,
            hidden_by_default: false,
            description: "",
        }
    }

    pub const fn flex(id: &'static str, title: &'static str, min_size: f32) -> Self {
        Self {
            id,
            title,
            size: min_size,
            min_size,
            max_size: DEFAULT_MAX_SIZE,
            flex: true,
            align: Align::Left,
            locked: false,
            pin_end: false,
            resizable: true,
            hideable: true,
            sortable: false,
            drop_order: 0,
            hidden_by_default: false,
            description: "",
        }
    }

    pub const fn locked(id: &'static str, width: f32) -> Self {
        Self {
            id,
            title: "",
            size: width,
            min_size: width,
            max_size: width,
            flex: false,
            align: Align::Center,
            locked: true,
            pin_end: false,
            resizable: false,
            hideable: false,
            sortable: false,
            drop_order: 0,
            hidden_by_default: false,
            description: "",
        }
    }

    /// The column's name in the user's language; `title` is its text key.
    pub fn heading(&self) -> &'static str {
        if self.title.is_empty() {
            ""
        } else {
            t(self.title)
        }
    }

    pub const fn pin_end(mut self) -> Self {
        self.pin_end = true;
        self.align = Align::Right;
        self
    }

    pub const fn right(mut self) -> Self {
        self.align = Align::Right;
        self
    }

    pub const fn center(mut self) -> Self {
        self.align = Align::Center;
        self
    }

    pub const fn sortable(mut self) -> Self {
        self.sortable = true;
        self
    }

    pub const fn drop_order(mut self, order: u8) -> Self {
        self.drop_order = order;
        self
    }

    pub const fn hidden_by_default(mut self) -> Self {
        self.hidden_by_default = true;
        self
    }

    pub const fn description(mut self, text: &'static str) -> Self {
        self.description = text;
        self
    }

    pub const fn non_hideable(mut self) -> Self {
        self.hideable = false;
        self
    }

    pub fn is_resizable(&self) -> bool {
        !self.locked && self.resizable
    }

    pub fn is_hideable(&self) -> bool {
        !self.locked && self.hideable
    }

    pub fn clamp_width(&self, width: f32) -> f32 {
        let min = self.min_size.max(if self.locked { 0.0 } else { 24.0 });
        let max = self.max_size.max(min);
        width.clamp(min, max).round()
    }
}

#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct ColumnState {
    pub order: Vec<String>,
    pub sizing: BTreeMap<String, f32>,
    pub hidden: Vec<String>,
}

#[derive(Clone, Debug)]
pub struct ResolvedColumn<'a> {
    pub def: &'a ColumnDef,
    /// Exact resolved width in CSS pixels (shared identically by header and rows).
    pub width: f32,
    /// True for the column absorbing extra viewport space.
    pub is_flex_fill: bool,
    /// True if this column can display a right-edge resize grip.
    pub has_grip: bool,
}

pub fn default_state(defs: &[ColumnDef]) -> ColumnState {
    ColumnState {
        order: defs.iter().map(|d| d.id.to_string()).collect(),
        sizing: BTreeMap::new(),
        hidden: defs.iter().filter(|d| d.hidden_by_default && d.is_hideable()).map(|d| d.id.to_string()).collect(),
    }
}

pub fn normalize_state(defs: &[ColumnDef], raw: Option<&ColumnState>) -> ColumnState {
    let base = default_state(defs);
    let Some(raw) = raw else { return base };

    let by_id = |id: &str| defs.iter().find(|d| d.id == id);

    // 1. Order: locked leading -> saved reorderable -> newly added reorderable -> locked trailing.
    let mut seen = HashSet::new();
    let mut middle = Vec::new();
    for id in &raw.order {
        if let Some(def) = by_id(id) {
            if !def.locked && seen.insert(def.id) {
                middle.push(def.id.to_string());
            }
        }
    }
    for def in defs {
        if !def.locked && seen.insert(def.id) {
            middle.push(def.id.to_string());
        }
    }
    let mut order = Vec::with_capacity(defs.len());
    for def in defs.iter().filter(|d| d.locked && !d.pin_end) {
        order.push(def.id.to_string());
    }
    order.extend(middle);
    for def in defs.iter().filter(|d| d.locked && d.pin_end) {
        order.push(def.id.to_string());
    }

    // 2. Sizing: keep finite widths for known resizable columns, clamped.
    let mut sizing = BTreeMap::new();
    for (id, &w) in &raw.sizing {
        if w.is_finite() {
            if let Some(def) = by_id(id) {
                if def.is_resizable() {
                    sizing.insert(def.id.to_string(), def.clamp_width(w));
                }
            }
        }
    }

    // 3. Hidden: keep known hideable columns; guarantee at least one non-locked column stays visible.
    let mut hidden_set = HashSet::new();
    let mut hidden = Vec::new();
    for id in &raw.hidden {
        if let Some(def) = by_id(id) {
            if def.is_hideable() && hidden_set.insert(def.id) {
                hidden.push(def.id.to_string());
            }
        }
    }
    let any_content_visible = defs.iter().any(|d| !d.locked && !hidden_set.contains(d.id));
    if !any_content_visible {
        if let Some(keep) = defs.iter().find(|d| !d.locked && !d.hidden_by_default).or_else(|| defs.iter().find(|d| !d.locked)) {
            hidden.retain(|id| id != keep.id);
        }
    }

    ColumnState { order, sizing, hidden }
}

pub fn is_default_state(defs: &[ColumnDef], state: &ColumnState) -> bool {
    let def = default_state(defs);
    if !state.sizing.is_empty() || state.order != def.order || state.hidden.len() != def.hidden.len() {
        return false;
    }
    let a: HashSet<&str> = state.hidden.iter().map(String::as_str).collect();
    let b: HashSet<&str> = def.hidden.iter().map(String::as_str).collect();
    a == b
}

pub fn visible_defs<'a>(defs: &'a [ColumnDef], state: &ColumnState) -> Vec<&'a ColumnDef> {
    let hidden: HashSet<&str> = state.hidden.iter().map(String::as_str).collect();
    state
        .order
        .iter()
        .filter_map(|id| defs.iter().find(|d| d.id == id))
        .filter(|d| !hidden.contains(d.id))
        .collect()
}

pub fn set_column_size(defs: &[ColumnDef], state: &ColumnState, id: &str, width: f32) -> ColumnState {
    let Some(def) = defs.iter().find(|d| d.id == id) else { return state.clone() };
    if !def.is_resizable() || !width.is_finite() {
        return state.clone();
    }
    let mut next = state.clone();
    next.sizing.insert(def.id.to_string(), def.clamp_width(width));
    next
}

pub fn toggle_column(defs: &[ColumnDef], state: &ColumnState, id: &str) -> ColumnState {
    let Some(def) = defs.iter().find(|d| d.id == id) else { return state.clone() };
    if !def.is_hideable() {
        return state.clone();
    }
    let mut next = state.clone();
    if let Some(pos) = next.hidden.iter().position(|h| h == id) {
        next.hidden.remove(pos);
        return next;
    }
    // Never hide the last visible non-locked column.
    let visible_content = visible_defs(defs, state).into_iter().filter(|d| !d.locked).count();
    if visible_content <= 1 {
        return state.clone();
    }
    next.hidden.push(id.to_string());
    next
}

pub fn move_column(defs: &[ColumnDef], state: &ColumnState, from_id: &str, to_id: &str) -> ColumnState {
    if from_id == to_id {
        return state.clone();
    }
    let (Some(from_def), Some(to_def)) = (defs.iter().find(|d| d.id == from_id), defs.iter().find(|d| d.id == to_id)) else {
        return state.clone();
    };
    if from_def.locked || to_def.locked {
        return state.clone();
    }
    let mut next = state.clone();
    let (Some(from_ix), Some(to_ix)) = (
        next.order.iter().position(|id| id == from_id),
        next.order.iter().position(|id| id == to_id),
    ) else {
        return state.clone();
    };
    let moved = next.order.remove(from_ix);
    next.order.insert(to_ix, moved);
    next
}

pub fn auto_fit_column(defs: &[ColumnDef], state: &ColumnState, id: &str, natural_width: f32) -> ColumnState {
    set_column_size(defs, state, id, natural_width)
}

pub fn auto_fit_all(defs: &[ColumnDef], state: &ColumnState, widths: &BTreeMap<String, f32>) -> ColumnState {
    let mut next = state.clone();
    for def in visible_defs(defs, state) {
        if !def.is_resizable() {
            continue;
        }
        if let Some(&w) = widths.get(def.id) {
            if w.is_finite() {
                // Keep the primary flex column flexible unless it's explicitly constrained;
                // fit every fixed column tightly to content so the flex column gets the rest!
                if def.flex {
                    next.sizing.remove(def.id);
                } else {
                    next.sizing.insert(def.id.to_string(), def.clamp_width(w));
                }
            }
        }
    }
    next
}

/// The state to save when a column edge is let go. If fitting it afresh would move anything, the widths
/// on screen are saved as they are; otherwise the other columns stay free to follow the window.
pub fn keep_painted(
    defs: &[ColumnDef],
    preview: &ColumnState,
    dragged: &str,
    painted: &BTreeMap<String, f32>,
    available_px: f32,
) -> ColumnState {
    let mut kept = preview.clone();
    if let Some(&width) = painted.get(dragged) {
        kept.sizing.insert(dragged.to_string(), width);
    }
    let moves = |state: &ColumnState| {
        fit_layout(defs, state, available_px, None, None).iter().any(|c| painted.get(c.def.id).is_none_or(|w| (w - c.width).abs() > 1.0))
    };
    if moves(&kept) {
        for def in defs.iter().filter(|d| d.is_resizable()) {
            if def.flex && !kept.sizing.contains_key(def.id) {
                continue;
            }
            if let Some(&width) = painted.get(def.id) {
                kept.sizing.insert(def.id.to_string(), width);
            }
        }
    }
    kept
}

/// Resolve every visible column to an exact CSS pixel width that fits `available_px`.
///
/// `frozen_widths`: temporary pixel widths captured at drag-start (only while
/// actively resizing a column) so columns to the left never jump behind your back
/// during a drag, without permanently pinning flex columns after release!
pub fn fit_layout<'a>(
    defs: &'a [ColumnDef],
    state: &ColumnState,
    available_px: f32,
    hold_id: Option<&str>,
    frozen_widths: Option<&BTreeMap<String, f32>>,
) -> Vec<ResolvedColumn<'a>> {
    let mut cols = visible_defs(defs, state);
    if cols.is_empty() {
        return Vec::new();
    }

    // Step 1: Drop lowest-priority columns (`drop_order > 0`) when minimums exceed available width.
    if available_px > 0.0 {
        // Not the dragged width: a drag must not make other columns vanish and return on release.
        let min_of = |d: &ColumnDef| d.min_size;
        let mut total_min: f32 = cols.iter().map(|d| min_of(d)).sum();
        if total_min > available_px {
            let mut droppable: Vec<(&'static str, u8)> = cols
                .iter()
                .filter(|d| d.drop_order > 0 && hold_id != Some(d.id))
                .map(|d| (d.id, d.drop_order))
                .collect();
            droppable.sort_by_key(|(_, order)| *order);
            let mut dropped = HashSet::new();
            let content_count = cols.iter().filter(|d| !d.locked).count();
            let mut kept_content = content_count;
            for (id, _) in droppable {
                if total_min <= available_px || kept_content <= 1 {
                    break;
                }
                if let Some(d) = cols.iter().find(|c| c.id == id) {
                    dropped.insert(id);
                    total_min -= min_of(d);
                    if !d.locked {
                        kept_content -= 1;
                    }
                }
            }
            cols.retain(|d| !dropped.contains(d.id));
        }
    }

    // Step 2: Assign starting widths.
    let mut widths: Vec<f32> = cols
        .iter()
        .map(|d| {
            if let Some(frozen) = frozen_widths.and_then(|m| m.get(d.id)).copied() {
                if hold_id != Some(d.id) {
                    return frozen;
                }
            }
            if let Some(&saved) = state.sizing.get(d.id) {
                return d.clamp_width(saved);
            }
            if d.flex {
                d.min_size.max(FLEX_COMFORT)
            } else {
                d.size
            }
        })
        .collect();

    // Identify the primary flex column (or last resizable non-locked column if no flex column is visible).
    let flex_ix = cols
        .iter()
        .position(|d| d.flex)
        .or_else(|| cols.iter().rposition(|d| !d.locked && d.is_resizable()));

    // Who takes spare room: the flex column, until the user gave it a width of its own. Then the room
    // stays empty before the row buttons, which keep to the right edge, as in Explorer.
    let filler_ix = flex_ix
        .filter(|&ix| hold_id != Some(cols[ix].id) && !state.sizing.contains_key(cols[ix].id))
        .or_else(|| cols.iter().rposition(|d| d.pin_end));

    // Step 3: Fit to `available_px` (both shrink when over-budget and slack-fill when under-budget).
    if available_px > 0.0 {
        let sum: f32 = widths.iter().sum();
        if sum > available_px {
            let mut excess = sum - available_px;
            let mut shrink_tier = |excess: &mut f32, filter: &dyn Fn(usize, &ColumnDef) -> Option<f32>| {
                if *excess <= 0.5 {
                    return;
                }
                let slack: Vec<(usize, f32)> = cols
                    .iter()
                    .enumerate()
                    .filter_map(|(i, d)| {
                        let floor = filter(i, d)?;
                        let give = (widths[i] - floor).max(0.0);
                        (give > 0.0).then_some((i, give))
                    })
                    .collect();
                let total_give: f32 = slack.iter().map(|(_, g)| *g).sum();
                if total_give <= 0.0 {
                    return;
                }
                let take = (*excess).min(total_give);
                let ratio = take / total_give;
                for (i, give) in slack {
                    widths[i] = (widths[i] - give * ratio).max(0.0);
                }
                *excess -= take;
            };

            // Tier 1: Flex column down to comfort width.
            shrink_tier(&mut excess, &|_, d| {
                (d.flex && hold_id != Some(d.id)).then_some(d.min_size.max(FLEX_COMFORT))
            });
            // Tier 2: Un-sized default fixed columns down to min_size.
            shrink_tier(&mut excess, &|_, d| {
                (!d.locked && !d.flex && !state.sizing.contains_key(d.id) && hold_id != Some(d.id)).then_some(d.min_size)
            });
            // Tier 3: User-resized fixed columns down to min_size (not held).
            shrink_tier(&mut excess, &|_, d| {
                (!d.locked && !d.flex && state.sizing.contains_key(d.id) && hold_id != Some(d.id)).then_some(d.min_size)
            });
            // The dragged column stops where its neighbours cannot give more.
            shrink_tier(&mut excess, &|_, d| (hold_id == Some(d.id)).then_some(d.min_size));
            // Tier 4: Flex column down to min_size.
            shrink_tier(&mut excess, &|_, d| {
                (d.flex && hold_id != Some(d.id)).then_some(d.min_size)
            });
            // Tier 5: Extreme narrow safety — trim proportionally below min_size down to a safe floor
            // so nothing EVER overflows the right edge of the viewport!
            shrink_tier(&mut excess, &|_, d| {
                (!d.locked && hold_id != Some(d.id)).then_some((d.min_size * 0.62).max(40.0))
            });
            if excess > 0.5 {
                if let Some(hi) = hold_id.and_then(|id| cols.iter().position(|d| d.id == id)) {
                    widths[hi] = (widths[hi] - excess).max(cols[hi].min_size * 0.65);
                }
            }
        } else if sum < available_px {
            if let Some(ix) = filler_ix {
                widths[ix] += available_px - sum;
            }
        }
    }

    // Round cleanly while conserving total width so header and body align to the exact pixel.
    let mut rounded: Vec<f32> = widths.iter().map(|w| w.floor()).collect();
    if available_px > 0.0 {
        let rem = (available_px.floor() - rounded.iter().sum::<f32>()).round();
        if rem.abs() >= 1.0 {
            if let Some(ix) = filler_ix {
                rounded[ix] = (rounded[ix] + rem).max(24.0);
            }
        }
    }

    let last_ix = cols.len().saturating_sub(1);
    cols.into_iter()
        .enumerate()
        .map(|(ix, def)| {
            let is_flex_fill = flex_ix == Some(ix);
            // Every resizable column except the very last column (or a column immediately before
            // a locked pin_end column when it's the only flex column, wait — allowing grip even
            // before pin_end lets users resize the last data column too!).
            let has_grip = def.is_resizable() && ix < last_ix;
            ResolvedColumn { def, width: rounded[ix], is_flex_fill, has_grip }
        })
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    const SAMPLE: &[ColumnDef] = &[
        ColumnDef::locked("select", 36.0),
        ColumnDef::flex("name", "File", 160.0).sortable(),
        ColumnDef::fixed("status", "Status", 128.0, 96.0, 360.0).sortable(),
        ColumnDef::fixed("host", "Host", 136.0, 90.0, 420.0).drop_order(1).sortable(),
        ColumnDef::fixed("speed", "Speed", 112.0, 82.0, 280.0).drop_order(3).sortable(),
        ColumnDef::fixed("eta", "ETA", 74.0, 56.0, 200.0).drop_order(2).right().sortable(),
        ColumnDef::fixed("size", "Size", 132.0, 96.0, 320.0).right().sortable(),
        ColumnDef::fixed("folder", "Saved to", 200.0, 100.0, 500.0).hidden_by_default(),
        ColumnDef::locked("actions", 74.0).pin_end(),
    ];

    #[test]
    fn default_and_normalize_reconcile_cleanly() {
        let mut raw = ColumnState {
            order: vec!["size".into(), "ghost".into(), "name".into()],
            sizing: BTreeMap::from([("status".into(), 9999.0), ("select".into(), 200.0), ("ghost".into(), 50.0)]),
            hidden: vec!["select".into(), "folder".into(), "ghost".into()],
        };
        let norm = normalize_state(SAMPLE, Some(&raw));
        assert_eq!(norm.order.first().map(String::as_str), Some("select"));
        assert_eq!(norm.order.last().map(String::as_str), Some("actions"));
        assert_eq!(norm.sizing.get("status"), Some(&360.0));
        assert!(!norm.sizing.contains_key("select"));
        assert_eq!(norm.hidden, vec!["folder"]);

        // Never allow hiding every content column.
        raw.hidden = SAMPLE.iter().filter(|d| !d.locked).map(|d| d.id.to_string()).collect();
        let kept = normalize_state(SAMPLE, Some(&raw));
        assert!(visible_defs(SAMPLE, &kept).iter().any(|d| !d.locked));
    }

    #[test]
    fn fit_layout_fills_wide_viewport_without_dead_gutter() {
        let state = set_column_size(SAMPLE, &default_state(SAMPLE), "status", 160.0);
        let resolved = fit_layout(SAMPLE, &state, 1200.0, None, None);
        let sum: f32 = resolved.iter().map(|c| c.width).sum();
        assert!((sum - 1200.0).abs() <= 1.0, "sum={sum}");
        let name = resolved.iter().find(|c| c.def.id == "name").unwrap();
        assert!(name.width > 300.0, "flex column should absorb slack, got {}", name.width);
    }

    #[test]
    fn fit_layout_drops_by_priority_and_never_overflows_narrow_window() {
        let state = default_state(SAMPLE);
        for avail in [1200.0, 900.0, 720.0, 520.0, 420.0] {
            let resolved = fit_layout(SAMPLE, &state, avail, None, None);
            let sum: f32 = resolved.iter().map(|c| c.width).sum();
            assert!(sum <= avail + 1.0, "overflow at {avail}: sum={sum}");
            assert!(resolved.iter().any(|c| c.def.id == "name"));
            assert!(resolved.iter().any(|c| c.def.id == "actions"));
        }
        // At 540px, host (drop 1) and eta (drop 2) should drop before speed (drop 3).
        let narrow = fit_layout(SAMPLE, &state, 620.0, None, None);
        let ids: Vec<&str> = narrow.iter().map(|c| c.def.id).collect();
        assert!(!ids.contains(&"host"), "host should drop first: {ids:?}");
    }

    #[test]
    fn hold_id_preserves_dragged_column_and_frozen_neighbors() {
        let state = default_state(SAMPLE);
        let initial = fit_layout(SAMPLE, &state, 1100.0, None, None);
        let frozen: BTreeMap<String, f32> = initial.iter().map(|c| (c.def.id.to_string(), c.width)).collect();
        let name_before = frozen["name"];
        let dragged = set_column_size(SAMPLE, &state, "status", 200.0);
        let during = fit_layout(SAMPLE, &dragged, 1100.0, Some("status"), Some(&frozen));
        assert_eq!(during.iter().find(|c| c.def.id == "status").unwrap().width, 200.0);
        // Flex column only gives up space as needed without jumping permanently into saved state.
        assert!(!dragged.sizing.contains_key("name"));
        assert!(during.iter().find(|c| c.def.id == "name").unwrap().width <= name_before);
    }

    /// Drags `id` to `width` the way the header does and returns the widths before and after letting go.
    fn drag(state: &ColumnState, id: &str, width: f32, avail: f32) -> [BTreeMap<String, f32>; 2] {
        let widths = |cols: Vec<ResolvedColumn>| cols.iter().map(|c| (c.def.id.to_string(), c.width)).collect::<BTreeMap<_, _>>();
        let frozen = widths(fit_layout(SAMPLE, state, avail, None, None));
        let preview = set_column_size(SAMPLE, state, id, width);
        let during = widths(fit_layout(SAMPLE, &preview, avail, Some(id), Some(&frozen)));
        let kept = keep_painted(SAMPLE, &preview, id, &during, avail);
        [during, widths(fit_layout(SAMPLE, &kept, avail, None, None))]
    }

    #[test]
    fn nothing_moves_when_a_column_edge_is_let_go() {
        for avail in [760.0, 1100.0, 1600.0] {
            for id in ["name", "status", "size"] {
                for width in [60.0, 170.0, 330.0, 700.0, 1500.0] {
                    let [during, after] = drag(&default_state(SAMPLE), id, width, avail);
                    assert_eq!(during.len(), after.len(), "{id} to {width} in {avail}");
                    for (col, w) in &during {
                        assert!((w - after[col]).abs() <= 1.0, "{id} to {width} in {avail}: {col} went from {w} to {}", after[col]);
                    }
                    let sum: f32 = after.values().sum();
                    assert!((sum - avail).abs() <= 1.0, "{id} to {width} in {avail}: sum={sum}");
                }
            }
        }
    }

    #[test]
    fn a_name_column_keeps_the_width_the_user_gave_it() {
        for width in [260.0, 420.0] {
            let [_, after] = drag(&default_state(SAMPLE), "name", width, 1200.0);
            assert_eq!(after["name"], width);
        }
    }

    #[test]
    fn reorder_and_toggle_respect_locked_and_last_content_guards() {
        let s0 = default_state(SAMPLE);
        let s1 = move_column(SAMPLE, &s0, "host", "status");
        assert_eq!(s1.order.iter().position(|id| id == "host"), s0.order.iter().position(|id| id == "status"));
        assert_eq!(move_column(SAMPLE, &s0, "select", "status"), s0);
        assert_eq!(move_column(SAMPLE, &s0, "status", "actions"), s0);

        let toggled = toggle_column(SAMPLE, &s0, "folder");
        assert!(!toggled.hidden.contains(&"folder".to_string()));
        assert!(!is_default_state(SAMPLE, &toggled));
    }
}
