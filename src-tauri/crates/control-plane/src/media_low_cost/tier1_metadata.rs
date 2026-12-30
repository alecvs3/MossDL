//! Pure offline generic OpenGraph HTML & oEmbed JSON metadata extractors plus shared
//! URI/XML/HTML utility helpers for Tier 1 parsers.

use super::{FallbackReason, MediaPlan, MediaStream, MediaTier, StreamKind};
use serde_json::Value;
use url::Url;

pub(crate) fn resolve_uri(base_url: &str, candidate: &str) -> String {
    let trimmed = candidate.trim();
    if trimmed.is_empty() {
        return String::new();
    }
    if let Ok(base) = Url::parse(base_url) {
        if let Ok(joined) = base.join(trimmed) {
            return joined.to_string();
        }
    }
    trimmed.to_string()
}

pub(crate) fn unescape_html_entities(input: &str) -> String {
    input
        .replace("&amp;", "&")
        .replace("&quot;", "\"")
        .replace("&#39;", "'")
        .replace("&#x27;", "'")
        .replace("&lt;", "<")
        .replace("&gt;", ">")
}

pub(crate) fn get_xml_attr(tag: &str, attr_name: &str) -> Option<String> {
    let lower = tag.to_ascii_lowercase();
    let needle = format!("{}=", attr_name.to_ascii_lowercase());
    let mut search = 0usize;
    while let Some(pos) = lower[search..].find(&needle) {
        let idx = search + pos;
        let boundary_ok = idx == 0
            || tag.as_bytes()[idx - 1].is_ascii_whitespace()
            || tag.as_bytes()[idx - 1] == b'<';
        let val_start = idx + needle.len();
        search = val_start;
        if !boundary_ok || val_start >= tag.len() {
            continue;
        }
        let quote = tag.as_bytes()[val_start];
        if quote == b'"' || quote == b'\'' {
            let rest = &tag[val_start + 1..];
            if let Some(end_q) = rest.find(quote as char) {
                return Some(rest[..end_q].to_string());
            }
        }
    }
    None
}

/// Extracts OpenGraph (`og:video`, `og:image`, `og:title`) media metadata from raw HTML.
pub fn parse_opengraph_html(
    page_url: &str,
    html: &str,
    proxy_url: Option<&str>,
) -> Result<MediaPlan, (FallbackReason, String)> {
    let mut plan = MediaPlan::empty(page_url, "opengraph", MediaTier::Tier1RustFast, proxy_url);
    let mut video_url: Option<String> = None;
    let mut video_mime: Option<String> = None;
    let mut video_w: Option<u32> = None;
    let mut video_h: Option<u32> = None;
    let mut image_url: Option<String> = None;

    let lower = html.to_ascii_lowercase();
    let mut offset = 0usize;
    while let Some(rel) = lower[offset..].find("<meta") {
        let start = offset + rel;
        let Some(rel_gt) = html[start..].find('>') else {
            break;
        };
        let end = start + rel_gt + 1;
        let tag = &html[start..end];
        let prop = get_xml_attr(tag, "property")
            .or_else(|| get_xml_attr(tag, "name"))
            .unwrap_or_default()
            .to_ascii_lowercase();
        let content = get_xml_attr(tag, "content").map(|c| unescape_html_entities(&c));
        if let Some(val) = content.filter(|v| !v.trim().is_empty()) {
            match prop.as_str() {
                "og:title" | "twitter:title" if plan.title.is_none() => plan.title = Some(val),
                "og:video:secure_url" | "og:video:url" | "og:video" | "twitter:player:stream"
                    if video_url.is_none() =>
                {
                    video_url = Some(resolve_uri(page_url, &val));
                }
                "og:video:type" if video_mime.is_none() => video_mime = Some(val),
                "og:video:width" if video_w.is_none() => video_w = val.parse().ok(),
                "og:video:height" if video_h.is_none() => video_h = val.parse().ok(),
                "og:image:secure_url" | "og:image:url" | "og:image" | "twitter:image"
                    if image_url.is_none() =>
                {
                    image_url = Some(resolve_uri(page_url, &val));
                }
                _ => {}
            }
        }
        offset = end;
    }

    plan.thumbnail = image_url.clone();
    if let Some(vurl) = video_url {
        let mut s = MediaStream::new(vurl, StreamKind::Progressive);
        s.mime = video_mime;
        s.width = video_w;
        s.height = video_h;
        plan.streams.push(s);
    } else if let Some(iurl) = image_url {
        plan.streams.push(MediaStream::new(iurl, StreamKind::Image));
    }

    if plan.streams.is_empty() {
        if lower.contains("cf-turnstile")
            || lower.contains("challenge-platform")
            || lower.contains("g-recaptcha")
            || lower.contains("h-captcha")
        {
            return Err((
                FallbackReason::CaptchaOrAuthRequired,
                "HTML response is a CAPTCHA/anti-bot interstitial".to_string(),
            ));
        }
        return Err((
            FallbackReason::EmptyManifest,
            "HTML page contained no og:video or og:image media tags".to_string(),
        ));
    }
    Ok(plan)
}

/// Extracts direct media from an oEmbed JSON response.
pub fn parse_oembed_json(
    page_url: &str,
    json_str: &str,
    proxy_url: Option<&str>,
) -> Result<MediaPlan, (FallbackReason, String)> {
    let val: Value = serde_json::from_str(json_str)
        .map_err(|e| (FallbackReason::MalformedPayload, format!("Invalid oEmbed JSON: {e}")))?;
    let mut plan = MediaPlan::empty(page_url, "oembed", MediaTier::Tier1RustFast, proxy_url);
    plan.title = val.get("title").and_then(Value::as_str).map(ToOwned::to_owned);
    plan.thumbnail = val
        .get("thumbnail_url")
        .and_then(Value::as_str)
        .map(|u| resolve_uri(page_url, u));

    let oembed_type = val.get("type").and_then(Value::as_str).unwrap_or("");
    if let Some(media_url) = val.get("url").and_then(Value::as_str) {
        let kind = if oembed_type.eq_ignore_ascii_case("photo") {
            StreamKind::Image
        } else {
            StreamKind::Progressive
        };
        let mut s = MediaStream::new(resolve_uri(page_url, media_url), kind);
        s.width = val.get("width").and_then(Value::as_u64).map(|n| n as u32);
        s.height = val.get("height").and_then(Value::as_u64).map(|n| n as u32);
        plan.streams.push(s);
    }

    if plan.streams.is_empty() {
        return Err((
            FallbackReason::EmptyManifest,
            format!("oEmbed type '{oembed_type}' has no direct media URL"),
        ));
    }
    Ok(plan)
}
