//! Windows 11 File Explorer Details-view column header and shared body cell renderer.
//!
//! Layering & separator geometry guarantees:
//! - Header bar clips strictly with `overflow_hidden()`; every vertical separator spans
//!   flush `0%..100%` of the header height (meets top border cleanly, zero bottom overhang).
//! - During drag-to-reorder:
//!   - Layer 0: empty transparent placeholder slot at the dragged column's source position
//!     (no ghost text, no stray resize grip, zero separator residue).
//!   - Layer 1: sliding sibling columns with clean interior 1px separators (straddling
//!     resize grips are suppressed during reorder so dividers never double-up or leave trails).
//!   - Layer 2: opaque elevated ghost card (`col-drag-ghost`) rendered strictly on top of
//!     the track so zero separator pixels bleed through.

use std::collections::BTreeMap;

use gpui_kit::prelude::FluentBuilder as _;
use gpui_kit::*;

pub use crate::column_anims::{ease_fluent, render_header_find};
use crate::column_anims::{AnimatedSortChevron, SlidingCell};
use crate::column_layout::{Align, ResolvedColumn};
use crate::column_store::{ReorderDrag, ReorderSlot, ResizeDrag, TableId};
use crate::form_parts::hint;
use crate::i18n::{fill, t};
use crate::shell_view::MossdlAppView;
use crate::test_hook::{ObserveExt as _, ObservedStatefulDiv};
use crate::theme::{css, UiPalette};

/// Logical window pixels per 1 CSS pixel (tracks active zoom 80%..=150% exactly).
pub fn css_scale(window: &Window) -> f32 {
    let px_val: f32 = css(1.0).to_pixels(window.rem_size()).into();
    px_val.max(0.25)
}

/// Active sort indicator for a table header.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct SortBadge {
    pub key: &'static str,
    pub desc: bool,
}

/// Configuration for rendering one table's Explorer column header.
pub struct HeaderSpec<'a> {
    pub table: TableId,
    pub columns: &'a [ResolvedColumn<'static>],
    pub sort: Option<SortBadge>,
    pub sort_prefix: &'static str,
    pub header_selector: &'static str,
    pub leading: Option<AnyElement>,
    pub trailing: Option<AnyElement>,
    pub pad_left_css: f32,
    pub pad_right_css: f32,
    pub border_top: bool,
}

impl MossdlAppView {
    pub(crate) fn render_explorer_header(
        &mut self,
        spec: HeaderSpec<'_>,
        p: UiPalette,
        window: &Window,
        cx: &mut Context<Self>,
        on_sort: fn(&mut Self, &'static str, &mut Window, &mut Context<Self>),
    ) -> ObservedStatefulDiv {
        let scale = css_scale(window);
        let table = spec.table;
        let track_bounds = self.columns_ui.track_bounds_cell(table);
        let active_resize = self.columns_ui.resize.as_ref().filter(|d| d.table == table);
        let active_reorder = self.columns_ui.reorder.as_ref().filter(|d| d.table == table);
        let dragging_reorder = active_reorder.is_some_and(|r| r.dragging);

        // Precompute horizontal slot geometry in CSS px for reorder hit-testing & ghost placement.
        let mut cursor_x = 0.0_f32;
        let slots: Vec<ReorderSlot> = spec
            .columns
            .iter()
            .map(|c| {
                let slot = ReorderSlot {
                    id: c.def.id.to_string(),
                    left_css: cursor_x,
                    width_css: c.width,
                    locked: c.def.locked,
                };
                cursor_x += c.width;
                slot
            })
            .collect();

        let frozen_map: BTreeMap<String, f32> = spec
            .columns
            .iter()
            .map(|c| (c.def.id.to_string(), c.width))
            .collect();

        let mut leading = spec.leading;
        let mut trailing = spec.trailing;
        let mut cells_row = div().relative().flex().flex_row().items_center().h_full().w_full();

        for (ix, col) in spec.columns.iter().enumerate() {
            let col_id = col.def.id;
            let width = col.width;

            // Locked utility columns (select checkbox, expand toggle, actions tail).
            if col.def.locked {
                let custom = if col.def.pin_end { trailing.take() } else { leading.take() };
                let mut cell = div()
                    .relative()
                    .flex_none()
                    .w(css(width))
                    .h_full()
                    .flex()
                    .items_center()
                    // This column can be wider than its buttons; they stay at the right edge.
                    .map(|cell| if col.def.pin_end { cell.justify_end() } else { cell.justify_center() })
                    .children(custom);
                if !col.def.pin_end {
                    cell = cell.child(div().absolute().right_0().top_0().bottom_0().w(px(1.0)).bg(p.border_subtle));
                }
                cells_row = cells_row.child(cell);
                continue;
            }

            let is_resizing = active_resize.is_some_and(|r| r.col_id == col_id);
            let is_reorder_src = dragging_reorder && active_reorder.is_some_and(|r| r.col_id == col_id);
            let sibling_shift = active_reorder.map_or(0.0, |r| r.sibling_shift_css(ix));

            // Source slot while dragging: completely clean empty placeholder — zero text ghosting,
            // zero stray dashed outline, zero floating resize grip residue!
            if is_reorder_src {
                let empty_slot = div()
                    .id(SharedString::from(format!("colhdr-{}-{col_id}", table.slug())))
                    .observe()
                    .debug_selector({
                        let selector = format!("{}-{col_id}", spec.sort_prefix);
                        move || selector
                    })
                    .flex_none()
                    .w(css(width))
                    .h_full();
                cells_row = cells_row.child(empty_slot);
                continue;
            }

            let is_sorted = col.def.sortable && spec.sort.as_ref().is_some_and(|s| s.key == col_id);
            let sort_desc = spec.sort.as_ref().is_some_and(|s| s.key == col_id && s.desc);
            let selector = format!("{}-{col_id}", spec.sort_prefix);
            let cell_id = SharedString::from(format!("colhdr-{}-{col_id}", table.slug()));
            let grip_id = SharedString::from(format!("{}-grip-{col_id}", table.slug()));
            let grip_selector = format!("{}-grip-{col_id}", table.slug());
            let grip_focused = self
                .columns_ui
                .focused_grip
                .as_ref()
                .is_some_and(|g| g.table == table && g.col_id == col_id);

            let label_color = if is_sorted {
                p.fg_accent
            } else if is_resizing {
                p.fg_primary
            } else {
                p.fg_secondary
            };

            let slots_for_drag = slots.clone();
            let bounds_for_drag = track_bounds.clone();
            let title_str = col.def.heading();
            let align = col.def.align;
            let sortable = col.def.sortable;

            let mut head = div()
                .id(cell_id)
                .observe()
                .debug_selector(move || selector)
                .role(Role::ColumnHeader)
                .aria_label(title_str)
                .relative()
                .w_full()
                .h_full()
                .px(css(12.0))
                .flex()
                .flex_row()
                .items_center()
                .when(align == Align::Right, |s| s.justify_end())
                .when(align == Align::Center, |s| s.justify_center())
                .text_size(css(11.0))
                .font_weight(FontWeight::MEDIUM)
                .text_color(label_color)
                .when(is_resizing, |s| s.bg(p.bg_surface_2))
                // During reorder drag, draw crisp interior separator inside each sliding sibling
                // (never straddling outside its bounds so dividers never collide or smear).
                .when(dragging_reorder && col.has_grip, |s| s.border_r_1().border_color(p.border))
                .when(!dragging_reorder && !is_resizing, |s| {
                    s.cursor_pointer()
                        .hover(move |h| h.bg(p.bg_surface_2).text_color(p.fg_primary))
                        .active(move |a| a.bg(p.bg_surface_3).pt(px(0.5)))
                })
                .when(!col.def.description.is_empty(), |s| s.tooltip(hint(t(col.def.description))))
                .child(div().min_w_0().truncate().whitespace_nowrap().child(title_str))
                .when(is_sorted, |s| {
                    s.child(
                        div()
                            .absolute()
                            .top(px(1.0))
                            .left_0()
                            .right_0()
                            .flex()
                            .justify_center()
                            .child(AnimatedSortChevron {
                                id: SharedString::from(format!("sort-chev-{}-{col_id}", table.slug())),
                                desc: sort_desc,
                                color: p.fg_accent,
                            }),
                    )
                })
                .on_mouse_down(
                    MouseButton::Left,
                    cx.listener(move |this, event: &MouseDownEvent, _, cx| {
                        this.columns_ui.menu = None;
                        this.columns_ui.focused_grip = None;
                        if slots_for_drag.iter().filter(|s| !s.locked).count() < 2 {
                            return;
                        }
                        let reorderable: Vec<&ReorderSlot> = slots_for_drag.iter().filter(|s| !s.locked).collect();
                        let min_left = reorderable.first().map_or(0.0, |s| s.left_css);
                        let max_right = reorderable.last().map_or(width, |s| s.left_css + s.width_css);
                        let start_left = slots_for_drag[ix].left_css;
                        let measured_origin = f32::from(bounds_for_drag.get().origin.x);
                        let fallback_origin = f32::from(event.position.x) - (start_left + width * 0.5) * scale;
                        let track_origin_x_px = if f32::from(bounds_for_drag.get().size.width) > 1.0 {
                            measured_origin
                        } else {
                            fallback_origin
                        };
                        this.columns_ui.reorder = Some(ReorderDrag {
                            table,
                            col_id: col_id.to_string(),
                            title: title_str.to_string(),
                            align,
                            width_css: width,
                            start_x_px: f32::from(event.position.x),
                            track_origin_x_px,
                            scale,
                            current_left_css: start_left,
                            min_left_css: min_left,
                            max_left_css: (max_right - width).max(min_left),
                            from_index: ix,
                            to_index: ix,
                            slots: slots_for_drag.clone(),
                            dragging: false,
                            settling: None,
                        });
                        cx.notify();
                    }),
                )
                .on_mouse_down(
                    MouseButton::Right,
                    cx.listener(move |this, event: &MouseDownEvent, _, cx| {
                        cx.stop_propagation();
                        this.open_column_menu(table, Some(col_id.to_string()), event.position, cx);
                    }),
                );

            if sortable {
                head = head.on_click(cx.listener(move |this, _, window, cx| {
                    if this
                        .columns_ui
                        .suppress_click
                        .as_ref()
                        .is_some_and(|(t, id)| *t == table && id == col_id)
                    {
                        this.columns_ui.suppress_click = None;
                        return;
                    }
                    on_sort(this, col_id, window, cx);
                }));
            }

            // 10px straddling resize grip (`right: -5px`), suppressed during reorder so zero
            // grips collide or leave residue. Divider bar spans flush 0..100% height (zero overhang!).
            let grip = (col.has_grip && !dragging_reorder).then(|| {
                let frozen = frozen_map.clone();
                let grip_group = grip_id.clone();
                let active_bar = is_resizing || grip_focused;
                div()
                    .id(grip_id)
                    .observe()
                    .debug_selector(move || grip_selector)
                    .group(grip_group.clone())
                    .role(Role::Slider)
                    .aria_label(fill("shellExt.resizeColumn", &[("column", title_str)]))
                    .cursor(CursorStyle::ResizeLeftRight)
                    .absolute()
                    .top_0()
                    .bottom_0()
                    .right(px(-5.0))
                    .w(px(10.0))
                    .flex()
                    .justify_center()
                    .on_mouse_down(
                        MouseButton::Left,
                        cx.listener(move |this, event: &MouseDownEvent, _, cx| {
                            cx.stop_propagation();
                            this.columns_ui.menu = None;
                            this.columns_ui.reorder = None;
                            this.columns_ui.focused_grip = Some(crate::column_store::FocusedGrip {
                                table,
                                col_id: col_id.to_string(),
                            });
                            if event.click_count >= 2 {
                                this.columns_ui.fit_one(table, col_id);
                                this.columns_ui.suppress_click = Some((table, col_id.to_string()));
                                cx.notify();
                                return;
                            }
                            let base_state = this.columns_ui.persisted_state(table);
                            this.columns_ui.resize = Some(ResizeDrag {
                                table,
                                col_id: col_id.to_string(),
                                start_x_px: f32::from(event.position.x),
                                scale,
                                start_width_css: width,
                                base_state: base_state.clone(),
                                frozen_widths: frozen.clone(),
                                preview_state: base_state,
                            });
                            cx.notify();
                        }),
                    )
                    // Flush top-to-bottom 1px border (no margin on h_full -> zero top gap, zero bottom overhang!);
                    // widens cleanly to 2px accent on hover/focus/drag.
                    .child(
                        div()
                            .h_full()
                            .w(px(if active_bar { 2.0 } else { 1.0 }))
                            .bg(if active_bar { p.fg_accent } else { p.border })
                            .group_hover(grip_group, move |s| s.w(px(2.0)).bg(p.fg_accent)),
                    )
            });

            let wrapped = SlidingCell {
                id: SharedString::from(format!("colslide-{}-{col_id}", table.slug())),
                width_css: width,
                shift_css: sibling_shift,
                active: dragging_reorder,
                child: div().relative().size_full().child(head).children(grip).into_any_element(),
            };
            cells_row = cells_row.child(wrapped);
        }

        // Layer 2: Opaque elevated floating ghost header card strictly on top of all cells & separators.
        let ghost = active_reorder.filter(|r| r.dragging).map(|r| {
            let left_css = match &r.settling {
                Some(settle) => {
                    let frac = (settle.started_at.elapsed().as_secs_f32()
                        / crate::column_store::SETTLE_DURATION.as_secs_f32())
                    .clamp(0.0, 1.0);
                    settle.from_left_css + (settle.to_left_css - settle.from_left_css) * ease_fluent(frac)
                }
                None => r.current_left_css,
            };
            div()
                .id(SharedString::from(format!("col-ghost-{}", table.slug())))
                .observe()
                .debug_selector(|| "col-drag-ghost".into())
                .absolute()
                .top(px(1.0))
                .bottom(px(1.0))
                .left(css(left_css))
                .w(css(r.width_css))
                .px(css(12.0))
                .rounded(px(4.0))
                .bg(p.bg_modal)
                .border_1()
                .border_color(p.accent)
                .shadow_lg()
                .cursor(CursorStyle::ClosedHand)
                .flex()
                .items_center()
                .when(r.align == Align::Right, |s| s.justify_end())
                .when(r.align == Align::Center, |s| s.justify_center())
                .text_size(css(11.0))
                .font_weight(FontWeight::SEMIBOLD)
                .text_color(p.fg_primary)
                .child(div().truncate().whitespace_nowrap().child(r.title.clone()))
        });

        let measure_cell = track_bounds.clone();
        let hdr_sel = spec.header_selector;
        div()
            .id(SharedString::from(format!("hdr-bar-{}", table.slug())))
            .observe()
            .debug_selector(move || hdr_sel.into())
            .role(Role::Row)
            .relative()
            .flex_none()
            .w_full()
            .h(css(32.0))
            .overflow_hidden()
            .pl(css(spec.pad_left_css))
            .pr(css(spec.pad_right_css))
            .when(spec.border_top, |s| s.border_t_1())
            .border_b_1()
            .border_color(p.border_subtle)
            .flex()
            .flex_row()
            .items_center()
            .when(active_resize.is_some(), |s| s.cursor(CursorStyle::ResizeLeftRight))
            .when(dragging_reorder, |s| s.cursor(CursorStyle::ClosedHand))
            .on_mouse_down(
                MouseButton::Right,
                cx.listener(move |this, event: &MouseDownEvent, _, cx| {
                    this.open_column_menu(table, None, event.position, cx);
                }),
            )
            .child(
                div()
                    .relative()
                    .size_full()
                    .child(canvas(move |area, _, _| measure_cell.set(area), |_, _, _, _| {}).absolute().inset_0())
                    .child(cells_row)
                    .children(ghost),
            )
    }
}

/// Shared body cell builder — guarantees pixel-identical width, symmetric 12px padding,
/// alignment, and subtle 22%..78% vertical column dividers matching `render_explorer_header`.
pub fn column_cell(col: &ResolvedColumn<'_>, is_last: bool, p: UiPalette, content: impl IntoElement) -> Div {
    column_cell_inner(col, is_last, p, content.into_any_element())
}

fn column_cell_inner(col: &ResolvedColumn<'_>, is_last: bool, p: UiPalette, content: AnyElement) -> Div {
    let mut cell = div()
        .relative()
        .flex_none()
        .w(css(col.width))
        .h_full()
        .min_w_0()
        .overflow_hidden()
        .flex()
        .flex_row()
        .items_center();
    if col.def.locked {
        cell = if col.def.pin_end { cell.justify_end() } else { cell.justify_center() };
    } else {
        cell = cell
            .px(css(12.0))
            .when(col.def.align == Align::Right, |s| s.justify_end())
            .when(col.def.align == Align::Center, |s| s.justify_center());
    }
    if !is_last && !col.def.locked {
        cell = cell.child(
            div()
                .absolute()
                .right_0()
                .top(relative(0.22))
                .h(relative(0.56))
                .w(px(1.0))
                .bg(p.border_subtle),
        );
    }
    cell.child(content)
}
