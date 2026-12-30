//! Small controls the Captchas and History pages share: text boxes, switches, chips and notices.

use gpui_kit::component::input::{Input, InputState};
use gpui_kit::component::tooltip::Tooltip;
use gpui_kit::*;

use crate::icons::{ic, icon};
use crate::test_hook::{ObserveExt as _, ObservedStatefulDiv};
use crate::theme::{css, UiPalette, MONO_FONT};
use crate::widgets::Reachable as _;

/// A text box in the app's own frame.
pub fn text_field(id: &'static str, label: &str, input: &Entity<InputState>, glyph: Option<&'static str>, p: UiPalette) -> ObservedStatefulDiv {
    div()
        .id(id)
        .observe()
        .debug_selector(move || id.into())
        .min_w_0()
        .h(css(26.0))
        .px(css(if glyph.is_some() { 9.0 } else { 2.0 }))
        .rounded(px(5.0))
        .bg(p.bg_surface_2)
        .border_1()
        .border_color(p.border)
        .hover(move |s| s.border_color(p.border_strong))
        .flex()
        .flex_row()
        .items_center()
        .overflow_hidden()
        .text_size(css(11.5))
        .children(glyph.map(|path| icon(path, 13.0, p.fg_faint)))
        .child(div().flex_1().min_w_0().child(Input::new(input).appearance(false).aria_label(label.to_string()).text_size(css(11.5))))
}

/// The switch alone; wrap it in something clickable.
pub fn switch_mark(id: &str, on: bool, p: UiPalette) -> crate::motion::Knob {
    crate::motion::Knob {
        id: format!("{id}-knob").into(),
        on,
        size: (28.0, 16.0),
        knob: 10.0,
        track: (p.bg_surface_3, p.accent),
        ink: (p.fg_secondary, p.on_accent),
        time: std::time::Duration::from_millis(120),
    }
}

/// A switch with its label to the left, as in a page header. `label` empty shows the switch only.
pub fn head_switch(id: &str, label: &'static str, name: &str, on: bool, p: UiPalette) -> ObservedStatefulDiv {
    let selector = id.to_string();
    div()
        .id(SharedString::from(id.to_string()))
        .observe()
        .debug_selector(move || selector)
        .role(Role::Switch)
        .reachable(p)
        .aria_label(name.to_string())
        .aria_toggled(if on { Toggled::True } else { Toggled::False })
        .flex_none()
        .flex()
        .flex_row()
        .items_center()
        .gap(css(8.0))
        .text_size(css(11.5))
        .text_color(p.fg_muted)
        .hover(move |s| s.text_color(p.fg_strong))
        .children((!label.is_empty()).then_some(label))
        .child(switch_mark(id, on, p))
}

pub fn chip(text: impl Into<SharedString>, ink: Rgba, p: UiPalette) -> Div {
    let plain = ink == p.fg_secondary;
    div()
        .flex_none()
        .px(css(6.0))
        .py(css(1.0))
        .rounded(px(3.0))
        .bg(if plain { p.bg_surface_2 } else { Rgba { a: 0.14, ..ink } })
        .text_size(css(10.5))
        .text_color(ink)
        .child(text.into())
}

pub fn error_note(text: impl Into<SharedString>, p: UiPalette) -> Div {
    div()
        .debug_selector(|| "error-note".into())
        .w_full()
        .px(css(10.0))
        .py(css(8.0))
        .rounded(px(6.0))
        .bg(Rgba { a: 0.10, ..p.danger })
        .border_1()
        .border_color(Rgba { a: 0.25, ..p.danger })
        .flex()
        .flex_row()
        .items_center()
        .gap(css(8.0))
        .text_size(css(11.5))
        .text_color(p.danger)
        .child(icon(ic::ALERT_TRIANGLE, 15.0, p.danger))
        .child(div().flex_1().min_w_0().child(text.into()))
}

/// The middle of an empty table or list.
pub fn empty_note(glyph: Option<&'static str>, title: &str, detail: Option<&str>, p: UiPalette) -> Div {
    div()
        .w_full()
        .p(css(40.0))
        .flex()
        .flex_col()
        .items_center()
        .gap(css(6.0))
        .text_center()
        .text_size(css(12.0))
        .text_color(p.fg_subtle)
        .children(glyph.map(|path| icon(path, 28.0, p.fg_faint)))
        .child(title.to_string())
        .children(detail.map(str::to_string))
}

pub fn mono(text: impl Into<SharedString>, size: f32, ink: Rgba) -> Div {
    div().font_family(MONO_FONT).text_size(css(size)).text_color(ink).whitespace_nowrap().child(text.into())
}

pub fn hint(text: impl Into<SharedString>) -> impl Fn(&mut Window, &mut App) -> AnyView + 'static {
    let text = text.into();
    move |window, cx| Tooltip::new(text.clone()).build(window, cx)
}
