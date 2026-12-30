//! Column header interaction handlers (global pointer move/up for resize & reorder,
//! 150ms settle commit, keyboard grip resizing) and right-click Explorer column menu.

use std::collections::HashSet;
use std::time::{Duration, Instant};

use gpui_kit::*;

use crate::column_layout::{is_default_state, set_column_size, visible_defs};
use crate::column_store::{ColumnMenu, SettleAnim, TableId, REORDER_THRESHOLD_CSS, SETTLE_DURATION};
use crate::i18n::{fill, t};
use crate::icons::ic;
use crate::shell_view::MossdlAppView;
use crate::test_hook::ObserveExt as _;
use crate::theme::UiPalette;
use crate::widgets::{menu_panel, menu_row, menu_separator};

impl MossdlAppView {
    pub(crate) fn open_column_menu(
        &mut self,
        table: TableId,
        col_id: Option<String>,
        pos: Point<Pixels>,
        cx: &mut Context<Self>,
    ) {
        self.model.menu_open = None;
        self.model.context_menu_open = false;
        self.downloads_ui.menu = None;
        self.pages_ui.history.menu = None;
        self.explore_ui.menu = None;
        self.routes_ui.menu = None;
        self.columns_ui.menu = Some(ColumnMenu { table, col_id, pos });
        cx.notify();
    }

    /// Global pointer-move handler wired on the root view so fast drags outside the
    /// 32px header strip continue smoothly, and releasing outside the OS window commits cleanly.
    pub(crate) fn handle_column_mouse_move(&mut self, event: &MouseMoveEvent, cx: &mut Context<Self>) {
        let active_drag = self.columns_ui.resize.is_some()
            || self.columns_ui.reorder.as_ref().is_some_and(|r| r.settling.is_none());
        if active_drag && event.pressed_button != Some(MouseButton::Left) {
            self.handle_column_mouse_up(cx);
            return;
        }

        // 1. Active column resize drag (1:1 CSS-px tracking across all zoom levels).
        if let Some(drag) = self.columns_ui.resize.as_mut() {
            let dx_css = (f32::from(event.position.x) - drag.start_x_px) / drag.scale;
            let next_width = drag.start_width_css + dx_css;
            drag.preview_state = set_column_size(drag.table.defs(), &drag.base_state, &drag.col_id, next_width);
            cx.notify();
            return;
        }

        // 2. Active or armed column reorder drag (5px activation threshold, pointer-X hit-testing).
        if let Some(drag) = self.columns_ui.reorder.as_mut() {
            if drag.settling.is_some() {
                return;
            }
            let dx_css = (f32::from(event.position.x) - drag.start_x_px) / drag.scale;
            if !drag.dragging {
                if dx_css.abs() < REORDER_THRESHOLD_CSS {
                    return;
                }
                drag.dragging = true;
            }
            let start_left = drag.slots[drag.from_index].left_css;
            let next_left = (start_left + dx_css).clamp(drag.min_left_css, drag.max_left_css);
            drag.current_left_css = next_left;

            // Pointer-X hit-testing against sibling midpoints (matches Windows File Explorer / Tauri):
            // makes dragging wide flex columns across narrow neighbors immediate and responsive!
            let pointer_css = (f32::from(event.position.x) - drag.track_origin_x_px) / drag.scale;
            let mut target = drag.from_index;
            for (ix, slot) in drag.slots.iter().enumerate() {
                if slot.locked || ix == drag.from_index {
                    continue;
                }
                let mid = slot.left_css + slot.width_css * 0.5;
                if ix < drag.from_index && pointer_css < mid {
                    target = ix;
                    break;
                }
                if ix > drag.from_index && pointer_css > mid {
                    target = ix;
                }
            }
            drag.to_index = target;
            cx.notify();
        }
    }

    /// Global pointer-up handler: commits resize or glides reorder ghost into its slot.
    pub(crate) fn handle_column_mouse_up(&mut self, cx: &mut Context<Self>) {
        if let Some(drag) = self.columns_ui.resize.take() {
            let changed = drag.preview_state != drag.base_state;
            if changed {
                self.columns_ui.finish_resize(drag.clone());
            }
            self.columns_ui.suppress_click = Some((drag.table, drag.col_id));
            cx.notify();
            return;
        }

        let Some(drag) = self.columns_ui.reorder.as_mut() else {
            return;
        };
        if drag.settling.is_some() {
            return;
        }
        if !drag.dragging {
            self.columns_ui.reorder = None;
            return;
        }
        let table = drag.table;
        let col_id = drag.col_id.clone();
        self.columns_ui.suppress_click = Some((table, col_id.clone()));

        if drag.from_index == drag.to_index {
            self.columns_ui.reorder = None;
            cx.notify();
            return;
        }

        let to_id = drag.slots[drag.to_index].id.clone();
        if cx.reduce_motion() {
            self.columns_ui.reorder = None;
            self.columns_ui.move_col(table, &col_id, &to_id);
            cx.notify();
            return;
        }
        let from_left = drag.current_left_css;
        let to_left = drag.target_left_css();
        drag.settling = Some(SettleAnim { from_left_css: from_left, to_left_css: to_left, started_at: Instant::now() });
        cx.notify();

        // Smooth 150ms settle animation ticks (~60fps) and commits `move_column` at the end.
        cx.spawn(async move |this, cx| {
            let steps = 9u32;
            let step = SETTLE_DURATION / steps;
            for _ in 0..steps {
                cx.background_executor().timer(step).await;
                let still_settling = this
                    .update(cx, |this, cx| {
                        let alive = this
                            .columns_ui
                            .reorder
                            .as_ref()
                            .is_some_and(|r| r.table == table && r.col_id == col_id && r.settling.is_some());
                        if alive {
                            cx.notify();
                        }
                        alive
                    })
                    .unwrap_or(false);
                if !still_settling {
                    return;
                }
            }
            let _ = this.update(cx, |this, cx| {
                let commit = this
                    .columns_ui
                    .reorder
                    .as_ref()
                    .is_some_and(|r| r.table == table && r.col_id == col_id && r.settling.is_some());
                if commit {
                    this.columns_ui.reorder = None;
                    this.columns_ui.move_col(table, &col_id, &to_id);
                    cx.notify();
                }
            });
        })
        .detach();
    }

    /// Keyboard support for a focused column resize grip (mirrors `ColumnHeader.tsx`):
    /// ArrowLeft/Right ±8px, Shift+Arrow ±32px, Home = min, End = max, Enter/Space = auto-fit.
    pub(crate) fn handle_column_grip_key(&mut self, keystroke: &Keystroke, cx: &mut Context<Self>) -> bool {
        let Some(grip) = self.columns_ui.focused_grip.clone() else {
            return false;
        };
        let Some(def) = grip.table.defs().iter().find(|d| d.id == grip.col_id) else {
            self.columns_ui.focused_grip = None;
            return false;
        };
        let state = self.columns_ui.persisted_state(grip.table);
        let cur_w = state.sizing.get(&grip.col_id).copied().unwrap_or(def.size);
        let step = if keystroke.modifiers.shift { 32.0 } else { 8.0 };
        match keystroke.key.as_str() {
            "left" => self.columns_ui.update_size(grip.table, &grip.col_id, cur_w - step),
            "right" => self.columns_ui.update_size(grip.table, &grip.col_id, cur_w + step),
            "home" => self.columns_ui.update_size(grip.table, &grip.col_id, def.min_size),
            "end" => self.columns_ui.update_size(grip.table, &grip.col_id, def.max_size),
            "enter" | "space" => self.columns_ui.fit_one(grip.table, &grip.col_id),
            "escape" => {
                self.columns_ui.cancel_interactions();
            }
            _ => {
                // Another key means something else now, such as another page or a text.
                self.columns_ui.focused_grip = None;
                return false;
            }
        }
        cx.notify();
        true
    }

    /// Floating Windows 11 File Explorer right-click column context menu.
    pub(crate) fn render_column_menu_overlay(&self, p: UiPalette, cx: &mut Context<Self>) -> Option<Deferred> {
        let menu = self.columns_ui.menu.clone()?;
        let defs = menu.table.defs();
        let state = self.columns_ui.persisted_state(menu.table);
        let default_now = is_default_state(defs, &state);
        let hidden: HashSet<&str> = state.hidden.iter().map(String::as_str).collect();
        let visible_content = visible_defs(defs, &state).into_iter().filter(|d| !d.locked).count();
        let target_def = menu
            .col_id
            .as_deref()
            .and_then(|id| defs.iter().find(|d| d.id == id && d.is_resizable()));

        let mut panel = menu_panel(p)
            .id("col-menu")
            .observe()
            .debug_selector(|| "col-menu".into())
            .occlude()
            .role(Role::Menu)
            .min_w(rems(14.5))
            .on_mouse_down_out(cx.listener(|this, _, _, cx| {
                this.columns_ui.menu = None;
                cx.notify();
            }));

        if let Some(def) = target_def {
            let table = menu.table;
            let id = def.id.to_string();
            panel = panel.child(
                menu_row(
                    "col-menu-fit-one",
                    Some(ic::SLIDERS),
                    false,
                    fill("shellExt.sizeColumnToFit", &[("column", def.heading())]),
                    None,
                    true,
                    p,
                )
                .on_click(cx.listener(move |this, _, _, cx| {
                    cx.stop_propagation();
                    this.columns_ui.fit_one(table, &id);
                    this.columns_ui.menu = None;
                    cx.notify();
                })),
            );
        }

        let table = menu.table;
        panel = panel
            .child(
                menu_row("col-menu-fit-all", Some(ic::SLIDERS), false, t("shellExt.sizeAllColumnsToFit").into(), None, true, p)
                    .on_click(cx.listener(move |this, _, _, cx| {
                        cx.stop_propagation();
                        this.columns_ui.fit_all(table);
                        this.columns_ui.menu = None;
                        cx.notify();
                    })),
            )
            .child(
                menu_row("col-menu-reset", Some(ic::REFRESH_CW), false, t("shellExt.resetColumns").into(), None, !default_now, p)
                    .on_click(cx.listener(move |this, _, _, cx| {
                        cx.stop_propagation();
                        if !default_now {
                            this.columns_ui.reset(table);
                            this.columns_ui.menu = None;
                            cx.notify();
                        }
                    })),
            )
            .child(menu_separator(p))
            .child(
                div()
                    .px(rems(0.55))
                    .py(rems(0.18))
                    .text_size(rems(0.62))
                    .font_weight(FontWeight::BOLD)
                    .text_color(p.fg_faint)
                    .child(t("shellExt.columns").to_uppercase()),
            );

        for def in defs.iter().filter(|d| d.is_hideable()) {
            let shown = !hidden.contains(def.id);
            let can_toggle = !shown || visible_content > 1;
            let col_id = def.id.to_string();
            panel = panel.child(
                menu_row(
                    &format!("col-menu-toggle-{}", def.id),
                    shown.then_some(ic::CHECK),
                    shown,
                    def.heading().to_string(),
                    None,
                    can_toggle,
                    p,
                )
                .aria_toggled(if shown { Toggled::True } else { Toggled::False })
                .on_click(cx.listener(move |this, _, _, cx| {
                    cx.stop_propagation();
                    if can_toggle {
                        // Keep menu open so users can toggle several columns at once!
                        this.columns_ui.toggle(table, &col_id);
                        cx.notify();
                    }
                })),
            );
        }

        Some(deferred(anchored().position(menu.pos).snap_to_window().child(panel)).with_priority(2))
    }
}

/// Helper used by tests and `main.rs` to verify settle timing stays snappy.
pub const fn settle_duration() -> Duration {
    SETTLE_DURATION
}
