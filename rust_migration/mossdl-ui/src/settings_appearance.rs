//! The theme gallery at the top of the Appearance tab.

use gpui_kit::*;
use mossdl_ui_model::actions::UiAction;

use crate::i18n::tr;
use crate::icons::{ic, icon};
use crate::settings_controls::{frame, heading};
use crate::shell_view::MossdlAppView;
use crate::test_hook::ObserveExt as _;
use crate::theme::{UiPalette, NAMED_THEMES};
use crate::widgets::Reachable as _;

/// The same choice as `SettingsPage.tsx`.
const ACCENTS: [(&str, &str, &str); 5] = [
    ("own", "var(--accent)", "settingsExt.accentDefault"),
    ("green", "#107C10", "settingsExt.accentGreen"),
    ("red", "#E81123", "settingsExt.accentRed"),
    ("purple", "#9333ea", "settingsExt.accentPurple"),
    ("orange", "#ea580c", "settingsExt.accentOrange"),
];

impl MossdlAppView {
    pub(crate) fn theme_gallery(&self, body: Div, p: UiPalette, cx: &mut Context<Self>) -> Div {
        let mut cards = div().w_full().flex().flex_row().flex_wrap().gap(rems(0.55));
        for &(id, bg, accent) in NAMED_THEMES {
            let (name, about) = (tr(&format!("themes.{id}.name")), tr(&format!("themes.{id}.description")));
            let on = self.model.theme == id;
            // Lines of the little preview, drawn on the theme's own background.
            let ink = UiPalette::for_theme(id);
            cards = cards.child(
                div()
                    .id(SharedString::from(format!("theme-card-{id}")))
                    .observe()
                    .debug_selector(move || format!("theme-card-{id}"))
                    .role(Role::RadioButton)
                    .reachable(p)
                    .aria_label(format!("{name}, {about}"))
                    .aria_toggled(if on { Toggled::True } else { Toggled::False })
                    .w(rems(9.2))
                    .p(rems(0.5))
                    .rounded(px(7.0))
                    .bg(if on { p.bg_nav_active } else { p.bg_surface })
                    .border_1()
                    .border_color(if on { p.accent_line } else { p.border_subtle })
                    .hover(move |s| s.border_color(if on { p.accent_line } else { p.border_strong }))
                    .cursor_pointer()
                    .flex()
                    .flex_col()
                    .gap(rems(0.3))
                    .child(
                        div()
                            .w_full()
                            .h(rems(2.4))
                            .p(px(5.0))
                            .rounded(px(4.0))
                            .bg(rgb(bg))
                            .border_1()
                            .border_color(p.border)
                            .flex()
                            .flex_col()
                            .justify_between()
                            .child(
                                div()
                                    .flex()
                                    .justify_between()
                                    .child(div().w(rems(2.4)).h(px(4.0)).rounded(px(2.0)).bg(ink.bg_surface_3))
                                    .child(div().w(rems(1.4)).h(px(5.0)).rounded(px(2.0)).bg(rgb(accent))),
                            )
                            .child(div().w(rems(5.2)).h(px(3.0)).rounded(px(2.0)).bg(ink.fg_faint))
                            .child(div().w(rems(3.6)).h(px(3.0)).rounded(px(2.0)).bg(ink.fg_disabled)),
                    )
                    .child(
                        div()
                            .flex()
                            .items_center()
                            .justify_between()
                            .text_size(rems(0.76))
                            .text_color(if on { p.fg_accent } else { p.fg_primary })
                            .child(name)
                            .children(on.then(|| icon(ic::CHECK, 11.0, p.fg_accent))),
                    )
                    .child(div().text_size(rems(0.66)).text_color(p.fg_muted).child(about))
                    .on_click(cx.listener(move |this, _, window, cx| {
                        this.dispatch_with_window(UiAction::SetTheme(id.to_string()), Some(window), cx);
                        // A theme brings its own accent, as in the current app.
                        this.choose_accent(&format!("#{accent:06x}"), cx);
                    })),
            );
        }
        body.child(heading(tr("settings.sections.theme").to_uppercase(), p)).child(cards)
    }

    fn choose_accent(&mut self, accent: &str, cx: &mut Context<Self>) {
        let value = serde_json::Value::String(accent.into());
        match self.model.set_setting("appearance", "colorAccent", value.clone()) {
            Ok(_) => self.save_setting("appearance", "colorAccent", &value, cx),
            Err(error) => self.push_toast(error),
        }
        cx.notify();
    }

    pub(crate) fn accent_row(&self, ix: &mut usize, p: UiPalette, cx: &mut Context<Self>) -> impl IntoElement {
        let now = self.look.accent;
        let own = UiPalette::for_theme(&self.look.theme).accent;
        let mut dots = div().flex().items_center().gap(rems(0.5));
        for (id, value, label) in ACCENTS {
            let hex = crate::theme::chosen_accent(value);
            let on = hex == now;
            let ink = hex.map_or(own, rgb);
            dots = dots.child(
                div()
                    .id(SharedString::from(format!("accent-{id}")))
                    .observe()
                    .debug_selector(move || format!("accent-{id}"))
                    .role(Role::RadioButton)
                    .reachable(p)
                    .aria_label(tr(label))
                    .aria_toggled(if on { Toggled::True } else { Toggled::False })
                    .size(rems(1.5))
                    .rounded_full()
                    .border_2()
                    .border_color(if on { p.fg_primary } else { gpui_kit::transparent_black().into() })
                    .flex()
                    .items_center()
                    .justify_center()
                    .cursor_pointer()
                    .child(div().size(rems(1.05)).rounded_full().bg(ink))
                    .on_click(cx.listener(move |this, _, _, cx| this.choose_accent(value, cx))),
            );
        }
        frame(ix, tr("settings.rows.accentColor"), tr("settings.rows.accentColorSub"), p).child(dots)
    }
}
