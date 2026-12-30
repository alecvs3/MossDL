//! A recording engine and the helpers to drive a window against it.

use std::collections::HashMap;
use std::sync::{Arc, Mutex};

use gpui_kit::component::Root;
use gpui_kit::{px, size, AppContext, Entity, Modifiers, MouseButton, TestAppContext, VisualTestContext};
use mossdl_ui::live::EngineApi;
use mossdl_ui::shell_view::MossdlAppView;
use mossdl_ui_model::shell::AppUiModel;
use serde_json::{json, Map, Value};

/// An engine that remembers every request and gives prepared answers.
#[derive(Default)]
pub struct Recorder {
    pub calls: Mutex<Vec<(String, Value)>>,
    pub tasks: Mutex<Value>,
    /// Other snapshot sections, for example "routes".
    pub sections: Mutex<Map<String, Value>>,
    /// Answers by method, or by method and link ("intake_analyze https://…"); anything else gets a general success.
    pub answers: Mutex<HashMap<&'static str, Value>>,
    /// When set, every command fails with this reason.
    pub refuse: Mutex<Option<&'static str>>,
}

impl Recorder {
    /// The commands sent, without what every refresh asks.
    pub fn sent(&self) -> Vec<(String, Value)> {
        self.calls.lock().unwrap().iter().filter(|(method, params)| method != "ui_snapshot" && !(method == "list_events" && params["limit"] == 500)).cloned().collect()
    }
}

impl EngineApi for Recorder {
    fn request(&self, method: &str, params: Value) -> Result<Value, String> {
        self.calls.lock().unwrap().push((method.into(), params.clone()));
        if method == "ui_snapshot" {
            let mut snapshot = json!({
                "tasks": *self.tasks.lock().unwrap(),
                "settings": { "general": { "onboardingCompleted": true }, "appearance": { "themeName": "graphite" } },
            });
            snapshot.as_object_mut().unwrap().extend(self.sections.lock().unwrap().clone());
            return Ok(snapshot);
        }
        if self.refuse.lock().unwrap().is_none() {
            let answers = self.answers.lock().unwrap();
            let for_link = format!("{method} {}", params["url"].as_str().unwrap_or_default());
            if let Some(answer) = answers.get(for_link.as_str()).or_else(|| answers.get(method)) {
                return Ok(answer.clone());
            }
        }
        if let (None, "intake_analyze") = (*self.refuse.lock().unwrap(), method) {
            let url = params["url"].as_str().unwrap_or_default();
            return Ok(json!({ "url": url, "kind": "file", "file": { "name": url.rsplit('/').next(), "size": 1000 } }));
        }
        match *self.refuse.lock().unwrap() {
            Some(reason) => Err(reason.into()),
            None => Ok(json!({ "id": "new", "path": "D:/Downloads", "affected_ids": ["b"], "ids": [], "skipped": [] })),
        }
    }
}

pub fn task(id: &str, state: &str) -> Value {
    json!({
        "id": id, "source_url": format!("https://host.test/{id}/same.zip"), "display_name": "same.zip",
        "state": state, "size": 1000, "completed_bytes": 250, "speed_bytes_per_second": 99.0, "revision": 7,
        "destination": "D:/Downloads", "provider": "generic",
    })
}

pub fn draw(cx: &mut VisualTestContext) {
    cx.run_until_parked();
    cx.update(|window, cx| window.draw(cx).clear(cx));
    cx.run_until_parked();
}

pub fn open(cx: &mut TestAppContext, tasks: Value) -> (Arc<Recorder>, Entity<MossdlAppView>, &mut VisualTestContext) {
    cx.update(gpui_kit::init);
    let engine = Arc::new(Recorder { tasks: Mutex::new(tasks), ..Default::default() });
    let mut view = None;
    let (_, vcx) = cx.add_window_view(|window, cx| {
        let app = cx.new(|cx| {
            let mut app = MossdlAppView::new(AppUiModel::default(), cx);
            app.connect(engine.clone(), cx);
            app
        });
        view = Some(app.clone());
        Root::new(app, window, cx)
    });
    vcx.simulate_resize(size(px(1280.0), px(820.0)));
    draw(vcx);
    // Asked once at the start; the tests are about what follows.
    engine.calls.lock().unwrap().retain(|(method, _)| method != "capture_review_list");
    (engine, view.unwrap(), vcx)
}

pub fn click(cx: &mut VisualTestContext, selector: &'static str) {
    let bounds = cx.debug_bounds(selector).unwrap_or_else(|| panic!("{selector} is not on screen"));
    cx.simulate_click(bounds.center(), Modifiers::default());
    draw(cx);
}

pub fn right_click(cx: &mut VisualTestContext, selector: &'static str) {
    let at = cx.debug_bounds(selector).unwrap_or_else(|| panic!("{selector} is not on screen")).center();
    cx.simulate_mouse_down(at, MouseButton::Right, Modifiers::default());
    cx.simulate_mouse_up(at, MouseButton::Right, Modifiers::default());
    draw(cx);
}

pub fn press(cx: &mut VisualTestContext, keys: &str) {
    cx.simulate_keystrokes(keys);
    draw(cx);
}
