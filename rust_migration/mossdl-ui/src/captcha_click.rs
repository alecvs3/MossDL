//! A check answered by clicking in its picture, on the Captchas page and as a dialog over any page.

use gpui_kit::*;
use serde_json::{json, Value};

use crate::activity_view::now;
use crate::captchas_data::{is_click_picture, seconds_left, text_of};
use crate::form_parts::{error_note, mono};
use crate::i18n::{fill, t};
use crate::shell_view::MossdlAppView;
use crate::test_hook::ObserveExt as _;
use crate::theme::{css, UiPalette};
use crate::widgets::{button, ButtonKind};

/// Where a click fell, as a share of the picture, so its size on screen does not matter to the engine.
pub(crate) fn click_share(at: Point<Pixels>, picture: Bounds<Pixels>) -> Option<(f32, f32)> {
    let share = |at: Pixels, start: Pixels, length: Pixels| (length > px(0.0)).then(|| (at - start) / length).filter(|s| (0.0..=1.0).contains(s));
    Some((
        share(at.x, picture.origin.x, picture.size.width)?,
        share(at.y, picture.origin.y, picture.size.height)?,
    ))
}

impl MossdlAppView {
    pub(crate) fn click_picture(&mut self, id: &str, c: &Value, p: UiPalette, cx: &mut Context<Self>) -> Div {
        let busy = self.pages_ui.captchas.busy.as_deref() == c["id"].as_str();
        let notice = match c["params"]["notice"].as_str() {
            Some("changed") => Some(t("routesExt.clickPictureChanged")),
            Some("again") => Some(t("routesExt.clickPictureAgain")),
            _ => None,
        };
        let label = text_of(&c["params"], "instruction").unwrap_or(t("routesExt.captchaToRead")).to_string();
        let bounds = self.pages_ui.captchas.picture_bounds.clone();
        let (measure, clicked, skipped) = (bounds.clone(), c.clone(), c.clone());
        let selector = format!("{id}-picture");
        let picture = self.captcha_picture(c).map(|image| {
            div()
                .id(SharedString::from(selector.clone()))
                .observe()
                .debug_selector(move || selector)
                .role(Role::Image)
                .aria_label(label)
                .relative()
                .self_center()
                .flex_none()
                .max_w_full()
                .cursor_crosshair()
                .opacity(if busy { 0.55 } else { 1.0 })
                .child(img(image).max_w_full().max_h(rems(30.0)))
                .child(canvas(move |area, _, _| measure.set(area), |_, _, _, _| {}).absolute().inset_0())
                .on_click(cx.listener(move |this, event: &ClickEvent, _, cx| {
                    let Some((x, y)) = click_share(event.position(), bounds.get()).filter(|_| !busy) else { return };
                    let params = json!({
                        "challenge_id": clicked["id"],
                        "solution": { "click": { "x": x, "y": y } },
                        "generation": clicked["lifecycle"]["generation"],
                    });
                    this.send_captcha("captcha_solve", params, t("routesExt.couldNotSubmitAnswer"), cx);
                }))
        });
        let missing = picture.is_none().then(|| error_note(t("native.noPicture"), p));
        div()
            .flex()
            .flex_col()
            .gap(css(10.0))
            .text_size(css(12.0))
            .text_color(p.fg_secondary)
            .children(notice)
            .children(picture)
            .children(missing)
            .child(
                div()
                    .flex()
                    .flex_row()
                    .items_center()
                    .gap(css(12.0))
                    .child(div().flex_1().min_w_0().child(if busy { t("routesExt.sending") } else { t("routesExt.clickPicture") }))
                    .child(t("routesExt.timeLeft"))
                    .child(mono(seconds_left(c, now()), 12.0, p.warning))
                    .child(button(&format!("{id}-skip"), t("captchas.skip"), None, ButtonKind::Secondary, !busy, p).on_click(cx.listener(
                        move |this, _, _, cx| this.captcha_action("skip", &skipped, cx),
                    ))),
            )
    }

    /// Shown over any page: the site is waiting for this one, and only one waits at a time.
    pub(crate) fn render_click_dialog(&mut self, p: UiPalette, cx: &mut Context<Self>) -> Option<impl IntoElement> {
        let c = self.waiting_captchas().iter().find(|c| is_click_picture(c))?.clone();
        let title = fill("routesExt.siteWantsCaptcha", &[("site", text_of(&c, "provider_id").unwrap_or(t("routesExt.aSiteFallback")))]);
        let error = self.pages_ui.captchas.error.clone();
        let panel = div()
            .id("click-check")
            .observe()
            .debug_selector(|| "click-check".into())
            .role(Role::Dialog)
            .aria_label(title.clone())
            .min_w(css(340.0))
            .max_w(relative(0.95))
            .px(css(20.0))
            .py(css(16.0))
            .rounded(px(8.0))
            .bg(p.bg_modal)
            .border_1()
            .border_color(p.border_strong)
            .shadow_xl()
            .flex()
            .flex_col()
            .gap(css(10.0))
            .child(div().text_size(css(14.0)).font_weight(FontWeight::SEMIBOLD).child(title))
            .child(self.click_picture("click-check", &c, p, cx))
            .children(error.map(|e| error_note(e, p)));
        Some(div().id("click-check-backdrop").absolute().inset_0().occlude().bg(p.bg_backdrop).flex().items_center().justify_center().child(panel))
    }
}

#[cfg(test)]
mod tests {
    use gpui_kit::{point, px, size, Bounds};

    use super::click_share;

    #[test]
    fn a_click_is_measured_in_the_picture() {
        let picture = Bounds { origin: point(px(100.0), px(50.0)), size: size(px(200.0), px(100.0)) };
        assert_eq!(click_share(point(px(150.0), px(100.0)), picture), Some((0.25, 0.5)));
        assert_eq!(click_share(point(px(99.0), px(100.0)), picture), None);
        assert_eq!(click_share(point(px(0.0), px(0.0)), Bounds::default()), None);
    }
}
