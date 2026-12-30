//! Fluent animation primitives for Explorer column headers:
//! - Exact `cubic-bezier(0.2, 0, 0, 1)` easing (`ease_fluent`).
//! - 180ms rotating top-center sort chevron (`AnimatedSortChevron`).
//! - 180ms sliding sibling header cell (`SlidingCell`).
//! - 200ms re-triggerable Downloads header Find-box expansion (`render_header_find`).

use std::time::Duration;

use gpui_kit::component::input::{Input, InputState};
use gpui_kit::*;

use crate::i18n::t;
use crate::icons::{ic, icon};
use crate::shell_view::MossdlAppView;
use crate::test_hook::ObserveExt as _;
use crate::theme::{css, UiPalette};
use crate::widgets::icon_button;

/// Exact Windows 11 / Fluent `cubic-bezier(0.2, 0, 0, 1)` easing curve.
pub fn ease_fluent(t: f32) -> f32 {
    let t = t.clamp(0.0, 1.0);
    let mut u = t;
    for _ in 0..5 {
        let inv = 1.0 - u;
        let x = 0.6 * inv * inv * u + u * u * u;
        let dx = 0.6 * inv * inv - 1.2 * inv * u + 3.0 * u * u;
        if dx.abs() < 1e-5 {
            break;
        }
        u = (u - (x - t) / dx).clamp(0.0, 1.0);
    }
    let inv = 1.0 - u;
    (3.0 * inv * u * u + u * u * u).clamp(0.0, 1.0)
}

/// Top-center Explorer sort chevron that smoothly rotates 0° <-> 180° in 180ms.
#[derive(IntoElement)]
pub(crate) struct AnimatedSortChevron {
    pub id: SharedString,
    pub desc: bool,
    pub color: Rgba,
}

impl RenderOnce for AnimatedSortChevron {
    fn render(self, window: &mut Window, cx: &mut App) -> impl IntoElement {
        let target = if self.desc { 0.0_f32 } else { 0.5_f32 };
        let state = window.use_keyed_state(self.id.clone(), cx, |_, _| (target, target, 0u64));
        let (mut from, prev_target, mut turn) = *state.read(cx);
        if (prev_target - target).abs() > 0.01 {
            from = prev_target;
            turn += 1;
            state.update(cx, |s, _| *s = (from, target, turn));
        }
        let color = self.color;
        div().flex().items_center().justify_center().with_animation(
            ElementId::NamedInteger(self.id, turn),
            Animation::new(Duration::from_millis(if turn == 0 { 1 } else { 180 })).with_easing(ease_fluent),
            move |el, t| {
                let rot = from + (target - from) * t;
                el.child(icon(ic::CHEVRON_DOWN, 9.0, color).with_transformation(Transformation::rotate(percentage(rot))))
            },
        )
    }
}

/// Wrapper for a header column cell that glides smoothly (180ms Fluent ease) when
/// neighboring columns make room during drag-to-reorder.
#[derive(IntoElement)]
pub(crate) struct SlidingCell {
    pub id: SharedString,
    pub width_css: f32,
    pub shift_css: f32,
    pub active: bool,
    pub child: AnyElement,
}

impl RenderOnce for SlidingCell {
    fn render(self, window: &mut Window, cx: &mut App) -> impl IntoElement {
        let state = window.use_keyed_state(self.id.clone(), cx, |_, _| (0.0_f32, 0.0_f32, 0u64));
        let (mut from, prev_target, mut turn) = *state.read(cx);
        let target = if self.active { self.shift_css } else { 0.0 };
        if !self.active {
            if prev_target.abs() > 0.01 || from.abs() > 0.01 {
                state.update(cx, |s, _| *s = (0.0, 0.0, s.2.wrapping_add(1)));
            }
            return div().flex_none().w(css(self.width_css)).h_full().child(self.child).into_any_element();
        }
        if (prev_target - target).abs() > 0.5 {
            from = prev_target;
            turn = turn.wrapping_add(1);
            state.update(cx, |s, _| *s = (from, target, turn));
        }
        let width_css = self.width_css;
        div()
            .relative()
            .flex_none()
            .w(css(width_css))
            .h_full()
            .child(self.child)
            .with_animation(
                ElementId::NamedInteger(self.id, turn),
                Animation::new(Duration::from_millis(if turn == 0 { 1 } else { 180 })).with_easing(ease_fluent),
                move |el, t| el.left(css(from + (target - from) * t)),
            )
            .into_any_element()
    }
}

/// Folded Downloads header Find field (`dl-find`): transparent icon at rest (zero
/// dark box on glass), sliding smoothly open over the header tail in 200ms every
/// time it opens.
pub fn render_header_find(
    open: bool,
    table_width_css: f32,
    input: Option<&Entity<InputState>>,
    search_shortcut: Option<String>,
    p: UiPalette,
    cx: &mut Context<MossdlAppView>,
) -> AnyElement {
    let target_w = (table_width_css * 0.33).clamp(180.0, 320.0);
    let field = input
        .filter(|_| open)
        .map(|input| Input::new(input).cleanable(true).prefix(icon(ic::SEARCH, 12.0, p.fg_subtle)).into_any_element());
    let toggle_label = match search_shortcut {
        Some(keys) => format!("{} ({keys})", t("shellExt.filterDownloads")),
        None => t("shellExt.filterDownloads").into(),
    };
    let toggle = (!open).then(|| {
        icon_button("header-search-toggle", &toggle_label, ic::SEARCH, p.fg_accent, p)
            .on_click(cx.listener(|this, _, window, cx| this.run_command("search", window, cx)))
            .into_any_element()
    });
    div()
        .relative()
        .w_full()
        .h_full()
        .pr(css(4.0))
        .flex()
        .items_center()
        .justify_end()
        .child(AnimatedFindSlot {
            open,
            target_w,
            bg: p.bg_modal,
            border: p.border_strong,
            field,
            toggle,
        })
        .into_any_element()
}

#[derive(IntoElement)]
struct AnimatedFindSlot {
    open: bool,
    target_w: f32,
    bg: Rgba,
    border: Rgba,
    field: Option<AnyElement>,
    toggle: Option<AnyElement>,
}

impl RenderOnce for AnimatedFindSlot {
    fn render(self, window: &mut Window, cx: &mut App) -> impl IntoElement {
        // Track (was_open, anim_turn) so EVERY open transition re-triggers the 200ms slide-out!
        let state = window.use_keyed_state("dl-find-state", cx, |_, _| (self.open, 0u64));
        let (was_open, mut turn) = *state.read(cx);
        if was_open != self.open {
            turn = turn.wrapping_add(1);
            state.update(cx, |s, _| *s = (self.open, turn));
        }
        if !self.open {
            return div()
                .flex()
                .items_center()
                .justify_end()
                .children(self.toggle)
                .into_any_element();
        }
        let target_w = self.target_w;
        div()
            .id("header-search-box")
            .observe()
            .debug_selector(|| "header-search-box".into())
            .absolute()
            .right(css(0.0))
            .rounded(px(6.0))
            .bg(self.bg)
            .border_1()
            .border_color(self.border)
            .shadow_md()
            .overflow_hidden()
            .children(self.field)
            .with_animation(
                ElementId::NamedInteger("dl-find-anim".into(), turn),
                Animation::new(Duration::from_millis(200)).with_easing(ease_fluent),
                move |el, t| el.w(css(28.0 + (target_w - 28.0) * t)),
            )
            .into_any_element()
    }
}
