//! The two tours: what each step says and points at, and the sample downloads that run on a small local server.
//! A port of `src/figma/tours`.

use std::cell::Cell;
use std::collections::HashMap;
use std::rc::Rc;

use gpui_kit::{Bounds, Context, Keystroke, Pixels, Window};
use mossdl_ui_model::actions::UiAction;
use serde_json::{json, Value};

use crate::i18n::t;
use crate::live::EngineApi;
use crate::shell_view::MossdlAppView;

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub enum TourId {
    #[default]
    Quickstart,
    Advanced,
}

/// Where the card stands.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Place {
    Center,
    /// In the corner, so the page stays usable.
    Corner,
    /// Next to the part of the window with this name, below it or on its right.
    Below(&'static str),
    RightOf(&'static str),
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Demo {
    Download,
    Explore,
}

pub struct Step {
    pub id: &'static str,
    pub page: &'static str,
    pub place: Place,
    /// Texts are `<text>.title` and `<text>.body`.
    pub text: &'static str,
    pub demo: Option<Demo>,
}

const fn step(id: &'static str, page: &'static str, place: Place, text: &'static str, demo: Option<Demo>) -> Step {
    Step { id, page, place, text, demo }
}

const QUICKSTART: &[Step] = &[
    step("welcome", "downloads", Place::Center, "tours.onboarding.welcome", None),
    step("multipart", "downloads", Place::Corner, "tours.onboarding.multipart", Some(Demo::Download)),
    step("toolbar", "downloads", Place::Below("toolbar"), "tours.onboarding.toolbar", None),
    step("explore", "explore", Place::Corner, "tours.onboarding.explore", Some(Demo::Explore)),
    step("finish", "downloads", Place::Center, "tours.onboarding.finish", None),
];

const ADVANCED: &[Step] = &[
    step("routes", "routes", Place::RightOf("nav-routes"), "tours.advanced.routes", None),
    step("captchas", "captchas", Place::RightOf("nav-captchas"), "tours.advanced.captchas", None),
    step("settings", "settings", Place::RightOf("nav-settings"), "tours.advanced.settings", None),
];

impl TourId {
    pub const fn steps(self) -> &'static [Step] {
        match self {
            Self::Quickstart => QUICKSTART,
            Self::Advanced => ADVANCED,
        }
    }

    pub fn badge(self) -> &'static str {
        match self {
            Self::Quickstart => t("tours.onboarding.badge"),
            Self::Advanced => t("tours.advanced.badge"),
        }
    }
}

#[derive(Default)]
pub struct TourUi {
    pub tour: TourId,
    pub at: usize,
    pub busy: bool,
    pub said: Option<&'static str>,
    pub error: Option<String>,
    pub ran: Vec<Demo>,
    /// A tour is under way; `model.tour_visible` is what the rest of the window sees.
    open: bool,
    /// The sample server was asked for, so it must be stopped.
    server: bool,
    /// Late answers of an earlier tour are not used.
    run: usize,
    places: HashMap<&'static str, Rc<Cell<Bounds<Pixels>>>>,
}

impl TourUi {
    pub fn step(&self) -> &'static Step {
        let steps = self.tour.steps();
        &steps[self.at.min(steps.len() - 1)]
    }

    /// Where a part of the window was drawn last.
    pub fn place(&mut self, name: &'static str) -> Rc<Cell<Bounds<Pixels>>> {
        self.places.entry(name).or_default().clone()
    }

    pub fn placed(&self, name: &str) -> Option<Bounds<Pixels>> {
        self.places.get(name).map(|at| at.get()).filter(|at| f32::from(at.size.width) > 1.0)
    }
}

/// Adds the sample set, and takes it away again if the tour ended meanwhile.
fn add_samples(engine: &dyn EngineApi, session: &Value) -> Result<(), String> {
    let folder = session["demo_dir"].as_str().unwrap_or_default();
    for url in session["multipart_urls"].as_array().into_iter().flatten() {
        let task = engine.request("add_task", json!({ "url": url, "destination": folder, "add_anyway": true }))?;
        engine.request("download_task", json!({ "id": task["id"] }))?;
    }
    Ok(())
}

/// Removes the sample downloads with their files. The server's own stop clears what is left of them.
fn remove_samples(engine: &dyn EngineApi, folder: &str) -> Result<(), String> {
    let snapshot = engine.request("ui_snapshot", json!({}))?;
    let ours = |task: &&Value| !folder.is_empty() && task["destination"].as_str().is_some_and(|at| at.starts_with(folder));
    let ids: Vec<Value> = snapshot["tasks"].as_array().into_iter().flatten().filter(ours).map(|task| task["id"].clone()).collect();
    if ids.is_empty() {
        return Ok(());
    }
    engine.request("delete_task", json!({ "ids": ids, "delete_files": true }))?;
    engine.request("history_clear", json!({ "task_ids": ids })).map(drop)
}

impl MossdlAppView {
    pub(crate) fn start_tour(&mut self, tour: TourId, cx: &mut Context<Self>) {
        self.tour_ui.tour = tour;
        self.tour_ui.open = false;
        self.model.tour_visible = true;
        cx.notify();
    }

    /// Follows `model.tour_visible`, which Escape, the welcome window and the menus change.
    pub(crate) fn sync_tour(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        let wanted = self.model.tour_visible && !self.model.wizard_visible;
        if wanted && !self.tour_ui.open {
            let ui = &mut self.tour_ui;
            (ui.open, ui.at, ui.busy, ui.said, ui.error) = (true, 0, false, None, None);
            ui.ran.clear();
            self.enter_step(window, cx);
        } else if !self.model.tour_visible && self.tour_ui.open {
            self.end_tour(cx);
        }
    }

    fn enter_step(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        (self.tour_ui.said, self.tour_ui.error) = (None, None);
        let step = self.tour_ui.step();
        self.dispatch_with_window(UiAction::Navigate(step.page.into()), Some(window), cx);
        if let Some(demo) = step.demo.filter(|demo| !self.tour_ui.ran.contains(demo)) {
            self.run_demo(demo, cx);
        }
    }

    pub(crate) fn tour_go(&mut self, forward: bool, window: &mut Window, cx: &mut Context<Self>) {
        let last = self.tour_ui.at + 1 >= self.tour_ui.tour.steps().len();
        match (forward, last) {
            (true, true) => self.model.tour_visible = false,
            (true, false) => self.tour_ui.at += 1,
            (false, _) if self.tour_ui.at == 0 => return,
            (false, _) => self.tour_ui.at -= 1,
        }
        if self.model.tour_visible {
            self.enter_step(window, cx);
        }
        cx.notify();
    }

    /// Left and Right turn the pages, unless a text is being typed.
    pub(crate) fn tour_key(&mut self, key: &Keystroke, window: &mut Window, cx: &mut Context<Self>) -> bool {
        let shown = self.model.tour_visible && self.tour_ui.open && self.model.modal_stack.is_empty();
        if !shown || key.modifiers.modified() || !matches!(key.key.as_str(), "left" | "right") || self.is_typing_in_input(window, cx) {
            return false;
        }
        self.tour_go(key.key == "right", window, cx);
        true
    }

    pub(crate) fn end_tour(&mut self, cx: &mut Context<Self>) {
        let ui = &mut self.tour_ui;
        ui.open = false;
        ui.run += 1;
        let server = std::mem::take(&mut ui.server);
        if std::mem::take(&mut ui.tour) == TourId::Quickstart {
            self.save_setting("general", "tutorialCompleted", &Value::Bool(true), cx);
        }
        if !server {
            return;
        }
        self.explore_ui.recent.retain(|url| !url.starts_with("http://127.0.0.1:"));
        let job = |engine: &dyn EngineApi| {
            let folder = engine.request("tutorial_demo_status", json!({}))?["demo_dir"].as_str().unwrap_or_default().to_string();
            let removed = remove_samples(engine, &folder);
            // Stopped in any case: a server nobody needs must not stay.
            engine.request("tutorial_demo_stop", json!({}))?;
            removed
        };
        self.work(cx, job, |this, answer, cx| {
            if let Err(error) = answer {
                this.push_toast(error);
            }
            this.refresh(cx);
        });
    }

    pub(crate) fn run_demo(&mut self, demo: Demo, cx: &mut Context<Self>) {
        let ui = &mut self.tour_ui;
        if ui.busy {
            return;
        }
        (ui.busy, ui.server, ui.error) = (true, true, None);
        ui.said = (demo == Demo::Download).then(|| t("tours.onboarding.multipart.statusRunning"));
        let (run, again) = (ui.run, ui.ran.contains(&demo));
        let job = move |engine: &dyn EngineApi| {
            let session = engine.request("tutorial_demo_start", json!({}))?;
            if demo == Demo::Download {
                if again {
                    remove_samples(engine, session["demo_dir"].as_str().unwrap_or_default())?;
                }
                add_samples(engine, &session)?;
            }
            Ok(session)
        };
        self.work(cx, job, move |this, answer, cx| {
            if this.tour_ui.run != run {
                // The tour ended while the samples were being added: take them away as well.
                this.tour_ui.server = true;
                this.tour_ui.tour = TourId::Advanced;
                return this.end_tour(cx);
            }
            this.tour_ui.busy = false;
            match answer {
                Ok(session) => {
                    this.tour_ui.ran.push(demo);
                    if demo == Demo::Explore {
                        this.explore_address(session["explore_url"].as_str().unwrap_or_default(), cx);
                        this.tour_ui.said = Some(t("tours.onboarding.explore.statusDone"));
                    } else {
                        this.tour_ui.said = Some(t("tours.onboarding.multipart.statusDone"));
                    }
                }
                Err(error) => (this.tour_ui.error, this.tour_ui.said) = (Some(error), None),
            }
            this.refresh(cx);
        });
        cx.notify();
    }
}
