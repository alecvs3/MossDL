//! Shared card row primitives and page-width calculation for History, Captchas, and Connections.

use gpui_kit::*;

use crate::theme::{css, UiPalette};

/// How much room a page has, in the current app's CSS pixels, so zoom counts too.
pub fn page_width(window: &Window) -> f32 {
    const SIDEBAR_REMS: f32 = 5.5;
    (window.viewport_size().width / window.rem_size() - SIDEBAR_REMS) * 16.0 / 1.175
}

/// A rounded row with a coloured left edge. Put cells into the returned inner row.
pub fn card(accent: Rgba, selected: bool, group: SharedString, p: UiPalette, inner: Div) -> Div {
    let tint = if selected { p.accent_soft } else { p.bg_card };
    let hover = if selected { p.bg_row_selected } else { p.bg_card_hover };
    div()
        .relative()
        .w_full()
        .rounded(px(8.0))
        .border_1()
        .border_color(if selected { p.accent_line } else { p.border })
        .child(div().absolute().left_0().top_0().bottom_0().w(px(12.0)).rounded_l(px(7.0)).bg(accent))
        .child(
            inner
                .relative()
                .ml(px(3.0))
                .rounded(px(7.0))
                // Opaque, or the accent colour behind it shines through.
                .bg(over(p.bg_base, tint))
                .group_hover(group, move |s| s.bg(over(p.bg_base, hover))),
        )
}

/// What a screen reader says about a row besides its name.
#[derive(Clone, Copy, Default)]
pub struct RowFacts {
    /// Its place among all rows, from 0, also those that are not drawn.
    pub at: usize,
    pub count: usize,
    /// How deep it is in a tree, from 0.
    pub depth: usize,
    pub selected: bool,
    /// Whether it is open, for rows that hold others.
    pub open: Option<bool>,
    /// The keys are on this row. The focus itself stays on the window or the list.
    pub current: bool,
}

/// Rows are tree items, in a [`Role::Tree`]: Windows is not told that a table row is selected (AccessKit 0.35).
pub fn row_facts<E: StatefulInteractiveElement>(row: E, facts: RowFacts) -> E {
    let mut row = row
        .role(Role::TreeItem)
        .aria_position_in_set(facts.at + 1)
        .aria_size_of_set(facts.count)
        .aria_level(facts.depth + 1)
        .aria_selected(facts.selected);
    if let Some(open) = facts.open {
        row = row.aria_expanded(open);
    }
    if facts.current {
        row = row.aria_active_descendant();
    }
    row
}

pub fn card_row() -> Div {
    div().h(css(44.0)).pl(css(11.0)).pr(css(10.0)).flex().flex_row().items_center()
}

fn over(base: Rgba, tint: Rgba) -> Rgba {
    let mix = |b: f32, t: f32| b + (t - b) * tint.a;
    Rgba { r: mix(base.r, tint.r), g: mix(base.g, tint.g), b: mix(base.b, tint.b), a: 1.0 }
}
