//! A stream the browser captured often comes in several qualities. This window asks the engine which,
//! and adds the chosen one; the engine joins video and sound. Same rules as MediaCaptureOverlay.tsx.

use std::sync::Arc;

use gpui_kit::*;
use serde_json::{json, Value};

use crate::dialog::{dlg, notice, spinner, Tone};
use crate::explore_node::*;
use crate::explore_parts::press;
use crate::i18n::{fill, t};
use crate::shell_view::MossdlAppView;
use crate::test_hook::ObserveExt as _;
use crate::theme::UiPalette;
use crate::widgets::{button, ButtonKind};

pub struct StreamUi {
    name: String,
    candidate: Arc<Candidate>,
    batch: String,
    /// The qualities to choose from, best first: address, name and bits per second.
    choices: Vec<(String, String, u64)>,
    chosen: usize,
    busy: bool,
    error: Option<String>,
}

/// Sound or video that may consist of several streams.
pub fn is_stream(n: &Node) -> bool {
    const ENDS: [&str; 9] = [".m3u8", ".mpd", ".mp4", ".webm", ".m4a", ".mp3", ".aac", ".ts", ".m4s"];
    let Origin::Capture { candidate, .. } = &n.origin else { return false };
    let mime = candidate.mime.to_lowercase();
    let path = candidate.url.split('?').next().unwrap_or_default().to_lowercase();
    mime.starts_with("audio/") || mime.starts_with("video/") || ENDS.iter().any(|end| path.ends_with(end))
}

fn choices(plan: &Value, url: &str) -> Vec<(String, String, u64)> {
    let address = |v: &Value| v["url"].as_str().or(v["manifest_url"].as_str()).filter(|url| !url.is_empty()).map(str::to_string);
    let speed = |v: &Value| v["bandwidth"].as_u64().or_else(|| v["bandwidth"].as_str().and_then(|text| text.parse().ok())).unwrap_or(0);
    let shape = |v: &Value| {
        let text = |key: &str| v[key].as_str().map(str::to_string);
        text("RESOLUTION").or_else(|| text("resolution")).or_else(|| v["height"].as_u64().map(|h| format!("{h}p")).or_else(|| text("height").map(|h| format!("{h}p"))))
    };
    let best = &plan["selected_variant"];
    let first = address(best).unwrap_or_else(|| url.to_string());
    let mut found = vec![(first.clone(), shape(best).unwrap_or_default(), speed(best))];
    for variant in plan["variants"].as_array().into_iter().flatten() {
        let Some(url) = address(variant).filter(|url| found.iter().all(|(known, _, _)| known != url)) else { continue };
        let name = shape(variant).unwrap_or_else(|| fill("exploreExt.mediaAlternative", &[("index", &found.len().to_string())]));
        found.push((url, name, speed(variant)));
    }
    found[1..].sort_by_key(|(_, _, speed)| std::cmp::Reverse(*speed));
    found
}

impl MossdlAppView {
    pub(crate) fn choose_stream(&mut self, n: &Arc<Node>, cx: &mut Context<Self>) {
        let Origin::Capture { batch, candidate, .. } = &n.origin else { return };
        let ui = StreamUi { name: n.label.clone(), candidate: candidate.clone(), batch: batch.clone(), choices: vec![], chosen: 0, busy: true, error: None };
        let asked = candidate.clone();
        self.explore_ui.stream = Some(ui);
        self.call("media_plan", json!({ "url": candidate.url }), cx, move |this, answer, _| {
            let Some(ui) = this.explore_ui.stream.as_mut().filter(|ui| Arc::ptr_eq(&ui.candidate, &asked)) else { return };
            ui.busy = false;
            match answer {
                Ok(plan) if plan["encrypted"] == true => ui.error = Some(t("exploreExt.mediaDrmUnsupported").into()),
                Ok(plan) => ui.choices = choices(&plan, &asked.url),
                Err(error) => {
                    let locked = ["drm", "encrypt", "unsupported"].iter().any(|word| error.to_lowercase().contains(word));
                    ui.error = Some(if locked { t("exploreExt.mediaDrmUnsupported").into() } else { error });
                }
            }
        });
        cx.notify();
    }

    fn add_stream(&mut self, cx: &mut Context<Self>) {
        let batches: Vec<Batch> = self.explore_ui.facts.batches.clone();
        let Some(ui) = self.explore_ui.stream.as_mut().filter(|ui| !ui.busy) else { return };
        let Some((url, _, _)) = ui.choices.get(ui.chosen).cloned() else { return };
        ui.busy = true;
        let (candidate, name) = (ui.candidate.clone(), ui.name.clone());
        let batch = batches.into_iter().find(|b| b.batch_id == ui.batch).unwrap_or_default();
        let asked = candidate.clone();
        self.work(
            cx,
            move |engine| {
                let folder = engine.request("get_download_directory", json!({}))?;
                let headers = if candidate.headers.is_object() { candidate.headers.clone() } else { json!({}) };
                let referrer = Some(&candidate.referrer).filter(|r| !r.is_empty());
                let task = engine.request("browser_import", json!({
                    "url": url, "destination": folder["path"], "display_name": name, "headers": headers, "referrer": referrer, "queue_id": "default",
                    "page_context": { "page_url": batch.page_url, "page_origin": batch.page_origin, "session_ref": batch.session_ref },
                }))?;
                if task["duplicate"].as_bool() == Some(true) || task["duplicate"].is_object() {
                    return Ok(fill("shellExt.dupAlready", &[("name", &name)]));
                }
                engine.request("download_task", json!({ "id": task["id"] }))?;
                Ok(t("exploreExt.exploreStreamAddedToast").to_string())
            },
            move |this, answer, cx| {
                match answer {
                    Ok(said) => {
                        if this.explore_ui.stream.as_ref().is_some_and(|ui| Arc::ptr_eq(&ui.candidate, &asked)) {
                            this.explore_ui.stream = None;
                        }
                        this.push_toast(said);
                    }
                    Err(error) => match this.explore_ui.stream.as_mut().filter(|ui| Arc::ptr_eq(&ui.candidate, &asked)) {
                        Some(ui) => (ui.busy, ui.error) = (false, Some(error)),
                        None => this.push_toast(error),
                    },
                }
                this.refresh(cx);
            },
        );
        cx.notify();
    }

    /// Returns whether the window used the key.
    pub(crate) fn stream_key(&mut self, key: &str, cx: &mut Context<Self>) -> bool {
        let Some(ui) = self.explore_ui.stream.as_mut() else { return false };
        match key {
            "escape" => self.explore_ui.stream = None,
            "down" => ui.chosen = (ui.chosen + 1).min(ui.choices.len().saturating_sub(1)),
            "up" => ui.chosen = ui.chosen.saturating_sub(1),
            "enter" => self.add_stream(cx),
            _ => {}
        }
        true
    }

    pub(crate) fn render_stream_window(&self, p: UiPalette, cx: &mut Context<Self>) -> Option<impl IntoElement> {
        let ui = self.explore_ui.stream.as_ref()?;
        let rows = ui.choices.iter().enumerate().map(|(n, (_, name, speed))| {
            let on = ui.chosen == n;
            let best = (n == 0).then(|| t("exploreExt.mediaRecommendedLower").to_string());
            let name = if name.is_empty() { t("exploreExt.mediaSourceFallback").to_string() } else { name.clone() };
            let rate = (*speed > 0).then(|| if *speed >= 1_000_000 { format!("{:.1} Mbit/s", *speed as f64 / 1e6) } else { format!("{} kbit/s", speed / 1000) });
            let about = [best, rate].into_iter().flatten().collect::<Vec<_>>().join(" · ");
            press(format!("stream-{n}"), Role::RadioButton, name.clone())
                .aria_selected(on)
                .cursor_pointer()
                .px(dlg(10.0))
                .py(dlg(7.0))
                .rounded(px(5.0))
                .border_1()
                .border_color(if on { p.accent_line } else { p.border_subtle })
                .bg(if on { p.accent_soft } else { p.bg_surface })
                .flex()
                .items_center()
                .gap(dlg(8.0))
                .child(div().flex_1().min_w_0().truncate().text_color(p.fg_primary).child(name))
                .child(div().flex_none().text_size(dlg(10.5)).text_color(p.fg_muted).child(about))
                .on_click(cx.listener(move |this, _, _, cx| {
                    if let Some(ui) = &mut this.explore_ui.stream {
                        ui.chosen = n;
                    }
                    cx.notify();
                }))
        });
        let waiting = (ui.busy && ui.choices.is_empty()).then(|| {
            div().flex().items_center().gap(dlg(8.0)).child(spinner("stream-asking", 13.0, p.fg_muted)).child(t("exploreExt.mediaInspecting"))
        });
        let foot = div()
            .flex()
            .justify_end()
            .gap(dlg(8.0))
            .child(button("stream-close", t("common.close"), None, ButtonKind::Secondary, true, p).on_click(cx.listener(|this, _, _, cx| {
                this.explore_ui.stream = None;
                cx.notify();
            })))
            .child(button("stream-add", t("exploreExt.mediaAddSelected"), None, ButtonKind::Primary, !ui.busy && !ui.choices.is_empty(), p).on_click(cx.listener(|this, _, _, cx| this.add_stream(cx))));
        let panel = div()
            .id("stream-window")
            .observe()
            .debug_selector(|| "stream-window".into())
            .role(Role::Dialog)
            .aria_label(t("exploreExt.mediaCaptureOptionsAria"))
            .w(dlg(420.0))
            .max_w(relative(0.95))
            .p(dlg(16.0))
            .rounded(px(9.0))
            .bg(p.bg_modal)
            .border_1()
            .border_color(p.border_strong)
            .shadow_xl()
            .flex()
            .flex_col()
            .gap(dlg(9.0))
            .text_size(dlg(11.5))
            .text_color(p.fg_secondary)
            .child(div().text_size(dlg(13.5)).font_weight(FontWeight::SEMIBOLD).text_color(p.fg_primary).child(t("exploreExt.mediaChooseVariant")))
            .child(div().truncate().text_color(p.fg_muted).child(ui.name.clone()))
            .children(waiting)
            .children(rows)
            .children(ui.error.clone().map(|error| notice("stream-error", Tone::Error, error, p)))
            .child(foot);
        Some(deferred(div().absolute().inset_0().occlude().bg(p.bg_backdrop).flex().items_center().justify_center().child(panel)).with_priority(5))
    }
}

#[cfg(test)]
mod tests {
    use serde_json::json;

    use super::choices;

    #[test]
    fn the_best_quality_comes_first_and_only_once() {
        let of = |url: &str, size: &str, bandwidth: u64| json!({ "url": url, "RESOLUTION": size, "bandwidth": bandwidth });
        let plan = json!({ "selected_variant": of("h", "1920x1080", 5_000_000), "variants": [of("l", "640x360", 800_000), of("m", "1280x720", 2_000_000), of("h", "1920x1080", 5_000_000)] });
        let found: Vec<String> = choices(&plan, "x").into_iter().map(|(url, _, _)| url).collect();
        assert_eq!(found, ["h", "m", "l"]);
        assert_eq!(choices(&json!({ "variants": [] }), "x"), [("x".to_string(), String::new(), 0)]);
    }
}
