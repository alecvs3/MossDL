//! Video choices in the Add window.

use std::sync::Arc;

use gpui_kit::{ClipboardItem, Entity, TestAppContext, VisualTestContext};
use mossdl_ui::shell_view::MossdlAppView;
use serde_json::{json, Value};

use crate::support::*;

const VIDEO: &str = "https://v.test/watch?v=1";
type Opened<'a> = (Arc<Recorder>, Entity<MossdlAppView>, &'a mut VisualTestContext);

/// The Add window with a video link the engine has looked at.
fn look<'a>(cx: &'a mut TestAppContext, result: Value, more: &[(&'static str, Value)]) -> Opened<'a> {
    let (engine, view, cx) = open(cx, json!([]));
    let mut answers = engine.answers.lock().unwrap();
    answers.insert("intake_analyze", json!({ "url": VIDEO, "kind": "hoster", "provider_id": "media", "provider_name": "Video", "media_kind": "video" }));
    answers.insert("media_capabilities", json!({ "ffmpeg_available": true }));
    answers.insert("media_components", json!({ "running": false }));
    answers.insert("media_preview", json!({ "title": "Quick title", "author": "Ann", "provider_name": "VTest" }));
    answers.insert("media_inspect_start", json!({ "job_id": "j" }));
    answers.insert("media_inspect_poll", json!({ "status": "done", "result": result }));
    answers.extend(more.iter().cloned());
    drop(answers);
    cx.update(|_, cx| cx.write_to_clipboard(ClipboardItem::new_string(VIDEO.into())));
    cx.simulate_keystrokes("secondary-n");
    draw(cx);
    (engine, view, cx)
}

fn one_video() -> Value {
    json!({ "title": "A film", "uploader": "Ann", "duration": 125, "available_heights": [1080, 720, 360], "is_playlist": false })
}

fn sent(engine: &Recorder, method: &str) -> Vec<Value> {
    engine.sent().into_iter().filter(|(name, _)| name == method).map(|(_, params)| params).collect()
}

fn pick(cx: &mut VisualTestContext, list: &'static str, option: &'static str) {
    click(cx, list);
    click(cx, option);
}

#[gpui_kit::test]
fn the_choices_apply_to_this_download_only(cx: &mut TestAppContext) {
    let (engine, _, cx) = look(cx, one_video(), &[]);
    assert!(cx.debug_bounds("add-media-best").is_some(), "the best size is shown");
    assert!(cx.debug_bounds("add-media-choices").is_none(), "closed until asked for");
    click(cx, "add-media-options");
    pick(cx, "add-mediaMaxResolution", "opt-720");
    pick(cx, "add-mediaContainer", "opt-mp4");
    click(cx, "add-media-tags");
    click(cx, "add-url-submit");
    let task = sent(&engine, "add_task").remove(0);
    let media = &task["media_options"];
    assert_eq!((&media["mediaMaxResolution"], &media["mediaContainer"], &media["mediaEmbedMetadata"]), (&json!("720"), &json!("mp4"), &json!(false)));
    assert!(task.get("display_name").is_none(), "the title MossDL found is not a typed name: {task}");
    assert_eq!(task["auto_extract"], false);
    assert!(sent(&engine, "ui_settings_update").is_empty());
}

#[gpui_kit::test]
fn audio_has_its_own_choices_and_can_become_the_default(cx: &mut TestAppContext) {
    let (engine, _, cx) = look(cx, one_video(), &[]);
    click(cx, "add-media-options");
    click(cx, "add-mode-audio_only");
    assert!(cx.debug_bounds("add-mediaMaxResolution").is_none() && cx.debug_bounds("add-mediaAudioBitrate").is_none());
    pick(cx, "add-mediaAudioFormat", "opt-mp3");
    pick(cx, "add-mediaAudioBitrate", "opt-320");
    click(cx, "add-media-save");
    click(cx, "add-url-submit");
    let chosen = json!({ "mediaMode": "audio_only", "mediaAudioFormat": "mp3", "mediaAudioBitrate": "320" });
    assert_eq!(sent(&engine, "ui_settings_update"), [json!({ "settings": { "media": chosen } })]);
    assert_eq!(sent(&engine, "add_task")[0]["media_options"]["mediaAudioBitrate"], "320");
}

#[gpui_kit::test]
fn a_size_the_video_lacks_cannot_be_picked(cx: &mut TestAppContext) {
    let (_, view, cx) = look(cx, one_video(), &[]);
    click(cx, "add-media-options");
    click(cx, "add-mediaMaxResolution");
    click(cx, "opt-2160");
    assert!(cx.debug_bounds("add-media-menu").is_some(), "the list stays open");
    cx.simulate_keystrokes("escape");
    draw(cx);
    assert!(cx.debug_bounds("add-media-menu").is_none());
    assert!(view.read_with(cx, |app, _| app.model.modal_stack == ["Add URL"]), "Esc closes the list first");
}

#[gpui_kit::test]
fn each_ticked_video_of_a_playlist_is_added(cx: &mut TestAppContext) {
    let mut items = vec![json!({ "item_id": "root", "display_name": "Mix", "metadata": { "type": "folder", "node": "root" } })];
    items.extend((1..=3).map(|n| {
        json!({ "item_id": format!("v{n}"), "display_name": format!("Video {n}"), "source_url": format!("https://v.test/{n}"), "track_number": n,
            "metadata": { "type": "file", "parent_id": "root", "album": "Mix", "track_total": 3 } })
    }));
    let list = json!({ "title": "Mix", "is_playlist": true, "playlist_count": 3, "tree_items": items });
    let (engine, _, cx) = look(cx, list, &[]);
    click(cx, "add-file-2");
    click(cx, "add-url-submit");
    let tasks = sent(&engine, "add_task");
    assert_eq!(tasks.iter().map(|t| &t["url"]).collect::<Vec<_>>(), ["https://v.test/1", "https://v.test/3"]);
    assert_eq!((&tasks[1]["package_name"], &tasks[1]["package_part_number"], &tasks[1]["display_name"]), (&json!("Mix"), &json!(3), &json!("Video 3")));
}

#[gpui_kit::test]
fn a_video_that_cannot_be_inspected_can_still_be_added(cx: &mut TestAppContext) {
    let failed = json!({ "status": "error", "error": "Cloudflare challenge" });
    let (engine, _, cx) = look(cx, Value::Null, &[("media_inspect_poll", failed)]);
    assert!(cx.debug_bounds("add-media-error").is_some());
    click(cx, "add-url-submit");
    assert_eq!(sent(&engine, "add_task")[0]["url"], VIDEO);
}

#[gpui_kit::test]
fn without_ffmpeg_it_offers_to_install_it(cx: &mut TestAppContext) {
    let (engine, _, cx) = look(cx, one_video(), &[("media_capabilities", json!({ "ffmpeg_available": false }))]);
    assert!(cx.debug_bounds("add-media-no-ffmpeg").is_some());
    click(cx, "add-media-options");
    click(cx, "add-mediaContainer");
    click(cx, "opt-mp4");
    assert!(cx.debug_bounds("add-media-menu").is_some(), "MP4 needs FFmpeg");
    cx.simulate_keystrokes("escape");
    draw(cx);
    click(cx, "add-media-ffmpeg");
    assert!(sent(&engine, "media_components").contains(&json!({ "action": "ffmpeg" })));
}

#[gpui_kit::test]
fn media_settings_are_one_click_away(cx: &mut TestAppContext) {
    let (_, view, cx) = look(cx, one_video(), &[]);
    click(cx, "add-media-options");
    click(cx, "add-media-settings");
    view.read_with(cx, |app, _| assert_eq!((app.model.active_page.as_str(), app.model.settings_tab.as_str(), app.model.modal_stack.len()), ("settings", "media", 0)));
}
