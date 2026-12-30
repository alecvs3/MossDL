//! What the video choices of the Add window ask the engine for, and saving them as the default.

use std::time::{Duration, Instant};

use gpui_kit::*;
use serde_json::{json, Map, Value};

use crate::i18n::t;
use crate::add_actions::ADD_DIALOG;
use crate::add_state::Found;
use crate::captchas_data::decode_picture;
use crate::live::EngineApi;
use crate::media_state::{Inspection, Looked, Preview};
use crate::shell_view::MossdlAppView;

const ASK_AGAIN: Duration = Duration::from_millis(150);
/// The engine gives up on a site sooner than this.
const LONGEST: Duration = Duration::from_secs(15);

/// Runs off the UI thread until the engine has looked at the video.
fn inspect(engine: &dyn EngineApi, url: &str, options: Value) -> Result<Inspection, String> {
    let started = engine.request("media_inspect_start", json!({ "url": url, "media_options": options }))?;
    let job = started["job_id"].as_str().ok_or(t("native.mediaNoStart"))?.to_string();
    let until = Instant::now() + LONGEST;
    while Instant::now() < until {
        let answer = engine.request("media_inspect_poll", json!({ "job_id": job }))?;
        match answer["status"].as_str() {
            Some("done") if answer["result"].is_object() => return Ok(Inspection::read(&answer["result"])),
            Some("running") => std::thread::sleep(ASK_AGAIN),
            _ => return Err(answer["error"].as_str().unwrap_or(t("native.mediaNoFormats")).to_string()),
        }
    }
    Err(t("native.mediaTooLong").into())
}

fn read_preview(answer: &Value) -> Option<Preview> {
    let text = |key: &str| answer[key].as_str().unwrap_or_default().trim().to_string();
    let preview = Preview {
        title: text("title"),
        author: text("author"),
        site: text("provider_name"),
        about: text("description"),
        seconds: answer["duration"].as_f64(),
        picture: answer["thumbnail_data_url"].as_str().and_then(decode_picture),
    };
    (!preview.title.is_empty() || preview.picture.is_some()).then_some(preview)
}

impl MossdlAppView {
    /// The saved media settings with the changes made in this window.
    pub(crate) fn media_options(&self) -> Value {
        const KEYS: [&str; 12] = [
            "mediaMode", "mediaMaxResolution", "mediaContainer", "mediaAudioFormat", "mediaAudioBitrate", "mediaSubtitles",
            "mediaSubtitleLang", "mediaEmbedMetadata", "mediaSkipSponsors", "mediaPlaylist", "mediaFfmpegPath", "mediaCookiesBrowser",
        ];
        let saved = KEYS.iter().filter_map(|key| Some((key.to_string(), self.model.settings.get("media", key)?.clone())));
        let mut options = Map::from_iter(saved);
        options.extend(self.add_ui.media.changed.clone());
        Value::Object(options)
    }

    pub(crate) fn change_media(&mut self, key: &str, value: Value, cx: &mut Context<Self>) {
        let ui = &mut self.add_ui;
        ui.media.changed.insert(key.into(), value);
        // A site with nothing but audio has no mode to choose; its format says it.
        if key == "mediaAudioFormat" && ui.only_audio() {
            ui.media.changed.insert("mediaMode".into(), json!("audio_only"));
        }
        cx.notify();
    }

    /// Looks at a video link once. The quick preview and the full inspection arrive in any order.
    pub(crate) fn look_at_media(&mut self, found: &Found, handle: AnyWindowHandle, cx: &mut Context<Self>) {
        if self.add_ui.media.looked.as_ref().is_some_and(|looked| looked.url == found.url) {
            return;
        }
        self.add_ui.media.looked = Some(Looked { url: found.url.clone(), previewing: true, inspecting: true, ..Looked::default() });
        self.load_media(cx);
        let (run, options, url) = (self.add_ui.run, self.media_options(), found.url.clone());
        self.call("media_preview", json!({ "url": url }), cx, move |this, answer, cx| {
            let Some(looked) = this.add_ui.media.looked.as_mut().filter(|_| this.add_ui.run == run) else { return };
            looked.previewing = false;
            match answer {
                Ok(answer) => looked.preview = read_preview(&answer),
                // Many sites have no preview. The inspection fills the card then, and says so if it fails too.
                Err(error) => eprintln!("[mossdl-ui] no video preview: {error}"),
            }
            let title = looked.preview.as_ref().map(|preview| preview.title.clone()).unwrap_or_default();
            this.offer_title(title, handle, cx);
        });
        self.work(cx, move |engine| inspect(engine, &url, options), move |this, answer, cx| {
            let Some(looked) = this.add_ui.media.looked.as_mut().filter(|_| this.add_ui.run == run) else { return };
            looked.inspecting = false;
            match answer {
                Ok(found) => {
                    let title = found.title.clone();
                    this.add_ui.tree = found.tree().map(Ok);
                    looked.inspection = Some(found);
                    this.offer_title(title, handle, cx);
                }
                Err(error) => looked.error = Some(error),
            }
        });
    }

    /// The video's title goes in the name box unless a name was typed there.
    fn offer_title(&mut self, title: String, handle: AnyWindowHandle, cx: &mut Context<Self>) {
        let run = self.add_ui.run;
        if title.is_empty() {
            return;
        }
        self.with_window(handle, cx, move |this, window, cx| {
            let Some(inputs) = this.add_ui.inputs.as_ref().filter(|_| this.add_ui.run == run) else { return };
            let now = inputs.name.read(cx).value();
            if now.is_empty() || *now == this.add_ui.offered_name {
                inputs.name.update(cx, |state, cx| state.set_value(title.clone(), window, cx));
                this.add_ui.offered_name = title;
            }
        });
    }

    /// Called as the download is added.
    pub(crate) fn keep_media_choices(&mut self, cx: &mut Context<Self>) {
        let media = &self.add_ui.media;
        if media.save_as_default && !media.changed.is_empty() && self.add_ui.found().is_some_and(Found::is_media) {
            self.command("ui_settings_update", json!({ "settings": { "media": media.changed } }), "", cx);
        }
    }

    pub(crate) fn open_media_settings(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        self.close_modal(ADD_DIALOG);
        self.open_settings_tab("media", Some("mediaMode"), window, cx);
    }
}
