//! The open list of a setting with several choices. The list of languages has a search box.

use gpui_kit::*;

use crate::form_parts::text_field;
use crate::i18n::t;
use crate::icons::ic;
use crate::settings_controls::shown;
use crate::shell_view::MossdlAppView;
use crate::test_hook::ObserveExt as _;
use crate::theme::UiPalette;
use crate::widgets::{menu_panel, menu_row};

const LANGUAGE_SEARCH: &str = "language-search";

impl MossdlAppView {
    /// An empty search box, ready to type in.
    pub(crate) fn open_language_search(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        let input = self.settings_box(LANGUAGE_SEARCH, "", t("language.searchPlaceholder"), false, None, window, cx);
        input.update(cx, |state, cx| {
            state.set_value("", window, cx);
            state.focus(window, cx);
        });
    }

    /// The open list, drawn over the page.
    pub(crate) fn render_select_menu(&self, p: UiPalette, cx: &mut Context<Self>) -> Option<impl IntoElement> {
        let menu = self.settings_ui.menu.as_ref()?;
        let (section, key) = (menu.section, menu.key);
        let mut panel = menu_panel(p)
            .with_search(key == "language")
            .id("set-menu")
            .observe()
            .debug_selector(|| "set-menu".into())
            .role(Role::Menu)
            .min_w(rems(10.0))
            .max_h(rems(22.0))
            .overflow_y_scroll()
            .occlude()
            .on_mouse_down_out(cx.listener(|this, _, _, cx| {
                this.settings_ui.menu = None;
                cx.notify();
            }));
        // Twenty-six languages are too many to look through.
        let search = (key == "language").then(|| self.settings_ui.boxes.get(LANGUAGE_SEARCH)).flatten().map(|text_box| text_box.input.clone());
        let typed = search.as_ref().map(|input| input.read(cx).value().to_string()).unwrap_or_default();
        if let Some(input) = &search {
            panel = panel.child(text_field(LANGUAGE_SEARCH, t("language.searchPlaceholder"), input, None, p).w(rems(15.0)));
        }
        let mut none = true;
        for (value, label) in &menu.items {
            if search.is_some() && !crate::languages::matches(value.as_str().unwrap_or_default(), label, &typed) {
                continue;
            }
            none = false;
            let checked = *value == menu.current;
            let value = value.clone();
            let id = format!("opt-{}", shown(&value));
            panel = panel.child(
                menu_row(&id, checked.then_some(ic::CHECK), checked, label.clone(), None, true, p).on_click(cx.listener(
                    move |this, _, window, cx| {
                        this.settings_ui.menu = None;
                        if section.is_empty() {
                            this.pick_account_provider(value.as_str().unwrap_or_default(), cx);
                        } else {
                            this.save_value(section, key, value.clone(), window, cx);
                        }
                        cx.notify();
                    },
                )),
            );
        }
        if none {
            panel = panel.child(div().px(rems(0.6)).py(rems(0.5)).text_size(rems(0.72)).text_color(p.fg_muted).child(t("language.noMatches")));
        }
        Some(deferred(anchored().position(menu.at).snap_to_window_with_margin(px(8.0)).child(panel)).with_priority(3))
    }
}
