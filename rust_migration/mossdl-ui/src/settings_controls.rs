//! The pieces every settings tab is drawn with: a row, a switch, a list and a text box.

use gpui_kit::component::input::InputState;
use gpui_kit::prelude::FluentBuilder as _;
use gpui_kit::*;
use serde_json::{json, Value};

use crate::form_parts::text_field;
use crate::i18n::t;
use crate::icons::{ic, icon};
use crate::settings_catalog::{words, Control, Row};
use crate::settings_state::SelectMenu;
use crate::shell_view::MossdlAppView;
use crate::test_hook::{ObserveExt as _, ObservedStatefulDiv};
use crate::theme::{css, UiPalette};
use crate::widgets::{button, ButtonKind, Reachable as _};

/// A group heading.
pub fn heading(text: impl Into<SharedString>, p: UiPalette) -> Div {
    heading_inner(text.into(), p)
}

fn heading_inner(text: SharedString, p: UiPalette) -> Div {
    div().pt(css(18.0)).pb(css(4.0)).text_size(css(10.0)).font_weight(FontWeight::BOLD).text_color(p.fg_muted).child(text)
}

/// One line of settings: words on the left, the control on the right. Numbered for the tests.
pub fn frame(ix: &mut usize, title: impl Into<SharedString>, about: impl Into<SharedString>, p: UiPalette) -> ObservedStatefulDiv {
    frame_inner(ix, title.into(), about.into(), p)
}

fn frame_inner(ix: &mut usize, title: SharedString, about: SharedString, p: UiPalette) -> ObservedStatefulDiv {
    let name = format!("settings-row-{ix}");
    *ix += 1;
    div()
        .id(SharedString::from(name.clone()))
        .observe()
        .debug_selector(move || name)
        .w_full()
        .py(css(10.0))
        .border_b_1()
        .border_color(p.border_subtle)
        .flex()
        .flex_row()
        .items_center()
        .gap(rems(1.0))
        .child(
            div()
                .flex_1()
                .min_w_0()
                .flex()
                .flex_col()
                .gap(px(1.0))
                .child(div().text_size(css(11.5)).font_weight(FontWeight::MEDIUM).text_color(p.fg_strong).child(title))
                .when(!about.is_empty(), |d| d.child(div().text_size(css(10.5)).text_color(p.fg_muted).child(about))),
        )
}

/// A small status chip.
pub fn status(text: impl Into<SharedString>, ink: Rgba) -> Div {
    status_inner(text.into(), ink)
}

fn status_inner(text: SharedString, ink: Rgba) -> Div {
    div().flex_none().px(rems(0.45)).py(rems(0.12)).rounded(px(4.0)).bg(Rgba { a: 0.14, ..ink }).text_size(rems(0.68)).text_color(ink).child(text)
}

/// The `win-toggle` of the current app: larger than the switch of a page header.
fn big_switch(id: &str, on: bool, p: UiPalette) -> crate::motion::Knob {
    crate::motion::Knob {
        id: format!("{id}-knob").into(),
        on,
        size: (38.0, 21.0),
        knob: 16.0,
        track: (p.border_strong, p.accent),
        ink: (rgba(0xffffffd9), rgb(0xffffff)),
        time: std::time::Duration::from_millis(180),
    }
}

/// A switch. A disabled one is faded and ignores the pointer.
pub fn toggle(id: &str, label: &str, on: bool, enabled: bool, p: UiPalette) -> ObservedStatefulDiv {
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
        .p(px(2.0))
        .rounded_full()
        .when(!enabled, |d| d.opacity(0.4))
        .when(enabled, |d| d.cursor_pointer())
        .child(big_switch(id, on, p))
}

/// The closed state of a list: the chosen label and a chevron.
pub fn select_box(id: &str, label: &str, chosen: String, p: UiPalette) -> ObservedStatefulDiv {
    let selector = id.to_string();
    div()
        .id(SharedString::from(id.to_string()))
        .observe()
        .debug_selector(move || selector)
        .role(Role::ComboBox)
        .reachable(p)
        .aria_label(label.to_string())
        .aria_value(chosen.clone())
        .flex_none()
        .h(css(26.0))
        .min_w(css(96.0))
        .max_w(css(220.0))
        .px(css(9.0))
        .rounded(px(5.0))
        .bg(p.bg_surface_2)
        .border_1()
        .border_color(p.border)
        .hover(move |s| s.border_color(p.border_strong))
        .cursor_pointer()
        .flex()
        .items_center()
        .gap(css(8.0))
        .text_size(css(11.5))
        .text_color(p.fg_strong)
        .child(div().flex_1().min_w_0().truncate().child(chosen))
        .child(icon(ic::CHEVRON_DOWN, 11.0, p.fg_muted))
}

/// A framed text box of a given width.
pub fn boxed(id: &'static str, label: &str, input: &Entity<InputState>, width: f32, p: UiPalette) -> Div {
    div().flex_none().w(css(width)).child(text_field(id, label, input, None, p).w_full())
}

fn choice_text(key: &str, value: &str, label: &'static str) -> String {
    match (key, value) {
        ("language", "auto") => {
            let language = crate::languages::native_name(crate::languages::system());
            crate::i18n::fill("language.systemDefault", &[("language", language)])
        }
        _ => words(label).to_string(),
    }
}

pub(crate) fn shown(value: &Value) -> String {
    match value {
        Value::String(text) => text.clone(),
        Value::Number(number) => number.as_f64().map_or_else(|| number.to_string(), |n| n.to_string()),
        _ => String::new(),
    }
}

impl MossdlAppView {
    /// The control of one catalog row.
    pub(crate) fn row_control(&mut self, row: &'static Row, p: UiPalette, window: &mut Window, cx: &mut Context<Self>) -> AnyElement {
        let Row { section, key, control, .. } = *row;
        let title = words(row.title);
        let value = self.setting_value(section, key);
        match control {
            Control::Toggle => {
                let enabled = self.toggle_enabled(key);
                let on = value == json!(true) && (enabled || key != "captchaAutoSolveExplore");
                let sw = toggle(&format!("sw-{key}"), title, on, enabled, p);
                if !enabled {
                    return sw.into_any_element();
                }
                sw.on_click(cx.listener(move |this, _, window, cx| this.press_toggle(section, key, !on, window, cx))).into_any_element()
            }
            Control::Proxy => {
                let on = value == json!(true) || self.settings_ui.proxy_entering;
                toggle("sw-proxy", title, on, true, p)
                    .on_click(cx.listener(move |this, _, window, cx| this.press_proxy(window, cx)))
                    .into_any_element()
            }
            Control::Choice(choices) => {
                let mut current = shown(&value);
                // Older builds saved these under other spellings.
                match (key, current.as_str()) {
                    ("colorMode", _) => current = current.to_lowercase(),
                    ("soundPreset", "Windows Notify") => current = "windows_notify".into(),
                    ("soundPreset", "Chime" | "Ding") => current = current.to_lowercase(),
                    ("language", saved) => current = crate::languages::supported(saved).unwrap_or("auto").into(),
                    _ => {}
                }
                let items: Vec<(Value, String)> = choices.iter().map(|(v, label)| (json!(v), choice_text(key, v, label))).collect();
                self.select(row, json!(current), current.clone(), items, p, cx)
            }
            Control::Pick(numbers, unit) => {
                let current = value.as_f64().unwrap_or_default() as i64;
                let mut numbers = numbers.to_vec();
                if !numbers.contains(&current) {
                    numbers.push(current);
                    numbers.sort_unstable();
                }
                let items = numbers.iter().map(|n| (json!(n), format!("{n}{unit}"))).collect();
                self.select(row, json!(current), format!("{current}{unit}"), items, p, cx)
            }
            Control::Number(unit) => {
                let saved = shown(&value);
                let input = self.settings_box(key, &saved, "", false, Some(Self::commit_setting), window, cx);
                div()
                    .flex()
                    .items_center()
                    .gap(css(6.0))
                    .child(boxed(key, title, &input, 68.0, p))
                    .child(div().text_size(css(10.5)).text_color(p.fg_subtle).child(unit))
                    .into_any_element()
            }
            Control::Text(placeholder) | Control::Folder(placeholder) => {
                let saved = shown(&value).trim_start_matches(r"\\?\").to_string();
                let input = self.settings_box(key, &saved, words(placeholder), false, Some(Self::commit_setting), window, cx);
                let field = div().flex().items_center().gap(css(6.0)).child(boxed(key, title, &input, 200.0, p));
                if !matches!(control, Control::Folder(_)) {
                    return field.into_any_element();
                }
                let pick = button(&format!("pick-{key}"), t("common.browse"), Some(ic::FOLDER), ButtonKind::Secondary, true, p).h(css(26.0));
                field
                    .child(pick.on_click(cx.listener(move |this, _, _, cx| match key {
                        "savePath" => this.choose_save_folder(cx),
                        _ => this.pick_extract_folder(cx),
                    })))
                    .into_any_element()
            }
        }
    }

    fn select(
        &self,
        row: &'static Row,
        current: Value,
        fallback: String,
        items: Vec<(Value, String)>,
        p: UiPalette,
        cx: &mut Context<Self>,
    ) -> AnyElement {
        let Row { section, key, .. } = *row;
        let chosen = items.iter().find(|item| item.0 == current).map_or(fallback, |item| item.1.clone());
        select_box(&format!("sel-{key}"), words(row.title), chosen, p)
            .on_click(cx.listener(move |this, event: &ClickEvent, window, cx| {
                let (current, items) = (current.clone(), items.clone());
                if key == "language" {
                    this.open_language_search(window, cx);
                }
                this.settings_ui.menu = Some(SelectMenu { at: event.position(), section, key, items, current });
                cx.notify();
            }))
            .into_any_element()
    }

    fn toggle_enabled(&self, key: &str) -> bool {
        let on = |key| self.setting_on("captcha", key);
        match key {
            "captchaMaster" => on("captchaAcknowledged"),
            "captchaAutoSolveExplore" => on("captchaMaster") && on("captchaAutoSolve"),
            _ => true,
        }
    }

    fn press_toggle(&mut self, section: &str, key: &str, next: bool, window: &mut Window, cx: &mut Context<Self>) {
        match key {
            // Turning solving on asks first.
            "captchaMaster" if next => {
                self.settings_ui.captcha_confirm = true;
                cx.notify();
            }
            "captchaAcknowledged" if !next => {
                self.settings_ui.captcha_confirm = false;
                self.save_value(section, key, json!(false), window, cx);
                if self.setting_on(section, "captchaMaster") {
                    self.save_value(section, "captchaMaster", json!(false), window, cx);
                }
            }
            _ => self.save_value(section, key, json!(next), window, cx),
        }
    }

    fn press_proxy(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        let saved = self.model.settings.get_str("network", "proxyAddr").unwrap_or_default().to_string();
        let typed = self.settings_typed("proxyAddr", cx);
        if self.setting_on("network", "proxy") {
            self.save_value("network", "proxy", json!(false), window, cx);
        } else if self.settings_ui.proxy_entering {
            if crate::settings_save::is_proxy_address(&typed) {
                self.save_proxy(typed, cx);
            } else {
                self.settings_ui.proxy_entering = false;
            }
        } else if crate::settings_save::is_proxy_address(&saved) {
            self.save_value("network", "proxy", json!(true), window, cx);
        } else {
            self.settings_ui.proxy_entering = true;
        }
        cx.notify();
    }
}
