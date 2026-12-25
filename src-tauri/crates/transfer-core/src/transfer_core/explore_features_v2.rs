//! Modular Explore V2 Feature Families (F1-F6 + S1/S2) — exact parity with `engine/explore_features_v2.py`.
//!
//! Computes 28 O(n) relational, provenance, information-density, template/sequence,
//! context-aware platform/version (F6), and train-fitted corpus-IDF lexical/char-trigram
//! (S1/S2) features for additive and leave-one-family-out ablation.
#![allow(dead_code)]

use std::collections::{BTreeSet, HashMap, HashSet};
use std::sync::OnceLock;

use regex::Regex;
use serde::Deserialize;
use url::Url;

pub const V2_FEATURE_COUNT: usize = 32;

#[allow(dead_code)]
pub const V2_FEATURE_NAMES: [&str; V2_FEATURE_COUNT] = [
    // F1: Extension type & provenance (6)
    "anchor_has_video_audio_ext",
    "url_has_video_audio_ext",
    "has_image_ext",
    "anchor_has_payload_ext",
    "url_has_html_ext",
    "anchor_url_ext_disagree",
    // F2: Filename structure, information density & page-relative z-scores (4)
    "filename_info_density",
    "filename_info_zscore",
    "title_overlap_zscore",
    "alnum_transition_ratio",
    // F3: O(n) Template discovery, Shannon entropy & sequence completeness (5)
    "template_cluster_log",
    "template_consistency",
    "slot_entropy_norm",
    "sequence_completeness",
    "cluster_distinct_url_ratio",
    // F4: Clean DOM context & site-asset recognition (2)
    "is_site_theme_asset",
    "in_negative_section",
    // F5: Host-independent URL structure (1)
    "has_hoster_id_path",
    // F6: Context-aware platform, artifact-role & version recency (6)
    "matches_intended_os",
    "wrong_os_with_alt",
    "is_source_pkg_unexpected",
    "is_prereq_runtime_unexpected",
    "is_translation_pack",
    "version_recency_rank",
    // S1/S2: Train-fitted corpus-IDF lexical & character 3-gram semantics (4)
    "corpus_idf_title_overlap",
    "char_trigram_jaccard",
    "heading_intent_overlap",
    "lexical_match_zscore",
    // C1 (V7 Track #9): Container / card anchor-vs-context variation contrast (4)
    "anchor_uniformity",
    "context_diversity",
    "anchor_context_contrast",
    "has_distinct_container_heading",
];

const EMBEDDED_CORPUS_IDF_JSON: &str = include_str!("explore_corpus_idf.json");

#[derive(Debug, Deserialize)]
struct CorpusIdfTable {
    #[serde(default = "default_one")]
    default_idf: f64,
    #[serde(default)]
    idf: HashMap<String, f64>,
}

fn default_one() -> f64 {
    1.0
}

fn corpus_idf() -> &'static CorpusIdfTable {
    static TABLE: OnceLock<CorpusIdfTable> = OnceLock::new();
    TABLE.get_or_init(|| {
        serde_json::from_str(EMBEDDED_CORPUS_IDF_JSON).unwrap_or(CorpusIdfTable {
            default_idf: 1.0,
            idf: HashMap::new(),
        })
    })
}

const VIDEO_AUDIO_EXTS: &[&str] = &[
    ".mkv", ".mp4", ".webm", ".avi", ".mov", ".m4v", ".mp3", ".flac", ".wav", ".ogg", ".m4a", ".aac",
];
const IMAGE_EXTS: &[&str] = &[".jpg", ".jpeg", ".png", ".gif", ".webp", ".svg", ".ico", ".bmp"];
const ARCHIVE_EXEC_EXTS: &[&str] = &[
    ".zip", ".rar", ".7z", ".tar", ".gz", ".tgz", ".xz", ".bz2", ".iso", ".img", ".001", ".r00",
    ".exe", ".msi", ".dmg", ".pkg", ".deb", ".rpm", ".appimage", ".apk", ".ipa", ".bin", ".msix",
];
const HTML_EXTS: &[&str] = &[".html", ".htm", ".php", ".asp", ".aspx", ".jsp", ".shtml", ".xhtml"];
const RELEASE_TAGS: &[&str] = &[
    "1080p", "720p", "2160p", "4k", "bluray", "bdrip", "webrip", "webdl", "hdr", "hevc",
    "x265", "x264", "av1", "flac", "aac", "ddp5", "dual", "multi", "repack", "gog", "iso", "mkv", "rar",
];
const THEME_ASSET_SEGS: &[&str] = &[
    "/styles/", "/themes/", "/assets/", "/static/", "/wp-content/themes/",
    "/wp-content/plugins/", "/xenforo/", "/skins/", "/images/icons/",
];
const NEG_SECTION_HINTS: &[&str] = &[
    "screenshot", "screenshots", "preview", "trailer", "related", "comment",
    "comments", "changelog", "older version", "how to install", "faq", "guide", "donate", "sponsor",
];
const POS_SECTION_HINTS: &[&str] = &[
    "download", "mirror", "mirrors", "direct link", "installer", "release",
    "assets", "files", "episodes", "season", "links",
];
const STOPWORDS: &[&str] = &[
    "the", "and", "for", "with", "from", "this", "that", "free", "download", "http", "https", "www", "com", "net", "org",
];
const SOURCE_CUES: &[&str] = &[
    "-src.", "_src.", ".src.", "source code", "source-code", "source_code",
    "sources.tar", "sources.zip", "/archive/refs/tags/", "/archive/refs/heads/",
];
const PREREQ_CUES: &[&str] = &[
    "vc_redist", "vcredist", "directx", "dotnet", ".net runtime", "webview2",
    "redistributable", "runtime-installer", "xnafx", "openal",
];
const TRANSLATION_CUES: &[&str] = &[
    "langpack", "language-pack", "language_pack", "language pack", "translation",
    "subtitles", "fg-selective-", "selective-",
    "_hungarian", "_russian", "_german", "_french", "_spanish", "_polish",
    "_italian", "_chinese", "_japanese", "_korean", "_portuguese", "_turkish",
];
const WIN_CUES: &[&str] = &[".exe", ".msi", ".msix", "win64", "win32", "win-x64", "win_x64", "windows", "mingw", "msvc"];
const MAC_CUES: &[&str] = &[".dmg", ".pkg", "macos", "mac-os", "mac_os", "osx", "darwin", "apple-silicon", "-mac", "_mac"];
const LINUX_CUES: &[&str] = &[".appimage", ".deb", ".rpm", "linux", "ubuntu", "fedora", "debian", "flatpak"];
const ANDROID_CUES: &[&str] = &[".apk", "android"];
const ARM64_CUES: &[&str] = &["arm64", "aarch64", "apple-silicon", "apple_silicon"];
const X64_CUES: &[&str] = &["x86_64", "amd64", "win64", "x64", "64-bit", "64bit"];
const X86_CUES: &[&str] = &["win32", "i386", "i686", "32-bit", "32bit"];

#[derive(Debug, Clone, Default)]
pub struct V2CandidateInput<'a> {
    pub url: &'a str,
    pub text: &'a str,
    pub filename_hint: &'a str,
    pub host: &'a str,
    pub dom_region: &'a str,
    pub section_heading: &'a str,
}

fn norm_os(raw: &str) -> &'static str {
    match raw.trim().to_ascii_lowercase().as_str() {
        "win" | "win32" | "win64" | "windows" | "arm64" => "windows",
        "mac" | "macos" | "darwin" | "osx" | "mac-intel" => "macos",
        "linux" | "ubuntu" | "debian" => "linux",
        "android" => "android",
        _ => "windows",
    }
}

fn norm_arch(raw: &str) -> &'static str {
    match raw.trim().to_ascii_lowercase().as_str() {
        "arm64" | "aarch64" | "mac" => "arm64",
        "x86" | "i386" | "i686" | "32bit" => "x86",
        _ => "x64",
    }
}

fn detect_arch(text_lower: &str) -> &'static str {
    if text_lower.is_empty() {
        return "";
    }
    let has_arm = ARM64_CUES.iter().any(|c| text_lower.contains(c));
    let has_x64 = X64_CUES.iter().any(|c| text_lower.contains(c));
    if has_arm && has_x64 {
        return "";
    }
    if has_arm {
        return "arm64";
    }
    if has_x64 {
        return "x64";
    }
    if X86_CUES.iter().any(|c| text_lower.contains(c)) {
        return "x86";
    }
    ""
}

fn detect_os(text_lower: &str) -> &'static str {
    if text_lower.is_empty() {
        return "";
    }
    if ANDROID_CUES.iter().any(|c| text_lower.contains(c)) {
        return "android";
    }
    if MAC_CUES.iter().any(|c| text_lower.contains(c)) {
        return "macos";
    }
    if LINUX_CUES.iter().any(|c| text_lower.contains(c)) {
        return "linux";
    }
    if WIN_CUES.iter().any(|c| text_lower.contains(c)) {
        return "windows";
    }
    ""
}

fn parse_version_tuple(text: &str) -> Option<(u32, u32, u32, u8)> {
    let low = text.to_lowercase();
    if low.is_empty() {
        return None;
    }
    let cleaned = low
        .replace("windows 11", " ")
        .replace("windows 10", " ")
        .replace("7-zip", " ");
    let bytes = cleaned.as_bytes();
    let len = bytes.len();
    let mut best: Option<(u32, u32, u32, u8)> = None;
    let mut i = 0;

    while i < len {
        // Optional leading 'v' preceded by non-alnum (or start)
        let prev_is_alnum = i > 0 && (bytes[i - 1] as char).is_ascii_alphanumeric();
        if prev_is_alnum {
            i += 1;
            continue;
        }
        let mut p = i;
        if bytes[p] == b'v' && p + 1 < len && bytes[p + 1].is_ascii_digit() {
            p += 1;
        }
        if p >= len || !bytes[p].is_ascii_digit() {
            i += 1;
            continue;
        }
        let d1_start = p;
        while p < len && bytes[p].is_ascii_digit() && p - d1_start < 4 {
            p += 1;
        }
        let d1_end = p;
        if d1_end >= len || bytes[d1_end] != b'.' || (d1_end < len && bytes[d1_end].is_ascii_digit()) {
            i = d1_end.max(i + 1);
            continue;
        }
        // Ensure d1 didn't have >4 digits
        p = d1_end + 1;
        if p >= len || !bytes[p].is_ascii_digit() {
            i = p;
            continue;
        }
        let d2_start = p;
        while p < len && bytes[p].is_ascii_digit() && p - d2_start < 3 {
            p += 1;
        }
        let d2_end = p;
        if d2_end < len && bytes[d2_end].is_ascii_digit() {
            i = d2_end;
            continue;
        }
        let mut pat: u32 = 0;
        let mut end_pos = d2_end;
        if end_pos < len && bytes[end_pos] == b'.' && end_pos + 1 < len && bytes[end_pos + 1].is_ascii_digit() {
            let d3_start = end_pos + 1;
            let mut q = d3_start;
            while q < len && bytes[q].is_ascii_digit() && q - d3_start < 4 {
                q += 1;
            }
            if q == len || !bytes[q].is_ascii_digit() {
                if let Ok(v3) = cleaned[d3_start..q].parse::<u32>() {
                    pat = v3;
                    end_pos = q;
                }
            }
        }

        // Check trailing unit exclusions (gb, mb, kb, tb, bit, p)
        let tail_end = (end_pos + 12).min(len);
        let tail = &cleaned[end_pos..tail_end];
        let mut tail_alnum = String::new();
        for ch in tail.chars() {
            if ch.is_ascii_alphanumeric() {
                tail_alnum.push(ch);
            } else {
                break;
            }
        }
        if matches!(tail_alnum.as_str(), "gb" | "mb" | "kb" | "tb" | "p" | "bit")
            || tail_alnum.ends_with("gb")
            || tail_alnum.ends_with("mb")
            || tail_alnum.ends_with("kb")
            || tail_alnum.ends_with("tb")
            || tail_alnum.ends_with("bit")
        {
            i = end_pos.max(i + 1);
            continue;
        }

        if let (Ok(maj), Ok(mn)) = (
            cleaned[d1_start..d1_end].parse::<u32>(),
            cleaned[d2_start..d2_end].parse::<u32>(),
        ) {
            if maj <= 2099 {
                let chan: u8 = if ["nightly", "alpha", "canary", "dev"].iter().any(|k| tail.contains(k)) {
                    0
                } else if ["beta", "rc", "pre"].iter().any(|k| tail.contains(k)) {
                    1
                } else {
                    2
                };
                let cand_v = (maj, mn, pat, chan);
                if best.map_or(true, |b| cand_v > b) {
                    best = Some(cand_v);
                }
            }
        }
        i = end_pos.max(i + 1);
    }
    best
}

fn norm_host(raw: &str) -> String {
    let trimmed = raw.trim().to_ascii_lowercase();
    if trimmed.is_empty() {
        return String::new();
    }
    let h = if trimmed.contains("://") {
        Url::parse(&trimmed)
            .ok()
            .and_then(|u| u.host_str().map(|s| s.to_ascii_lowercase()))
            .unwrap_or_default()
    } else {
        trimmed
            .split('/')
            .next()
            .unwrap_or("")
            .split(':')
            .next()
            .unwrap_or("")
            .to_owned()
    };
    if let Some(rest) = h.strip_prefix("www.") {
        if rest.contains('.') {
            return rest.to_owned();
        }
    }
    h
}

fn tokens(text: &str) -> Vec<String> {
    let mut out = Vec::new();
    let mut cur = String::new();
    for ch in text.chars() {
        if ch.is_alphanumeric() {
            for lc in ch.to_lowercase() {
                cur.push(lc);
            }
        } else if !cur.is_empty() {
            if cur.len() >= 2 && !STOPWORDS.contains(&cur.as_str()) {
                out.push(std::mem::take(&mut cur));
            } else {
                cur.clear();
            }
        }
    }
    if cur.len() >= 2 && !STOPWORDS.contains(&cur.as_str()) {
        out.push(cur);
    }
    out
}

fn char_trigrams(text: &str) -> HashSet<String> {
    let mut chars: Vec<char> = Vec::with_capacity(120);
    let mut prev_sp = true;
    for ch in text.chars() {
        if ch.is_alphanumeric() {
            for lc in ch.to_lowercase() {
                chars.push(lc);
                if chars.len() >= 120 {
                    break;
                }
            }
            prev_sp = false;
        } else if !prev_sp {
            chars.push(' ');
            prev_sp = true;
        }
        if chars.len() >= 120 {
            break;
        }
    }
    while chars.last() == Some(&' ') {
        chars.pop();
    }
    let mut set = HashSet::new();
    if chars.is_empty() {
        return set;
    }
    if chars.len() < 3 {
        set.insert(chars.into_iter().collect());
        return set;
    }
    for win in chars.windows(3) {
        set.insert(win.iter().collect());
    }
    set
}

fn url_slug(raw_url: &str) -> String {
    if raw_url.is_empty() {
        return String::new();
    }
    let path = Url::parse(raw_url)
        .map(|u| u.path().to_owned())
        .unwrap_or_default();
    let segs: Vec<&str> = path.split('/').filter(|s| !s.is_empty()).collect();
    let start = segs.len().saturating_sub(2);
    segs[start..].join(" ")
}

fn ends_or_contains_ext(text: &str, exts: &[&str]) -> bool {
    let low = text.trim().to_ascii_lowercase();
    if low.is_empty() {
        return false;
    }
    for &ext in exts {
        if low.ends_with(ext) {
            return true;
        }
        if let Some(idx) = low.find(ext) {
            if idx > 0 {
                let end = idx + ext.len();
                if end == low.len() || !low.as_bytes()[end].is_ascii_alphanumeric() {
                    return true;
                }
            }
        }
    }
    false
}

fn filename_density(text: &str) -> (f64, f64) {
    let s = text.trim();
    if s.is_empty() {
        return (0.0, 0.0);
    }
    let toks = tokens(s);
    let uniq: HashSet<String> = toks.into_iter().collect();
    if uniq.len() == 1
        && s.len() >= 16
        && s.bytes()
            .all(|b| b.is_ascii_hexdigit() || b == b'-' || b == b'_')
    {
        return (0.05, 0.0);
    }
    let rel_hits = uniq
        .iter()
        .filter(|t| RELEASE_TAGS.contains(&t.as_str()))
        .count();
    let density = ((uniq.len() as f64 / 10.0) * 0.65 + ((rel_hits as f64 / 3.0).min(1.0)) * 0.35).min(1.0);
    let mut transitions = 0usize;
    let mut prev_kind = 0u8;
    for ch in s.chars() {
        let kind = if ch.is_alphabetic() {
            1
        } else if ch.is_ascii_digit() {
            2
        } else {
            0
        };
        if kind != 0 && prev_kind != 0 && kind != prev_kind {
            transitions += 1;
        }
        if kind != 0 {
            prev_kind = kind;
        }
    }
    let denom = (s.chars().count() as f64 / 4.0).max(6.0);
    let trans_ratio = (transitions as f64 / denom).min(1.0);
    (density, trans_ratio)
}

fn zscores(vals: &[f64]) -> Vec<f64> {
    let n = vals.len();
    if n <= 1 {
        return vec![0.0; n];
    }
    let mean = vals.iter().sum::<f64>() / n as f64;
    let var = vals.iter().map(|v| (v - mean) * (v - mean)).sum::<f64>() / n as f64;
    let std = var.sqrt();
    if std < 1e-6 {
        return vec![0.0; n];
    }
    vals.iter()
        .map(|v| ((v - mean) / std).clamp(-3.0, 3.0))
        .collect()
}

fn template_mask(text: &str) -> (String, Vec<i64>) {
    let clean: String = text.split_whitespace().collect::<Vec<_>>().join(" ");
    let mut masked = String::with_capacity(clean.len());
    let mut nums = Vec::new();
    let mut digits = String::new();
    for ch in clean.chars() {
        if ch.is_ascii_digit() {
            digits.push(ch);
        } else {
            if !digits.is_empty() {
                nums.push(digits.parse::<i64>().unwrap_or(0));
                digits.clear();
                masked.push_str("{#}");
            }
            masked.push(ch);
        }
    }
    if !digits.is_empty() {
        nums.push(digits.parse::<i64>().unwrap_or(0));
        masked.push_str("{#}");
    }
    (masked, nums)
}

fn hoster_id_regex() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(r"^/(?:(?:f|d|file|s|v|e|dl|files|download)/)?[a-zA-Z0-9_-]{8,24}(?:\.html?)?$")
            .expect("valid hoster id regex")
    })
}

pub fn extract_v2_features(
    candidates: &[V2CandidateInput<'_>],
    page_title: &str,
    source_url: &str,
) -> Vec<[f64; V2_FEATURE_COUNT]> {
    extract_v2_features_with_context(
        candidates,
        page_title,
        source_url,
        "",
        std::env::consts::OS,
        std::env::consts::ARCH,
    )
}

pub fn extract_v2_features_with_context(
    candidates: &[V2CandidateInput<'_>],
    page_title: &str,
    source_url: &str,
    goal_title: &str,
    target_os: &str,
    target_arch: &str,
) -> Vec<[f64; V2_FEATURE_COUNT]> {
    let n = candidates.len();
    if n == 0 {
        return Vec::new();
    }
    let source_host = norm_host(source_url);
    let title_toks: HashSet<String> = tokens(page_title).into_iter().collect();
    let hoster_id_re = hoster_id_regex();
    let idf_table = corpus_idf();

    let user_os = norm_os(if target_os.trim().is_empty() {
        std::env::consts::OS
    } else {
        target_os
    });
    let user_arch = norm_arch(if target_arch.trim().is_empty() {
        std::env::consts::ARCH
    } else {
        target_arch
    });
    let slug = url_slug(source_url);
    let doc_intent = format!("{page_title} {goal_title} {slug}").trim().to_owned();
    let doc_intent_low = doc_intent.to_lowercase();
    let page_os = detect_os(&doc_intent_low);
    let page_arch = detect_arch(&doc_intent_low);
    let intended_os = if !page_os.is_empty() { page_os } else { user_os };
    let intended_arch = if !page_arch.is_empty() { page_arch } else { user_arch };

    let page_expects_source = ["source code", "source-code", "tarball", "src"]
        .iter()
        .any(|k| doc_intent_low.contains(k));
    let page_expects_prereq = PREREQ_CUES.iter().any(|k| doc_intent_low.contains(k));
    let page_expects_translation = ["subtitle", "subtitles", "translation", "language pack", "langpack"]
        .iter()
        .any(|k| doc_intent_low.contains(k));

    let doc_toks: HashSet<String> = tokens(&doc_intent).into_iter().collect();
    let doc_idf_denom: f64 = doc_toks
        .iter()
        .map(|t| *idf_table.idf.get(t).unwrap_or(&idf_table.default_idf))
        .sum();
    let doc_trigrams = char_trigrams(&doc_intent);

    let mut densities = Vec::with_capacity(n);
    let mut trans_ratios = Vec::with_capacity(n);
    let mut title_overlaps = Vec::with_capacity(n);
    let mut idf_overlaps = Vec::with_capacity(n);
    let mut tri_jaccards = Vec::with_capacity(n);
    let mut lex_combined = Vec::with_capacity(n);

    let mut bucket_keys: Vec<(String, String, String)> = Vec::with_capacity(n);
    let mut bucket_nums: HashMap<(String, String, String), Vec<Vec<i64>>> = HashMap::new();
    let mut bucket_sec_nums: HashMap<(String, String, String), HashMap<String, Vec<Vec<i64>>>> = HashMap::new();
    let mut bucket_urls: HashMap<(String, String, String), HashSet<String>> = HashMap::new();
    let mut bucket_const_ratio: HashMap<(String, String, String), f64> = HashMap::new();
    let mut bucket_versions: HashMap<(String, String, String), BTreeSet<(u32, u32, u32, u8)>> = HashMap::new();
    let mut bucket_raw_anchors: HashMap<(String, String, String), Vec<String>> = HashMap::new();
    let mut bucket_raw_headings: HashMap<(String, String, String), Vec<String>> = HashMap::new();

    struct ParsedRow<'a> {
        url_path: String,
        url_frag: String,
        anchor_text: &'a str,
        host: String,
        dom_region: String,
        section: String,
        cand_blob_low: String,
        cand_os: &'static str,
        cand_arch: &'static str,
        version: Option<(u32, u32, u32, u8)>,
    }

    let mut parsed: Vec<ParsedRow<'_>> = Vec::with_capacity(n);
    let mut page_has_intended_or_generic = false;
    let mut page_has_intended_arch = false;

    for c in candidates {
        let anchor_text = if c.filename_hint.len() >= c.text.len() {
            c.filename_hint
        } else {
            c.text
        };
        let host = if !c.host.trim().is_empty() {
            norm_host(c.host)
        } else {
            norm_host(c.url)
        };
        let dom_region = c.dom_region.trim().to_ascii_lowercase();
        let section = c.section_heading.trim().to_ascii_lowercase();
        let (url_path, url_frag) = match Url::parse(c.url) {
            Ok(u) => (
                u.path().to_ascii_lowercase(),
                u.fragment().unwrap_or("").to_ascii_lowercase(),
            ),
            Err(_) => (String::new(), String::new()),
        };

        let (dens, tr) = filename_density(anchor_text);
        densities.push(dens);
        trans_ratios.push(tr);

        let ctoks: HashSet<String> = tokens(anchor_text).into_iter().collect();
        let jacc = if !title_toks.is_empty() && !ctoks.is_empty() {
            let inter = title_toks.intersection(&ctoks).count() as f64;
            let uni = title_toks.union(&ctoks).count() as f64;
            inter / uni
        } else {
            0.0
        };
        title_overlaps.push(jacc);

        let cand_sem = format!("{anchor_text} {section}").trim().to_owned();
        let sem_toks: HashSet<String> = tokens(&cand_sem).into_iter().collect();
        let idf_ov = if !doc_toks.is_empty() && !sem_toks.is_empty() && doc_idf_denom > 1e-6 {
            let inter_idf: f64 = doc_toks
                .intersection(&sem_toks)
                .map(|t| *idf_table.idf.get(t).unwrap_or(&idf_table.default_idf))
                .sum();
            (inter_idf / doc_idf_denom).min(1.0)
        } else {
            0.0
        };
        idf_overlaps.push(idf_ov);

        let ctri = char_trigrams(&cand_sem);
        let tri_j = if !doc_trigrams.is_empty() && !ctri.is_empty() {
            let inter = doc_trigrams.intersection(&ctri).count() as f64;
            let uni = doc_trigrams.union(&ctri).count() as f64;
            inter / uni
        } else {
            0.0
        };
        tri_jaccards.push(tri_j);
        lex_combined.push(0.6 * idf_ov + 0.4 * tri_j);

        let (masked, nums) = template_mask(anchor_text);
        let bkey = (host.clone(), dom_region.clone(), masked.to_lowercase());
        if masked.len() >= 4 {
            bucket_nums.entry(bkey.clone()).or_default().push(nums);
            bucket_urls
                .entry(bkey.clone())
                .or_default()
                .insert(c.url.to_owned());
            bucket_raw_anchors
                .entry(bkey.clone())
                .or_default()
                .push(anchor_text.trim().to_lowercase());
            bucket_raw_headings
                .entry(bkey.clone())
                .or_default()
                .push(section.clone());
            if !section.is_empty()
                && !matches!(
                    dom_region.as_str(),
                    "aside" | "nav" | "header" | "footer" | "sidebar" | "comments" | "related"
                )
            {
                let (sec_masked, sec_nums) = template_mask(&section);
                if !sec_nums.is_empty() && sec_masked.len() >= 4 {
                    bucket_sec_nums
                        .entry(bkey.clone())
                        .or_default()
                        .entry(sec_masked.to_lowercase())
                        .or_default()
                        .push(sec_nums);
                }
            }
            bucket_const_ratio.entry(bkey.clone()).or_insert_with(|| {
                let raw_len = anchor_text.trim().chars().count().max(1) as f64;
                let const_len = masked.replace("{#}", "").chars().count() as f64;
                (const_len / raw_len).min(1.0)
            });
        }
        bucket_keys.push(bkey.clone());

        let cand_blob_low = format!("{anchor_text} {url_path} {url_frag}").to_lowercase();
        let cand_os = detect_os(&cand_blob_low);
        let cand_arch = detect_arch(&cand_blob_low);
        let cand_is_payload = ends_or_contains_ext(anchor_text, VIDEO_AUDIO_EXTS)
            || ends_or_contains_ext(anchor_text, ARCHIVE_EXEC_EXTS)
            || VIDEO_AUDIO_EXTS.iter().any(|e| url_path.ends_with(e))
            || ARCHIVE_EXEC_EXTS.iter().any(|e| url_path.ends_with(e));
        if cand_os == intended_os || (cand_os.is_empty() && cand_is_payload) {
            page_has_intended_or_generic = true;
            if cand_arch == intended_arch {
                page_has_intended_arch = true;
            }
        }

        let ver = parse_version_tuple(&format!("{anchor_text} {url_path}"));
        if let Some(v) = ver {
            if masked.len() >= 4 {
                bucket_versions.entry(bkey).or_default().insert(v);
            }
        }

        parsed.push(ParsedRow {
            url_path,
            url_frag,
            anchor_text,
            host,
            dom_region,
            section,
            cand_blob_low,
            cand_os,
            cand_arch,
            version: ver,
        });
    }

    let dens_z = zscores(&densities);
    let title_z = zscores(&title_overlaps);
    let lex_z = zscores(&lex_combined);

    let bucket_ver_sorted: HashMap<(String, String, String), Vec<(u32, u32, u32, u8)>> = bucket_versions
        .into_iter()
        .filter(|(_, vs)| vs.len() >= 2)
        .map(|(k, vs)| (k, vs.into_iter().collect()))
        .collect();

    let mut bucket_stats: HashMap<(String, String, String), (f64, f64, f64, f64, f64)> = HashMap::new();
    for (bkey, num_lists) in &bucket_nums {
        let m = num_lists.len();
        if m < 2 {
            bucket_stats.insert(bkey.clone(), (0.0, 0.0, 0.0, 0.0, 1.0));
            continue;
        }
        let cluster_log = ((m as f64).ln_1p() / (32.0_f64).ln_1p()).min(1.0);
        let const_ratio = *bucket_const_ratio.get(bkey).unwrap_or(&0.0);
        let distinct_ratio = (bucket_urls.get(bkey).map(|s| s.len()).unwrap_or(0) as f64 / m as f64).min(1.0);
        let slot_count = num_lists.iter().map(|nl| nl.len()).min().unwrap_or(0);
        let mut best_entropy = 0.0_f64;
        let mut best_seq = 0.0_f64;
        for s_idx in 0..slot_count {
            let mut counts: HashMap<i64, usize> = HashMap::new();
            for nl in num_lists {
                *counts.entry(nl[s_idx]).or_insert(0) += 1;
            }
            if counts.len() < 2 {
                continue;
            }
            let ent: f64 = counts
                .values()
                .map(|&cnt| {
                    let p = cnt as f64 / m as f64;
                    -p * p.log2()
                })
                .sum();
            if ent > best_entropy {
                best_entropy = ent;
                let vmin = *counts.keys().min().unwrap_or(&0);
                let vmax = *counts.keys().max().unwrap_or(&0);
                let span = (vmax - vmin) + 1;
                best_seq = if span > 0 {
                    counts.len() as f64 / span as f64
                } else {
                    0.0
                };
            }
        }
        // Anchor-vs-context contrast (Track #9): identical button labels inside
        // sequentially numbered section/card headings (e.g. "HSA 1" under "Episode 1..6").
        if distinct_ratio >= 0.5 {
            if let Some(sec_map) = bucket_sec_nums.get(bkey) {
                for sec_lists in sec_map.values() {
                    let sm = sec_lists.len();
                    if sm < 2 {
                        continue;
                    }
                    let sec_slots = sec_lists.iter().map(|nl| nl.len()).min().unwrap_or(0);
                    for s_idx in 0..sec_slots {
                        let mut counts: HashMap<i64, usize> = HashMap::new();
                        for nl in sec_lists {
                            *counts.entry(nl[s_idx]).or_insert(0) += 1;
                        }
                        if counts.len() < 2 {
                            continue;
                        }
                        let ent: f64 = counts
                            .values()
                            .map(|&cnt| {
                                let p = cnt as f64 / sm as f64;
                                -p * p.log2()
                            })
                            .sum();
                        if ent > best_entropy {
                            best_entropy = ent;
                            let vmin = *counts.keys().min().unwrap_or(&0);
                            let vmax = *counts.keys().max().unwrap_or(&0);
                            let span = (vmax - vmin) + 1;
                            best_seq = if span > 0 {
                                counts.len() as f64 / span as f64
                            } else {
                                0.0
                            };
                        }
                    }
                }
            }
        }
        bucket_stats.insert(
            bkey.clone(),
            (cluster_log, const_ratio, (best_entropy / 5.0).min(1.0), best_seq.min(1.0), distinct_ratio),
        );
    }

    // Compute O(n) per-bucket C1 anchor-vs-context variation contrast (V7 Track #9)
    let is_chrome_region = |reg: &str| {
        matches!(reg, "aside" | "nav" | "header" | "footer" | "sidebar" | "comments" | "related")
    };
    let mut bucket_c1: HashMap<(String, String, String), (f64, f64, f64)> = HashMap::new();
    for (bkey, anchors) in &bucket_raw_anchors {
        let m = anchors.len();
        if m < 2 || is_chrome_region(&bkey.1) {
            bucket_c1.insert(bkey.clone(), (0.0, 0.0, 0.0));
            continue;
        }
        let uniq_a: usize = anchors.iter().filter(|a| !a.is_empty()).collect::<HashSet<_>>().len();
        let anchor_unif = (1.0 - ((uniq_a.max(1) as f64 - 1.0) / ((m - 1).max(1) as f64))).clamp(0.0, 1.0);
        let heads = bucket_raw_headings.get(bkey);
        let (non_empty_h, uniq_h) = match heads {
            Some(hs) => {
                let ne: Vec<&String> = hs.iter().filter(|h| !h.is_empty()).collect();
                let u = ne.iter().copied().collect::<HashSet<_>>().len();
                (ne.len(), u)
            }
            None => (0, 0),
        };
        let ctx_div = if non_empty_h >= 2 && uniq_h >= 2 {
            (uniq_h as f64 / m as f64).min(1.0)
        } else {
            0.0
        };
        let dist_r = (bucket_urls.get(bkey).map(|s| s.len()).unwrap_or(0) as f64 / m as f64).min(1.0);
        let contrast = (anchor_unif * ctx_div * dist_r).min(1.0);
        bucket_c1.insert(bkey.clone(), (anchor_unif, ctx_div, contrast));
    }

    let mut out = Vec::with_capacity(n);
    for (i, r) in parsed.into_iter().enumerate() {
        let a_va = if ends_or_contains_ext(r.anchor_text, VIDEO_AUDIO_EXTS) { 1.0 } else { 0.0 };
        let u_va = if VIDEO_AUDIO_EXTS.iter().any(|e| r.url_path.ends_with(e) || r.url_frag.ends_with(e)) { 1.0 } else { 0.0 };
        let img_ext = if ends_or_contains_ext(r.anchor_text, IMAGE_EXTS)
            || IMAGE_EXTS.iter().any(|e| r.url_path.ends_with(e) || r.url_frag.ends_with(e))
        {
            1.0
        } else {
            0.0
        };
        let a_pay = if a_va > 0.5 || ends_or_contains_ext(r.anchor_text, ARCHIVE_EXEC_EXTS) { 1.0 } else { 0.0 };
        let u_html = if HTML_EXTS.iter().any(|e| r.url_path.ends_with(e)) { 1.0 } else { 0.0 };
        let disagree = if a_pay > 0.5 && u_html > 0.5 { 1.0 } else { 0.0 };

        let bkey = &bucket_keys[i];
        let &(c_log, c_const, s_ent, s_seq, c_dist) =
            bucket_stats.get(bkey).unwrap_or(&(0.0, 0.0, 0.0, 0.0, 1.0));

        let is_same_origin = !source_host.is_empty() && r.host == source_host;
        let theme_asset = if is_same_origin && THEME_ASSET_SEGS.iter().any(|s| r.url_path.contains(s)) { 1.0 } else { 0.0 };
        let neg_sec = if NEG_SECTION_HINTS.iter().any(|h| r.section.contains(h)) { 1.0 } else { 0.0 };

        let is_external = !r.host.is_empty() && (source_host.is_empty() || r.host != source_host);
        let hoster_id = if is_external && hoster_id_re.is_match(&r.url_path) { 1.0 } else { 0.0 };

        let arch_conflict = !r.cand_arch.is_empty() && r.cand_arch != intended_arch && page_has_intended_arch;
        let os_conflict = !r.cand_os.is_empty() && r.cand_os != intended_os && page_has_intended_or_generic;
        let matches_os = if (r.cand_os == intended_os || (r.cand_os.is_empty() && r.cand_arch == intended_arch)) && !arch_conflict {
            1.0
        } else {
            0.0
        };
        let wrong_os = if os_conflict || (arch_conflict && (r.cand_os.is_empty() || r.cand_os == intended_os)) {
            1.0
        } else {
            0.0
        };
        let is_src = if !page_expects_source && SOURCE_CUES.iter().any(|c| r.cand_blob_low.contains(c)) { 1.0 } else { 0.0 };
        let is_prereq = if !page_expects_prereq && PREREQ_CUES.iter().any(|c| r.cand_blob_low.contains(c)) { 1.0 } else { 0.0 };
        let is_trans = if !page_expects_translation && s_seq < 0.5 && TRANSLATION_CUES.iter().any(|c| r.cand_blob_low.contains(c)) { 1.0 } else { 0.0 };

        let ver_recency = match (r.version, bucket_ver_sorted.get(bkey)) {
            (Some(v), Some(vs)) => {
                let idx = vs.iter().position(|x| x == &v).unwrap_or(0);
                idx as f64 / (vs.len() - 1) as f64
            }
            _ => 0.5,
        };

        let head_intent = if neg_sec > 0.5 {
            -1.0
        } else if POS_SECTION_HINTS.iter().any(|h| r.section.contains(h)) {
            1.0
        } else {
            0.0
        };

        let &(a_unif, ctx_div, a_ctx_contrast) = bucket_c1.get(bkey).unwrap_or(&(0.0, 0.0, 0.0));
        let a_low = r.anchor_text.trim().to_lowercase();
        let has_dist_head = if !r.section.is_empty()
            && neg_sec < 0.5
            && !is_chrome_region(&r.dom_region)
            && r.section != a_low
            && !a_low.contains(&r.section)
        {
            1.0
        } else {
            0.0
        };

        out.push([
            a_va, u_va, img_ext, a_pay, u_html, disagree,
            densities[i], dens_z[i], title_z[i], trans_ratios[i],
            c_log, c_const, s_ent, s_seq, c_dist,
            theme_asset, neg_sec,
            hoster_id,
            matches_os, wrong_os, is_src, is_prereq, is_trans, ver_recency,
            idf_overlaps[i], tri_jaccards[i], head_intent, lex_z[i],
            a_unif, ctx_div, a_ctx_contrast, has_dist_head,
        ]);
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn separates_tv_episode_cluster_from_theme_mp4_and_screenshots() {
        let mut cands = Vec::new();
        let ep_urls: Vec<String> = (1..=12).map(|i| format!("https://usersdrive.com/abcde12345{i:02}.html")).collect();
        let ep_names: Vec<String> = (1..=12)
            .map(|i| format!("Miss.Caretaker.of.Sunohara-sou.S01E{i:02}.1080p.BluRay.FLAC.x265.mkv"))
            .collect();
        for i in 0..12 {
            cands.push(V2CandidateInput {
                url: &ep_urls[i],
                text: &ep_names[i],
                filename_hint: &ep_names[i],
                host: "usersdrive.com",
                dom_region: "article",
                section_heading: "Download Mirrors",
            });
        }
        cands.push(V2CandidateInput {
            url: "https://anime-sharing.com/styles/default/xenforo/add_to_home.mp4",
            text: "add_to_home.mp4",
            filename_hint: "add_to_home.mp4",
            host: "anime-sharing.com",
            dom_region: "",
            section_heading: "",
        });
        cands.push(V2CandidateInput {
            url: "https://i.kek.sh/E7FfHBYu2om.jpg",
            text: "E7FfHBYu2om.jpg",
            filename_hint: "E7FfHBYu2om.jpg",
            host: "i.kek.sh",
            dom_region: "article",
            section_heading: "Screenshots",
        });

        let vecs = extract_v2_features(
            &cands,
            "[1080p] Sunohara-sou no Kanrinin-san [Bluray]",
            "https://www.anime-sharing.com/threads/sunohara.2160324/",
        );
        let ep = vecs[0];
        assert_eq!(ep[0], 1.0);
        assert_eq!(ep[2], 0.0);
        assert_eq!(ep[5], 1.0);
        assert!((ep[13] - 1.0).abs() < 1e-6);
        assert!(ep[12] > 0.70);
        assert_eq!(ep[15], 0.0);
        assert_eq!(ep[17], 1.0);
        // Corpus IDF overlap & positive heading intent
        assert!(ep[24] > 0.20, "expected positive corpus IDF overlap, got {}", ep[24]);
        assert_eq!(ep[26], 1.0);

        let mp4 = vecs[12];
        assert_eq!(mp4[15], 1.0);
        assert_eq!(mp4[13], 0.0);

        let jpg = vecs[13];
        assert_eq!(jpg[2], 1.0);
        assert_eq!(jpg[16], 1.0);
        assert_eq!(jpg[26], -1.0);
    }

    #[test]
    fn f6_context_aware_os_source_prereq_and_version_recency() {
        let cands = vec![
            V2CandidateInput {
                url: "https://dl.example.org/app-2.10-win64.exe",
                text: "App v2.10 Windows x64",
                filename_hint: "app-2.10-win64.exe",
                host: "dl.example.org",
                dom_region: "main",
                section_heading: "Downloads",
            },
            V2CandidateInput {
                url: "https://dl.example.org/app-2.9-win64.exe",
                text: "App v2.9 Windows x64",
                filename_hint: "app-2.9-win64.exe",
                host: "dl.example.org",
                dom_region: "main",
                section_heading: "Downloads",
            },
            V2CandidateInput {
                url: "https://dl.example.org/app-2.10-linux.AppImage",
                text: "App v2.10 Linux",
                filename_hint: "app-2.10-linux.AppImage",
                host: "dl.example.org",
                dom_region: "main",
                section_heading: "Downloads",
            },
            V2CandidateInput {
                url: "https://dl.example.org/app-2.10-src.zip",
                text: "Source code (zip)",
                filename_hint: "app-2.10-src.zip",
                host: "dl.example.org",
                dom_region: "main",
                section_heading: "Downloads",
            },
            V2CandidateInput {
                url: "https://dl.example.org/vc_redist.x64.exe",
                text: "vc_redist.x64.exe",
                filename_hint: "vc_redist.x64.exe",
                host: "dl.example.org",
                dom_region: "main",
                section_heading: "Downloads",
            },
        ];
        // On Windows x64: win64 matches, linux is wrong_os_with_alt, v2.10 > v2.9, src & prereq flagged
        let vecs = extract_v2_features_with_context(&cands, "App Download", "https://dl.example.org/app", "", "windows", "x86_64");
        assert_eq!(vecs[0][18], 1.0); // matches_intended_os
        assert_eq!(vecs[0][19], 0.0); // wrong_os_with_alt
        assert_eq!(vecs[0][23], 1.0); // v2.10 newest in cluster
        assert_eq!(vecs[1][23], 0.0); // v2.9 older in cluster
        assert_eq!(vecs[2][19], 1.0); // linux wrong_os_with_alt on Windows
        assert_eq!(vecs[3][20], 1.0); // is_source_pkg_unexpected
        assert_eq!(vecs[4][21], 1.0); // is_prereq_runtime_unexpected

        // Intent hierarchy: Windows user on a Linux-specific page -> Linux is intended, NOT wrong!
        let linux_vecs = extract_v2_features_with_context(&cands, "App for Linux Download", "https://dl.example.org/linux", "", "windows", "x86_64");
        assert_eq!(linux_vecs[2][18], 1.0);
        assert_eq!(linux_vecs[2][19], 0.0);

        // Arch conflict: x86_64 host with both x86_64 and arm64 Windows installers -> arm64 flagged wrong_os_with_alt!
        let arch_cands = vec![
            V2CandidateInput { url: "https://dl.example.org/kicad-10.0-x86_64.exe", text: "Setup (x86_64)", filename_hint: "kicad-10.0-x86_64.exe", host: "dl.example.org", dom_region: "main", section_heading: "Downloads" },
            V2CandidateInput { url: "https://dl.example.org/kicad-10.0-arm64.exe", text: "Setup (arm64)", filename_hint: "kicad-10.0-arm64.exe", host: "dl.example.org", dom_region: "main", section_heading: "Downloads" },
        ];
        let arch_vecs = extract_v2_features_with_context(&arch_cands, "KiCad Download", "https://dl.example.org/kicad", "", "windows", "x86_64");
        assert_eq!(arch_vecs[0][18], 1.0);
        assert_eq!(arch_vecs[0][19], 0.0);
        assert_eq!(arch_vecs[1][18], 0.0);
        assert_eq!(arch_vecs[1][19], 1.0);
    }

    #[test]
    fn identical_buttons_recover_sequence_from_section_headings() {
        let urls: Vec<String> = (1..=6)
            .map(|i| format!("https://unknown-locker.example/drive/id{i}"))
            .collect();
        let headings_en: Vec<String> = (1..=6).map(|i| format!("Episode {i}")).collect();
        let headings_jp: Vec<String> = (1..=6).map(|i| format!("第{i}話")).collect();
        for headings in [&headings_en, &headings_jp] {
            let cards: Vec<V2CandidateInput<'_>> = (0..6)
                .map(|i| V2CandidateInput {
                    url: &urls[i],
                    text: "HSA 1",
                    filename_hint: "",
                    host: "unknown-locker.example",
                    dom_region: "",
                    section_heading: &headings[i],
                })
                .collect();
            let vecs = extract_v2_features_with_context(&cards, "Series S3", "https://index.example/s3", "", "", "");
            assert!(vecs[0][12] > 0.4, "slot_entropy_norm expected > 0.4, got {}", vecs[0][12]);
            assert!((vecs[0][13] - 1.0).abs() < 1e-6, "sequence_completeness expected 1.0, got {}", vecs[0][13]);
        }

        // Guardrail: identical nav buttons must not form a sequence.
        let nav: Vec<V2CandidateInput<'_>> = (0..4)
            .map(|i| V2CandidateInput {
                url: "https://index.example/",
                text: "HSA 1",
                filename_hint: "",
                host: "index.example",
                dom_region: "nav",
                section_heading: &headings_en[i],
            })
            .collect();
        let nav_vecs = extract_v2_features_with_context(&nav, "Series S3", "https://index.example/s3", "", "", "");
        assert_eq!(nav_vecs[0][12], 0.0);
        assert_eq!(nav_vecs[0][13], 0.0);
    }
}
