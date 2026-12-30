//! The video card of the Add window: preview, playlist, and the choices for this download.

use gpui_kit::component::input::{Input, InputState};
use gpui_kit::prelude::FluentBuilder as _;
use gpui_kit::*;
use serde_json::{json, Value};

use crate::add_parts::{card, duration, tick_line};
use crate::add_state::Found;
use crate::add_view::add_field;
use crate::dialog::{dlg, spinner};
use crate::explore_parts::press;
use crate::explore_url::host_of;
use crate::form_parts::hint;
use crate::i18n::{fill, t};
use crate::icons::{ic, icon};
use crate::media_state::{has_bitrate, looks_like_playlist, summary, unavailable, Looked};
use crate::settings_catalog::{AUDIO_FORMATS, BITRATES, CONTAINERS, MODES, RESOLUTIONS};
use crate::settings_controls::select_box;
use crate::settings_media::install_report;
use crate::shell_view::MossdlAppView;
use crate::theme::UiPalette;
use crate::widgets::{button, menu_panel, menu_row, ButtonKind};

type Choices = &'static [(&'static str, &'static str)];

const SUBTITLES: Choices = &[("off", "Off"), ("embed", "Embed"), ("sidecar", "Separate file")];

/// A choice's words; codec and size names stay as they are.
fn choice_words(key: &str, value: &str, label: &str) -> String {
    let known = match (key, value) {
        ("mediaSubtitles", "off") => "shellExt.mediaSubtitlesOff",
        ("mediaSubtitles", "embed") => "shellExt.mediaSubtitlesEmbed",
        ("mediaSubtitles", "sidecar") => "shellExt.mediaSubtitlesSeparate",
        ("mediaContainer", "auto") => "shellExt.mediaContainerAuto",
        ("mediaContainer", "mp4") => "shellExt.mediaContainerMp4",
        ("mediaContainer", "mkv") => "shellExt.mediaContainerMkv",
        ("mediaAudioFormat", "best") => "shellExt.mediaAudioBest",
        ("mediaAudioFormat", "flac") => "shellExt.mediaAudioFlac",
        ("mediaMaxResolution", "best") => "settingsExt.mediaResBest",
        ("mediaMode", "video_audio") => "shellExt.mediaVideoAudio",
        ("mediaMode", "video_only") => "shellExt.mediaVideoOnly",
        ("mediaMode", "audio_only") => "shellExt.mediaAudioOnly",
        _ => return label.to_string(),
    };
    t(known).to_string()
}

fn choices_of(key: &str) -> Choices {
    match key {
        "mediaMaxResolution" => RESOLUTIONS,
        "mediaContainer" => CONTAINERS,
        "mediaAudioFormat" => AUDIO_FORMATS,
        "mediaAudioBitrate" => BITRATES,
        _ => SUBTITLES,
    }
}

/// What applies while the engine does not say otherwise.
fn chosen(options: &Value, key: &str) -> String {
    let fallback = match key {
        "mediaMaxResolution" | "mediaAudioFormat" => "best",
        "mediaContainer" => "auto",
        "mediaAudioBitrate" => "192",
        "mediaMode" => "video_audio",
        _ => "off",
    };
    options[key].as_str().unwrap_or(fallback).to_string()
}

fn mark(id: &'static str, text: impl Into<SharedString>, ink: Rgba) -> Div {
    div()
        .debug_selector(move || id.into())
        .flex_none()
        .px(dlg(6.0))
        .py(px(1.0))
        .rounded(px(4.0))
        .bg(Rgba { a: 0.14, ..ink })
        .border_1()
        .border_color(Rgba { a: 0.3, ..ink })
        .text_size(dlg(9.5))
        .font_weight(FontWeight::SEMIBOLD)
        .text_color(ink)
        .child(text.into())
}

fn line(p: UiPalette) -> Div {
    div().px(dlg(12.0)).border_t_1().border_color(p.border_subtle).bg(p.bg_surface)
}

fn link(id: &'static str, text: &'static str, p: UiPalette) -> crate::test_hook::ObservedStatefulDiv {
    press(id, Role::Button, text).flex_none().cursor_pointer().underline().text_size(dlg(10.5)).text_color(p.fg_accent).child(text)
}

impl MossdlAppView {
    fn has_ffmpeg(&self) -> bool {
        // Until the engine answers nothing is greyed out.
        self.settings_answer("media_capabilities").is_none_or(|tools| tools["ffmpeg_available"] != false)
    }

    pub(crate) fn render_media_card(&self, found: &Found, name: &Entity<InputState>, focused: bool, p: UiPalette, cx: &mut Context<Self>) -> Div {
        let nothing = Looked::default();
        let ui = &self.add_ui.media;
        let looked = ui.looked.as_ref().unwrap_or(&nothing);
        let options = self.media_options();
        let playlist = match &self.add_ui.tree {
            Some(Ok(tree)) => {
                let audio = self.add_ui.only_audio();
                let shown = tree.all_files().len();
                let more = looked.inspection.as_ref().map(|i| i.count).filter(|count| *count > tree.items.iter().filter(|i| !i.folder).count());
                let title = match (audio, more) {
                    (true, None) => t("shellExt.mediaAlbumTracks").to_string(),
                    (false, None) => t("shellExt.mediaPlaylistItems").to_string(),
                    (_, Some(count)) => fill("shellExt.providerShowingFirst", &[("shown", &shown.to_string()), ("total", &count.to_string())]),
                };
                Some(line(p).py(dlg(10.0)).child(self.tree_picker(tree, title, if audio { "tracks" } else { "items" }, p, cx)))
            }
            _ => None,
        };
        card(p)
            .debug_selector(|| "add-media".into())
            .overflow_hidden()
            .flex()
            .flex_col()
            .child(self.media_preview(found, looked, name, focused, p))
            .children(playlist)
            .child(self.media_summary(found, looked, &options, p, cx))
            .children(ui.open.then(|| self.media_choices(found, looked, &options, p, cx)))
    }

    fn media_preview(&self, found: &Found, looked: &Looked, name: &Entity<InputState>, focused: bool, p: UiPalette) -> Div {
        let (preview, inspection) = (looked.preview.as_ref(), looked.inspection.as_ref());
        let audio = self.add_ui.only_audio();
        let seconds = inspection.and_then(|i| i.seconds).or(preview.and_then(|v| v.seconds)).filter(|s| *s > 0.0);
        let slot = div()
            .flex_none()
            .relative()
            .w(dlg(136.0))
            .h(dlg(76.0))
            .rounded(px(6.0))
            .overflow_hidden()
            .bg(p.bg_surface_2)
            .border_1()
            .border_color(p.border)
            .flex()
            .items_center()
            .justify_center()
            .map(|slot| match preview.and_then(|v| v.picture.clone()) {
                Some(picture) => slot.child(img(picture).size_full().object_fit(ObjectFit::Cover)),
                None if looked.previewing => slot.child(spinner("add-previewing", 18.0, p.fg_subtle)),
                None => slot.child(icon(ic::PLAY, 18.0, p.fg_subtle)),
            })
            .children(seconds.map(|seconds| {
                // On a picture, so it does not follow the theme.
                div()
                    .absolute()
                    .right(dlg(4.0))
                    .bottom(dlg(4.0))
                    .px(dlg(5.0))
                    .rounded(px(4.0))
                    .bg(rgba(0x000000c7))
                    .text_size(dlg(9.5))
                    .font_weight(FontWeight::SEMIBOLD)
                    .text_color(rgb(0xf8fafc))
                    .child(duration(seconds))
            }));
        let first = |texts: [Option<&String>; 2]| texts.into_iter().flatten().find(|text| !text.is_empty()).cloned();
        let author = first([inspection.map(|i| &i.author), preview.map(|v| &v.author)]);
        let site = first([preview.map(|v| &v.site), None]).unwrap_or_else(|| host_of(&found.url));
        let about = first([preview.map(|v| &v.about), inspection.map(|i| &i.about)]);
        let state = if let Some(best) = inspection.and_then(|i| i.heights.first()) {
            mark("add-media-best", fill("shellExt.mediaUpToHeight", &[("height", &best.to_string())]), p.fg_accent)
        } else if looked.inspecting {
            div().flex_none().flex().items_center().gap(dlg(4.0)).child(spinner("add-inspecting", 9.0, p.fg_muted)).child(t("shellExt.mediaCheckingStreams"))
        } else if audio {
            mark("add-media-audio", t("shellExt.mediaAudioOnly"), p.fg_accent)
        } else {
            div()
        };
        let failure = looked.error.as_ref().map(|error| {
            let low = error.to_lowercase();
            let blocked = ["client challenge", "captcha", "cloudflare", "verify you are human"].iter().any(|word| low.contains(word));
            let text = if blocked {
                t("shellExt.mediaAntiBotChallenge").to_string()
            } else {
                error.clone()
            };
            div()
                .id("add-media-error")
                .debug_selector(|| "add-media-error".into())
                .truncate()
                .text_size(dlg(10.0))
                .text_color(p.warning)
                .tooltip(hint(text.clone()))
                .child(text)
        });
        let words = div()
            .flex_1()
            .min_w_0()
            .flex()
            .flex_col()
            .gap(dlg(4.0))
            .child(
                add_field("add-name", focused, p)
                    .child(Input::new(name).appearance(false).aria_label(if audio { t("native.trackTitle") } else { t("native.videoTitle") }).text_size(dlg(12.0))),
            )
            .child(
                div()
                    .flex()
                    .items_center()
                    .gap(dlg(6.0))
                    .text_size(dlg(10.5))
                    .text_color(p.fg_muted)
                    .children(author.map(|author| div().min_w_0().max_w(dlg(200.0)).truncate().text_color(p.fg_secondary).child(format!("{author}  ·"))))
                    .child(div().min_w_0().truncate().child(site))
                    .child(state),
            )
            .children(failure)
            .children(about.map(|about| {
                div().id("add-media-about").truncate().text_size(dlg(10.0)).text_color(p.fg_subtle).tooltip(hint(about.clone())).child(about)
            }));
        div().p(dlg(12.0)).flex().flex_row().items_center().gap(dlg(14.0)).child(slot).child(words)
    }

    /// Always there: what the choices come to, and the button that opens them.
    fn media_summary(&self, found: &Found, looked: &Looked, options: &Value, p: UiPalette, cx: &mut Context<Self>) -> Div {
        let audio = self.add_ui.only_audio();
        let ffmpeg = self.has_ffmpeg();
        let open = self.add_ui.media.open;
        let whole = options["mediaPlaylist"] == "all";
        let playlist = match (&self.add_ui.tree, &looked.inspection) {
            (Some(Ok(tree)), Some(inspection)) => {
                let ticked = tree.ticked.len();
                Some((fill(if audio { "shellExt.mediaAlbumRatio" } else { "shellExt.mediaPlaylistRatio" }, &[("selected", &ticked.to_string()), ("total", &inspection.count.to_string())]), p.fg_accent))
            }
            _ if !looks_like_playlist(&found.url) && !looked.inspection.as_ref().is_some_and(|i| i.playlist) => None,
            _ if whole => Some((t("shellExt.mediaPlaylist").to_string(), p.fg_accent)),
            _ => Some((if audio { t("shellExt.mediaSingleTrack") } else { t("shellExt.mediaSingleVideo") }.to_string(), p.fg_muted)),
        };
        line(p)
            .py(dlg(8.0))
            .flex()
            .flex_row()
            .items_center()
            .gap(dlg(8.0))
            .child(icon(ic::SLIDERS, 13.0, p.fg_accent))
            .child(
                div()
                    .debug_selector(|| "add-media-summary".into())
                    .min_w_0()
                    .truncate()
                    .text_size(dlg(11.0))
                    .font_weight(FontWeight::MEDIUM)
                    .text_color(p.fg_strong)
                    .child(summary(options, audio, ffmpeg)),
            )
            .children(playlist.map(|(text, ink)| mark("add-media-playlist", text, ink)))
            .children((!ffmpeg).then(|| mark("add-media-no-ffmpeg", t("shellExt.mediaNoFfmpeg"), p.warning)))
            .child(div().flex_1())
            .child(
                button("add-media-options", if open { t("shellExt.mediaHideOptions") } else { t("shellExt.mediaOptions") }, None, ButtonKind::Secondary, true, p)
                    .aria_expanded(open)
                    .h(dlg(25.0))
                    .on_click(cx.listener(|this, _, _, cx| {
                        this.add_ui.media.open = !this.add_ui.media.open;
                        cx.notify();
                    })),
            )
    }

    fn media_choices(&self, found: &Found, looked: &Looked, options: &Value, p: UiPalette, cx: &mut Context<Self>) -> Div {
        let only_audio = self.add_ui.only_audio();
        let ffmpeg = self.has_ffmpeg();
        let mode = chosen(options, "mediaMode");
        let audio = only_audio || mode == "audio_only";
        let heights = looked.inspection.as_ref().map(|i| i.heights.as_slice()).unwrap_or_default();
        let modes = (!only_audio).then(|| {
            let mut bar = div().id("add-media-modes").role(Role::RadioGroup).aria_label(t("shellExt.mediaModeAria")).flex_none().flex().p(px(2.0)).rounded(px(6.0)).bg(p.bg_surface_2).border_1().border_color(p.border_subtle);
            for (value, label) in MODES {
                let on = mode == *value;
                bar = bar.child(
                    press(format!("add-mode-{value}"), Role::RadioButton, choice_words("mediaMode", value, label))
                        .aria_selected(on)
                        .px(dlg(10.0))
                        .py(dlg(4.0))
                        .rounded(px(5.0))
                        .cursor_pointer()
                        .border_1()
                        .border_color(if on { p.accent_line } else { rgba(0) })
                        .when(on, |tab| tab.bg(p.accent_soft).font_weight(FontWeight::SEMIBOLD))
                        .when(!on, |tab| tab.hover(move |s| s.bg(p.bg_surface_3)))
                        .text_size(dlg(11.0))
                        .text_color(if on { p.fg_accent } else { p.fg_muted })
                        .child(choice_words("mediaMode", value, label))
                        .on_click(cx.listener(move |this, _, _, cx| this.change_media("mediaMode", json!(value), cx))),
                );
            }
            let sizes = heights.iter().take(5).map(|h| format!("{h}p")).collect::<Vec<_>>().join(" · ");
            div()
                .flex()
                .items_center()
                .justify_between()
                .gap(dlg(8.0))
                .child(bar)
                .child(div().min_w_0().truncate().text_size(dlg(10.0)).text_color(p.fg_subtle).child(sizes))
        });
        let mut lists: Vec<(&'static str, &'static str)> = Vec::new();
        if audio {
            lists.push(("mediaAudioFormat", t("shellExt.mediaAudioFormat")));
            if ffmpeg && has_bitrate(&chosen(options, "mediaAudioFormat")) {
                lists.push(("mediaAudioBitrate", t("shellExt.mediaBitrate")));
            }
        } else {
            lists.extend([("mediaMaxResolution", t("shellExt.mediaMaxQuality")), ("mediaContainer", t("shellExt.mediaContainer")), ("mediaSubtitles", t("shellExt.mediaSubtitlesLabel").trim_end_matches(':'))]);
        }
        let lists = lists.into_iter().map(|(key, label)| {
            let now = chosen(options, key);
            let shown = choices_of(key).iter().find(|(value, _)| *value == now).map_or(now.clone(), |(value, label)| choice_words(key, value, label));
            div()
                .flex_1()
                .min_w_0()
                .child(div().mb(dlg(4.0)).text_size(dlg(10.0)).font_weight(FontWeight::SEMIBOLD).text_color(p.fg_muted).child(label))
                .child(select_box(&format!("add-{key}"), label, shown, p).w_full().max_w_full().h(dlg(28.0)).text_size(dlg(11.0)).on_click(
                    cx.listener(move |this, event: &ClickEvent, _, cx| {
                        this.add_ui.media.menu = Some((event.position(), key));
                        cx.notify();
                    }),
                ))
        });
        let whole = options["mediaPlaylist"] == "all";
        let host = host_of(&found.url);
        let youtube = ["youtube.com", "youtu.be"].iter().any(|site| host == *site || host.ends_with(&format!(".{site}")));
        let switch = |id: &'static str, key: &'static str, label: &str, on: bool, cx: &mut Context<Self>| {
            let line = tick_line(id, label.into(), on && ffmpeg, p);
            if ffmpeg {
                line.on_click(cx.listener(move |this, _, _, cx| this.change_media(key, json!(!on), cx)))
            } else {
                line.opacity(0.5).cursor_default().tooltip(hint(t("shellExt.mediaRequiresFfmpeg")))
            }
        };
        let save = self.add_ui.media.save_as_default;
        line(p)
            .debug_selector(|| "add-media-choices".into())
            .py(dlg(10.0))
            .flex()
            .flex_col()
            .gap(dlg(11.0))
            .children(modes)
            .child(div().flex().flex_row().gap(dlg(10.0)).children(lists))
            .child(
                div()
                    .flex()
                    .flex_wrap()
                    .gap_x(dlg(18.0))
                    .gap_y(dlg(8.0))
                    .child(switch("add-media-tags", "mediaEmbedMetadata", t("shellExt.mediaEmbedMetadata"), options["mediaEmbedMetadata"] != false, cx))
                    .children(youtube.then(|| switch("add-media-sponsors", "mediaSkipSponsors", t("settingsExt.mediaSkipSponsors"), options["mediaSkipSponsors"] == true, cx)))
                    .child(tick_line("add-media-whole", t("shellExt.mediaDownloadFullPlaylist").into(), whole, p).on_click(cx.listener(
                        move |this, _, _, cx| this.change_media("mediaPlaylist", json!(if whole { "single" } else { "all" }), cx),
                    ))),
            )
            .children((!ffmpeg).then(|| self.media_install(p, cx)))
            .child(
                div()
                    .pt(dlg(9.0))
                    .border_t_1()
                    .border_color(p.border_subtle)
                    .flex()
                    .items_center()
                    .justify_between()
                    .gap(dlg(8.0))
                    .child(tick_line("add-media-save", t("shellExt.mediaSaveAsDefault").into(), save, p).on_click(cx.listener(|this, _, _, cx| {
                        this.add_ui.media.save_as_default = !this.add_ui.media.save_as_default;
                        cx.notify();
                    })))
                    .child(link("add-media-settings", t("shellExt.mediaSettingsLink"), p).on_click(cx.listener(|this, _, window, cx| this.open_media_settings(window, cx)))),
            )
    }

    fn media_install(&self, p: UiPalette, cx: &mut Context<Self>) -> Div {
        let state = self.settings_answer("media_components");
        let running = state.is_some_and(|s| s["running"] == true);
        div()
            .debug_selector(|| "add-media-install".into())
            .p(dlg(10.0))
            .rounded(px(6.0))
            .bg(Rgba { a: 0.1, ..p.warning })
            .flex()
            .flex_col()
            .gap(dlg(6.0))
            .child(
                div()
                    .flex()
                    .items_center()
                    .gap(dlg(10.0))
                    .child(div().flex_1().min_w_0().text_size(dlg(10.5)).text_color(p.fg_secondary).child(
                        t("shellExt.mediaFfmpegMissingBanner"),
                    ))
                    .child(button("add-media-ffmpeg", t("mediaSetup.install"), None, ButtonKind::Primary, !running, p).on_click(cx.listener(move |this, _, _, cx| {
                        if !running {
                            this.media_action(json!({ "action": "ffmpeg" }), cx);
                        }
                    }))),
            )
            .children(state.and_then(|state| install_report(state, running, p)))
    }

    /// The open list of one choice, over the window.
    pub(crate) fn render_media_menu(&self, p: UiPalette, cx: &mut Context<Self>) -> Option<impl IntoElement> {
        let (at, key) = self.add_ui.media.menu?;
        let options = self.media_options();
        let now = chosen(&options, key);
        let ffmpeg = self.has_ffmpeg();
        let looked = self.add_ui.media.looked.as_ref().and_then(|l| l.inspection.as_ref());
        let heights = looked.map(|i| i.heights.as_slice()).unwrap_or_default();
        let mut panel = menu_panel(p)
            .id("add-media-menu")
            .debug_selector(|| "add-media-menu".into())
            .role(Role::Menu)
            .min_w(rems(10.0))
            .occlude()
            .on_mouse_down_out(cx.listener(|this, _, _, cx| {
                this.add_ui.media.menu = None;
                cx.notify();
            }));
        for (value, label) in choices_of(key) {
            let on = now == *value;
            let reason = unavailable(key, value, heights, ffmpeg);
            let label = choice_words(key, value, label);
            let label = reason.map_or_else(|| label.clone(), |reason| match reason {
                "needs FFmpeg" => format!("{label} {}", t("shellExt.mediaNeedsFfmpegSuffix")),
                _ => format!("{label} {}", t("shellExt.mediaNotAvailable")),
            });
            let row = menu_row(&format!("opt-{value}"), on.then_some(ic::CHECK), on, label, None, reason.is_none(), p);
            panel = panel.child(if reason.is_some() {
                row
            } else {
                row.on_click(cx.listener(move |this, _, _, cx| {
                    this.add_ui.media.menu = None;
                    this.change_media(key, json!(value), cx);
                }))
            });
        }
        Some(deferred(anchored().position(at).snap_to_window_with_margin(px(8.0)).child(panel)).with_priority(3))
    }
}
