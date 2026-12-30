//! What the Settings page keeps between frames: open list, text boxes and engine answers.

use std::collections::{HashMap, HashSet};

use gpui_kit::component::input::{InputEvent, InputState};
use gpui_kit::*;
use serde_json::Value;

use crate::settings_portability::Portability;
use crate::shell_view::MossdlAppView;

const SAMPLES: &str = include_str!("samples/settings.json");

fn sample(name: &str) -> Option<Value> {
    let mut samples: Value = serde_json::from_str(SAMPLES).expect("sample data is valid JSON");
    samples.get_mut(name).map(Value::take)
}

/// A text box for one setting or form field.
pub(crate) struct TextBox {
    pub input: Entity<InputState>,
    /// The saved value the box last showed. The box is rewritten only when this changes, so
    /// typing is never overwritten.
    seen: String,
    _sub: Subscription,
}

pub(crate) struct SelectMenu {
    pub at: Point<Pixels>,
    pub section: &'static str,
    pub key: &'static str,
    pub items: Vec<(Value, String)>,
    pub current: Value,
}

#[derive(Default)]
pub struct SettingsUi {
    pub(crate) boxes: HashMap<&'static str, TextBox>,
    pub(crate) menu: Option<SelectMenu>,
    /// Engine answers by method name.
    pub(crate) answers: HashMap<&'static str, Value>,
    pub(crate) errors: HashMap<&'static str, String>,
    asked: HashSet<&'static str>,
    pub(crate) shown_tab: String,
    pub(crate) scroll: ScrollHandle,
    /// The setting somebody was sent to, and whether the page has scrolled there.
    pub(crate) wanted: Option<(&'static str, std::rc::Rc<std::cell::Cell<bool>>)>,
    /// The proxy switch was pressed but no usable address is saved yet.
    pub(crate) proxy_entering: bool,
    pub(crate) captcha_confirm: bool,
    pub(crate) portability: Portability,
    pub(crate) accounts: crate::accounts_view::AccountsUi,
    pub(crate) plugins: crate::plugins_view::PluginsUi,
    pub(crate) shortcuts: crate::settings_shortcuts::ShortcutsUi,
    /// Whether an install was running, and when its progress was last asked.
    pub(crate) media_running: bool,
    pub(crate) media_asked: Option<std::time::Instant>,
}

/// Called with the typed text when Enter is pressed or the box loses focus.
pub(crate) type Commit = fn(&mut MossdlAppView, &'static str, String, &mut Window, &mut Context<MossdlAppView>);

impl MossdlAppView {
    /// Sample data is shown only under `--demo`: no engine, but sections were loaded.
    fn settings_demo(&self) -> bool {
        !self.live.connected() && !self.live.sections.is_empty()
    }

    /// Ask the engine once; the answer or the reason it failed is kept by method name.
    pub(crate) fn settings_ask(&mut self, method: &'static str, params: Value, cx: &mut Context<Self>) {
        self.settings_ask_as(method, method, params, cx);
    }

    /// Like [`Self::settings_ask`] for a method that answers more than one question.
    pub(crate) fn settings_ask_as(&mut self, name: &'static str, method: &'static str, params: Value, cx: &mut Context<Self>) {
        if self.settings_demo() {
            if let Some(sample) = sample(name) {
                self.settings_ui.answers.insert(name, sample);
                return;
            }
        }
        if !self.settings_ui.asked.insert(name) {
            return;
        }
        self.call(method, params, cx, move |this, answer, _| {
            let ui = &mut this.settings_ui;
            ui.asked.remove(name);
            match answer {
                Ok(value) => {
                    ui.errors.remove(name);
                    ui.answers.insert(name, value);
                }
                Err(error) => {
                    ui.answers.remove(name);
                    ui.errors.insert(name, error);
                }
            }
        });
    }

    /// A list the engine sends with every refresh. `Err` says why there is none yet.
    pub(crate) fn settings_list(&self, name: &str) -> Result<Vec<Value>, String> {
        if let Some(list) = self.live.section(name).as_array() {
            return Ok(list.clone());
        }
        if self.settings_demo() {
            if let Some(Value::Array(list)) = sample(name) {
                return Ok(list);
            }
        }
        match &self.live.error {
            Some(error) => Err(error.clone()),
            None if self.live.connected() => Err(crate::i18n::t("common.loading").into()),
            None => Err(crate::live::NO_ENGINE.into()),
        }
    }

    pub(crate) fn settings_answer(&self, method: &str) -> Option<&Value> {
        self.settings_ui.answers.get(method)
    }

    pub(crate) fn settings_error(&self, method: &str) -> Option<&str> {
        self.settings_ui.errors.get(method).map(String::as_str)
    }

    /// The text box called `id`, showing `saved` until the person types something else.
    #[allow(clippy::too_many_arguments)]
    pub(crate) fn settings_box(
        &mut self,
        id: &'static str,
        saved: &str,
        placeholder: &'static str,
        masked: bool,
        commit: Option<Commit>,
        window: &mut Window,
        cx: &mut Context<Self>,
    ) -> Entity<InputState> {
        if !self.settings_ui.boxes.contains_key(id) {
            let input = cx.new(|cx| InputState::new(window, cx).placeholder(placeholder).masked(masked));
            let sub = cx.subscribe_in(&input, window, move |this, input, event: &InputEvent, window, cx| {
                match event {
                    InputEvent::PressEnter { .. } | InputEvent::Blur => {
                        if let Some(commit) = commit {
                            let typed = input.read(cx).value().trim().to_string();
                            commit(this, id, typed, window, cx);
                        }
                    }
                    // Forms enable their buttons from what is typed.
                    InputEvent::Change => cx.notify(),
                    _ => {}
                }
            });
            input.update(cx, |state, cx| state.set_value(saved.to_string(), window, cx));
            self.settings_ui.boxes.insert(id, TextBox { input, seen: saved.to_string(), _sub: sub });
        }
        let text_box = self.settings_ui.boxes.get_mut(id).expect("just inserted");
        if text_box.seen != saved {
            text_box.seen = saved.to_string();
            let input = text_box.input.clone();
            input.update(cx, |state, cx| state.set_value(saved.to_string(), window, cx));
        }
        self.settings_ui.boxes[id].input.clone()
    }

    pub(crate) fn settings_typed(&self, id: &str, cx: &App) -> String {
        self.settings_ui.boxes.get(id).map_or_else(String::new, |b| b.input.read(cx).value().trim().to_string())
    }

    /// Forget a form's boxes, so secrets do not stay in memory and the form opens empty.
    pub(crate) fn settings_drop_boxes(&mut self, ids: &[&str]) {
        self.settings_ui.boxes.retain(|id, _| !ids.contains(id));
    }
}
