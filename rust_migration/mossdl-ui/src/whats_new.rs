//! "What's new" after an update. The engine keeps the version seen last (`general.lastSeenTourVersion`).

use gpui_kit::*;
use serde_json::Value;

use crate::i18n::{fill, t};
use crate::icons::{ic, icon};
use crate::shell_view::MossdlAppView;
use crate::test_hook::ObserveExt as _;
use crate::theme::{css, UiPalette};
use crate::widgets::{button, ButtonKind};

const VERSION: &str = env!("CARGO_PKG_VERSION");
const NEWS: &str = "https://github.com/alecvs3/MossDL/releases";

/// The numbers of a version; what follows a `-` does not count, as in `compareSemver`.
fn numbers(version: &str) -> Vec<u64> {
    let plain = version.trim().trim_start_matches(['v', 'V']);
    let mut numbers: Vec<u64> = plain.split('-').next().unwrap_or_default().split('.').map(|part| part.parse().unwrap_or(0)).collect();
    numbers.resize(numbers.len().max(3), 0);
    numbers
}

/// Whether this version is newer than the one seen last. Without one nobody knows of an update.
fn is_news(seen: &str) -> bool {
    !seen.trim().is_empty() && numbers(seen) < numbers(VERSION)
}

impl MossdlAppView {
    fn version_seen(&self) -> &str {
        self.model.settings.get_str("general", "lastSeenTourVersion").unwrap_or_default()
    }

    /// From now on the engine's settings are looked at for an update.
    pub fn watch_for_whats_new(&mut self) {
        self.tells_whats_new = true;
    }

    /// Called with the engine's settings. A new user, or one from before this was kept, starts at this version.
    pub(crate) fn note_version(&mut self, cx: &mut Context<Self>) {
        let set_up = self.model.settings.get_bool("general", "onboardingCompleted") == Some(true);
        if self.tells_whats_new && self.live.loaded && set_up && self.version_seen().trim().is_empty() {
            self.mark_version_seen(cx);
        }
    }

    fn mark_version_seen(&mut self, cx: &mut Context<Self>) {
        let value = Value::String(VERSION.into());
        if let Err(error) = self.model.set_setting("general", "lastSeenTourVersion", value.clone()) {
            eprintln!("[mossdl-ui] [WHATS_NEW] {error}");
        }
        self.save_setting("general", "lastSeenTourVersion", &value, cx);
    }

    /// The page with the changes of every version.
    pub(crate) fn open_whats_new(&mut self, cx: &mut Context<Self>) {
        if is_news(self.version_seen()) {
            self.mark_version_seen(cx);
        }
        match crate::opener::noted("browse", NEWS) {
            Ok(true) => {}
            Ok(false) => cx.open_url(NEWS),
            Err(error) => self.push_toast(error),
        }
    }

    pub(crate) fn render_whats_new(&self, p: UiPalette, cx: &mut Context<Self>) -> Option<Div> {
        if !self.tells_whats_new || !self.live.loaded || self.model.wizard_visible || self.model.tour_visible || !is_news(self.version_seen()) {
            return None;
        }
        let text = fill("tours.banner.whatsNew", &[("version", VERSION)]);
        Some(
            div()
                .debug_selector(|| "news-banner".into())
                .flex_none()
                .w_full()
                .px(css(12.0))
                .py(css(7.0))
                .border_b_1()
                .border_color(p.border_subtle)
                .bg(Rgba { a: 0.10, ..p.success })
                .flex()
                .items_center()
                .gap(css(8.0))
                .text_size(css(12.0))
                .text_color(p.fg_strong)
                .child(icon(ic::SPARKLES, 15.0, p.fg_accent))
                .child(div().id("news-text").observe().role(Role::Status).aria_label(text.clone()).flex_1().min_w_0().truncate().child(text))
                .child(button("news-open", t("native.seeWhatsNew"), None, ButtonKind::Primary, true, p).on_click(cx.listener(|this, _, _, cx| this.open_whats_new(cx))))
                .child(button("news-dismiss", t("tours.banner.dismiss"), None, ButtonKind::Secondary, true, p).on_click(cx.listener(|this, _, _, cx| this.mark_version_seen(cx)))),
        )
    }
}

#[cfg(test)]
mod tests {
    use super::{is_news, numbers, VERSION};

    #[test]
    fn only_a_known_older_version_means_an_update() {
        assert!(is_news("0.4.0") && is_news("v0.5"));
        assert!(!is_news(VERSION) && !is_news("") && !is_news("99.0.0"));
        assert!(numbers("0.10.0") > numbers("0.9.9"));
        assert_eq!(numbers("0.6.0-alpha.1"), numbers("0.6"));
    }
}
