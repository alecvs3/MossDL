//! Small pieces the Connections page repeats. Sizes are the CSS pixels of
//! `src/figma/pages/routes/connections.css`.

use gpui_kit::prelude::FluentBuilder as _;
use gpui_kit::*;

use crate::icons::{ic, icon};
use crate::routes_data::Health;
use crate::test_hook::{ObserveExt as _, ObservedStatefulDiv};
use crate::theme::UiPalette;
use crate::widgets::{badge, button, ButtonKind, Reachable as _};

/// The current app draws its CSS this much larger in a 1280 pixel window.
const SCALE: f32 = 1.1765;

pub fn s(css: f32) -> Rems {
    rems(css * SCALE / 16.0)
}

pub fn glyph(path: &'static str, css: f32, ink: impl Into<Hsla>) -> Svg {
    icon(path, css * SCALE, ink)
}

pub fn dot(ink: Rgba) -> Div {
    div().flex_none().size(s(8.0)).rounded_full().bg(ink)
}

/// The dot for a check result: a halo when it is up, a pulse while it is being checked.
pub fn health_dot(id: impl Into<ElementId>, health: Option<&Health>, p: UiPalette) -> AnyElement {
    let ink = Health::dot(health, p);
    match health {
        Some(h) if h.checking => dot(ink)
            .with_animation(id, Animation::new(std::time::Duration::from_secs(1)).repeat(), |dot, t| {
                dot.opacity(0.35 + 0.65 * (t * 2.0 - 1.0).abs())
            })
            .into_any_element(),
        Some(h) if h.healthy => ok_dot(p).into_any_element(),
        _ => dot(ink).into_any_element(),
    }
}

pub fn ok_dot(p: UiPalette) -> Div {
    let halo = BoxShadow {
        color: Rgba { a: 0.16, ..p.success }.into(),
        offset: point(px(0.0), px(0.0)),
        blur_radius: px(0.0),
        spread_radius: px(3.0),
        inset: false,
    };
    dot(p.success).shadow(vec![halo])
}

pub fn chip(label: impl Into<SharedString>, ok: bool, p: UiPalette) -> Div {
    div()
        .flex_none()
        .px(s(6.0))
        .py(s(1.0))
        .rounded(px(3.0))
        .bg(if ok { Rgba { a: 0.14, ..p.success } } else { p.bg_surface_3 })
        .text_size(s(10.5))
        .whitespace_nowrap()
        .text_color(if ok { p.success } else { p.fg_secondary })
        .child(label.into())
}

/// The shared button at this page's size.
pub fn btn(id: &str, label: &str, path: Option<&'static str>, kind: ButtonKind, enabled: bool, p: UiPalette) -> ObservedStatefulDiv {
    button(id, label, path, kind, enabled, p).h(s(28.0)).px(s(11.0)).text_size(s(11.5)).when(!enabled, |b| b.cursor_not_allowed())
}

pub fn link(id: &str, label: &str, p: UiPalette) -> ObservedStatefulDiv {
    let selector = id.to_string();
    div()
        .id(SharedString::from(id.to_string()))
        .observe()
        .debug_selector(move || selector)
        .role(Role::Button)
        .reachable(p)
        .aria_label(label.to_string())
        .flex_none()
        .flex()
        .items_center()
        .gap(s(5.0))
        .text_size(s(11.5))
        .text_color(p.fg_accent)
        .cursor_pointer()
        .hover(|s| s.underline())
        .child(label.to_string())
}

/// The small switch. Clicks are handled by the row around it, or add `.on_click(..)`.
pub fn mini_switch(id: &str, label: &str, on: bool, p: UiPalette) -> ObservedStatefulDiv {
    let selector = id.to_string();
    div()
        .id(SharedString::from(id.to_string()))
        .observe()
        .debug_selector(move || selector)
        .role(Role::Switch)
        .reachable(p)
        .aria_label(label.to_string())
        .aria_toggled(if on { Toggled::True } else { Toggled::False })
        .flex_none()
        .rounded_full()
        .cursor_pointer()
        .child(crate::form_parts::switch_mark(id, on, p))
}

#[derive(Clone, Copy, PartialEq)]
pub enum Tick {
    Off,
    On,
    Mixed,
}

pub fn checkbox(tick: Tick, p: UiPalette) -> Div {
    let filled = tick != Tick::Off;
    div()
        .flex_none()
        .size(s(15.0))
        .rounded(px(3.0))
        .border_1()
        .border_color(if filled { p.accent } else { p.fg_faint })
        .when(filled, |d| d.bg(p.accent))
        .flex()
        .items_center()
        .justify_center()
        .when(tick == Tick::On, |d| d.child(glyph(ic::CHECK, 10.0, rgb(0xffffff))))
        .when(tick == Tick::Mixed, |d| d.child(div().w(s(7.0)).h(px(2.0)).bg(rgb(0xffffff))))
}

/// A framed hint with an icon.
pub fn note(path: &'static str, text: impl Into<SharedString>, p: UiPalette) -> Div {
    div()
        .mt(s(14.0))
        .px(s(12.0))
        .py(s(9.0))
        .rounded(px(6.0))
        .border_1()
        .border_color(p.border_subtle)
        .bg(p.bg_card)
        .flex()
        .gap(s(8.0))
        .text_size(s(11.5))
        .line_height(relative(1.45))
        .text_color(p.fg_secondary)
        .child(div().pt(s(2.0)).child(glyph(path, 13.0, p.fg_subtle)))
        .child(div().flex_1().min_w_0().child(text.into()))
}

pub fn help(text: impl Into<SharedString>, p: UiPalette) -> Div {
    div().mt(s(6.0)).text_size(s(11.0)).line_height(relative(1.45)).text_color(p.fg_faint).child(text.into())
}

pub fn label(text: impl Into<SharedString>, p: UiPalette) -> Div {
    div().mt(s(12.0)).mb(s(5.0)).text_size(s(11.0)).text_color(p.fg_muted).child(text.into())
}

pub fn heading(text: impl Into<SharedString>, p: UiPalette) -> Div {
    div().text_size(s(13.0)).font_weight(FontWeight::SEMIBOLD).text_color(p.fg_primary).child(text.into())
}

/// A message under a form: green when fine, red when not.
pub fn verdict(id: &'static str, ok: bool, text: impl Into<SharedString>, p: UiPalette) -> ObservedStatefulDiv {
    let text = text.into();
    div()
        .id(id)
        .observe()
        .debug_selector(move || id.into())
        .role(Role::Status)
        .aria_label(text.clone())
        .mt(s(6.0))
        .text_size(s(11.5))
        .text_color(if ok { p.success } else { p.danger })
        .child(text)
}

/// The square picture of a provider, or an icon for Direct, imports and unknown providers.
pub fn provider_tile(id: &str, name: &str, css: f32, p: UiPalette) -> Div {
    let side = s(css);
    let tile = div()
        .flex_none()
        .size(side)
        .rounded(px(css * SCALE * 0.24))
        .overflow_hidden()
        .border_1()
        .border_color(p.border)
        .bg(p.bg_surface_3)
        .flex()
        .items_center()
        .justify_center();
    let path = match id {
        "direct" => ic::GLOBE,
        "import" => ic::UPLOAD,
        "custom" => ic::SHIELD,
        _ => {
            let has_picture = crate::icons::picture("vpn", id).is_some();
            // These pictures are already a full tile; the others are a mark on the grey one.
            let full = matches!(id, "ivpn" | "expressvpn" | "warp");
            if has_picture {
                return tile.child(badge("vpn", id, name, css * SCALE * if full { 1.0 } else { 0.72 }));
            }
            let color = crate::routes_providers::provider(id).map_or(p.accent, |known| rgb(known.color));
            let letter = name.chars().next().unwrap_or('?').to_uppercase().to_string();
            return tile
                .bg(color)
                .text_size(s(css * 0.45))
                .font_weight(FontWeight::BOLD)
                .text_color(rgb(0xffffff))
                .child(letter);
        }
    };
    tile.child(glyph(path, (css * 0.5).round(), p.fg_secondary))
}

#[derive(Clone, Copy, PartialEq, Default)]
pub struct Sort {
    pub key: &'static str,
    pub desc: bool,
}

impl Sort {
    pub fn by(key: &'static str) -> Self {
        Self { key, desc: false }
    }

    pub fn toggled(self, key: &'static str) -> Self {
        Self { key, desc: self.key == key && !self.desc }
    }
}

/// The box around a text field.
pub fn field(id: &'static str, p: UiPalette) -> ObservedStatefulDiv {
    div()
        .id(id)
        .observe()
        .debug_selector(move || id.into())
        .flex_1()
        .min_w_0()
        .h(s(28.0))
        .rounded(px(4.0))
        .border_1()
        .border_color(p.border)
        .bg(p.bg_surface)
        .flex()
        .items_center()
        .text_size(s(12.0))
}
