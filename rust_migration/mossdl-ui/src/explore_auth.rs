//! t("exploreExt.authButtonLabel") beside the address box: a password or cookies sent with each look-up.

use gpui_kit::component::input::Textarea;
use gpui_kit::*;

use crate::explore_parts::*;
use crate::form_parts::hint;
use crate::i18n::t;
use crate::icons::{ic, icon};
use crate::shell_view::MossdlAppView;
use crate::test_hook::ObserveExt as _;
use crate::theme::{css, UiPalette};

impl MossdlAppView {
    pub(crate) fn render_explore_auth(&self, p: UiPalette, window: &Window, cx: &mut Context<Self>) -> Div {
        let (open, active) = (self.explore_ui.auth_open, self.explore_ui.auth.is_set());
        let button = press("explore-auth", Role::Button, t("exploreExt.authButtonLabel"))
            .aria_expanded(open)
            .flex_none()
            .h(css(30.0))
            .px(css(9.0))
            .rounded(px(5.0))
            .border_1()
            .border_color(if active { p.fg_accent } else { p.border })
            .bg(if open { p.bg_surface_3 } else { rgba(0) })
            .flex()
            .flex_row()
            .items_center()
            .gap(css(6.0))
            .text_size(css(12.0))
            .text_color(p.fg_secondary)
            .hover(move |s| s.bg(p.bg_surface_3))
            .tooltip(hint(t("exploreExt.authHeading")))
            .child(icon(ic::KEY, 15.0, p.fg_secondary))
            .child(t("exploreExt.authButtonLabel"))
            .children(active.then(|| div().size(css(6.0)).rounded_full().bg(p.accent)))
            .on_click(cx.listener(|this, _, _, cx| {
                this.explore_ui.auth_open = !this.explore_ui.auth_open;
                cx.notify();
            }));
        let sheet = open.then(|| self.auth_sheet(p, window, cx)).flatten();
        div().relative().flex_none().child(button).children(sheet.map(|sheet| deferred(div().absolute().top(css(36.0)).right_0().child(sheet)).with_priority(3)))
    }

    fn auth_sheet(&self, p: UiPalette, window: &Window, cx: &mut Context<Self>) -> Option<impl IntoElement> {
        let inputs = self.explore_ui.inputs.as_ref()?;
        let auth = &self.explore_ui.auth;
        let labelled = |label: &'static str, body: AnyElement| div().flex().flex_col().gap(css(4.0)).text_size(css(11.0)).text_color(p.fg_muted).child(label).child(body);
        let line = |id, label, input: &Entity<_>| field(id, label, None, input, input.focus_handle(cx).is_focused(window), p).into_any_element();
        let (user, password) = (t("exploreExt.authUsernameLabel"), t("exploreExt.authPasswordLabel"));
        let cookies = t("exploreExt.authCookiesLabel");
        let cookie_box = div()
            .debug_selector(|| "explore-auth-cookies".into())
            .rounded(px(5.0))
            .border_1()
            .border_color(p.border)
            .bg(p.bg_surface_2)
            .child(Textarea::new(&inputs.cookies).appearance(false).aria_label(cookies).text_size(css(12.0)));
        let save = press("explore-auth-save", Role::CheckBox, t("exploreExt.authSaveForDomain"))
            .aria_toggled(toggled(on_off(auth.save)))
            .flex()
            .flex_row()
            .items_center()
            .gap(css(7.0))
            .text_size(css(11.5))
            .child(tick(on_off(auth.save), 13.0, p))
            .child(t("exploreExt.authSaveForDomain"))
            .on_click(cx.listener(|this, _, _, cx| {
                this.explore_ui.auth.save = !this.explore_ui.auth.save;
                cx.notify();
            }));
        let close = |this: &mut Self, window: &mut Window, cx: &mut Context<Self>| {
            this.explore_ui.auth_open = false;
            this.focus_explore_list(window, cx);
            cx.notify();
        };
        Some(
            div()
                .id("explore-auth-sheet")
                .observe()
                .debug_selector(|| "explore-auth-sheet".into())
                .role(Role::Dialog)
                .aria_label(t("exploreExt.authHeading"))
                .occlude()
                .on_mouse_down(MouseButton::Left, |_, _, cx| cx.stop_propagation())
                .w(css(280.0))
                .p(css(12.0))
                .rounded(px(7.0))
                .bg(p.bg_menu)
                .border_1()
                .border_color(p.border_strong)
                .shadow_xl()
                .flex()
                .flex_col()
                .gap(css(10.0))
                .text_color(p.fg_secondary)
                .child(
                    div()
                        .flex()
                        .flex_row()
                        .items_center()
                        .text_size(css(12.0))
                        .font_weight(FontWeight::SEMIBOLD)
                        .text_color(p.fg_primary)
                        .child(div().flex_1().child(t("exploreExt.authHeading")))
                        .child(small_button("explore-auth-close", t("exploreExt.authCloseAria"), ic::CLOSE, 13.0, p).on_click(cx.listener(move |this, _, window, cx| close(this, window, cx)))),
                )
                .child(labelled(user, line("explore-auth-user", user, &inputs.username)))
                .child(labelled(password, line("explore-auth-password", password, &inputs.password)))
                .child(labelled(cookies, cookie_box.into_any_element()))
                .child(save)
                .child(
                    div()
                        .flex()
                        .flex_row()
                        .items_center()
                        .child(bar_button("explore-auth-clear", t("exploreExt.authClear"), None, p).opacity(if auth.is_set() || auth.save { 1.0 } else { 0.45 }).on_click(cx.listener(|this, _, window, cx| {
                            this.clear_explore_auth(window, cx);
                            cx.notify();
                        })))
                        .child(div().flex_1())
                        .child(main_button("explore-auth-done", t("exploreExt.authDone"), None, 26.0, true, p).on_click(cx.listener(move |this, _, window, cx| close(this, window, cx)))),
                ),
        )
    }
}
