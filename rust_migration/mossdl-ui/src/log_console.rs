//! The log panel's own state. The same view sits in the drawer and in the window of its own.

use std::rc::Rc;
use std::time::Duration;

use gpui_kit::component::input::{InputEvent, InputState};
use gpui_kit::*;
use serde_json::Value;

use crate::clipboard::copy_text;
use crate::i18n::{fill, t};
use crate::log_lines::{add_lines, Filter, Level, Line};
use crate::report::{log_report, scrub};
use crate::shell_view::MossdlAppView;

/// How long "copied" stays on screen.
const NOTE: Duration = Duration::from_millis(2500);
/// Lines drawn above and below what is seen.
const SPARE: Pixels = px(200.0);

pub struct LogConsole {
    pub(crate) app: WeakEntity<MossdlAppView>,
    /// In a window of its own, which has its own close button.
    pub(crate) alone: bool,
    pub(crate) lines: Vec<Rc<Line>>,
    pub(crate) shown: Vec<Rc<Line>>,
    pub(crate) filter: Filter,
    pub(crate) search: Entity<InputState>,
    pub(crate) list: ListState,
    pub(crate) following: bool,
    pub(crate) unfolded: Option<String>,
    pub(crate) picking: bool,
    pub(crate) note: Option<String>,
    /// Why the log cannot be read.
    pub(crate) failed: Option<String>,
    /// The newest event read from the shell and from the engine.
    pub(crate) read_to: (u64, u64),
    _note_timer: Option<Task<()>>,
    _typed: Subscription,
}

impl LogConsole {
    pub fn new(app: WeakEntity<MossdlAppView>, alone: bool, window: &mut Window, cx: &mut Context<Self>) -> Self {
        let search = cx.new(|cx| InputState::new(window, cx).placeholder(t("exploreExt.devLogSearchPlaceholder")));
        let typed = cx.subscribe(&search, |this, search, event: &InputEvent, cx| {
            if matches!(event, InputEvent::Change) {
                this.filter.search(&search.read(cx).value());
                this.pick(cx);
            }
        });
        let list = ListState::new(0, ListAlignment::Top, SPARE);
        list.set_follow_mode(FollowMode::Tail);
        Self {
            app,
            alone,
            lines: Vec::new(),
            shown: Vec::new(),
            filter: Filter::default(),
            search,
            list,
            following: true,
            unfolded: None,
            picking: false,
            note: None,
            failed: None,
            read_to: (0, 0),
            _note_timer: None,
            _typed: typed,
        }
    }

    /// Takes the answer to `logs_query`.
    pub(crate) fn take(&mut self, answer: Result<Value, String>, cx: &mut Context<Self>) {
        match answer {
            Ok(mut answer) => {
                self.failed = None;
                let newest = |name: &str, known: u64| answer[name].as_u64().unwrap_or(0).max(known);
                self.read_to = (newest("shell_max_id", self.read_to.0), newest("engine_max_id", self.read_to.1));
                if let Value::Array(events) = answer["events"].take() {
                    if add_lines(&mut self.lines, events) {
                        self.pick(cx);
                    }
                }
            }
            Err(error) => self.failed = Some(error),
        }
        cx.notify();
    }

    /// Works out the lines on show again, keeping the place when lines were only added.
    pub(crate) fn pick(&mut self, cx: &mut Context<Self>) {
        let shown: Vec<_> = self.lines.iter().filter(|line| self.filter.takes(line)).cloned().collect();
        let old = self.shown.len();
        let grown = shown.len() >= old && self.shown.iter().zip(&shown).all(|(a, b)| Rc::ptr_eq(a, b));
        if grown {
            self.list.splice(old..old, shown.len() - old);
        } else {
            self.list.reset(shown.len());
            if self.following {
                self.list.set_follow_mode(FollowMode::Tail);
            }
        }
        self.shown = shown;
        cx.notify();
    }

    pub(crate) fn show_level(&mut self, level: Option<Level>, cx: &mut Context<Self>) {
        self.filter.level = level;
        self.pick(cx);
    }

    pub(crate) fn follow(&mut self, on: bool, cx: &mut Context<Self>) {
        self.following = on;
        self.list.set_follow_mode(if on { FollowMode::Tail } else { FollowMode::Normal });
        cx.notify();
    }

    pub(crate) fn unfold(&mut self, at: usize, cx: &mut Context<Self>) {
        let Some(line) = self.shown.get(at) else { return };
        let before = self.unfolded.take();
        if before.as_ref() != Some(&line.key) {
            self.unfolded = Some(line.key.clone());
        }
        // Their heights changed.
        for (ix, line) in self.shown.iter().enumerate() {
            if ix == at || before.as_ref() == Some(&line.key) {
                self.list.remeasure_items(ix..ix + 1);
            }
        }
        cx.notify();
    }

    fn say(&mut self, note: String, cx: &mut Context<Self>) {
        self.note = Some(note);
        self._note_timer = Some(cx.spawn(async move |this, cx| {
            cx.background_executor().timer(NOTE).await;
            // The panel can close first.
            let _ = this.update(cx, |this, cx| {
                this.note = None;
                cx.notify();
            });
        }));
        cx.notify();
    }

    pub(crate) fn copy(&mut self, text: String, what: &str, cx: &mut Context<Self>) {
        copy_text(text, cx);
        self.say(fill("exploreExt.devLogCopiedLabel", &[("label", what)]), cx);
    }

    pub(crate) fn copy_shown(&mut self, cx: &mut Context<Self>) {
        if self.shown.is_empty() {
            return self.say(t("exploreExt.devLogNoLogsToCopy").into(), cx);
        }
        let text = self.shown.iter().map(|line| line.copied()).collect::<Vec<_>>().join("\n");
        copy_text(scrub(&text), cx);
        self.say(fill("exploreExt.devLogCopiedLines", &[("count", &self.shown.len().to_string())]), cx);
    }

    pub(crate) fn copy_report(&mut self, cx: &mut Context<Self>) {
        copy_text(log_report(self.lines.iter().map(|line| &line.event)), cx);
        self.say(t("exploreExt.devLogReportCopied").into(), cx);
    }

    pub(crate) fn clear(&mut self, cx: &mut Context<Self>) {
        let console = cx.entity();
        let app = self.app.clone();
        // Later in this turn, because the answer comes back to this view, which is still in use here.
        cx.defer(move |cx| {
            let asked = app.update(cx, |app, cx| {
                app.call("logs_clear", serde_json::json!({}), cx, move |_, answer, cx| console.update(cx, |this, cx| this.cleared(answer, cx)));
            });
            if asked.is_err() {
                eprintln!("[mossdl-ui] [LOGS] not cleared: the main window is closed");
            }
        });
    }

    fn cleared(&mut self, answer: Result<Value, String>, cx: &mut Context<Self>) {
        match answer {
            Ok(_) => {
                // What was read stays read: the engine's file still holds the old lines.
                self.lines.clear();
                self.unfolded = None;
                self.pick(cx);
            }
            Err(error) => self.say(error, cx),
        }
    }

    pub(crate) fn subsystems(&self) -> Vec<String> {
        let names: std::collections::BTreeSet<_> = self.lines.iter().map(|line| line.subsystem.clone()).filter(|name| !name.is_empty()).collect();
        names.into_iter().collect()
    }

    pub(crate) fn count(&self, level: Option<Level>) -> usize {
        self.lines.iter().filter(|line| level.is_none_or(|level| line.level == level)).count()
    }
}
