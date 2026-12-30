//! Native Rust Tier 1 fast-path (`0 ms` Python spawn) URL classifier and unified
//! re-exports for all Tier 1 offline parsers.

use super::{FallbackReason, MediaPlan, MediaStream, MediaTier, StreamKind};
use serde::{Deserialize, Serialize};
use url::Url;

pub use super::tier1_hosters::{
    parse_archive_org_metadata, parse_buzzheavier_response, parse_gofile_json, parse_imgur_json,
    parse_pixeldrain_list_json, parse_reddit_json,
};
pub use super::tier1_manifests::{parse_dash_manifest, parse_hls_manifest};
pub use super::tier1_metadata::{parse_oembed_json, parse_opengraph_html};

const SIG_CHALLENGE_HOSTS: &[&str] = &[
    "youtube.com", "www.youtube.com", "m.youtube.com", "youtu.be", "music.youtube.com",
    "tiktok.com", "www.tiktok.com", "vm.tiktok.com", "x.com", "www.x.com",
    "twitter.com", "www.twitter.com", "instagram.com", "www.instagram.com",
    "twitch.tv", "www.twitch.tv", "vimeo.com", "www.vimeo.com",
];

const GALLERY_DL_HOSTS: &[&str] = &[
    "pixiv.net", "www.pixiv.net", "deviantart.com", "www.deviantart.com",
    "danbooru.donmai.us", "gelbooru.com", "artstation.com", "www.artstation.com",
    "kemono.su", "coomer.su",
];

/// High-traffic site family handled natively in Tier 1 Rust.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Tier1Candidate {
    DirectHls,
    DirectDash,
    Reddit,
    Imgur,
    Catbox,
    Litterbox,
    Gofile,
    Pixeldrain,
    Buzzheavier,
    ArchiveOrg,
    OpenGraphOrOembed,
}

/// Output of zero-I/O Tier 1 URL classification.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Tier1Classification {
    DirectPlan {
        candidate: Tier1Candidate,
        plan: MediaPlan,
    },
    NeedsFetch {
        candidate: Tier1Candidate,
        fetch_url: String,
    },
    Declined {
        reason: FallbackReason,
        detail: String,
        prefer_gallery_dl: bool,
    },
}

/// Pure zero-network classifier deciding if `raw_url` is eligible for Tier 1 fast-path.
pub fn classify_url(raw_url: &str, proxy_url: Option<&str>) -> Tier1Classification {
    let Ok(parsed) = Url::parse(raw_url.trim()) else {
        return declined(FallbackReason::MalformedPayload, "URL failed RFC 3986 parsing", false);
    };
    if !matches!(parsed.scheme(), "http" | "https") {
        return declined(
            FallbackReason::UnsupportedHost,
            format!("Unsupported URL scheme '{}'", parsed.scheme()),
            false,
        );
    }

    let host = parsed.host_str().unwrap_or("").to_ascii_lowercase();
    let path = parsed.path();
    let path_lc = path.to_ascii_lowercase();
    let segs: Vec<&str> = parsed
        .path_segments()
        .map(|s| s.filter(|p| !p.is_empty()).collect())
        .unwrap_or_default();

    if path_lc.ends_with(".m3u8") {
        return needs_fetch(Tier1Candidate::DirectHls, raw_url);
    }
    if path_lc.ends_with(".mpd") {
        return needs_fetch(Tier1Candidate::DirectDash, raw_url);
    }

    if (host == "files.catbox.moe" || host == "litter.catbox.moe") && !segs.is_empty() {
        let is_litter = host == "litter.catbox.moe";
        let (cand, ext) = if is_litter {
            (Tier1Candidate::Litterbox, "litterbox")
        } else {
            (Tier1Candidate::Catbox, "catbox")
        };
        return direct_single(cand, ext, raw_url, raw_url, segs.last().copied(), proxy_url);
    }

    if host == "pixeldrain.com" || host == "www.pixeldrain.com" {
        let direct_id = segs
            .get(1)
            .filter(|_| segs.first().copied() == Some("u"))
            .or_else(|| {
                segs.get(2).filter(|_| {
                    segs.first().copied() == Some("api") && segs.get(1).copied() == Some("file")
                })
            });
        if let Some(id) = direct_id {
            let direct = format!("https://pixeldrain.com/api/file/{id}");
            let mut plan = MediaPlan::empty(raw_url, "pixeldrain", MediaTier::Tier1RustFast, proxy_url);
            let mut st = MediaStream::new(direct, StreamKind::ArchiveOrFile);
            st.format_id = Some((*id).to_string());
            plan.streams.push(st);
            return Tier1Classification::DirectPlan {
                candidate: Tier1Candidate::Pixeldrain,
                plan,
            };
        }
        if segs.first().copied() == Some("l") {
            if let Some(id) = segs.get(1) {
                return needs_fetch(Tier1Candidate::Pixeldrain, format!("https://pixeldrain.com/api/list/{id}"));
            }
        }
    }

    if host == "i.redd.it" && !segs.is_empty() {
        return direct_single(Tier1Candidate::Reddit, "reddit", raw_url, raw_url, segs.last().copied(), proxy_url);
    }
    if host == "v.redd.it" && !segs.is_empty() {
        return needs_fetch(Tier1Candidate::Reddit, format!("https://v.redd.it/{}/HLSPlaylist.m3u8", segs[0]));
    }
    if matches!(host.as_str(), "reddit.com" | "www.reddit.com" | "old.reddit.com" | "np.reddit.com")
        && path_lc.contains("/comments/")
    {
        let clean = path.trim_end_matches('/').trim_end_matches(".json");
        return needs_fetch(Tier1Candidate::Reddit, format!("https://www.reddit.com{clean}.json?raw_json=1"));
    }

    if host == "i.imgur.com" && !segs.is_empty() {
        let target = if path_lc.ends_with(".gifv") {
            let mut mp4_url = parsed.clone();
            mp4_url.set_path(&format!("{}.mp4", &path[..path.len() - 5]));
            mp4_url.to_string()
        } else {
            raw_url.to_string()
        };
        return direct_single(Tier1Candidate::Imgur, "imgur", raw_url, &target, segs.last().copied(), proxy_url);
    }
    if host == "imgur.com" || host == "www.imgur.com" {
        if matches!(segs.first().copied(), Some("a" | "gallery")) {
            if let Some(id) = segs.get(1) {
                return needs_fetch(Tier1Candidate::Imgur, format!("https://api.imgur.com/post/v1/albums/{id}?include=media"));
            }
        } else if let Some(id) = segs.first() {
            return needs_fetch(Tier1Candidate::Imgur, format!("https://api.imgur.com/post/v1/media/{id}?include=media"));
        }
    }

    if (host == "gofile.io" || host == "www.gofile.io") && segs.first().copied() == Some("d") {
        if let Some(id) = segs.get(1) {
            return needs_fetch(Tier1Candidate::Gofile, format!("https://api.gofile.io/contents/{id}"));
        }
    }

    if host == "buzzheavier.com" || host == "www.buzzheavier.com" {
        let id = if segs.first().copied() == Some("f") { segs.get(1).copied() } else { segs.first().copied() };
        if let Some(tok) = id.filter(|t| t.chars().all(|c| c.is_ascii_alphanumeric())) {
            return needs_fetch(Tier1Candidate::Buzzheavier, format!("https://buzzheavier.com/{tok}/download"));
        }
    }

    if (host == "archive.org" || host == "www.archive.org")
        && matches!(segs.first().copied(), Some("details" | "download"))
    {
        if let Some(id) = segs.get(1) {
            return needs_fetch(Tier1Candidate::ArchiveOrg, format!("https://archive.org/metadata/{id}"));
        }
    }

    if SIG_CHALLENGE_HOSTS.contains(&host.as_str()) {
        return declined(
            FallbackReason::SignatureChallengeRequired,
            format!("Host '{host}' requires signature/challenge extraction via Tier 2"),
            false,
        );
    }
    if GALLERY_DL_HOSTS.contains(&host.as_str()) {
        return declined(
            FallbackReason::UnsupportedHost,
            format!("Gallery host '{host}' routed to Tier 2 gallery-dl"),
            true,
        );
    }
    declined(
        FallbackReason::UnsupportedHost,
        format!("Host '{host}' is not covered by a Tier 1 fast-path extractor"),
        false,
    )
}

fn needs_fetch(candidate: Tier1Candidate, fetch_url: impl Into<String>) -> Tier1Classification {
    Tier1Classification::NeedsFetch { candidate, fetch_url: fetch_url.into() }
}

fn declined(reason: FallbackReason, detail: impl Into<String>, prefer_gallery_dl: bool) -> Tier1Classification {
    Tier1Classification::Declined { reason, detail: detail.into(), prefer_gallery_dl }
}

fn direct_single(
    candidate: Tier1Candidate,
    extractor: &str,
    source_url: &str,
    target_url: &str,
    filename: Option<&str>,
    proxy_url: Option<&str>,
) -> Tier1Classification {
    let mut plan = MediaPlan::empty(source_url, extractor, MediaTier::Tier1RustFast, proxy_url);
    let kind = filename
        .map(infer_stream_kind_from_name)
        .unwrap_or_else(|| infer_stream_kind_from_name(target_url));
    let mut st = MediaStream::new(target_url, kind);
    st.filename = filename.map(ToOwned::to_owned);
    st.ext = filename.and_then(extension_of).or_else(|| extension_of(target_url));
    plan.streams.push(st);
    Tier1Classification::DirectPlan { candidate, plan }
}

pub(crate) fn extension_of(name_or_url: &str) -> Option<String> {
    let clean = name_or_url.split(['?', '#']).next().unwrap_or(name_or_url);
    let last = clean.rsplit('/').next().unwrap_or(clean);
    let (_, ext) = last.rsplit_once('.')?;
    (!ext.is_empty() && ext.len() <= 8).then(|| ext.to_ascii_lowercase())
}

pub(crate) fn infer_stream_kind_from_name(name_or_url: &str) -> StreamKind {
    match extension_of(name_or_url).as_deref() {
        Some("mp4" | "webm" | "mkv" | "mov" | "m4v" | "gifv") => StreamKind::Progressive,
        Some("m4a" | "mp3" | "opus" | "ogg" | "flac" | "wav") => StreamKind::AudioOnly,
        Some("jpg" | "jpeg" | "png" | "webp" | "gif" | "avif" | "bmp") => StreamKind::Image,
        Some("m3u8") => StreamKind::HlsPlaylist,
        Some("mpd") => StreamKind::DashManifest,
        _ => StreamKind::ArchiveOrFile,
    }
}
