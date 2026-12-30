//! What the Captchas page knows and the requests it makes. Shapes as in `src/api.ts`.

use std::cell::Cell;
use std::collections::{HashMap, HashSet};
use std::rc::Rc;
use std::sync::Arc;
use std::time::{Duration, Instant};

use base64::Engine as _;
use gpui_kit::component::input::{InputEvent, InputState};
use gpui_kit::*;
use serde_json::{json, Value};

use crate::activity_view::is_web;
use crate::i18n::{fill, t};
use crate::shell_view::MossdlAppView;

/// Outcomes of old captchas can change without a new one arriving.
const HISTORY_REFRESH: Duration = Duration::from_secs(60);

#[derive(Default)]
pub(crate) struct CaptchasUi {
    pub tab: &'static str,
    pub filter: &'static str,
    pub sort: Option<(&'static str, bool)>,
    /// The last good answer by engine method, and why the last try failed.
    pub answers: HashMap<&'static str, Value>,
    pub failed: HashMap<&'static str, String>,
    pub error: Option<String>,
    /// The captcha an answer is on its way for.
    pub busy: Option<String>,
    pub inputs: HashMap<String, Entity<InputState>>,
    pub resolving: bool,
    pub resolve_error: Option<String>,
    pub balances: HashMap<String, String>,
    pub scroll: ScrollHandle,
    pub picture_bounds: Rc<Cell<Bounds<Pixels>>>,
    pictures: HashMap<u64, Option<Arc<Image>>>,
    auto_opened: HashSet<String>,
    asked: HashSet<&'static str>,
    waiting_key: String,
    history_at: Option<Instant>,
    pub installing: bool,
    pub polled_at: Option<Instant>,
    /// The address box was filled from the engine once; later text is the user's.
    pub flare_filled: bool,
}

pub(crate) fn text_of<'a>(value: &'a Value, key: &str) -> Option<&'a str> {
    value[key].as_str().filter(|s| !s.is_empty())
}

pub(crate) fn is_click_picture(c: &Value) -> bool {
    c["captcha_type"] == "positional_click" && text_of(&c["params"], "image_data").is_some()
}

pub(crate) fn vendor_of(kind: &str) -> &'static str {
    match kind.to_lowercase().as_str() {
        "turnstile" | "browser_session" => "cloudflare",
        k if k.starts_with("recaptcha") => "google",
        k if k.starts_with("hcaptcha") => "hcaptcha",
        _ => "image",
    }
}

pub(crate) fn seconds_left(c: &Value, now: f64) -> String {
    let left = c["expires_at"].as_f64().filter(|at| *at > 0.0).map(|at| at - now).or(c["time_remaining"].as_f64());
    left.map_or("—".into(), |s| format!("{:.0}s", s.max(0.0)))
}

/// The engine's own state in words; the engine decides it, this only names it.
pub(crate) fn state_words(c: &Value) -> String {
    let lifecycle = &c["lifecycle"];
    let Some(state) = text_of(lifecycle, "state") else {
        return text_of(c, "task_id")
            .map_or(t("routesExt.notTiedToDownload").into(), |id| fill("routesExt.downloadShortId", &[("id", &id.chars().take(8).collect::<String>())]));
    };
    let words = match state {
        "detected" => t("routesExt.captchaStateDetected"),
        "parked" => t("routesExt.captchaStateParked"),
        "routing" => t("routesExt.captchaStateRouting"),
        "solving" => t("routesExt.captchaStateSolving"),
        "manual_required" => t("routesExt.captchaStateManualRequired"),
        "verifying" => t("routesExt.captchaStateVerifying"),
        "rejected" => t("routesExt.captchaStateRejected"),
        other => other,
    };
    let reason = text_of(lifecycle, "reason").map(|r| format!(": {r}")).unwrap_or_default();
    let attempt = lifecycle["generation"].as_u64().filter(|n| *n > 1).map(|n| fill("routesExt.attemptSuffix", &[("count", &n.to_string())])).unwrap_or_default();
    format!("{words}{reason}{attempt}")
}

fn refusal(outcome: &str) -> Option<&'static str> {
    Some(match outcome {
        "stale" => t("native.capStale"),
        "duplicate" => t("native.capDuplicate"),
        "closed" => t("native.capClosed"),
        "unknown_challenge" => t("native.capUnknown"),
        "text_required" => t("native.capTypeIt"),
        _ => return None,
    })
}

/// An answer can arrive and still be a "no".
fn accepted(answer: Value, fallback: &str) -> Result<Value, String> {
    match answer["outcome"].as_str().and_then(refusal) {
        Some(reason) => Err(reason.into()),
        None if answer["success"] == false => Err(fallback.into()),
        None => Ok(answer),
    }
}

pub(crate) fn decode_picture(data: &str) -> Option<Arc<Image>> {
    let (head, body) = data.strip_prefix("data:").and_then(|rest| rest.split_once(',')).unwrap_or(("", data));
    let bytes = base64::engine::general_purpose::STANDARD.decode(body.trim()).ok()?;
    let format = match &bytes[..] {
        [0x89, b'P', ..] => ImageFormat::Png,
        [0xff, 0xd8, ..] => ImageFormat::Jpeg,
        [b'G', b'I', b'F', ..] => ImageFormat::Gif,
        [b'R', b'I', b'F', b'F', ..] => ImageFormat::Webp,
        [b'B', b'M', ..] => ImageFormat::Bmp,
        _ if head.contains("svg") => ImageFormat::Svg,
        _ => return None,
    };
    Some(Arc::new(Image::from_bytes(format, bytes)))
}

impl MossdlAppView {
    pub(crate) fn waiting_captchas(&self) -> &[Value] {
        let list = if self.live.connected() { self.live.section("captcha_pending") } else { &self.live.section("captchas")["captcha_pending"] };
        list.as_array().map_or(&[], Vec::as_slice)
    }

    pub(crate) fn sync_captchas(&mut self, opened: bool, cx: &mut Context<Self>) {
        let waiting = self.waiting_captchas();
        let key = waiting.iter().map(|c| format!("{}:{},", c["id"], c["status"])).collect::<String>();
        let ids: HashSet<String> = waiting.iter().filter_map(|c| Some(c["id"].as_str()?.to_string())).collect();
        let empty = waiting.is_empty();
        let ui = &mut self.pages_ui.captchas;
        ui.inputs.retain(|id, _| id.starts_with(':') || ids.contains(id));
        if ui.tab.is_empty() {
            ui.filter = "all";
            ui.tab = if empty { "history" } else { "waiting" };
        }
        if !self.live.connected() {
            if opened {
                let sample = self.live.section("captchas").clone();
                for method in ["captcha_history", "shortlink_history", "captcha_get_config", "clearcote_status", "camoufox_status", "flaresolverr_check_health"] {
                    if !sample[method].is_null() {
                        self.pages_ui.captchas.answers.insert(method, sample[method].clone());
                    }
                }
            }
            return;
        }
        let stale = ui.history_at.is_none_or(|at| at.elapsed() > HISTORY_REFRESH);
        let changed = std::mem::replace(&mut ui.waiting_key, key.clone()) != key;
        if opened {
            self.load_captcha_tab(cx);
        } else if self.pages_ui.captchas.tab == "history" && (changed || stale) {
            self.load_captcha_tab(cx);
        }
        self.poll_installs(cx);
    }

    pub(crate) fn show_captcha_tab(&mut self, tab: &'static str, cx: &mut Context<Self>) {
        self.pages_ui.captchas.tab = tab;
        self.pages_ui.captchas.scroll.set_offset(point(px(0.0), px(0.0)));
        if self.live.connected() {
            self.load_captcha_tab(cx);
        }
        cx.notify();
    }

    fn load_captcha_tab(&mut self, cx: &mut Context<Self>) {
        match self.pages_ui.captchas.tab {
            "history" => {
                self.pages_ui.captchas.history_at = Some(Instant::now());
                self.ask("captcha_history", json!({ "limit": 200 }), cx);
            }
            "shortlinks" => self.ask("shortlink_history", json!({ "limit": 30 }), cx),
            "solvers" => self.load_solvers(cx),
            _ => {}
        }
    }

    /// Ask the engine and keep the answer for drawing. One request per method at a time.
    pub(crate) fn ask(&mut self, method: &'static str, params: Value, cx: &mut Context<Self>) {
        if !self.pages_ui.captchas.asked.insert(method) {
            return;
        }
        self.call(method, params, cx, move |this, answer, _| {
            let ui = &mut this.pages_ui.captchas;
            ui.asked.remove(method);
            match answer {
                Ok(value) => {
                    ui.failed.remove(method);
                    ui.answers.insert(method, value);
                }
                Err(error) => {
                    ui.failed.insert(method, error);
                }
            }
        });
    }

    pub(crate) fn captcha_picture(&mut self, c: &Value) -> Option<Arc<Image>> {
        use std::hash::{DefaultHasher, Hash, Hasher};
        let data = text_of(&c["params"], "image_data")?;
        let mut hash = DefaultHasher::new();
        data.hash(&mut hash);
        let pictures = &mut self.pages_ui.captchas.pictures;
        if pictures.len() > 20 {
            pictures.clear();
        }
        pictures.entry(hash.finish()).or_insert_with(|| decode_picture(data)).clone()
    }

    /// A text box kept by `key`; Enter runs `enter`. Keys starting with ":" are not captcha ids.
    pub(crate) fn kept_input(
        &mut self,
        key: &str,
        placeholder: &str,
        secret: bool,
        window: &mut Window,
        cx: &mut Context<Self>,
        enter: impl Fn(&mut Self, &mut Context<Self>) + 'static,
    ) -> Entity<InputState> {
        if let Some(input) = self.pages_ui.captchas.inputs.get(key) {
            return input.clone();
        }
        let placeholder = SharedString::from(placeholder.to_string());
        let input = cx.new(|cx| InputState::new(window, cx).placeholder(placeholder).masked(secret));
        cx.subscribe(&input, move |this, _, event: &InputEvent, cx| match event {
            InputEvent::PressEnter { .. } => enter(this, cx),
            InputEvent::Change => cx.notify(),
            _ => {}
        })
        .detach();
        self.pages_ui.captchas.inputs.insert(key.into(), input.clone());
        input
    }

    pub(crate) fn typed(&self, key: &str, cx: &App) -> String {
        self.pages_ui.captchas.inputs.get(key).map(|i| i.read(cx).value().trim().to_string()).unwrap_or_default()
    }

    pub(crate) fn captcha_answer_box(&mut self, c: &Value, window: &mut Window, cx: &mut Context<Self>) -> Entity<InputState> {
        let id = c["id"].as_str().unwrap_or_default().to_string();
        let image = c["captcha_type"] == "image_text";
        let hint = if image { t("routesExt.charactersInImagePlaceholder") } else { t("routesExt.pasteTokenOrLinkPlaceholder") };
        let key = id.clone();
        self.kept_input(&key, hint, false, window, cx, move |this, cx| {
            // The attempt can have changed since the box was made.
            let current = this.waiting_captchas().iter().find(|c| c["id"] == id.as_str()).cloned();
            if let Some(c) = current.filter(|c| c["lifecycle"]["next_action"] != "wait") {
                this.captcha_action("submit", &c, cx);
            }
        })
    }

    pub(crate) fn captcha_action(&mut self, what: &str, c: &Value, cx: &mut Context<Self>) {
        let generation = &c["lifecycle"]["generation"];
        let mut params = json!({ "challenge_id": c["id"] });
        if !generation.is_null() {
            params["generation"] = generation.clone();
        }
        let (method, fallback) = match what {
            "submit" => {
                let typed = self.typed(c["id"].as_str().unwrap_or_default(), cx);
                if typed.is_empty() {
                    return;
                }
                params["solution"] = if c["captcha_type"] == "image_text" {
                    json!({ "text": typed })
                } else if is_web(&typed.to_lowercase()) {
                    json!({ "link": typed, "token": typed, "direct": typed })
                } else {
                    json!({ "token": typed })
                };
                ("captcha_solve", t("routesExt.couldNotSubmitAnswer"))
            }
            // No answer in it: the engine then starts its own solver.
            "auto" => {
                params["solution"] = json!({});
                ("captcha_solve", t("routesExt.couldNotStartSolver"))
            }
            "browser" => ("captcha_handoff_open", t("routesExt.couldNotOpenBrowser")),
            "helper" => {
                if let Some(url) = text_of(c, "loopback_url").filter(|url| is_web(url)) {
                    crate::opener::browse(url, cx);
                }
                return;
            }
            _ => {
                params["scope"] = json!("single");
                ("captcha_skip", t("routesExt.couldNotSkip"))
            }
        };
        self.send_captcha(method, params, fallback, cx);
    }

    pub(crate) fn send_captcha(&mut self, method: &'static str, params: Value, fallback: &'static str, cx: &mut Context<Self>) {
        let ui = &mut self.pages_ui.captchas;
        if ui.busy.is_some() {
            return;
        }
        let id = params["challenge_id"].as_str().unwrap_or_default().to_string();
        ui.busy = Some(id.clone());
        ui.error = None;
        let answered = params["solution"].as_object().is_some_and(|s| !s.is_empty());
        self.call(method, params, cx, move |this, answer, cx| {
            this.pages_ui.captchas.busy = None;
            let result = match (method, answer) {
                (_, Err(error)) => Err(error),
                ("captcha_handoff_open", Ok(answer)) => handoff_page(&answer).map(|url| crate::opener::browse(&url, cx)),
                (_, Ok(answer)) => accepted(answer, fallback).map(|_| ()),
            };
            match result {
                Ok(()) if answered => {
                    this.pages_ui.captchas.inputs.remove(&id);
                }
                Ok(()) => {}
                Err(error) => this.pages_ui.captchas.error = Some(error),
            }
            this.refresh(cx);
        });
        cx.notify();
    }

    /// Open new captchas in the browser when "Open in browser" is on, each one once.
    pub(crate) fn open_new_captchas(&mut self, cx: &mut Context<Self>) {
        if self.model.settings.get_bool("captcha", "captchaAutoOpenManual") != Some(true) {
            return;
        }
        let waiting = self.live.section("captcha_pending").as_array().cloned().unwrap_or_default();
        let opened = &mut self.pages_ui.captchas.auto_opened;
        opened.retain(|id| waiting.iter().any(|c| c["id"] == id.as_str()));
        for c in &waiting {
            let page = text_of(&c["params"], "page_url").or(text_of(&c["params"], "url"));
            let helper = text_of(c, "loopback_url");
            // Cloudflare only draws its check on the site's own address.
            let url = if c["captcha_type"] == "turnstile" { page.or(helper) } else { helper.or(page) };
            let (Some(id), Some(url)) = (c["id"].as_str(), url.filter(|url| is_web(url))) else { continue };
            if opened.insert(id.into()) {
                crate::opener::browse(url, cx);
            }
        }
    }
}

fn handoff_page(answer: &Value) -> Result<String, String> {
    let detail = answer["detail"].as_str().unwrap_or(t("native.unknownReason"));
    match (answer["outcome"].as_str(), text_of(answer, "url").filter(|url| is_web(url))) {
        (Some("opened"), Some(url)) => Ok(url.into()),
        (Some("unavailable"), _) => Err(fill("native.cantOpenInBrowser", &[("detail", detail)])),
        _ => Err(refusal(detail).map_or_else(|| fill("native.refused", &[("detail", detail)]), Into::into)),
    }
}
