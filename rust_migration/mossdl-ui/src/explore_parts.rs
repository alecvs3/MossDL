//! Small pieces the Explore page draws again and again.

use gpui_kit::component::input::{Input, InputState};
use gpui_kit::*;

use crate::explore_checks::Check;
use crate::explore_node::{file_host, Tone};
use crate::form_parts::hint;
use crate::icons::{ic, icon};
use crate::test_hook::{ObserveExt as _, ObservedStatefulDiv};
use crate::theme::{css, UiPalette, MONO_FONT};
use crate::widgets::badge;

/// Something to press, with the id screen readers and tests find it by.
pub fn press(id: impl Into<String>, role: Role, label: impl Into<SharedString>) -> ObservedStatefulDiv {
    let id: String = id.into();
    let selector = id.clone();
    div().id(SharedString::from(id)).observe().debug_selector(move || selector).role(role).aria_label(label)
}

pub fn site_icon(host: &str, size: f32) -> Div {
    badge("providers", file_host(host).unwrap_or(host), host, size * 1.175)
}

/// A box to type in, in the page's own frame. Add buttons after it as children.
pub fn field(id: &'static str, label: &'static str, path: Option<&'static str>, input: &Entity<InputState>, focused: bool, p: UiPalette) -> ObservedStatefulDiv {
    div()
        .id(id)
        .observe()
        .debug_selector(move || id.into())
        .h(css(30.0))
        .min_w_0()
        .pl(css(10.0))
        .pr(css(4.0))
        .rounded(px(5.0))
        .border_1()
        .border_color(if focused { p.fg_accent } else { p.border })
        .bg(if focused { p.bg_surface_3 } else { p.bg_surface_2 })
        .flex()
        .flex_row()
        .items_center()
        .gap(css(6.0))
        .children(path.map(|path| icon(path, 15.0, p.fg_subtle)))
        .child(div().flex_1().min_w_0().child(Input::new(input).appearance(false).aria_label(label).text_size(css(12.0)).px(px(0.0))))
}

/// A bare icon button inside a box or a row.
pub fn small_button(id: impl Into<String>, label: &str, path: &'static str, size: f32, p: UiPalette) -> ObservedStatefulDiv {
    press(id, Role::Button, label.to_string())
        .flex_none()
        .size(css(22.0))
        .rounded(px(4.0))
        .flex()
        .items_center()
        .justify_center()
        .hover(move |s| s.bg(p.bg_surface_3))
        .tooltip(hint(label.to_string()))
        .child(icon(path, size, p.fg_muted))
}

/// A square button with a frame, as beside the search box.
pub fn tool_button(id: &'static str, label: &'static str, path: &'static str, on: bool, p: UiPalette) -> ObservedStatefulDiv {
    press(id, Role::Button, label)
        .flex_none()
        .size(css(30.0))
        .rounded(px(5.0))
        .border_1()
        .border_color(p.border)
        .bg(if on { p.bg_surface_3 } else { rgba(0) })
        .flex()
        .items_center()
        .justify_center()
        .hover(move |s| s.bg(p.bg_surface_3))
        .tooltip(hint(label))
        .child(icon(path, 16.0, if on { p.fg_primary } else { p.fg_muted }))
}

/// A quiet text button, as in the bar below the list.
pub fn bar_button(id: &'static str, label: impl Into<SharedString>, path: Option<&'static str>, p: UiPalette) -> ObservedStatefulDiv {
    let label = label.into();
    press(id, Role::Button, label.clone())
        .flex_none()
        .h(css(26.0))
        .px(css(10.0))
        .rounded(px(4.0))
        .flex()
        .flex_row()
        .items_center()
        .gap(css(6.0))
        .text_size(css(11.0))
        .text_color(p.fg_secondary)
        .hover(move |s| s.bg(p.bg_surface_3).text_color(p.fg_primary))
        .children(path.map(|path| icon(path, 14.0, p.fg_secondary)))
        .child(label)
}

/// The app's blue button.
pub fn main_button(id: &'static str, label: impl Into<SharedString>, path: Option<&'static str>, height: f32, enabled: bool, p: UiPalette) -> ObservedStatefulDiv {
    let (label, white) = (label.into(), p.on_accent);
    let button = press(id, Role::Button, label.clone())
        .flex_none()
        .h(css(height))
        .px(css(14.0))
        .rounded(px(5.0))
        .bg(p.accent)
        .flex()
        .flex_row()
        .items_center()
        .gap(css(6.0))
        .text_size(css(if height > 28.0 { 12.0 } else { 11.0 }))
        .font_weight(FontWeight::SEMIBOLD)
        .text_color(white)
        .children(path.map(|path| icon(path, 14.0, white)))
        .child(label);
    if enabled { button.hover(move |s| s.bg(p.accent_hover)) } else { button.opacity(0.45) }
}

pub fn tick(check: Check, size: f32, p: UiPalette) -> Div {
    let (on, white) = (check != Check::Off, p.on_accent);
    let mark = match check {
        Check::On => Some(icon(ic::CHECK, size - 3.0, white).into_any_element()),
        Check::Mixed => Some(div().w(css(size - 8.0)).h(px(2.0)).rounded_full().bg(white).into_any_element()),
        Check::Off => None,
    };
    div()
        .flex_none()
        .size(css(size))
        .rounded(px(3.5))
        .border_1()
        .border_color(if on { p.accent } else { p.fg_faint })
        .bg(if on { p.accent } else { rgba(0) })
        .flex()
        .items_center()
        .justify_center()
        .children(mark)
}

pub fn toggled(check: Check) -> Toggled {
    match check {
        Check::On => Toggled::True,
        Check::Off => Toggled::False,
        Check::Mixed => Toggled::Mixed,
    }
}

pub fn on_off(on: bool) -> Check {
    if on { Check::On } else { Check::Off }
}

/// A small label on a row.
pub fn tag(text: impl Into<SharedString>, tone: Tone, path: Option<&'static str>, p: UiPalette) -> Div {
    let (bg, ink) = match tone {
        Tone::Muted => (p.bg_surface_2, p.fg_secondary),
        Tone::Info => (p.accent_soft, p.fg_accent),
        Tone::Ok => (Rgba { a: 0.12, ..p.success }, p.success),
        Tone::Warn => (Rgba { a: 0.12, ..p.warning }, p.warning),
        Tone::Danger => (Rgba { a: 0.12, ..p.danger }, p.danger),
    };
    div()
        .flex_none()
        .max_w(css(220.0))
        .px(css(5.0))
        .py(px(1.0))
        .rounded(px(3.0))
        .bg(bg)
        .text_size(css(10.0))
        .text_color(ink)
        .flex()
        .flex_row()
        .items_center()
        .gap(css(3.0))
        .children(path.map(|path| icon(path, 10.0, ink)))
        .child(div().truncate().child(text.into()))
}

/// A key as printed on a keyboard.
pub fn key_cap(text: &'static str, p: UiPalette) -> Div {
    div()
        .flex_none()
        .px(css(4.0))
        .rounded(px(3.0))
        .border_1()
        .border_color(p.border)
        .font_family(MONO_FONT)
        .text_size(css(10.0))
        .text_color(p.fg_faint)
        .child(text)
}
