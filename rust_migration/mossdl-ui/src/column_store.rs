//! Persistent per-table column store, measured header track bounds, active
//! resize/reorder state, and Unicode-aware natural content-width measurement.

use std::cell::Cell;
use std::collections::{BTreeMap, HashMap};
use std::path::{Path, PathBuf};
use std::rc::Rc;
use std::time::{Duration, Instant};

use gpui_kit::{Bounds, Pixels, Point};
use serde::{Deserialize, Serialize};

pub use crate::column_defs::TableId;
use crate::column_layout::{
    auto_fit_all, auto_fit_column, default_state, fit_layout, keep_painted, move_column, normalize_state, set_column_size,
    toggle_column, Align, ColumnDef, ColumnState, ResolvedColumn,
};

const COLUMNS_FILE: &str = "columns.json";
pub const REORDER_THRESHOLD_CSS: f32 = 5.0;
pub const SETTLE_DURATION: Duration = Duration::from_millis(150);
pub const FIT_HEADER_PADDING: f32 = 28.0;
pub const FIT_SORT_EXTRA: f32 = 14.0;
pub const FIT_CELL_PADDING: f32 = 24.0;

#[derive(Clone, Debug)]
pub struct ResizeDrag {
    pub table: TableId,
    pub col_id: String,
    pub start_x_px: f32,
    pub scale: f32,
    pub start_width_css: f32,
    pub base_state: ColumnState,
    pub frozen_widths: BTreeMap<String, f32>,
    pub preview_state: ColumnState,
}

#[derive(Clone, Debug)]
pub struct ReorderSlot {
    pub id: String,
    pub left_css: f32,
    pub width_css: f32,
    pub locked: bool,
}

#[derive(Clone, Debug)]
pub struct SettleAnim {
    pub from_left_css: f32,
    pub to_left_css: f32,
    pub started_at: Instant,
}

#[derive(Clone, Debug)]
pub struct ReorderDrag {
    pub table: TableId,
    pub col_id: String,
    pub title: String,
    pub align: Align,
    pub width_css: f32,
    pub start_x_px: f32,
    /// Left origin of the header track in logical window pixels (for pointer-X hit-testing).
    pub track_origin_x_px: f32,
    pub scale: f32,
    pub current_left_css: f32,
    pub min_left_css: f32,
    pub max_left_css: f32,
    pub from_index: usize,
    pub to_index: usize,
    pub slots: Vec<ReorderSlot>,
    pub dragging: bool,
    pub settling: Option<SettleAnim>,
}

impl ReorderDrag {
    /// Horizontal slide offset in CSS pixels for the column at `slot_ix`,
    /// opening a clean gap where the dragged column will land.
    pub fn sibling_shift_css(&self, slot_ix: usize) -> f32 {
        if !self.dragging || slot_ix == self.from_index {
            return 0.0;
        }
        if self.from_index < self.to_index && slot_ix > self.from_index && slot_ix <= self.to_index {
            -self.width_css
        } else if self.to_index < self.from_index && slot_ix >= self.to_index && slot_ix < self.from_index {
            self.width_css
        } else {
            0.0
        }
    }

    /// The final slot left edge for `to_index`, used for the 150ms settle glide.
    pub fn target_left_css(&self) -> f32 {
        let Some(target) = self.slots.get(self.to_index) else { return self.current_left_css };
        if self.to_index > self.from_index {
            target.left_css + target.width_css - self.width_css
        } else {
            target.left_css
        }
    }
}

#[derive(Clone, Debug)]
pub struct ColumnMenu {
    pub table: TableId,
    pub col_id: Option<String>,
    pub pos: Point<Pixels>,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct FocusedGrip {
    pub table: TableId,
    pub col_id: String,
}

#[derive(Default)]
pub struct ColumnsUi {
    states: HashMap<TableId, ColumnState>,
    pub resize: Option<ResizeDrag>,
    pub reorder: Option<ReorderDrag>,
    pub menu: Option<ColumnMenu>,
    pub focused_grip: Option<FocusedGrip>,
    pub suppress_click: Option<(TableId, String)>,
    pub fit_cache: HashMap<TableId, BTreeMap<String, f32>>,
    /// Measured header track bounds per table (real `ResizeObserver`-style bounds from GPUI `canvas`).
    track_bounds: HashMap<TableId, Rc<Cell<Bounds<Pixels>>>>,
    pub data_dir: Option<PathBuf>,
    sort: Option<KeptSort>,
    /// Read from disk and not yet used.
    sort_to_restore: bool,
}

#[derive(Default, Serialize, Deserialize)]
#[serde(default)]
struct StoredColumns {
    tables: HashMap<TableId, ColumnState>,
    sort: Option<KeptSort>,
}

/// The order of the Downloads list.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct KeptSort {
    pub column: String,
    pub descending: bool,
}

impl ColumnsUi {
    /// The order of the last run, once.
    pub fn restored_sort(&mut self) -> Option<KeptSort> {
        std::mem::take(&mut self.sort_to_restore).then(|| self.sort.clone()).flatten()
    }

    pub fn keep_sort(&mut self, sort: Option<KeptSort>) {
        if self.sort != sort {
            self.sort = sort;
            self.save_to_disk();
        }
    }

    pub fn track_bounds_cell(&mut self, table: TableId) -> Rc<Cell<Bounds<Pixels>>> {
        self.track_bounds.entry(table).or_default().clone()
    }

    pub fn track_origin_x_px(&self, table: TableId) -> Option<f32> {
        let b = self.track_bounds.get(&table)?.get();
        (f32::from(b.size.width) > 1.0).then(|| f32::from(b.origin.x))
    }

    /// Measured header track width in CSS pixels when available, falling back to `fallback_css`
    /// on the very first paint before layout bounds are populated.
    pub fn measured_width_css(&self, table: TableId, scale: f32, fallback_css: f32) -> f32 {
        if let Some(cell) = self.track_bounds.get(&table) {
            let w_px = f32::from(cell.get().size.width);
            if w_px > 60.0 {
                let measured = (w_px / scale).floor();
                // Use measured width when reasonably close to fallback (or if sibling layout changed),
                // guarding against stale bounds right after a major window resize.
                if (measured - fallback_css).abs() < 120.0 {
                    return measured.max(240.0);
                }
            }
        }
        fallback_css.max(240.0)
    }

    pub fn state(&self, table: TableId) -> ColumnState {
        if let Some(drag) = &self.resize {
            if drag.table == table {
                return drag.preview_state.clone();
            }
        }
        self.states.get(&table).cloned().unwrap_or_else(|| default_state(table.defs()))
    }

    pub fn persisted_state(&self, table: TableId) -> ColumnState {
        self.states.get(&table).cloned().unwrap_or_else(|| default_state(table.defs()))
    }

    pub fn resolve(&self, table: TableId, available_css: f32) -> Vec<ResolvedColumn<'static>> {
        let state = self.state(table);
        let (hold, frozen) = match &self.resize {
            Some(drag) if drag.table == table => (Some(drag.col_id.as_str()), Some(&drag.frozen_widths)),
            _ => (None, None),
        };
        fit_layout(table.defs(), &state, available_css, hold, frozen)
    }

    pub fn set_state(&mut self, table: TableId, state: ColumnState) {
        let norm = normalize_state(table.defs(), Some(&state));
        self.states.insert(table, norm);
        self.save_to_disk();
    }

    /// Ends a drag: what is on screen now is what is saved.
    pub fn finish_resize(&mut self, drag: ResizeDrag) {
        // The columns always fill the table, so together they are as wide as it is.
        let available = drag.frozen_widths.values().sum();
        let painted = fit_layout(drag.table.defs(), &drag.preview_state, available, Some(&drag.col_id), Some(&drag.frozen_widths));
        let painted = painted.iter().map(|c| (c.def.id.to_string(), c.width)).collect();
        self.set_state(drag.table, keep_painted(drag.table.defs(), &drag.preview_state, &drag.col_id, &painted, available));
    }

    pub fn update_size(&mut self, table: TableId, col_id: &str, width: f32) {
        let cur = self.persisted_state(table);
        let next = set_column_size(table.defs(), &cur, col_id, width);
        self.set_state(table, next);
    }

    pub fn toggle(&mut self, table: TableId, col_id: &str) {
        let cur = self.persisted_state(table);
        let next = toggle_column(table.defs(), &cur, col_id);
        self.set_state(table, next);
    }

    pub fn move_col(&mut self, table: TableId, from_id: &str, to_id: &str) {
        let cur = self.persisted_state(table);
        let next = move_column(table.defs(), &cur, from_id, to_id);
        self.set_state(table, next);
    }

    pub fn fit_one(&mut self, table: TableId, col_id: &str) {
        let natural = self
            .fit_cache
            .get(&table)
            .and_then(|m| m.get(col_id))
            .copied()
            .or_else(|| table.defs().iter().find(|d| d.id == col_id).map(|d| d.size))
            .unwrap_or(100.0);
        let cur = self.persisted_state(table);
        let next = auto_fit_column(table.defs(), &cur, col_id, natural);
        self.set_state(table, next);
    }

    pub fn fit_all(&mut self, table: TableId) {
        let widths = self.fit_cache.get(&table).cloned().unwrap_or_default();
        let cur = self.persisted_state(table);
        let next = auto_fit_all(table.defs(), &cur, &widths);
        self.set_state(table, next);
    }

    pub fn reset(&mut self, table: TableId) {
        self.set_state(table, default_state(table.defs()));
    }

    pub fn set_fit_widths(&mut self, table: TableId, widths: BTreeMap<String, f32>) {
        self.fit_cache.insert(table, widths);
    }

    pub fn cancel_interactions(&mut self) -> bool {
        if let Some(drag) = self.resize.take() {
            self.states.insert(drag.table, drag.base_state);
            self.focused_grip = None;
            return true;
        }
        if self.reorder.take().is_some() {
            return true;
        }
        if self.menu.take().is_some() {
            return true;
        }
        if self.focused_grip.take().is_some() {
            return true;
        }
        false
    }

    pub fn load_from_dir(&mut self, dir: PathBuf) {
        self.data_dir = Some(dir.clone());
        let path = dir.join(COLUMNS_FILE);
        match read_stored(&path) {
            Ok(stored) => {
                self.states.clear();
                self.sort_to_restore = stored.sort.is_some();
                self.sort = stored.sort;
                for (table, raw) in stored.tables {
                    self.states.insert(table, normalize_state(table.defs(), Some(&raw)));
                }
            }
            Err(err) => eprintln!("[mossdl-ui] columns: could not read {}: {err}", path.display()),
        }
    }

    fn save_to_disk(&self) {
        let Some(dir) = &self.data_dir else { return };
        let path = dir.join(COLUMNS_FILE);
        let stored = StoredColumns { tables: self.states.clone(), sort: self.sort.clone() };
        if let Err(err) = write_stored(&path, &stored) {
            eprintln!("[mossdl-ui] columns: could not save {}: {err}", path.display());
        }
    }
}

fn read_stored(path: &Path) -> Result<StoredColumns, String> {
    match std::fs::read_to_string(path) {
        Ok(text) => serde_json::from_str(&text).map_err(|e| e.to_string()),
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => Ok(StoredColumns::default()),
        Err(e) => Err(e.to_string()),
    }
}

fn write_stored(path: &Path, stored: &StoredColumns) -> Result<(), String> {
    if let Some(parent) = path.parent() {
        std::fs::create_dir_all(parent).map_err(|e| e.to_string())?;
    }
    let text = serde_json::to_string_pretty(stored).map_err(|e| e.to_string())?;
    let tmp = path.with_extension("json.tmp");
    std::fs::write(&tmp, text).and_then(|()| std::fs::rename(&tmp, path)).map_err(|e| e.to_string())
}

/// Fast Unicode-aware text width estimator in CSS pixels (including wide CJK/emoji glyphs).
pub fn measure_text_css(text: &str, font_size_css: f32, mono: bool) -> f32 {
    if text.is_empty() {
        return 0.0;
    }
    let units: f32 = text
        .chars()
        .map(|c| {
            if c > '\u{1100}' && is_wide_glyph(c) {
                1.05
            } else if mono {
                0.62
            } else {
                match c {
                    ' ' => 0.30,
                    'i' | 'l' | 'I' | '1' | '.' | ',' | ':' | ';' | '|' | '!' | '\'' | '·' => 0.34,
                    'f' | 'j' | 'r' | 't' | '(' | ')' | '[' | ']' | '/' | '-' => 0.42,
                    'm' | 'w' | 'M' | 'W' | '@' | '%' | '—' => 0.80,
                    c if c.is_ascii_uppercase() => 0.66,
                    c if c.is_ascii_digit() => 0.58,
                    _ => 0.54,
                }
            }
        })
        .sum();
    (units * font_size_css).ceil()
}

fn is_wide_glyph(c: char) -> bool {
    matches!(
        c as u32,
        0x1100..=0x115F | 0x2E80..=0xA4CF | 0xAC00..=0xD7A3 | 0xF900..=0xFAFF | 0xFE10..=0xFE6F | 0xFF00..=0xFF60 | 0x1F300..=0x1FAFF
    )
}

pub fn compute_fit_widths(defs: &[ColumnDef], cell_widths: &BTreeMap<String, f32>) -> BTreeMap<String, f32> {
    let mut out = BTreeMap::new();
    for def in defs {
        if !def.is_resizable() {
            continue;
        }
        let header_w = measure_text_css(def.heading(), 11.5, false)
            + FIT_HEADER_PADDING
            + if def.sortable { FIT_SORT_EXTRA } else { 0.0 };
        let cell_w = cell_widths.get(def.id).copied().unwrap_or(0.0);
        out.insert(def.id.to_string(), def.clamp_width(header_w.max(cell_w)));
    }
    out
}

pub fn record_fit(max_widths: &mut BTreeMap<String, f32>, col_id: &str, text: &str, font_css: f32, mono: bool, extra_css: f32) {
    let w = measure_text_css(text, font_css, mono) + FIT_CELL_PADDING + extra_css;
    let entry = max_widths.entry(col_id.to_string()).or_insert(0.0);
    if w > *entry {
        *entry = w;
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn columns_persist_and_reload_from_disk() {
        let dir = std::env::temp_dir().join(format!("mossdl-cols-test-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        let mut store = ColumnsUi::default();
        store.load_from_dir(dir.clone());
        store.update_size(TableId::Downloads, "status", 188.0);
        store.toggle(TableId::Downloads, "folder");
        store.move_col(TableId::Downloads, "host", "status");
        let sort = Some(KeptSort { column: "size".into(), descending: true });
        store.keep_sort(sort.clone());

        let mut reloaded = ColumnsUi::default();
        reloaded.load_from_dir(dir.clone());
        assert_eq!(reloaded.state(TableId::Downloads), store.state(TableId::Downloads));
        assert_eq!((reloaded.restored_sort(), reloaded.restored_sort()), (sort, None), "used once");
        assert!(measure_text_css("日本語テスト.zip", 12.0, false) > measure_text_css("abcdef.zip", 12.0, false));
        let _ = std::fs::remove_dir_all(&dir);
    }
}
