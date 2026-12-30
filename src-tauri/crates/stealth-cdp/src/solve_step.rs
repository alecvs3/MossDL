//! The decisions of a solve, kept apart from the browser so that they can be tested: when a control may be pressed,
//! what counts as the same press, and when a page has nothing more to give.

use std::collections::HashMap;
use std::time::{Duration, Instant};

use serde::Deserialize;

use crate::timer::Timer;

#[derive(Debug, Clone, Default, Deserialize)]
#[serde(default)]
pub(crate) struct Control {
    pub index: usize,
    pub rank: u32,
    pub tag: String,
    pub id: String,
    pub text: String,
    pub visible: bool,
    pub disabled: bool,
    pub href: String,
}

impl Control {
    /// The button without its address, which some hosts fill in once it was pressed.
    pub fn name(&self) -> String {
        format!("{}|{}|{}", self.tag, self.id, self.text.to_lowercase())
    }

    pub fn key(&self) -> String {
        format!("{}|{}", self.name(), self.href)
    }
}

#[derive(Debug, Clone, Deserialize)]
pub(crate) struct DomTimer {
    pub seconds: u64,
    pub source: String,
}

/// What `page_state.js` answers.
#[derive(Debug, Clone, Default, Deserialize)]
#[serde(default)]
pub(crate) struct PageState {
    pub ready: String,
    pub title: String,
    pub url: String,
    pub token: Option<String>,
    pub widget: bool,
    pub busy: bool,
    pub other_captcha: Option<String>,
    pub timer: Option<DomTimer>,
    pub link: Option<String>,
    pub site_wait: u64,
    pub controls: Vec<Control>,
    pub text: String,
    pub sig: String,
}

pub(crate) fn is_interstitial(title: &str) -> bool {
    let low = title.trim().to_lowercase();
    // The error page's title "host | 521: Web server is down" is no check; "Attention Required!" is a refusal.
    ["just a moment", "checking your browser", "client challenge", "ddos-guard"].iter().any(|m| low.contains(m)) || low == "cloudflare"
}

/// A countdown, followed by our own clock: a page's display may stop, or be drawn once.
#[derive(Debug, Clone)]
pub(crate) struct Countdown {
    pub initial: u64,
    pub source: String,
    pub strong: bool,
    started: Instant,
    shown: u64,
}

impl Countdown {
    pub fn new(seconds: u64, source: impl Into<String>, strong: bool, now: Instant) -> Self {
        Self { initial: seconds, source: source.into(), strong, started: now, shown: seconds }
    }

    pub fn from_timer(timer: Timer, now: Instant) -> Self {
        Self::new(timer.seconds, timer.source, timer.strong, now)
    }

    pub fn observe(&mut self, shown: u64) {
        self.shown = shown;
    }

    pub fn remaining(&self, now: Instant) -> u64 {
        let elapsed = now.saturating_duration_since(self.started);
        // Rounded up: pressing in a countdown's last second is refused by hosts that check.
        let own = Duration::from_secs(self.initial).saturating_sub(elapsed).as_millis().div_ceil(1000) as u64;
        own.min(self.shown)
    }
}

/// May the next control be pressed? A check's answer and a countdown both have to be there first.
pub(crate) fn may_press(state: &PageState, countdown: Option<u64>, countdown_strong: bool, control: &Control) -> Result<(), &'static str> {
    if is_interstitial(&state.title) {
        return Err("browser check");
    }
    if state.widget && state.token.is_none() {
        return Err("check not answered");
    }
    if state.other_captcha.is_some() {
        return Err("another captcha");
    }
    if !control.visible {
        return Err("hidden");
    }
    if control.disabled {
        return Err("switched off");
    }
    // A number in a script says little when the button itself is switched on.
    if countdown.is_some_and(|s| s > 0) && countdown_strong {
        return Err("countdown");
    }
    Ok(())
}

pub(crate) const MAX_PRESSES: u32 = 12;
const PRESSES_PER_CONTROL: u32 = 4;
/// After this long without an effect a press is repeated: scripts that were not ready yet, or an advert, took it.
const REPEAT_AFTER: Duration = Duration::from_millis(3000);

#[derive(Debug, Clone)]
struct Pressed {
    times: u32,
    at: Instant,
    /// The page did something, so pressing again could start over.
    worked: bool,
}

/// What was pressed on the current document.
#[derive(Default)]
pub(crate) struct Presses {
    document: u32,
    made: HashMap<String, Pressed>,
    last: Option<String>,
    pub total: u32,
}

impl Presses {
    /// A new document forgets the presses of the one before.
    pub fn on_document(&mut self, document: u32) {
        if self.document != document {
            self.document = document;
            self.made.clear();
            self.last = None;
        }
    }

    pub fn made(&mut self, key: String, now: Instant) {
        let entry = self.made.entry(key.clone()).or_insert(Pressed { times: 0, at: now, worked: false });
        (entry.times, entry.at) = (entry.times + 1, now);
        self.last = Some(key);
        self.total += 1;
    }

    pub fn last_worked(&mut self) {
        if let Some(entry) = self.last.as_ref().and_then(|k| self.made.get_mut(k)) {
            entry.worked = true;
        }
    }

    /// Give every control of this page another try.
    pub fn forget(&mut self) {
        self.made.clear();
        self.last = None;
    }

    /// An advert opened instead: the same control may be pressed again at once.
    pub fn last_was_advert(&mut self, now: Instant) {
        if let Some(entry) = self.last.as_ref().and_then(|k| self.made.get_mut(k)) {
            entry.at = now.checked_sub(REPEAT_AFTER).unwrap_or(now);
        }
    }

    pub fn allows(&self, key: &str, now: Instant) -> bool {
        self.total < MAX_PRESSES
            && self.made.get(key).is_none_or(|p| !p.worked && p.times < PRESSES_PER_CONTROL && now.saturating_duration_since(p.at) >= REPEAT_AFTER)
    }

    /// Whether this button was pressed on this document when it led somewhere else, or nowhere.
    pub fn changed(&self, control: &Control) -> bool {
        !self.made.contains_key(&control.key()) && self.made.keys().any(|k| k.starts_with(&format!("{}|", control.name())))
    }

    /// A press whose effect is still awaited.
    pub fn waiting(&self, now: Instant) -> bool {
        self.last.as_ref().and_then(|k| self.made.get(k)).is_some_and(|p| now.saturating_duration_since(p.at) < REPEAT_AFTER)
    }
}
