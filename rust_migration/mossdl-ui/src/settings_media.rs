//! FFmpeg, the extractors and archive support on the Media tab.

use std::time::{Duration, Instant};

use gpui_kit::*;
use serde_json::{json, Value};

use crate::i18n::{fill, t};
use crate::settings_controls::{frame, status, toggle};
use crate::shell_view::MossdlAppView;
use crate::theme::UiPalette;
use crate::widgets::{button, progress_track, ButtonKind};

const PROGRESS_EVERY: Duration = Duration::from_millis(600);
const SEVEN_ZIP: &str = "https://www.7-zip.org/download.html";

impl MossdlAppView {
    pub(crate) fn load_media(&mut self, cx: &mut Context<Self>) {
        let path = self.model.settings.get_str("media", "mediaFfmpegPath").unwrap_or_default().to_string();
        let params = if path.is_empty() { json!({}) } else { json!({ "ffmpeg_path": path }) };
        self.settings_ask("media_capabilities", params, cx);
        self.settings_ask("media_components", json!({ "action": "status" }), cx);
        self.settings_ask_as("rar_status", "media_components", json!({ "action": "rar_status" }), cx);
    }

    /// While something installs, ask for its progress; when it ends, look for the tools again.
    pub(crate) fn follow_media_install(&mut self, cx: &mut Context<Self>) {
        let running = self.settings_answer("media_components").is_some_and(|s| s["running"] == true);
        if !running {
            if std::mem::take(&mut self.settings_ui.media_running) {
                self.load_media(cx);
            }
            return;
        }
        self.settings_ui.media_running = true;
        if self.settings_ui.media_asked.is_none_or(|at| at.elapsed() >= PROGRESS_EVERY) {
            self.settings_ui.media_asked = Some(Instant::now());
            self.settings_ask("media_components", json!({ "action": "status" }), cx);
        }
    }

    pub(crate) fn media_action(&mut self, params: Value, cx: &mut Context<Self>) {
        self.call("media_components", params, cx, |this, answer, _| match answer {
            Ok(state) => {
                this.settings_ui.answers.insert("media_components", state);
            }
            Err(error) => this.push_toast(error),
        });
    }

    pub(crate) fn media_extras(&self, body: Div, ix: &mut usize, p: UiPalette, cx: &mut Context<Self>) -> Div {
        let tools = self.settings_answer("media_capabilities");
        let state = self.settings_answer("media_components");
        let running = state.is_some_and(|s| s["running"] == true);
        let ready = state.is_some() && !running;
        let mut body = body
            .children(self.settings_failure("media_capabilities", t("native.mediaToolsFail"), p))
            .children(self.settings_failure("media_components", t("native.componentsFail"), p));

        let found = tools.map(|t| t["ffmpeg_available"] == true);
        let about = match (found, tools.and_then(|t| t["ffmpeg_version"].as_str())) {
            (None, _) => t("common.checking").to_string(),
            (Some(true), version) => fill("settingsExt.mediaFfmpegDetected", &[("version", version.unwrap_or(t("settingsExt.mediaFfmpegReadyWord")))]),
            (Some(false), _) => t("settingsExt.mediaFfmpegMissingSub").to_string(),
        };
        let mut ffmpeg = frame(ix, "FFmpeg", about, p)
            .children(found.map(|ok| status(if ok { t("settingsExt.mediaStatusReady") } else { t("settingsExt.mediaStatusMissing") }, if ok { p.success } else { p.warning })));
        if found == Some(false) {
            ffmpeg = ffmpeg.child(
                button("ffmpeg-install", t("routesExt.install"), None, ButtonKind::Primary, ready, p).on_click(cx.listener(move |this, _, _, cx| {
                    if ready {
                        this.media_action(json!({ "action": "ffmpeg" }), cx);
                    }
                })),
            );
        }
        body = body.child(ffmpeg.child(
            button("ffmpeg-check", t("settingsExt.mediaCheckBtn"), None, ButtonKind::Secondary, true, p).on_click(cx.listener(|this, _, _, cx| this.load_media(cx))),
        ));

        let version = |name: &str| match tools {
            None => t("common.checking").to_string(),
            Some(t) => t[name].as_str().unwrap_or(crate::i18n::t("settingsExt.mediaStatusMissing")).to_string(),
        };
        let gallery = state.and_then(|s| s["gallery"].as_str()).map_or_else(|| "—".to_string(), str::to_string);
        body = body.child(
            frame(ix, t("native.siteExtractors"), format!("yt-dlp {} · gallery-dl {gallery}", version("ytdlp_version")), p).child(
                button("extractors-update", t("native.checkUpdates"), None, ButtonKind::Secondary, ready, p).on_click(cx.listener(move |this, _, _, cx| {
                    if ready {
                        this.media_action(json!({ "action": "update" }), cx);
                    }
                })),
            ),
        );
        if let Some(state) = state {
            let auto = state["auto"] == true;
            body = body.child(
                frame(ix, t("native.autoUpdateExtractors"), t("native.onceADay"), p).child(
                    toggle("sw-media-auto", t("native.autoUpdateExtractors"), auto, ready, p).on_click(cx.listener(move |this, _, _, cx| {
                        if ready {
                            this.media_action(json!({ "action": "auto", "enabled": !auto }), cx);
                        }
                    })),
                ),
            );
            body = body.children(install_report(state, running, p));
        }
        self.archive_support(body, ix, p, cx)
    }

    fn archive_support(&self, body: Div, ix: &mut usize, p: UiPalette, cx: &mut Context<Self>) -> Div {
        let body = body.children(self.settings_failure("rar_status", t("native.rarFail"), p));
        let Some(rar) = self.settings_answer("rar_status") else {
            return body;
        };
        let available = rar["available"] == true;
        let about = match (rar["builtin"] == true, available, rar["seven_zip_available"] == true) {
            (true, true, true) => t("native.rarBuiltin7z"),
            (true, true, false) => t("native.rarBuiltin"),
            (_, true, _) => "7-Zip",
            _ => t("native.rarNone"),
        };
        let mut row = frame(ix, t("native.archiveSupport"), about, p)
            .child(status(if available { t("settingsExt.mediaStatusReady") } else { t("settingsExt.mediaStatusMissing") }, if available { p.success } else { p.warning }));
        if rar["seven_zip_available"] != true {
            row = row.child(button("get-7zip", t("native.get7zip"), None, ButtonKind::Secondary, true, p).on_click(|_, _, cx| crate::opener::browse(SEVEN_ZIP, cx)));
        }
        body.child(row.child(
            button("rar-check", t("routesExt.recheck"), None, ButtonKind::Secondary, true, p).on_click(cx.listener(|this, _, _, cx| this.load_media(cx))),
        ))
    }
}

/// Progress, failure or restart notice of the last install, as the engine reports it.
pub fn install_report(state: &Value, running: bool, p: UiPalette) -> Option<Div> {
    let line = |text: String, ink: Rgba| div().py(rems(0.4)).text_size(rems(0.72)).text_color(ink).child(text);
    if running {
        let message = state["message"].as_str().filter(|m| !m.is_empty()).unwrap_or(t("routesExt.working")).to_string();
        let percent = state["percent"].as_f64().unwrap_or_default() as f32;
        return Some(
            line(format!("{message}… {percent:.0}%"), p.fg_secondary)
                .debug_selector(|| "media-progress".into())
                .flex()
                .items_center()
                .gap(rems(0.6))
                .child(progress_track("media-install", percent, 4.0, p.accent, p)),
        );
    }
    if let Some(error) = state["error"].as_str().filter(|e| !e.is_empty()) {
        return Some(line(error.to_string(), p.danger));
    }
    if state["restart"] == true {
        return Some(line(t("native.restartExtractors").into(), p.warning));
    }
    (state["action"] == "update").then(|| line(t("native.extractorsCurrent").into(), p.fg_secondary))
}
