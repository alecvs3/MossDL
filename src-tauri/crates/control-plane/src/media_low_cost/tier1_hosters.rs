//! Pure offline Tier 1 JSON/HTTP payload parsers for high-traffic hosts:
//! Reddit, Imgur, Gofile, Pixeldrain lists, Buzzheavier, and Archive.org.

use super::tier1_fast::{extension_of, infer_stream_kind_from_name};
use super::tier1_metadata::{resolve_uri, unescape_html_entities};
use super::{FallbackReason, MediaPlan, MediaStream, MediaTier, StreamKind};
use serde_json::Value;

fn parse_json(json_str: &str, label: &str) -> Result<Value, (FallbackReason, String)> {
    serde_json::from_str(json_str)
        .map_err(|e| (FallbackReason::MalformedPayload, format!("Invalid {label} JSON: {e}")))
}

fn opt_str(v: &Value, key: &str) -> Option<String> {
    v.get(key).and_then(Value::as_str).map(ToOwned::to_owned)
}

fn opt_u32(v: &Value, key: &str) -> Option<u32> {
    v.get(key).and_then(Value::as_u64).map(|n| n as u32)
}

/// Parses Reddit `.json` post payload (`data.children[0].data` -> video, image, or gallery).
pub fn parse_reddit_json(
    source_url: &str,
    json_str: &str,
    proxy_url: Option<&str>,
) -> Result<MediaPlan, (FallbackReason, String)> {
    let root = parse_json(json_str, "Reddit")?;
    let listing = root.as_array().and_then(|arr| arr.first()).unwrap_or(&root);
    let post = listing.pointer("/data/children/0/data").ok_or_else(|| {
        (FallbackReason::EmptyManifest, "Reddit JSON missing data.children[0].data".into())
    })?;

    let mut plan = MediaPlan::empty(source_url, "reddit", MediaTier::Tier1RustFast, proxy_url);
    plan.title = opt_str(post, "title");
    plan.thumbnail = opt_str(post, "thumbnail").filter(|t| t.starts_with("http"));

    let rvideo = post
        .pointer("/secure_media/reddit_video")
        .or_else(|| post.pointer("/media/reddit_video"))
        .or_else(|| post.pointer("/crosspost_parent_list/0/secure_media/reddit_video"));
    if let Some(rv) = rvideo {
        if let Some(fb) = rv.get("fallback_url").and_then(Value::as_str) {
            let mut st = MediaStream::new(unescape_html_entities(fb), StreamKind::VideoOnly);
            st.ext = Some("mp4".into());
            st.width = opt_u32(rv, "width");
            st.height = opt_u32(rv, "height");
            plan.streams.push(st);
        }
        if let Some(hls) = rv.get("hls_url").and_then(Value::as_str) {
            let mut st = MediaStream::new(unescape_html_entities(hls), StreamKind::HlsPlaylist);
            st.ext = Some("m3u8".into());
            plan.streams.push(st);
        }
    }

    if post.get("is_gallery").and_then(Value::as_bool) == Some(true) {
        if let (Some(items), Some(meta)) = (
            post.pointer("/gallery_data/items").and_then(Value::as_array),
            post.get("media_metadata").and_then(Value::as_object),
        ) {
            for item in items {
                let Some(mid) = item.get("media_id").and_then(Value::as_str) else { continue };
                let Some(src) = meta.get(mid).and_then(|e| e.get("s")) else { continue };
                let raw_u = src
                    .get("mp4")
                    .or_else(|| src.get("u"))
                    .or_else(|| src.get("gif"))
                    .and_then(Value::as_str);
                if let Some(u) = raw_u {
                    let kind = if src.get("mp4").is_some() { StreamKind::Progressive } else { StreamKind::Image };
                    let mut st = MediaStream::new(unescape_html_entities(u), kind);
                    st.format_id = Some(mid.to_string());
                    st.width = opt_u32(src, "x");
                    st.height = opt_u32(src, "y");
                    plan.streams.push(st);
                }
            }
        }
    }

    if plan.streams.is_empty() {
        if let Some(dest) = post.get("url_overridden_by_dest").and_then(Value::as_str) {
            let kind = infer_stream_kind_from_name(dest);
            if matches!(kind, StreamKind::Image | StreamKind::Progressive) || dest.contains("i.redd.it/") {
                let mut st = MediaStream::new(unescape_html_entities(dest), kind);
                st.ext = extension_of(dest);
                plan.streams.push(st);
            }
        }
    }
    if plan.streams.is_empty() {
        return Err((FallbackReason::EmptyManifest, "Reddit JSON post contained no direct media".into()));
    }
    Ok(plan)
}

/// Parses Imgur v3 (`data`/`data.images`) or post/v1 (`media`) JSON metadata.
pub fn parse_imgur_json(
    source_url: &str,
    json_str: &str,
    proxy_url: Option<&str>,
) -> Result<MediaPlan, (FallbackReason, String)> {
    let root = parse_json(json_str, "Imgur")?;
    let mut plan = MediaPlan::empty(source_url, "imgur", MediaTier::Tier1RustFast, proxy_url);
    let data = root.get("data").unwrap_or(&root);
    plan.title = opt_str(data, "title");

    let items: Vec<&Value> = if let Some(arr) = data.get("images").and_then(Value::as_array) {
        arr.iter().collect()
    } else if let Some(arr) = data.get("media").and_then(Value::as_array) {
        arr.iter().collect()
    } else if data.get("link").is_some() || data.get("url").is_some() {
        vec![data]
    } else {
        Vec::new()
    };

    for item in items {
        let best_url = item
            .get("mp4").and_then(Value::as_str).filter(|s| !s.is_empty())
            .or_else(|| item.get("link").and_then(Value::as_str))
            .or_else(|| item.get("url").and_then(Value::as_str));
        let Some(u) = best_url else { continue };
        let mut st = MediaStream::new(u, infer_stream_kind_from_name(u));
        st.format_id = opt_str(item, "id");
        st.mime = opt_str(item, "type").or_else(|| opt_str(item, "mime_type"));
        st.filesize = item.get("size").and_then(Value::as_u64);
        st.width = opt_u32(item, "width");
        st.height = opt_u32(item, "height");
        st.ext = extension_of(u);
        plan.streams.push(st);
    }
    if plan.streams.is_empty() {
        return Err((FallbackReason::EmptyManifest, "Imgur JSON contained no media items".into()));
    }
    Ok(plan)
}

/// Parses Gofile `/contents/{id}` JSON response.
pub fn parse_gofile_json(
    source_url: &str,
    json_str: &str,
    proxy_url: Option<&str>,
) -> Result<MediaPlan, (FallbackReason, String)> {
    let root = parse_json(json_str, "Gofile")?;
    let status = root.get("status").and_then(Value::as_str).unwrap_or("");
    if status.contains("password") || status.contains("notPublic") || status.contains("unauthorized") {
        return Err((FallbackReason::CaptchaOrAuthRequired, format!("Gofile auth required (status={status})")));
    }
    if status != "ok" {
        return Err((FallbackReason::MalformedPayload, format!("Gofile API status '{status}'")));
    }
    let data = root.get("data").unwrap_or(&Value::Null);
    if data.get("passwordStatus").and_then(Value::as_str) == Some("passwordRequired") {
        return Err((FallbackReason::CaptchaOrAuthRequired, "Gofile folder is password-protected".into()));
    }

    let mut plan = MediaPlan::empty(source_url, "gofile", MediaTier::Tier1RustFast, proxy_url);
    plan.title = opt_str(data, "name");
    if let Some(children) = data.get("children").and_then(Value::as_object) {
        let mut entries: Vec<&Value> = children.values().collect();
        entries.sort_by_key(|v| v.get("name").and_then(Value::as_str).unwrap_or(""));
        for child in entries {
            if child.get("type").and_then(Value::as_str) != Some("file") {
                continue;
            }
            let Some(link) = child.get("link").and_then(Value::as_str) else { continue };
            let name = child.get("name").and_then(Value::as_str);
            let mut st = MediaStream::new(link, StreamKind::ArchiveOrFile);
            st.filename = name.map(ToOwned::to_owned);
            st.ext = name.and_then(extension_of);
            st.filesize = child.get("size").and_then(Value::as_u64);
            st.mime = opt_str(child, "mimetype");
            plan.streams.push(st);
        }
    }
    if plan.streams.is_empty() {
        return Err((FallbackReason::EmptyManifest, "Gofile folder contained no downloadable files".into()));
    }
    Ok(plan)
}

/// Parses Pixeldrain `/api/list/{id}` JSON into direct `/api/file/{id}` streams.
pub fn parse_pixeldrain_list_json(
    source_url: &str,
    json_str: &str,
    proxy_url: Option<&str>,
) -> Result<MediaPlan, (FallbackReason, String)> {
    let root = parse_json(json_str, "Pixeldrain")?;
    if root.get("success").and_then(Value::as_bool) == Some(false) {
        return Err((FallbackReason::CaptchaOrAuthRequired, "Pixeldrain API returned success=false".into()));
    }
    let mut plan = MediaPlan::empty(source_url, "pixeldrain", MediaTier::Tier1RustFast, proxy_url);
    plan.title = opt_str(&root, "title");
    if let Some(files) = root.get("files").and_then(Value::as_array) {
        for f in files {
            let Some(id) = f.get("id").and_then(Value::as_str) else { continue };
            let name = f.get("name").and_then(Value::as_str);
            let kind = name.map(infer_stream_kind_from_name).unwrap_or(StreamKind::ArchiveOrFile);
            let mut st = MediaStream::new(format!("https://pixeldrain.com/api/file/{id}"), kind);
            st.format_id = Some(id.to_string());
            st.filename = name.map(ToOwned::to_owned);
            st.ext = name.and_then(extension_of);
            st.filesize = f.get("size").and_then(Value::as_u64);
            st.mime = opt_str(f, "mime_type");
            plan.streams.push(st);
        }
    }
    if plan.streams.is_empty() {
        return Err((FallbackReason::EmptyManifest, "Pixeldrain list contained no files".into()));
    }
    Ok(plan)
}

/// Parses Buzzheavier `/download` `HX-Redirect` header or HTML body.
pub fn parse_buzzheavier_response(
    source_url: &str,
    hx_redirect: Option<&str>,
    html_body: &str,
    proxy_url: Option<&str>,
) -> Result<MediaPlan, (FallbackReason, String)> {
    let mut plan = MediaPlan::empty(source_url, "buzzheavier", MediaTier::Tier1RustFast, proxy_url);
    plan.headers.insert("Referer".into(), source_url.to_string());
    if let Some(loc) = hx_redirect.map(str::trim).filter(|s| !s.is_empty()) {
        let mut st = MediaStream::new(resolve_uri(source_url, loc), StreamKind::ArchiveOrFile);
        st.headers.insert("Referer".into(), source_url.to_string());
        plan.streams.push(st);
        return Ok(plan);
    }
    let lower = html_body.to_ascii_lowercase();
    if lower.contains("cf-turnstile") || lower.contains("rate limit") {
        return Err((FallbackReason::CaptchaOrAuthRequired, "Buzzheavier presented a challenge".into()));
    }
    Err((FallbackReason::EmptyManifest, "Buzzheavier missing HX-Redirect download target".into()))
}

/// Parses Archive.org `/metadata/{id}` JSON, skipping system metadata XML/SQLite files.
pub fn parse_archive_org_metadata(
    source_url: &str,
    json_str: &str,
    proxy_url: Option<&str>,
) -> Result<MediaPlan, (FallbackReason, String)> {
    let root = parse_json(json_str, "Archive.org")?;
    let id = root.pointer("/metadata/identifier").and_then(Value::as_str).unwrap_or("");
    let mut plan = MediaPlan::empty(source_url, "archive_org", MediaTier::Tier1RustFast, proxy_url);
    plan.title = root.pointer("/metadata/title").and_then(Value::as_str).map(ToOwned::to_owned);

    let files = root.get("files").and_then(Value::as_array).map(Vec::as_slice).unwrap_or(&[]);
    let is_sys = |f: &&Value| {
        let lc = f.get("name").and_then(Value::as_str).unwrap_or("").to_ascii_lowercase();
        lc.ends_with("_meta.xml") || lc.ends_with("_files.xml") || lc.ends_with("_meta.sqlite")
            || lc.ends_with("_reviews.xml") || lc.ends_with(".torrent")
    };
    let originals: Vec<&Value> = files
        .iter()
        .filter(|f| f.get("source").and_then(Value::as_str) == Some("original") && !is_sys(f))
        .collect();
    let chosen = if originals.is_empty() { files.iter().filter(|f| !is_sys(f)).collect() } else { originals };

    for f in chosen {
        let Some(name) = f.get("name").and_then(Value::as_str) else { continue };
        if id.is_empty() {
            continue;
        }
        let encoded = name.trim_start_matches('/').replace(' ', "%20");
        let mut st = MediaStream::new(format!("https://archive.org/download/{id}/{encoded}"), infer_stream_kind_from_name(name));
        st.filename = Some(name.to_string());
        st.ext = extension_of(name);
        st.filesize = f.get("size").and_then(|v| v.as_u64().or_else(|| v.as_str().and_then(|s| s.parse().ok())));
        plan.streams.push(st);
    }
    if plan.streams.is_empty() {
        return Err((FallbackReason::EmptyManifest, "Archive.org metadata had no content files".into()));
    }
    Ok(plan)
}
