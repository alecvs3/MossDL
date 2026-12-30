//! Tier 2 short-lived standalone CLI command builders & JSON stdout parsers
//! for `yt-dlp` (`-J --no-download --no-warnings`) and `gallery-dl` (`-j`).

use super::tier1_fast::{extension_of, infer_stream_kind_from_name};
use super::{
    FallbackReason, MediaPlan, MediaStream, MediaTier, MuxPair, StreamKind, SubtitleTrack,
};
use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::collections::BTreeMap;
use std::path::{Path, PathBuf};
use std::process::Command;

/// Standalone metadata-only CLI tool invoked in Tier 2.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum CliToolKind {
    YtDlp,
    GalleryDl,
}

/// Route/proxy/auth options forwarded to short-lived Tier 2 CLI binaries.
#[derive(Debug, Clone, Default, PartialEq, Eq, Serialize, Deserialize)]
pub struct CliOptions {
    pub proxy_url: Option<String>,
    pub cookies_file: Option<PathBuf>,
    pub user_agent: Option<String>,
    pub extra_headers: BTreeMap<String, String>,
    pub playlist_limit: Option<u32>,
}

/// Constructed standalone CLI invocation ready for spawn or offline inspection.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct CliInvocation {
    pub tool: CliToolKind,
    pub program: PathBuf,
    pub args: Vec<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub proxy_url: Option<String>,
}

impl CliInvocation {
    pub fn to_std_command(&self) -> Command {
        let mut cmd = Command::new(&self.program);
        cmd.args(&self.args);
        cmd
    }
}

/// Resolves the expected binary path inside `<data_dir>/media-tools/`.
pub fn resolve_tool_binary(media_tools_dir: &Path, tool: CliToolKind) -> PathBuf {
    let name = match (tool, cfg!(windows)) {
        (CliToolKind::YtDlp, true) => "yt-dlp.exe",
        (CliToolKind::YtDlp, false) => "yt-dlp",
        (CliToolKind::GalleryDl, true) => "gallery-dl.exe",
        (CliToolKind::GalleryDl, false) => "gallery-dl",
    };
    media_tools_dir.join(name)
}

/// Builds a metadata-only `yt-dlp -J --no-download --no-warnings` CLI invocation.
pub fn build_ytdlp_command(
    binary_path: impl Into<PathBuf>,
    url: &str,
    opts: &CliOptions,
) -> CliInvocation {
    let mut args = vec!["-J".into(), "--no-download".into(), "--no-warnings".into()];
    let proxy = append_common_opts(&mut args, opts, true);
    args.extend(["--".into(), url.to_string()]);
    CliInvocation { tool: CliToolKind::YtDlp, program: binary_path.into(), args, proxy_url: proxy }
}

/// Builds a metadata-only `gallery-dl -j` CLI invocation.
pub fn build_gallerydl_command(
    binary_path: impl Into<PathBuf>,
    url: &str,
    opts: &CliOptions,
) -> CliInvocation {
    let mut args = vec!["-j".into()];
    let proxy = append_common_opts(&mut args, opts, false);
    args.extend(["--".into(), url.to_string()]);
    CliInvocation { tool: CliToolKind::GalleryDl, program: binary_path.into(), args, proxy_url: proxy }
}

fn append_common_opts(args: &mut Vec<String>, opts: &CliOptions, is_ytdlp: bool) -> Option<String> {
    let proxy = opts.proxy_url.as_deref().map(str::trim).filter(|s| !s.is_empty()).map(ToOwned::to_owned);
    if let Some(ref p) = proxy {
        args.extend(["--proxy".into(), p.clone()]);
    }
    if let Some(ref c) = opts.cookies_file {
        args.extend(["--cookies".into(), c.to_string_lossy().into_owned()]);
    }
    if let Some(ref ua) = opts.user_agent {
        let pair = if is_ytdlp { ["--user-agent".into(), ua.clone()] } else { ["-o".into(), format!("user-agent={ua}")] };
        args.extend(pair);
    }
    for (k, v) in &opts.extra_headers {
        let pair = if is_ytdlp { ["--add-headers".into(), format!("{k}:{v}")] } else { ["-o".into(), format!("headers.{k}={v}")] };
        args.extend(pair);
    }
    if let Some(limit) = opts.playlist_limit {
        let pair = if is_ytdlp { ["--playlist-end".into(), limit.to_string()] } else { ["--range".into(), format!("1-{limit}")] };
        args.extend(pair);
    } else if is_ytdlp {
        args.push("--no-playlist".into());
    }
    proxy
}

/// Parses `yt-dlp -J --no-download --no-warnings` JSON stdout into a [`MediaPlan`].
pub fn parse_ytdlp_json(
    source_url: &str,
    stdout: &str,
    proxy_url: Option<&str>,
) -> Result<MediaPlan, (FallbackReason, String)> {
    let root: Value = serde_json::from_str(stdout)
        .map_err(|e| (FallbackReason::MalformedPayload, format!("Invalid yt-dlp JSON: {e}")))?;
    let entry = if root.get("_type").and_then(Value::as_str) == Some("playlist") {
        root.get("entries")
            .and_then(Value::as_array)
            .and_then(|arr| arr.iter().find(|v| v.is_object()))
            .unwrap_or(&root)
    } else {
        &root
    };
    let extractor = entry
        .get("extractor")
        .or_else(|| entry.get("extractor_key"))
        .and_then(Value::as_str)
        .unwrap_or("yt_dlp");
    let mut plan = MediaPlan::empty(source_url, extractor, MediaTier::Tier2CliMetadata, proxy_url);
    plan.title = entry.get("title").and_then(Value::as_str).map(ToOwned::to_owned);
    plan.thumbnail = entry.get("thumbnail").and_then(Value::as_str).map(ToOwned::to_owned);
    plan.headers = extract_headers_map(entry.get("http_headers"));

    if let Some(subs) = entry.get("subtitles").and_then(Value::as_object) {
        for (lang, tracks) in subs {
            let best = tracks.as_array().and_then(|arr| {
                arr.iter()
                    .find(|t| t.get("ext").and_then(Value::as_str) == Some("vtt"))
                    .or_else(|| arr.first())
            });
            if let Some(u) = best.and_then(|b| b.get("url")).and_then(Value::as_str) {
                plan.subtitles.push(SubtitleTrack {
                    lang: lang.clone(),
                    url: u.to_string(),
                    ext: best.and_then(|b| b.get("ext")).and_then(Value::as_str).map(ToOwned::to_owned),
                });
            }
        }
    }

    if let Some(formats) = entry.get("formats").and_then(Value::as_array) {
        plan.streams.extend(formats.iter().filter_map(|f| parse_ytdlp_format(f, &plan.headers)));
    } else if let Some(st) = parse_ytdlp_format(entry, &plan.headers) {
        plan.streams.push(st);
    }

    let req_pair = entry.get("requested_formats").and_then(Value::as_array).and_then(|req| {
        let parsed: Vec<MediaStream> = req.iter().filter_map(|f| parse_ytdlp_format(f, &plan.headers)).collect();
        select_best_mux_pair(&parsed)
    });
    plan.mux_pair = req_pair.or_else(|| select_best_mux_pair(&plan.streams));
    plan.requires_ffmpeg_mux = plan.mux_pair.is_some();

    if plan.streams.is_empty() && plan.mux_pair.is_none() {
        return Err((FallbackReason::EmptyManifest, "yt-dlp JSON had no formats".into()));
    }
    Ok(plan)
}

/// Parses `gallery-dl -j` JSON stdout into a [`MediaPlan`].
pub fn parse_gallerydl_json(
    source_url: &str,
    stdout: &str,
    proxy_url: Option<&str>,
) -> Result<MediaPlan, (FallbackReason, String)> {
    let items: Vec<Value> = serde_json::from_str::<Vec<Value>>(stdout).or_else(|err| {
        stdout.lines().map(str::trim).filter(|l| !l.is_empty()).map(|l| {
            serde_json::from_str(l)
                .map_err(|_| (FallbackReason::MalformedPayload, format!("Invalid gallery-dl JSON: {err}")))
        }).collect()
    })?;

    let mut plan = MediaPlan::empty(source_url, "gallery_dl", MediaTier::Tier2CliMetadata, proxy_url);
    for entry in &items {
        let Some(arr) = entry.as_array() else { continue };
        match arr.first().and_then(Value::as_u64).unwrap_or(0) {
            2 => {
                if let Some(meta) = arr.get(1) {
                    if let Some(cat) = meta.get("category").and_then(Value::as_str) {
                        plan.extractor = format!("gallery_dl:{cat}");
                    }
                    if plan.title.is_none() {
                        plan.title = meta
                            .get("title")
                            .or_else(|| meta.get("gallery_title"))
                            .or_else(|| meta.get("post_title"))
                            .or_else(|| meta.get("description"))
                            .and_then(Value::as_str)
                            .map(ToOwned::to_owned);
                    }
                }
            }
            3 => {
                let Some(url) = arr.get(1).and_then(Value::as_str) else { continue };
                let meta = arr.get(2).unwrap_or(&Value::Null);
                let ext = meta.get("extension").and_then(Value::as_str).map(|s| s.to_ascii_lowercase()).or_else(|| extension_of(url));
                let filename = meta.get("filename").and_then(Value::as_str).map(|stem| match ext.as_deref() {
                    Some(e) if !stem.to_ascii_lowercase().ends_with(&format!(".{e}")) => format!("{stem}.{e}"),
                    _ => stem.to_string(),
                });
                let kind = filename.as_deref().map(infer_stream_kind_from_name).unwrap_or_else(|| infer_stream_kind_from_name(url));
                let mut st = MediaStream::new(url, kind);
                st.filename = filename;
                st.ext = ext;
                st.filesize = meta.get("filesize").and_then(Value::as_u64);
                st.width = meta.get("width").and_then(Value::as_u64).map(|n| n as u32);
                st.height = meta.get("height").and_then(Value::as_u64).map(|n| n as u32);
                st.headers = extract_headers_map(meta.get("_http_headers").or_else(|| meta.get("headers")));
                plan.streams.push(st);
            }
            _ => {}
        }
    }
    if plan.streams.is_empty() {
        return Err((FallbackReason::EmptyManifest, "gallery-dl JSON had no media entries".into()));
    }
    Ok(plan)
}

fn parse_ytdlp_format(fmt: &Value, default_headers: &BTreeMap<String, String>) -> Option<MediaStream> {
    let url = fmt.get("url").and_then(Value::as_str)?.trim();
    if url.is_empty() {
        return None;
    }
    let vcodec = normalize_codec(fmt.get("vcodec").and_then(Value::as_str));
    let acodec = normalize_codec(fmt.get("acodec").and_then(Value::as_str));
    let proto = fmt.get("protocol").and_then(Value::as_str).unwrap_or("");
    let kind = match (&vcodec, &acodec) {
        (Some(_), Some(_)) => StreamKind::Progressive,
        (Some(_), None) => StreamKind::VideoOnly,
        (None, Some(_)) => StreamKind::AudioOnly,
        (None, None) if proto.contains("m3u8") || url.to_ascii_lowercase().ends_with(".m3u8") => StreamKind::HlsPlaylist,
        (None, None) => StreamKind::Progressive,
    };
    let mut headers = default_headers.clone();
    headers.extend(extract_headers_map(fmt.get("http_headers")));
    let mut st = MediaStream::new(url, kind);
    st.format_id = fmt.get("format_id").and_then(Value::as_str).map(ToOwned::to_owned);
    st.ext = fmt.get("ext").and_then(Value::as_str).map(ToOwned::to_owned);
    st.filesize = fmt.get("filesize").or_else(|| fmt.get("filesize_approx")).and_then(Value::as_u64);
    st.bandwidth = fmt
        .get("tbr").or_else(|| fmt.get("vbr")).or_else(|| fmt.get("abr"))
        .and_then(Value::as_f64)
        .map(|kbps| (kbps.max(0.0) * 1000.0) as u64);
    st.width = fmt.get("width").and_then(Value::as_u64).map(|n| n as u32);
    st.height = fmt.get("height").and_then(Value::as_u64).map(|n| n as u32);
    st.vcodec = vcodec;
    st.acodec = acodec;
    st.headers = headers;
    Some(st)
}

fn select_best_mux_pair(streams: &[MediaStream]) -> Option<MuxPair> {
    let video = streams.iter().filter(|s| s.kind == StreamKind::VideoOnly)
        .max_by_key(|s| (s.height.unwrap_or(0), s.bandwidth.unwrap_or(0)))
        .cloned()?;
    let audio = streams.iter().filter(|s| s.kind == StreamKind::AudioOnly)
        .max_by_key(|s| s.bandwidth.unwrap_or(0))
        .cloned()?;
    let target_container = match (video.ext.as_deref(), audio.ext.as_deref()) {
        (Some("mp4"), Some("m4a" | "mp4")) => "mp4",
        (Some("webm"), Some("webm" | "opus")) => "webm",
        _ => "mkv",
    }
    .to_string();
    Some(MuxPair { video, audio, target_container })
}

fn normalize_codec(raw: Option<&str>) -> Option<String> {
    raw.map(str::trim).filter(|s| !s.is_empty() && !s.eq_ignore_ascii_case("none")).map(ToOwned::to_owned)
}

fn extract_headers_map(val: Option<&Value>) -> BTreeMap<String, String> {
    let mut map = BTreeMap::new();
    if let Some(obj) = val.and_then(Value::as_object) {
        for (k, v) in obj {
            if let Some(s) = v.as_str() {
                map.insert(k.clone(), s.to_string());
            }
        }
    }
    map
}
