//! The video choices of the Add window: what was changed, and what the engine found out about the link. No drawing.

use crate::i18n::t;
use std::sync::Arc;

use gpui_kit::{Image, Pixels, Point};
use serde_json::{json, Map, Value};

use crate::add_state::{Package, Planned};
use crate::add_tree::Tree;

/// A long list starts with only its first files ticked.
const TICK_ALL_UP_TO: usize = 50;
const TICK_FIRST: usize = 20;

#[derive(Default)]
pub struct MediaUi {
    /// Settings changed for this download only.
    pub changed: Map<String, Value>,
    pub save_as_default: bool,
    pub open: bool,
    /// The open list and where it was opened.
    pub menu: Option<(Point<Pixels>, &'static str)>,
    pub looked: Option<Looked>,
}

/// What is known about one video link. The preview is quick; the inspection knows sizes and playlists.
#[derive(Default)]
pub struct Looked {
    pub url: String,
    pub previewing: bool,
    pub preview: Option<Preview>,
    pub inspecting: bool,
    pub inspection: Option<Inspection>,
    pub error: Option<String>,
}

pub struct Preview {
    pub title: String,
    pub author: String,
    pub site: String,
    pub about: String,
    pub seconds: Option<f64>,
    pub picture: Option<Arc<Image>>,
}

#[derive(Clone, Debug, Default, PartialEq)]
pub struct Inspection {
    pub title: String,
    pub author: String,
    pub about: String,
    pub thumbnail: String,
    pub seconds: Option<f64>,
    /// Best first.
    pub heights: Vec<u64>,
    pub playlist: bool,
    pub audio: bool,
    /// How many the playlist has; the engine lists at most the first hundred.
    pub count: usize,
    /// The playlist's files as the engine sent them, in the order of the tree's items.
    pub items: Vec<Value>,
}

fn text(value: &Value) -> String {
    value.as_str().unwrap_or_default().trim().to_string()
}

impl Inspection {
    pub fn read(answer: &Value) -> Self {
        let mut heights: Vec<u64> = answer["available_heights"].as_array().into_iter().flatten().filter_map(Value::as_u64).collect();
        heights.sort_unstable_by(|a, b| b.cmp(a));
        let listed = |key: &str| answer[key].as_array().filter(|list| !list.is_empty()).cloned();
        let items = listed("tree_items").unwrap_or_else(|| listed("entries").unwrap_or_default().iter().map(entry_as_item).collect());
        // The tree leaves these out too, and both are looked up by position.
        let items: Vec<Value> = items.into_iter().filter(|item| item["display_name"].is_string()).collect();
        let files = items.iter().filter(|item| item["metadata"]["type"] != "folder").count();
        Self {
            title: text(&answer["title"]),
            author: text(&answer["uploader"]),
            about: text(&answer["description"]),
            thumbnail: text(&answer["thumbnail"]),
            seconds: answer["duration"].as_f64(),
            heights,
            playlist: answer["is_playlist"] == true,
            audio: answer["is_audio_collection"] == true,
            count: answer["playlist_count"].as_u64().map_or(files, |n| (n as usize).max(files)),
            items,
        }
    }

    /// The files to choose from, if the link has several.
    pub fn tree(&self) -> Option<Tree> {
        let mut tree = Tree::from_items(&self.items);
        let files = tree.all_files();
        if files.is_empty() {
            return None;
        }
        if files.len() > TICK_ALL_UP_TO {
            tree.ticked = files.into_iter().take(TICK_FIRST).collect();
        }
        Some(tree)
    }

    /// One download for each ticked file, all in one package.
    pub fn plan(&self, tree: &Tree, title: &str, audio: bool, base: &Planned, options: &Value) -> Vec<Planned> {
        let total = tree.all_files().len();
        let ticked: Vec<&Value> = tree.all_files().iter().filter(|n| tree.ticked.contains(n)).filter_map(|n| self.items.get(*n)).collect();
        let wanted = ticked.len();
        let mut plan = Vec::new();
        for item in ticked {
            let meta = &item["metadata"];
            let url = [&item["source_url"], &meta["source_url"]].into_iter().map(text).find(|url| !url.is_empty());
            let Some(url) = url else {
                eprintln!("[mossdl-ui] left out of the playlist, no address: {}", item["display_name"]);
                continue;
            };
            let mut track = meta.as_object().cloned().unwrap_or_default();
            let mut fill = |key: &str, value: Value| {
                if track.get(key).is_none_or(|known| known.is_null() || *known == "") {
                    track.insert(key.into(), value);
                }
            };
            fill("album", json!(self.title));
            fill("album_artist", json!(self.author));
            fill("thumbnail", json!(self.thumbnail));
            fill("track_number", item["track_number"].clone());
            fill("track_total", if total > 1 { json!(total) } else { Value::Null });
            track.retain(|_, value| !value.is_null() && *value != "");
            let album = track.get("album").map(text).filter(|album| !album.is_empty());
            let package = album.or_else(|| Some(title.trim().to_string()).filter(|name| !name.is_empty())).map(|name| Package {
                name,
                number: track.get("track_number").and_then(Value::as_u64).unwrap_or(plan.len() as u64 + 1),
                count: track.get("track_total").and_then(Value::as_u64).unwrap_or(wanted as u64),
                subtype: if audio || self.audio { "album" } else { "playlist" },
            });
            let mut media = options.as_object().cloned().unwrap_or_default();
            media.insert("trackMetadata".into(), Value::Object(track));
            plan.push(Planned {
                url,
                name: Some(text(&item["display_name"])).filter(|name| !name.is_empty()),
                package,
                media: Some(Value::Object(media)),
                ..base.clone()
            });
        }
        plan
    }
}

/// An engine that sends no tree still sends the playlist's entries.
fn entry_as_item(entry: &Value) -> Value {
    json!({
        "item_id": entry["url"], "display_name": entry["title"], "source_url": entry["url"], "duration": entry["duration"],
        "track_number": entry["track_number"], "drm_protected": entry["drm_protected"],
        "metadata": {
            "type": "file", "artist": entry["artist"], "album": entry["album"], "genre": entry["genre"], "thumbnail": entry["thumbnail"],
            "album_artist": if entry["album_artist"].is_string() { &entry["album_artist"] } else { &entry["artist"] },
            "track_number": entry["track_number"], "release_year": entry["release_year"],
        },
    })
}

pub fn looks_like_playlist(url: &str) -> bool {
    let url = url.to_lowercase();
    ["list=", "/playlist", "/sets/", "/album/"].iter().any(|mark| url.contains(mark))
}

/// One line that says what will be downloaded. `audio`: the site has nothing but audio.
pub fn summary(options: &Value, audio: bool, ffmpeg: bool) -> String {
    let of = |key: &str, fallback: &str| options[key].as_str().unwrap_or(fallback).to_string();
    let mode = of("mediaMode", "video_audio");
    if mode == "audio_only" || audio {
        let format = of("mediaAudioFormat", "best");
        let rate = if has_bitrate(&format) && ffmpeg { format!(" · {}k", of("mediaAudioBitrate", "192")) } else { String::new() };
        let format = if format == "best" { t("native.bestAudio").into() } else { format.to_uppercase() };
        return format!("{} · {format}{rate}", if mode == "audio_only" { t("shellExt.mediaAudioOnly") } else { t("settingsExt.pluginCatAudio") });
    }
    let quality = match of("mediaMaxResolution", "best").as_str() {
        "best" => t("settingsExt.mediaResBest").to_string(),
        height => format!("{height}p"),
    };
    let container = match of("mediaContainer", "auto").as_str() {
        "auto" => t("common.auto").to_string(),
        other => other.to_uppercase(),
    };
    format!("{quality} · {container} · {}", if mode == "video_only" { t("shellExt.mediaVideoOnly") } else { t("shellExt.mediaVideoAudio") })
}

pub fn has_bitrate(format: &str) -> bool {
    matches!(format, "mp3" | "m4a" | "opus")
}

/// Why a choice cannot be made now: the video is not that large, or FFmpeg is needed for it.
pub fn unavailable(key: &str, value: &str, heights: &[u64], ffmpeg: bool) -> Option<&'static str> {
    let too_large = |height: u64| heights.first().is_some_and(|best| height > *best);
    match key {
        "mediaMaxResolution" => value.parse().ok().filter(|height| too_large(*height)).map(|_| "not available"),
        "mediaContainer" if value != "auto" && !ffmpeg => Some("needs FFmpeg"),
        "mediaAudioFormat" if value != "best" && !ffmpeg => Some("needs FFmpeg"),
        "mediaSubtitles" if value == "embed" && !ffmpeg => Some("needs FFmpeg"),
        _ => None,
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::explore_requests::ArchiveSettings;

    const ARCHIVE: ArchiveSettings = ArchiveSettings { extract: false, subfolder: true, delete_after: false };

    fn playlist(count: usize) -> Inspection {
        let mut items = vec![json!({ "item_id": "root", "display_name": "Best of", "metadata": { "type": "folder", "node": "root" } })];
        items.extend((1..=count).map(|n| {
            json!({ "item_id": format!("v{n}"), "display_name": format!("Song {n}"), "source_url": format!("https://v.test/{n}"), "track_number": n,
                "drm_protected": n == 2, "metadata": { "type": "file", "parent_id": "root", "artist": "Band", "genre": null } })
        }));
        Inspection::read(&json!({ "title": "Best of", "uploader": "Label", "is_playlist": true, "playlist_count": count, "tree_items": items, "available_heights": [360, 1080, 720] }))
    }

    #[test]
    fn a_playlist_becomes_one_package_of_the_ticked_files() {
        let found = playlist(4);
        assert_eq!((found.heights.as_slice(), found.count), (&[1080, 720, 360][..], 4));
        let mut tree = found.tree().unwrap();
        tree.toggle(&[1]);
        let base = Planned::plain("https://v.test/list", ARCHIVE);
        let plan = found.plan(&tree, "Typed", false, &base, &json!({ "mediaMode": "audio_only" }));
        // 1 was unticked and 2 is protected.
        assert_eq!(plan.iter().map(|p| p.url.as_str()).collect::<Vec<_>>(), ["https://v.test/3", "https://v.test/4"]);
        let sent = plan[0].params("D:\\Files", ARCHIVE, false);
        assert_eq!((&sent["display_name"], &sent["package_name"], &sent["package_kind"]), (&json!("Song 3"), &json!("Best of"), &json!("collection")));
        assert_eq!((&sent["package_part_number"], &sent["package_part_count"], &sent["collection_subtype"]), (&json!(3), &json!(3), &json!("playlist")));
        let track = &sent["media_options"]["trackMetadata"];
        assert_eq!((&track["artist"], &track["album_artist"], &sent["media_options"]["mediaMode"]), (&json!("Band"), &json!("Label"), &json!("audio_only")));
        assert!(track.get("genre").is_none(), "unknown tags are not sent as empty: {track}");
    }

    #[test]
    fn long_playlists_start_with_the_first_files() {
        assert_eq!(playlist(50).tree().unwrap().ticked.len(), 49);
        assert_eq!(playlist(80).tree().unwrap().ticked.len(), 20);
        assert!(Inspection::read(&json!({ "title": "One video" })).tree().is_none());
    }

    #[test]
    fn entries_stand_in_for_a_missing_tree() {
        let entries = json!([{ "title": "A", "url": "https://v.test/a", "artist": "Band" }, { "title": "B", "url": "https://v.test/b" }]);
        let found = Inspection::read(&json!({ "title": "Mix", "is_playlist": true, "is_audio_collection": true, "entries": entries }));
        let plan = found.plan(&found.tree().unwrap(), "", false, &Planned::plain("https://v.test", ARCHIVE), &json!({}));
        let package = plan[1].package.as_ref().unwrap();
        assert_eq!((plan.len(), package.number, package.count, package.subtype), (2, 2, 2, "album"));
    }

    #[test]
    fn the_summary_and_what_cannot_be_chosen() {
        assert_eq!(summary(&json!({}), false, true), "Best available · Auto · Video + Audio");
        assert_eq!(summary(&json!({ "mediaMaxResolution": "720", "mediaContainer": "mp4", "mediaMode": "video_only" }), false, true), "720p · MP4 · Video only");
        assert_eq!(summary(&json!({ "mediaMode": "audio_only", "mediaAudioFormat": "mp3" }), false, true), "Audio only · MP3 · 192k");
        assert_eq!(summary(&json!({ "mediaAudioFormat": "mp3" }), true, false), "Audio · MP3");
        assert_eq!(unavailable("mediaMaxResolution", "2160", &[1080, 720], true), Some("not available"));
        assert_eq!(unavailable("mediaMaxResolution", "2160", &[], true), None, "unknown sizes stay open");
        assert_eq!(unavailable("mediaContainer", "mp4", &[], false), Some("needs FFmpeg"));
        assert!(looks_like_playlist("https://v.test/watch?v=1&list=2") && !looks_like_playlist("https://v.test/watch?v=1"));
    }
}
