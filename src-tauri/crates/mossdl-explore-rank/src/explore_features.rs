//! Deterministic 36-feature page-relative extractor for Explore GBDT ranking.
//! Exact parity with `engine/explore_features.py`.

use std::collections::{HashMap, HashSet};
use serde::{Deserialize, Serialize};

pub const FEATURE_COUNT: usize = 36;
pub const FEATURE_NAMES: [&str; FEATURE_COUNT] = [
    "base_score_norm", "base_score_zscore", "base_score_rank_pct", "base_score_gap_to_top",
    "area_ratio_to_median", "candidate_count_log", "page_has_real_downloads", "sibling_cluster_ratio",
    "is_main_region", "is_chrome_region", "spoiler_depth_norm", "is_button_tag",
    "is_form_post", "has_cta_class", "above_fold", "is_visible", "is_disabled",
    "title_token_overlap", "filename_title_overlap", "has_archive_ext", "has_exec_ext",
    "has_media_ext", "has_html_landing_ext", "is_known_hoster", "is_shortlink",
    "is_same_origin", "has_signed_token_params", "has_size_hint", "has_version_hint",
    "is_high_intent_text", "is_step_word_text", "is_penalty_signal",
    "newly_appeared", "became_enabled", "href_mutated", "hop_index_norm",
];

fn default_tag() -> String { "a".into() }
fn default_method() -> String { "GET".into() }
fn default_true() -> bool { true }
fn default_viewport() -> f64 { 900.0 }

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ExploreFeatureCandidate {
    #[serde(default)] pub id: String,
    #[serde(default)] pub url: String,
    #[serde(default)] pub text: String,
    #[serde(default)] pub host: String,
    #[serde(default)] pub filename_hint: String,
    #[serde(default)] pub file_kind: String,
    #[serde(default = "default_tag")] pub tag: String,
    #[serde(default = "default_method")] pub method: String,
    #[serde(default)] pub dom_region: String,
    #[serde(default)] pub element_classes: Vec<String>,
    #[serde(default)] pub spoiler_depth: u32,
    #[serde(default)] pub base_score: f64,
    #[serde(default)] pub bbox_width: f64,
    #[serde(default)] pub bbox_height: f64,
    #[serde(default)] pub bbox_top: Option<f64>,
    #[serde(default)] pub above_fold: Option<bool>,
    #[serde(default = "default_true")] pub is_visible: bool,
    #[serde(default)] pub is_disabled: bool,
    #[serde(default)] pub is_image: bool,
    #[serde(default)] pub is_known_hoster: bool,
    #[serde(default)] pub is_shortlink: bool,
    #[serde(default)] pub is_ad: bool,
    #[serde(default)] pub size_hint: String,
    #[serde(default)] pub size_bytes: Option<u64>,
    #[serde(default)] pub cluster_size: usize,
    #[serde(default)] pub newly_appeared: bool,
    #[serde(default)] pub became_enabled: bool,
    #[serde(default)] pub href_mutated: bool,
    #[serde(default)] pub hop_index: u32,
}

impl Default for ExploreFeatureCandidate {
    fn default() -> Self {
        Self {
            id: String::new(), url: String::new(), text: String::new(), host: String::new(),
            filename_hint: String::new(), file_kind: String::new(), tag: default_tag(),
            method: default_method(), dom_region: String::new(), element_classes: Vec::new(),
            spoiler_depth: 0, base_score: 0.0, bbox_width: 0.0, bbox_height: 0.0,
            bbox_top: None, above_fold: None, is_visible: true, is_disabled: false,
            is_image: false, is_known_hoster: false, is_shortlink: false, is_ad: false,
            size_hint: String::new(), size_bytes: None, cluster_size: 0,
            newly_appeared: false, became_enabled: false, href_mutated: false, hop_index: 0,
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ExploreFeaturePageContext {
    #[serde(default)] pub page_title: String,
    #[serde(default)] pub source_url: String,
    #[serde(default = "default_viewport")] pub viewport_height: f64,
    #[serde(default)] pub page_has_real_downloads: Option<bool>,
}

impl Default for ExploreFeaturePageContext {
    fn default() -> Self {
        Self { page_title: String::new(), source_url: String::new(), viewport_height: default_viewport(), page_has_real_downloads: None }
    }
}

const ARCHIVE_EXTS: &[&str] = &[".zip", ".rar", ".7z", ".tar", ".gz", ".tgz", ".xz", ".bz2", ".iso", ".img", ".001", ".r00"];
const EXEC_EXTS: &[&str] = &[".exe", ".msi", ".dmg", ".pkg", ".deb", ".rpm", ".appimage", ".apk", ".ipa", ".bin", ".run", ".sh", ".bat", ".msix"];
const MEDIA_EXTS: &[&str] = &[".mp4", ".mkv", ".webm", ".avi", ".mov", ".m4v", ".mp3", ".flac", ".wav", ".ogg", ".m4a", ".aac", ".jpg", ".jpeg", ".png", ".gif", ".webp", ".svg"];
const HTML_EXTS: &[&str] = &[".html", ".htm", ".php", ".asp", ".aspx", ".jsp", ".shtml", ".xhtml"];
const CHECKSUM_EXTS: &[&str] = &[".sha256", ".sha512", ".sha1", ".md5", ".sig", ".asc", ".gpg", ".sfv", ".minisig"];
const SIGNED_KEYS: &[&str] = &["token", "sig", "signature", "expires", "exp", "x-amz-signature", "x-amz-credential", "x-goog-signature", "hash", "key", "auth", "hdnts", "policy", "st", "e", "md5", "s", "download_token", "dl_token"];
const CTA_HINTS: &[&str] = &["btn", "button", "cta", "download", "dl-", "primary", "submit", "action"];
const HIGH_INTENT: &[&str] = &[
    "download", "direct link", "get file", "save file", "mirror",
    "telecharger", "télécharger", "descargar", "herunterladen",
    "baixar", "scarica", "scaricare", "pobierz", "indir",
    "скачать", "загрузить", "завантажити",
    "下载", "下載", "ダウンロード", "다운로드", "تحميل",
    "installer", "setup",
];
const STEP_WORDS: &[&str] = &["continue", "proceed", "next step", "create download", "generate link", "get link", "skip ad", "unlock", "free download", "slow download", "start download", "click here", "verify", "i am human", "go to link"];
const PENALTY_TEXT: &[&str] = &["upgrade to premium", "buy premium", "get premium", "go premium", "go pro", "premium download", "high-speed premium", "unlock fast download", "follow us", "join our", "subscribe", "share on", "patreon", "ko-fi", "donate", "support us"];
const PENALTY_URL: &[&str] = &["x.com/intent", "twitter.com/intent", "facebook.com/sharer", "reddit.com/submit", "t.me/share", "wa.me/", "doubleclick.net", "googlesyndication", "googleadservices", "adnxs.com", "popads.", "propellerads", "/login", "/register", "/signup", "/contact", "/privacy", "/terms"];

#[inline] fn bool_f(v: bool) -> f64 { if v { 1.0 } else { 0.0 } }
#[inline] fn ends_with_any(s: &str, exts: &[&str]) -> bool { exts.iter().any(|e| s.ends_with(e)) }
#[inline] fn contains_any(s: &str, needles: &[&str]) -> bool { needles.iter().any(|n| s.contains(n)) }
#[inline] fn is_chrome_region(r: &str) -> bool { matches!(r, "aside" | "nav" | "header" | "footer" | "sidebar" | "comments" | "related") }
#[inline] fn is_main_region(r: &str) -> bool { matches!(r, "main" | "article" | "content" | "section" | "body") }

fn extract_host(host: &str, url_str: &str) -> String {
    let h = host.trim().to_ascii_lowercase();
    if !h.is_empty() { return h.strip_prefix("www.").unwrap_or(&h).to_string(); }
    if let Ok(parsed) = url::Url::parse(url_str) {
        if let Some(d) = parsed.host_str() {
            let d = d.to_ascii_lowercase();
            return d.strip_prefix("www.").unwrap_or(&d).to_string();
        }
    }
    String::new()
}

fn effective_filename(hint: &str, url_str: &str, text: &str) -> String {
    if !hint.trim().is_empty() { return hint.trim().to_string(); }
    if let Ok(parsed) = url::Url::parse(url_str) {
        if let Some(f) = parsed.fragment().map(str::trim).filter(|f| f.contains('.') && f.len() >= 4) { return f.to_string(); }
        if let Some(seg) = parsed.path_segments().and_then(|s| s.last()).filter(|s| s.contains('.') && s.len() >= 4) { return seg.to_string(); }
    }
    text.trim().to_string()
}

fn tokenize(s: &str) -> HashSet<String> {
    s.to_lowercase().chars().map(|c| if c.is_alphanumeric() { c } else { ' ' }).collect::<String>()
        .split_whitespace()
        .filter(|w| w.len() >= 2 && !matches!(*w, "the"|"and"|"for"|"bin"|"rar"|"zip"|"site"|"repacks"|"fitgirl"|"download"|"free"|"www"|"http"|"https"|"com"|"net"|"org"))
        .map(str::to_string).collect()
}

fn jaccard(a: &HashSet<String>, b: &HashSet<String>) -> f64 {
    if a.is_empty() || b.is_empty() { 0.0 } else { a.intersection(b).count() as f64 / a.union(b).count() as f64 }
}

fn has_signed_token_params(url_str: &str) -> bool {
    let Ok(parsed) = url::Url::parse(url_str) else { return false };
    let Some(q) = parsed.query() else { return false };
    let ql = q.to_ascii_lowercase();
    ql.contains("download=true") || ql.contains("download=1") || ql.split('&').any(|p| SIGNED_KEYS.contains(&p.split('=').next().unwrap_or("")))
}

fn has_size_pattern(s: &str) -> bool {
    let chars: Vec<(usize, char)> = s.char_indices().collect();
    let len = chars.len();
    let is_wc = |c: char| c.is_alphanumeric() || c == '_';
    let mut i = 0;
    while i < len {
        if chars[i].1.is_ascii_digit() && (i == 0 || !is_wc(chars[i - 1].1)) {
            let mut j = i;
            while j < len && chars[j].1.is_ascii_digit() { j += 1; }
            if j + 1 < len && (chars[j].1 == '.' || chars[j].1 == ',') && chars[j + 1].1.is_ascii_digit() {
                j += 1;
                while j < len && chars[j].1.is_ascii_digit() { j += 1; }
            }
            while j < len && chars[j].1.is_whitespace() { j += 1; }
            let unit_start = j;
            while j < len && chars[j].1.is_alphabetic() { j += 1; }
            if j > unit_start && (j == len || !is_wc(chars[j].1)) {
                let start_b = chars[unit_start].0;
                let end_b = if j < len { chars[j].0 } else { s.len() };
                let u = s[start_b..end_b].to_lowercase();
                if matches!(
                    u.as_str(),
                    "bytes" | "kib" | "mib" | "gib" | "tib" | "kb" | "mb" | "gb" | "tb"
                        | "киб" | "миб" | "гиб" | "тиб" | "кб" | "мб" | "гб" | "тб"
                        | "байт" | "байта" | "байтов"
                ) {
                    return true;
                }
            }
            i = j;
        } else {
            i += 1;
        }
    }
    false
}

fn has_version_pattern(s: &str) -> bool {
    let b = s.to_ascii_lowercase().into_bytes();
    let (len, mut i) = (b.len(), 0);
    while i < len {
        let mut st = i;
        if b[st] == b'v' && (st == 0 || !b[st - 1].is_ascii_alphanumeric()) { st += 1; }
        if st < len && b[st].is_ascii_digit() && (st == 0 || !b[st - 1].is_ascii_alphanumeric() || b[st - 1] == b'v') {
            let mut j = st;
            while j < len && b[j].is_ascii_digit() { j += 1; }
            if j < len && b[j] == b'.' && j + 1 < len && b[j + 1].is_ascii_digit() { return true; }
            i = j;
        } else { i += 1; }
    }
    false
}

pub fn extract_page_features(candidates: &[ExploreFeatureCandidate], ctx: &ExploreFeaturePageContext) -> Vec<[f64; FEATURE_COUNT]> {
    let n = candidates.len();
    if n == 0 { return Vec::new(); }
    let title_tokens = tokenize(&ctx.page_title);
    let source_host = extract_host("", &ctx.source_url);
    let viewport_h = if ctx.viewport_height > 0.0 { ctx.viewport_height } else { 900.0 };

    let base_scores: Vec<f64> = candidates.iter().map(|c| c.base_score.clamp(0.0, 100.0)).collect();
    let mean_score = base_scores.iter().sum::<f64>() / n as f64;
    let std_score = (base_scores.iter().map(|&s| (s - mean_score).powi(2)).sum::<f64>() / n as f64).sqrt();
    let max_score = base_scores.iter().copied().fold(0.0_f64, f64::max);

    let areas: Vec<f64> = candidates.iter().map(|c| c.bbox_width.max(0.0) * c.bbox_height.max(0.0)).collect();
    let mut pos_areas: Vec<f64> = areas.iter().copied().filter(|&a| a > 0.0).collect();
    pos_areas.sort_by(|a, b| a.partial_cmp(b).unwrap_or(std::cmp::Ordering::Equal));
    let median_area = if pos_areas.is_empty() { 0.0 }
        else if pos_areas.len() % 2 == 1 { pos_areas[pos_areas.len() / 2] }
        else { 0.5 * (pos_areas[pos_areas.len() / 2 - 1] + pos_areas[pos_areas.len() / 2]) };

    let (mut hosts, mut regions, mut tags, mut eff_names, mut arch_f, mut exec_f) =
        (Vec::with_capacity(n), Vec::with_capacity(n), Vec::with_capacity(n), Vec::with_capacity(n), Vec::with_capacity(n), Vec::with_capacity(n));
    let mut cluster_counts: HashMap<(String, String, String), usize> = HashMap::new();
    for c in candidates {
        let (h, r, t) = (extract_host(&c.host, &c.url), c.dom_region.trim().to_ascii_lowercase(), c.tag.trim().to_ascii_lowercase());
        let ef = effective_filename(&c.filename_hint, &c.url, &c.text);
        let ef_l = ef.to_ascii_lowercase();
        let path_l = url::Url::parse(&c.url).map(|u| u.path().to_ascii_lowercase()).unwrap_or_default();
        let fk = c.file_kind.trim().to_ascii_lowercase();
        *cluster_counts.entry((h.clone(), r.clone(), t.clone())).or_insert(0) += 1;
        arch_f.push(ends_with_any(&ef_l, ARCHIVE_EXTS) || ends_with_any(&path_l, ARCHIVE_EXTS) || fk == "archives" || fk == "disk_images");
        exec_f.push(ends_with_any(&ef_l, EXEC_EXTS) || ends_with_any(&path_l, EXEC_EXTS) || fk == "applications");
        hosts.push(h); regions.push(r); tags.push(t); eff_names.push(ef);
    }

    let page_has_real = ctx.page_has_real_downloads.unwrap_or_else(|| {
        (0..n).any(|i| !is_chrome_region(&regions[i]) && !candidates[i].is_image && (candidates[i].is_known_hoster || arch_f[i] || exec_f[i]))
    });
    let cand_count_log = (1.0 + n as f64).ln();

    candidates.iter().enumerate().map(|(i, c)| {
        let bs = base_scores[i];
        let zscore = if std_score > 1e-6 { ((bs - mean_score) / std_score).clamp(-4.0, 4.0) } else { 0.0 };
        let rank_pct = if n <= 1 { 1.0 } else {
            let less = base_scores.iter().filter(|&&s| s < bs).count() as f64;
            let eq = base_scores.iter().filter(|&&s| (s - bs).abs() <= 1e-12).count() as f64;
            (less + 0.5 * (eq - 1.0)) / (n as f64 - 1.0)
        };
        let area_ratio = if median_area > 0.0 && areas[i] > 0.0 { (areas[i] / median_area).clamp(0.0, 10.0) } else { 1.0 };
        let cl_sz = if c.cluster_size > 0 { c.cluster_size } else { *cluster_counts.get(&(hosts[i].clone(), regions[i].clone(), tags[i].clone())).unwrap_or(&1) };
        let (url_l, text_l, ef_l) = (c.url.to_ascii_lowercase(), c.text.to_lowercase(), eff_names[i].to_ascii_lowercase());
        let parsed = url::Url::parse(&c.url).ok();
        let path_l = parsed.as_ref().map(|u| u.path().to_ascii_lowercase()).unwrap_or_default();
        let query_l = parsed.as_ref().and_then(|u| u.query()).map(|q| q.to_ascii_lowercase()).unwrap_or_default();
        let fk = c.file_kind.trim().to_ascii_lowercase();
        let has_media = c.is_image || ends_with_any(&ef_l, MEDIA_EXTS) || ends_with_any(&path_l, MEDIA_EXTS) || matches!(fk.as_str(), "pictures"|"video"|"audio"|"music");
        let query_direct = ARCHIVE_EXTS.iter().chain(EXEC_EXTS).chain(MEDIA_EXTS).any(|e| query_l.contains(e));
        let same_origin = !source_host.is_empty() && !hosts[i].is_empty() && (hosts[i] == source_host || hosts[i].ends_with(&format!(".{source_host}")));
        let has_cta = c.element_classes.iter().any(|cl| contains_any(&cl.to_ascii_lowercase(), CTA_HINTS));
        let above_fold = match (c.above_fold, c.bbox_top) { (Some(b), _) => bool_f(b), (None, Some(y)) => bool_f(y >= 0.0 && y < viewport_h), _ => 0.5 };
        let has_size = c.size_bytes.is_some_and(|b| b > 0) || !c.size_hint.trim().is_empty() || has_size_pattern(&c.text);
        let is_penalty = c.is_ad || fk == "checksums" || ends_with_any(&ef_l, CHECKSUM_EXTS) || contains_any(&text_l, PENALTY_TEXT) || contains_any(&url_l, PENALTY_URL);
        [
            bs / 100.0, zscore, rank_pct, (max_score - bs) / 100.0,
            area_ratio, cand_count_log, bool_f(page_has_real), (cl_sz as f64 / n as f64).clamp(0.0, 1.0),
            bool_f(is_main_region(&regions[i])), bool_f(is_chrome_region(&regions[i])), (c.spoiler_depth as f64 / 5.0).clamp(0.0, 1.0),
            bool_f(tags[i] == "button" || tags[i] == "input"), bool_f(c.method.eq_ignore_ascii_case("POST") || tags[i] == "form"),
            bool_f(has_cta), above_fold, bool_f(c.is_visible), bool_f(c.is_disabled),
            jaccard(&tokenize(&c.text), &title_tokens), jaccard(&tokenize(&eff_names[i]), &title_tokens),
            bool_f(arch_f[i]), bool_f(exec_f[i]), bool_f(has_media), bool_f(ends_with_any(&path_l, HTML_EXTS) && !query_direct),
            bool_f(c.is_known_hoster), bool_f(c.is_shortlink), bool_f(same_origin), bool_f(has_signed_token_params(&c.url)),
            bool_f(has_size), bool_f(has_version_pattern(&format!("{} {}", c.text, eff_names[i]))),
            bool_f(contains_any(&text_l, HIGH_INTENT)), bool_f(contains_any(&text_l, STEP_WORDS)), bool_f(is_penalty),
            bool_f(c.newly_appeared), bool_f(c.became_enabled), bool_f(c.href_mutated), (c.hop_index as f64 / 5.0).clamp(0.0, 1.0),
        ]
    }).collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn explore_features_schema_and_page_relative_zscore() {
        assert_eq!(FEATURE_NAMES.len(), 36);
        let cands = vec![
            ExploreFeatureCandidate {
                id: "dl".into(), url: "https://fuckingfast.co/abc?token=xyz#Cyberpunk_2077_v2.5.part01.rar".into(),
                text: "Download Cyberpunk 2077 v2.5 (45.2 GB)".into(), dom_region: "main".into(),
                element_classes: vec!["btn-primary".into()], base_score: 92.0, bbox_width: 240.0, bbox_height: 50.0,
                bbox_top: Some(320.0), is_known_hoster: true, newly_appeared: true, hop_index: 1, ..Default::default()
            },
            ExploreFeatureCandidate {
                id: "nav".into(), url: "https://fitgirl-repacks.site/login.php".into(),
                text: "Follow us on Patreon".into(), dom_region: "aside".into(), base_score: 12.0,
                bbox_width: 100.0, bbox_height: 20.0, bbox_top: Some(1200.0), ..Default::default()
            },
        ];
        let ctx = ExploreFeaturePageContext { page_title: "Cyberpunk 2077 Ultimate Edition".into(), source_url: "https://fitgirl-repacks.site/cyberpunk-2077/".into(), ..Default::default() };
        let feats = extract_page_features(&cands, &ctx);
        assert_eq!(feats.len(), 2);
        assert!((feats[0][0] - 0.92).abs() < 1e-9 && (feats[0][1] - 1.0).abs() < 1e-9 && (feats[1][1] + 1.0).abs() < 1e-9);
        assert_eq!((feats[0][2], feats[1][2], feats[0][6], feats[0][19], feats[0][26], feats[0][27], feats[0][28], feats[0][32]), (1.0, 0.0, 1.0, 1.0, 1.0, 1.0, 1.0, 1.0));
        assert_eq!((feats[1][9], feats[1][22], feats[1][31]), (1.0, 1.0, 1.0));
    }
}
