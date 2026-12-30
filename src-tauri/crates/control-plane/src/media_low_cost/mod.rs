//! Ultra-Low-Cost Media Extraction (Tier 1 Native Rust + Tier 2 Short-Lived CLI).
//!
//! Enforces `AGENTS.md` #5 (zero silent cascade bails): every Tier 1 -> Tier 2 -> Tier 3
//! escalation produces a structured [`TierDecision`] with explicit [`FallbackReason`]
//! and [`TierTransition`] telemetry.

use serde::{Deserialize, Serialize};
use std::collections::BTreeMap;

pub mod router;
pub mod tier1_fast;
pub mod tier1_hosters;
pub mod tier1_manifests;
pub mod tier1_metadata;
pub mod tier2_cli;

#[cfg(test)]
mod tests;

pub use router::{MediaRouter, RouterCapabilities, TierDecision, TierTransition};

/// Progressive extraction tier selected for a media URL.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum MediaTier {
    Tier1RustFast,
    Tier2CliMetadata,
    Tier3PythonWorker,
}

/// Logical media stream kind handed off to `transfer-core` / `ffmpeg`.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum StreamKind {
    Progressive,
    VideoOnly,
    AudioOnly,
    Image,
    ArchiveOrFile,
    HlsPlaylist,
    DashManifest,
    Subtitle,
}

/// Explicit disqualifying reason when a tier declines or escalates (AGENTS.md #5).
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum FallbackReason {
    SignatureChallengeRequired,
    UnsupportedHost,
    CaptchaOrAuthRequired,
    EmptyManifest,
    MalformedPayload,
    BinaryUnavailable,
    CliExecutionFailed,
    RequiresInteractiveBrowser,
}

impl FallbackReason {
    /// Stable short telemetry code for structured logs (`shell.jsonl`).
    pub fn code(&self) -> &'static str {
        match self {
            Self::SignatureChallengeRequired => "sig_challenge",
            Self::UnsupportedHost => "unsupported_host",
            Self::CaptchaOrAuthRequired => "captcha_required",
            Self::EmptyManifest => "empty_manifest",
            Self::MalformedPayload => "malformed_payload",
            Self::BinaryUnavailable => "binary_unavailable",
            Self::CliExecutionFailed => "cli_execution_failed",
            Self::RequiresInteractiveBrowser => "interactive_browser_required",
        }
    }
}

/// Single downloadable media stream or file asset.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct MediaStream {
    pub url: String,
    pub kind: StreamKind,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub format_id: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub ext: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub mime: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub filename: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub filesize: Option<u64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub bandwidth: Option<u64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub width: Option<u32>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub height: Option<u32>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub vcodec: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub acodec: Option<String>,
    #[serde(default, skip_serializing_if = "BTreeMap::is_empty")]
    pub headers: BTreeMap<String, String>,
}

impl MediaStream {
    pub fn new(url: impl Into<String>, kind: StreamKind) -> Self {
        Self {
            url: url.into(),
            kind,
            format_id: None,
            ext: None,
            mime: None,
            filename: None,
            filesize: None,
            bandwidth: None,
            width: None,
            height: None,
            vcodec: None,
            acodec: None,
            headers: BTreeMap::new(),
        }
    }
}

/// Subtitle track associated with a [`MediaPlan`].
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct SubtitleTrack {
    pub lang: String,
    pub url: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub ext: Option<String>,
}

/// Best video + audio streams to be downloaded via `transfer-core` and muxed by `ffmpeg`.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct MuxPair {
    pub video: MediaStream,
    pub audio: MediaStream,
    pub target_container: String,
}

/// Normalized extraction plan ready for `transfer-core` + optional `ffmpeg` muxing.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct MediaPlan {
    pub source_url: String,
    pub extractor: String,
    pub tier: MediaTier,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub title: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub thumbnail: Option<String>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub streams: Vec<MediaStream>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub mux_pair: Option<MuxPair>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub subtitles: Vec<SubtitleTrack>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub segments: Vec<String>,
    pub requires_ffmpeg_mux: bool,
    #[serde(default, skip_serializing_if = "BTreeMap::is_empty")]
    pub headers: BTreeMap<String, String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub proxy_url: Option<String>,
}

impl MediaPlan {
    pub fn empty(
        source_url: impl Into<String>,
        extractor: impl Into<String>,
        tier: MediaTier,
        proxy_url: Option<&str>,
    ) -> Self {
        Self {
            source_url: source_url.into(),
            extractor: extractor.into(),
            tier,
            title: None,
            thumbnail: None,
            streams: Vec::new(),
            mux_pair: None,
            subtitles: Vec::new(),
            segments: Vec::new(),
            requires_ffmpeg_mux: false,
            headers: BTreeMap::new(),
            proxy_url: proxy_url
                .map(str::trim)
                .filter(|s| !s.is_empty())
                .map(ToOwned::to_owned),
        }
    }
}
