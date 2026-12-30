//! Pure offline Tier 1 streaming manifest parsers for HLS (`.m3u8`) and DASH (`.mpd`).

use super::tier1_metadata::{get_xml_attr, resolve_uri, unescape_html_entities};
use super::{
    FallbackReason, MediaPlan, MediaStream, MediaTier, MuxPair, StreamKind, SubtitleTrack,
};

/// Parses an HLS `.m3u8` master or media playlist into a [`MediaPlan`].
pub fn parse_hls_manifest(
    manifest_url: &str,
    body: &str,
    proxy_url: Option<&str>,
) -> Result<MediaPlan, (FallbackReason, String)> {
    let mut plan = MediaPlan::empty(manifest_url, "hls", MediaTier::Tier1RustFast, proxy_url);
    let mut lines = body.lines().map(str::trim).filter(|l| !l.is_empty());
    if !lines.next().unwrap_or("").starts_with("#EXTM3U") {
        return Err((
            FallbackReason::MalformedPayload,
            "HLS playlist missing #EXTM3U header".to_string(),
        ));
    }

    let mut pending: Option<MediaStream> = None;
    for line in lines {
        if line.starts_with("#EXT-X-KEY:") {
            let up = line.to_ascii_uppercase();
            if up.contains("SAMPLE-AES")
                || up.contains("WIDEVINE")
                || up.contains("FAIRPLAY")
                || up.contains("PLAYREADY")
            {
                return Err((
                    FallbackReason::CaptchaOrAuthRequired,
                    "DRM-protected HLS playlist declined in Tier 1".to_string(),
                ));
            }
        } else if let Some(attrs) = line.strip_prefix("#EXT-X-STREAM-INF:") {
            let mut st = MediaStream::new(String::new(), StreamKind::HlsPlaylist);
            st.ext = Some("m3u8".to_string());
            st.bandwidth = parse_m3u8_attr(attrs, "BANDWIDTH")
                .or_else(|| parse_m3u8_attr(attrs, "AVERAGE-BANDWIDTH"))
                .and_then(|v| v.parse().ok());
            if let Some(res) = parse_m3u8_attr(attrs, "RESOLUTION") {
                if let Some((w, h)) = res.split_once('x').or_else(|| res.split_once('X')) {
                    st.width = w.parse().ok();
                    st.height = h.parse().ok();
                }
            }
            st.vcodec = parse_m3u8_attr(attrs, "CODECS");
            pending = Some(st);
        } else if let Some(attrs) = line.strip_prefix("#EXT-X-MEDIA:") {
            let mtype = parse_m3u8_attr(attrs, "TYPE").unwrap_or_default();
            if let Some(uri) = parse_m3u8_attr(attrs, "URI") {
                let resolved = resolve_uri(manifest_url, &uri);
                if mtype.eq_ignore_ascii_case("AUDIO") {
                    let mut audio = MediaStream::new(resolved, StreamKind::AudioOnly);
                    audio.ext = Some("m3u8".to_string());
                    audio.format_id = parse_m3u8_attr(attrs, "GROUP-ID");
                    plan.streams.push(audio);
                } else if mtype.eq_ignore_ascii_case("SUBTITLES") {
                    plan.subtitles.push(SubtitleTrack {
                        lang: parse_m3u8_attr(attrs, "LANGUAGE").unwrap_or_else(|| "und".into()),
                        url: resolved,
                        ext: Some("vtt".to_string()),
                    });
                }
            }
        } else if let Some(attrs) = line.strip_prefix("#EXT-X-MAP:") {
            if let Some(uri) = parse_m3u8_attr(attrs, "URI") {
                plan.segments.push(resolve_uri(manifest_url, &uri));
            }
        } else if !line.starts_with('#') {
            let resolved = resolve_uri(manifest_url, line);
            if let Some(mut variant) = pending.take() {
                variant.url = resolved;
                plan.streams.push(variant);
            } else {
                plan.segments.push(resolved);
            }
        }
    }

    plan.streams
        .sort_by(|a, b| b.bandwidth.unwrap_or(0).cmp(&a.bandwidth.unwrap_or(0)));
    if plan.streams.is_empty() && !plan.segments.is_empty() {
        let mut media = MediaStream::new(manifest_url, StreamKind::HlsPlaylist);
        media.ext = Some("m3u8".to_string());
        plan.streams.push(media);
    }
    if plan.streams.is_empty() && plan.segments.is_empty() {
        return Err((
            FallbackReason::EmptyManifest,
            "HLS playlist contained neither variants nor segments".to_string(),
        ));
    }
    Ok(plan)
}

/// Parses a DASH `.mpd` XML manifest, extracting video/audio representations and [`MuxPair`].
pub fn parse_dash_manifest(
    manifest_url: &str,
    xml: &str,
    proxy_url: Option<&str>,
) -> Result<MediaPlan, (FallbackReason, String)> {
    let lower = xml.to_ascii_lowercase();
    if !lower.contains("<mpd") {
        return Err((
            FallbackReason::MalformedPayload,
            "DASH manifest missing <MPD> root element".to_string(),
        ));
    }
    if lower.contains("edef8ba9-79d6-4ace-a3c8-27dcd51d21ed")
        || lower.contains("9a04f079-9840-4286-ab92-e65be0885f95")
    {
        return Err((
            FallbackReason::CaptchaOrAuthRequired,
            "DRM ContentProtection detected in DASH manifest".to_string(),
        ));
    }

    let mut plan = MediaPlan::empty(manifest_url, "dash", MediaTier::Tier1RustFast, proxy_url);
    let header_slice = lower.find("<period").map(|i| &xml[..i]).unwrap_or(xml);
    let root_base = extract_first_tag_text(header_slice, "BaseURL")
        .map(|b| resolve_uri(manifest_url, &unescape_html_entities(&b)))
        .unwrap_or_else(|| manifest_url.to_string());

    let mut offset = 0usize;
    let mut adapt_mime: Option<String> = None;
    while let Some(rel_lt) = xml[offset..].find('<') {
        let start = offset + rel_lt;
        let Some(rel_gt) = xml[start..].find('>') else {
            break;
        };
        let end = start + rel_gt + 1;
        let tag = &xml[start..end];
        let tag_lc = tag.to_ascii_lowercase();

        if tag_lc.starts_with("<adaptationset") {
            adapt_mime =
                get_xml_attr(tag, "mimeType").or_else(|| get_xml_attr(tag, "contentType"));
        } else if tag_lc.starts_with("</adaptationset") {
            adapt_mime = None;
        } else if tag_lc.starts_with("<representation") {
            let block = if tag.ends_with("/>") {
                tag
            } else if let Some(rel_end) = lower[end..].find("</representation>") {
                &xml[start..end + rel_end + "</representation>".len()]
            } else {
                tag
            };
            let mime = get_xml_attr(tag, "mimeType").or_else(|| adapt_mime.clone());
            let rep_url = extract_first_tag_text(block, "BaseURL")
                .or_else(|| extract_segment_template_url(block))
                .map(|u| resolve_uri(&root_base, &unescape_html_entities(&u)));
            if let Some(url) = rep_url {
                let mime_lc = mime.as_deref().unwrap_or("").to_ascii_lowercase();
                let kind = if mime_lc.starts_with("audio") {
                    StreamKind::AudioOnly
                } else if mime_lc.starts_with("video") {
                    StreamKind::VideoOnly
                } else {
                    StreamKind::DashManifest
                };
                let mut st = MediaStream::new(url, kind);
                st.format_id = get_xml_attr(tag, "id");
                st.bandwidth = get_xml_attr(tag, "bandwidth").and_then(|v| v.parse().ok());
                st.width = get_xml_attr(tag, "width").and_then(|v| v.parse().ok());
                st.height = get_xml_attr(tag, "height").and_then(|v| v.parse().ok());
                st.mime = mime;
                let codecs = get_xml_attr(tag, "codecs");
                if kind == StreamKind::AudioOnly {
                    st.acodec = codecs;
                    st.ext = Some("m4a".to_string());
                } else if kind == StreamKind::VideoOnly {
                    st.vcodec = codecs;
                    st.ext = Some("mp4".to_string());
                }
                plan.streams.push(st);
            }
        }
        offset = end;
    }

    plan.streams
        .sort_by(|a, b| b.bandwidth.unwrap_or(0).cmp(&a.bandwidth.unwrap_or(0)));
    let best_v = plan.streams.iter().find(|s| s.kind == StreamKind::VideoOnly).cloned();
    let best_a = plan.streams.iter().find(|s| s.kind == StreamKind::AudioOnly).cloned();
    if let (Some(video), Some(audio)) = (best_v, best_a) {
        plan.mux_pair = Some(MuxPair {
            video,
            audio,
            target_container: "mp4".to_string(),
        });
        plan.requires_ffmpeg_mux = true;
    }
    if plan.streams.is_empty() {
        return Err((
            FallbackReason::EmptyManifest,
            "DASH manifest contained no Representation URLs".to_string(),
        ));
    }
    Ok(plan)
}

fn parse_m3u8_attr(attrs: &str, key: &str) -> Option<String> {
    let bytes = attrs.as_bytes();
    let mut i = 0usize;
    while i < bytes.len() {
        while i < bytes.len() && (bytes[i] == b',' || bytes[i].is_ascii_whitespace()) {
            i += 1;
        }
        let k_start = i;
        while i < bytes.len() && bytes[i] != b'=' && bytes[i] != b',' {
            i += 1;
        }
        let k = attrs[k_start..i].trim();
        if i >= bytes.len() || bytes[i] != b'=' {
            continue;
        }
        i += 1;
        let val = if i < bytes.len() && bytes[i] == b'"' {
            i += 1;
            let v_start = i;
            while i < bytes.len() && bytes[i] != b'"' {
                i += 1;
            }
            let slice = &attrs[v_start..i];
            if i < bytes.len() {
                i += 1;
            }
            slice
        } else {
            let v_start = i;
            while i < bytes.len() && bytes[i] != b',' {
                i += 1;
            }
            attrs[v_start..i].trim()
        };
        if k.eq_ignore_ascii_case(key) {
            return Some(val.to_string());
        }
    }
    None
}

fn extract_first_tag_text(xml: &str, tag_name: &str) -> Option<String> {
    let lower = xml.to_ascii_lowercase();
    let open = format!("<{}", tag_name.to_ascii_lowercase());
    let close = format!("</{}>", tag_name.to_ascii_lowercase());
    let start = lower.find(&open)?;
    let gt = xml[start..].find('>')? + start + 1;
    let end = lower[gt..].find(&close)? + gt;
    let text = xml[gt..end].trim();
    (!text.is_empty()).then(|| text.to_string())
}

fn extract_segment_template_url(block: &str) -> Option<String> {
    let lower = block.to_ascii_lowercase();
    let start = lower.find("<segmenttemplate")?;
    let end = block[start..].find('>')? + start + 1;
    let tag = &block[start..end];
    get_xml_attr(tag, "media").or_else(|| get_xml_attr(tag, "initialization"))
}
