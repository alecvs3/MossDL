//! Which sites are for yt-dlp or gallery-dl, by address (`engine/extractor_index.py`, `media_extractor.can_handle`).

use mossdl_explore::shortlink::decode::is_path_scoped_shortlink;
use serde::Deserialize;
use std::collections::{HashMap, HashSet};
use std::sync::LazyLock;
use url::Url;

#[derive(Deserialize)]
struct Hosts {
    audio_hosts: HashSet<String>,
    gallerydl_hosts: HashSet<String>,
    ytdlp_hosts: HashSet<String>,
    route_preference: HashMap<String, String>,
}

static HOSTS: LazyLock<Hosts> = LazyLock::new(|| {
    serde_json::from_str(include_str!("../../../../../plugins/extractor_hosts.json")).expect("the list was built with the app")
});

/// The best-known sites, whose addresses need no yt-dlp to be read.
const KNOWN: &[&str] = &[
    "youtube.com", "youtu.be", "music.youtube.com", "m.youtube.com", "vimeo.com", "player.vimeo.com", "soundcloud.com", "m.soundcloud.com",
    "bandcamp.com", "twitch.tv", "clips.twitch.tv", "tiktok.com", "vm.tiktok.com", "dailymotion.com", "dai.ly", "odysee.com", "rumble.com",
    "streamable.com", "ted.com", "bilibili.com", "b23.tv", "mixcloud.com", "loom.com", "nicovideo.jp",
];

#[derive(Debug, PartialEq)]
pub(super) enum Media {
    Video,
    Audio,
    Gallery,
    /// yt-dlp has this site, but only its own patterns tell a video from any other page.
    AskYtDlp,
    None,
}

fn known(host: &str, path: &str) -> bool {
    let bandcamp = host == "bandcamp.com" || host.ends_with(".bandcamp.com");
    let rest = path.trim_matches('/');
    match host {
        _ if !bandcamp && !KNOWN.contains(&host) => false,
        "youtube.com" | "m.youtube.com" | "music.youtube.com" => ["/watch", "/shorts/", "/live/", "/playlist", "/embed/"].iter().any(|start| path.starts_with(start)),
        "youtu.be" => rest.len() >= 6,
        _ if bandcamp => path.contains("/album/") || path.contains("/track/"),
        _ => !rest.is_empty(),
    }
}

pub(super) fn lookup(url: &str) -> Media {
    let Ok(parsed) = Url::parse(url) else { return Media::None };
    let host = parsed.host_str().unwrap_or_default().trim_matches('.').to_lowercase();
    let host = host.strip_prefix("www.").unwrap_or(&host);
    let path = parsed.path().to_lowercase();
    if matches!(host, "youtube.com" | "m.youtube.com") && path.starts_with("/redirect") || host == "steamcommunity.com" && path.starts_with("/linkfilter") {
        return Media::None;
    }
    // The host itself and every domain above it, but not the last part alone.
    let mut names = vec![host];
    while let Some((_, above)) = names[names.len() - 1].split_once('.').filter(|(_, above)| above.contains('.')) {
        names.push(above);
    }
    let listed = |hosts: &HashSet<String>| names.iter().any(|name| hosts.contains(*name));
    let gallery = listed(&HOSTS.gallerydl_hosts);
    if gallery && names.iter().find_map(|name| HOSTS.route_preference.get(*name)).is_some_and(|first| first == "gallerydl") {
        return Media::Gallery;
    }
    if listed(&HOSTS.ytdlp_hosts) && !is_path_scoped_shortlink(url) {
        return match known(host, &path) {
            true if listed(&HOSTS.audio_hosts) => Media::Audio,
            true => Media::Video,
            false => Media::AskYtDlp,
        };
    }
    if gallery { Media::Gallery } else { Media::None }
}
