//! Building blocks shared by every page. Look here before drawing a button, chip or menu.

use gpui_kit::*;

use crate::icons::{icon, picture};
use crate::motion::Fill;
use crate::test_hook::{ObserveExt as _, ObservedStatefulDiv};
use crate::site_icons::site_icon;
use crate::theme::UiPalette;
pub use crate::menu::{menu_panel, menu_row, menu_separator};

#[derive(Clone, Copy, PartialEq)]
pub enum ButtonKind {
    /// The one main action of a page or dialog.
    Primary,
    Secondary,
    Danger,
}

/// A labelled button. Add `.on_click(..)`; a disabled one ignores the pointer.
/// Tab stops here, with the ring of the current app's `:focus-visible`; Enter and Space then press it.
pub trait Reachable: StatefulInteractiveElement + Styled {
    fn reachable(self, p: UiPalette) -> Self {
        self.tab_index(0)
            .focus_visible(move |s| {
                s.shadow(vec![BoxShadow { color: p.fg_accent.into(), offset: point(px(0.0), px(0.0)), blur_radius: px(0.0), spread_radius: px(2.0), inset: true }])
            })
            // A click leaves the keys where they were: in the list or the text box.
            .on_mouse_down(MouseButton::Left, |_, window, _| window.prevent_default())
    }
}

impl<E: StatefulInteractiveElement + Styled> Reachable for E {}

pub fn button(id: &str, label: &str, glyph: Option<&'static str>, kind: ButtonKind, enabled: bool, p: UiPalette) -> ObservedStatefulDiv {
    let (bg, hover, ink) = match kind {
        ButtonKind::Primary => (p.accent, p.accent_hover, p.on_accent),
        ButtonKind::Secondary => (p.bg_surface_2, p.bg_surface_3, p.fg_strong),
        ButtonKind::Danger => (Rgba { a: 0.16, ..p.danger }, Rgba { a: 0.28, ..p.danger }, p.danger),
    };
    let selector = id.to_string();
    let mut button = div()
        .id(SharedString::from(id.to_string()))
        .observe()
        .debug_selector(move || selector)
        .role(Role::Button)
        .aria_label(label.to_string())
        .flex_none()
        .h(rems(1.875))
        .px(rems(0.8))
        .rounded(px(5.0))
        .bg(bg)
        .border_1()
        .border_color(if kind == ButtonKind::Secondary { p.border_strong } else { rgba(0) })
        .flex()
        .flex_row()
        .items_center()
        .justify_center()
        .gap(rems(0.4))
        .text_size(rems(0.75))
        .font_weight(FontWeight::MEDIUM)
        .whitespace_nowrap()
        .text_color(ink)
        .children(glyph.map(|path| icon(path, 13.0, ink)))
        .child(label.to_string());
    if enabled {
        button = button.reachable(p).hover(move |s| s.bg(hover)).active(|s| s.opacity(0.85));
    } else {
        button = button.opacity(0.42);
    }
    button
}

/// A square icon button for rows and headers. `label` is what screen readers say.
pub fn icon_button(id: &str, label: &str, glyph: &'static str, tint: Rgba, p: UiPalette) -> ObservedStatefulDiv {
    let group = SharedString::from(id.to_string());
    let selector = id.to_string();
    div()
        .id(group.clone())
        .observe()
        .debug_selector(move || selector)
        .group(group.clone())
        .role(Role::Button)
        .reachable(p)
        .aria_label(label.to_string())
        .flex_none()
        .size(rems(1.625))
        .rounded(px(5.0))
        .flex()
        .items_center()
        .justify_center()
        .hover(move |s| s.bg(Rgba { a: 0.18, ..tint }))
        .child(icon(glyph, 13.0, p.fg_muted).group_hover(group, move |s| s.text_color(tint)))
}

/// Small rounded status label.
pub fn pill(label: impl Into<SharedString>, ink: Rgba) -> Div {
    div()
        .flex_none()
        .px(rems(0.6))
        .py(rems(0.17))
        .rounded_full()
        .bg(Rgba { a: 0.14, ..ink })
        .border_1()
        .border_color(Rgba { a: 0.28, ..ink })
        .text_size(rems(0.67))
        .line_height(rems(0.85))
        .font_weight(FontWeight::SEMIBOLD)
        .text_color(ink)
        .child(label.into())
}

/// A site or VPN picture, or a coloured tile with its first letter. `folder` is "providers" or "vpn".
pub fn badge(folder: &str, id: &str, name: &str, size: f32) -> Div {
    let side = rems(size / 16.0);
    let tile = div().flex_none().size(side).rounded(px(size * 0.2)).overflow_hidden().flex().items_center().justify_center();
    if let Some(picture) = picture(folder, id) {
        return tile.child(picture.size(side));
    }
    const TILES: [u32; 6] = [0x4f7cff, 0x43a047, 0xc99a06, 0xd9534f, 0x7c6cff, 0x0f8b8d];
    let color = TILES[id.bytes().map(usize::from).sum::<usize>() % TILES.len()];
    tile.bg(rgb(color))
        .text_size(rems(size / 16.0 * 0.5))
        .font_weight(FontWeight::BOLD)
        .text_color(rgb(0xffffff))
        .child(name.chars().next().unwrap_or('?').to_uppercase().to_string())
}

/// The icon of the site, or its first letter, for downloads without a provider picture.
pub fn host_chip(url: &str, p: UiPalette) -> Div {
    div().flex_none().size(rems(0.95)).child(site_icon(url, p))
}

/// A slim bar that glides to each new value instead of jumping.
pub fn progress_track(id: &str, percent: f32, height: f32, color: Rgba, p: UiPalette) -> impl IntoElement {
    let track = div().flex_1().min_w(rems(2.0)).h(px(height)).rounded_full().bg(p.bg_surface_3).overflow_hidden();
    let id = SharedString::from(format!("progress-{id}"));
    track.child(Fill { id, percent, color, round: true })
}

/// A small round icon button, as in the bottom bar.
pub fn round_button(id: &'static str, label: &'static str, glyph: &'static str, tint: Rgba, p: UiPalette) -> ObservedStatefulDiv {
    let group = SharedString::from(id);
    div()
        .id(id)
        .observe()
        .debug_selector(move || id.into())
        .group(group.clone())
        .role(Role::Button)
        .reachable(p)
        .aria_label(label)
        .flex_none()
        .size(rems(1.75))
        .rounded_full()
        .bg(p.bg_surface_3)
        .flex()
        .items_center()
        .justify_center()
        .hover(move |s| s.bg(Rgba { a: 0.2, ..tint }))
        .child(icon(glyph, 11.0, p.fg_secondary).group_hover(group, move |s| s.text_color(tint)))
}
