//! Pure-CPU HTML DOM cleaning and candidate link/element scoring in Rust.
//!
//! Exposes two JSON-RPC entrypoints for `transfer-core`:
//! - `handle_dom_clean(params)` — ports `engine/dom_cleaner.py` using `scraper` (`html5ever`).
//! - `handle_dom_score(params)` — ports `engine/element_scorer.py` and runs in-process
//!   `explore_ranker::rank_explore` for single-roundtrip structural ranking.

use std::collections::{BTreeMap, HashMap, HashSet};

use scraper::{Html, Node};
use serde::{Deserialize, Serialize};
use serde_json::Value;
use sha2::{Digest, Sha256};

use crate::explore_ranker::{self, ExploreElementInput, ExploreRankRequest, PayloadRole};

/// A page title as a browser shows it: `&amp;` and the like are read, tags are not.
pub fn title_text(raw: &str) -> String {
    Html::parse_document(&format!("<title>{raw}</title>")).root_element().text().collect()
}

// ---------------------------------------------------------------------------
// Shared DTOs (wire-compatible with engine/dom_cleaner.py & element_scorer.py)
// ---------------------------------------------------------------------------

#[derive(Debug, Clone, Deserialize)]
pub struct DomCleanRequest {
    pub html: String,
    #[serde(default)]
    pub base_url: String,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct CleanedElementDto {
    pub tag: String,
    #[serde(default)]
    pub text: String,
    #[serde(default)]
    pub target_url: String,
    #[serde(default = "default_get")]
    pub method: String,
    #[serde(default)]
    pub form_inputs: BTreeMap<String, String>,
    #[serde(default)]
    pub element_id: String,
    #[serde(default)]
    pub element_classes: Vec<String>,
    #[serde(default)]
    pub attributes: BTreeMap<String, String>,
    #[serde(default)]
    pub is_ad: bool,
    #[serde(default)]
    pub filter_reason: String,
    #[serde(default)]
    pub context_hint: String,
    #[serde(default)]
    pub dom_region: String,
    #[serde(default)]
    pub section_heading: String,
    #[serde(default)]
    pub spoiler_depth: u32,
    #[serde(default)]
    pub is_image: bool,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct DomCleanResponse {
    pub mirror_rows: Vec<MirrorRow>,
    pub page_title: String,
    pub favicon_url: String,
    pub elements: Vec<CleanedElementDto>,
    pub stripped_ads: Vec<CleanedElementDto>,
    pub has_countdown_timer: bool,
    pub countdown_seconds: Option<u64>,
    pub countdown_source: String,
    pub countdown_parse_miss: bool,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct MirrorRow {
    pub section: String,
    pub text: String,
    pub links: Vec<String>,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct DomScoreRequest {
    #[serde(default)]
    pub elements: Vec<CleanedElementDto>,
    #[serde(default)]
    pub source_url: String,
    #[serde(default)]
    pub page_title: String,
    #[serde(default)]
    pub goal_title: String,
    #[serde(default)]
    pub target_os: String,
    #[serde(default)]
    pub target_arch: String,
    #[serde(default = "default_true")]
    pub apply_structural_ranking: bool,
    #[serde(default)]
    pub host_quality: HashMap<String, f64>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct MatrixElementDto {
    pub id: String,
    pub tag: String,
    pub text: String,
    pub target_url: String,
    pub host: String,
    pub score: i32,
    pub category: String,
    pub is_shortlink: bool,
    pub method: String,
    pub form_data: Option<BTreeMap<String, String>>,
    pub filename_hint: String,
    pub size_hint: String,
    pub favicon: String,
    pub page_title: String,
    pub is_multipart: bool,
    pub multipart_base: String,
    pub multipart_part: u32,
    pub multipart_total: u32,
    pub multipart_format: String,
    pub package_name: String,
    pub file_kind: String,
    pub followable: bool,
    pub unfollowable_reason: Option<String>,
    pub format_id: Option<String>,
    pub media_extractor: Option<String>,
    pub payload_role: String,
    pub logical_group_id: String,
    pub mirror_host: String,
    pub is_best: bool,
    pub dom_region: String,
    pub is_chrome: bool,
    pub element_id: String,
    pub element_classes: Vec<String>,
    #[serde(default = "default_dom_order")]
    pub dom_order: i32,
    #[serde(default)]
    pub group_path: Vec<String>,
    #[serde(default)]
    pub mirrors: Vec<Value>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub host_terms: Option<Value>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct DomScoreResponse {
    pub elements: Vec<MatrixElementDto>,
    pub star_dropped: bool,
    pub star_dropped_context: Option<Value>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub shadow_diff_context: Option<Value>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub page_answerable_prob: Option<f32>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub page_state: Option<String>,
}

fn default_get() -> String {
    "GET".to_string()
}

fn default_true() -> bool {
    true
}

fn default_dom_order() -> i32 {
    -1
}

// ---------------------------------------------------------------------------
// Public JSON-RPC entrypoints
// ---------------------------------------------------------------------------

pub fn handle_dom_clean(params: &Value) -> Result<Value, String> {
    let req: DomCleanRequest = serde_json::from_value(params.clone())
        .map_err(|e| format!("invalid dom_clean params: {e}"))?;
    let resp = clean_dom(&req.html, &req.base_url);
    serde_json::to_value(resp).map_err(|e| e.to_string())
}

pub fn handle_dom_score(params: &Value) -> Result<Value, String> {
    let req: DomScoreRequest = serde_json::from_value(params.clone())
        .map_err(|e| format!("invalid dom_score params: {e}"))?;
    let resp = score_dom(&req);
    serde_json::to_value(resp).map_err(|e| e.to_string())
}

// ---------------------------------------------------------------------------
// Constants (synced with engine/dom_cleaner.py, element_scorer.py,
// shortlink_resolver.py, and file_classifier.py)
// ---------------------------------------------------------------------------

const EASYLIST_AD_DOMAINS: &[&str] = &[
    "adsterra.com", "popads.net", "popcash.net", "propellerads.com",
    "exoclick.com", "monetag.com", "hilltopads.com", "adcash.com",
    "clickadu.com", "trafficjunky.net", "juicyads.com", "admaven.com",
    "bidgear.com", "yllix.com", "revenuehits.com", "mgid.com",
    "taboola.com", "outbrain.com", "revcontent.com", "criteo.com",
    "doubleclick.net", "googlesyndication.com", "googleadservices.com",
    "adskeeper.co.uk", "adskeeper.com", "adrecover.com", "zergnet.com",
    "onclickprediction.com", "alwingulla.com", "whomeeno.com",
    "shoptonten.club", "highcpmrevenuenetwork.com", "directrev.com",
    "adtrue.com", "ad-maven.com", "clicksor.com", "infolinks.com",
    "adclx.com", "adnxs.com", "rubiconproject.com", "openx.net",
    "casalemedia.com", "pubmatic.com", "bidswitch.com", "smartadserver.com",
    "yieldmo.com", "sovrn.com", "contextweb.com", "exponential.com",
    "adblade.com", "inmobi.com", "applovin.com", "ironsrc.com",
    "unityads.unity3d.com", "startapp.com", "vungle.com", "chartboost.com",
    "leadbolt.com", "airpush.com", "tapjoy.com", "fyber.com",
    "dlhaven.com", "dlhaven.net", "linkpoi.me", "doubleverify.com", "adsrvr.org",
    "imasdk.googleapis.com", "fundingchoicesmessages.google.com",
    "privacymanager.io", "cookielaw.org", "onetrust.com", "consentmanager.net", "quantcast.com",
    "googletagservices.com", "googletagmanager.com", "google-analytics.com",
    "trafficbass.com", "amazon-adsystem.com", "2mdn.net", "scorecardresearch.com",
];

const COSMETIC_AD_PATTERNS: &[&str] = &[
    "ad", "ads", "adbanner", "ad-banner", "ad-container", "ad-wrapper", "ad-box", "advertisement",
    "sponsored", "sponsor", "fake-download", "fake_download", "fakebtn", "popads", "adsterra",
    "monetag", "clickjacking", "direct-ad", "ad-unit", "adsbygoogle", "banner-ad", "native-ad",
    "taboola", "outbrain", "criteo", "ad-placement", "ad-slot", "ad-holder", "ad-content",
    "ad-sidebar", "promo-banner",
];

const UI_IMG_NOISE_TOKENS: &[&str] = &[
    "favicon", "avatar", "emoji", "badge", "sprite", "spinner", "loader",
    "pixel", "spacer", "blank", "icon", "logo",
];

const CONTENT_MEDIA_HOSTS: &[&str] = &[
    "i.redd.it", "preview.redd.it", "i.imgur.com", "pbs.twimg.com", "media.giphy.com", "v.redd.it",
];

const DATA_URL_ATTRS: &[&str] = &[
    "hx-get", "hx-post", "data-url", "data-href", "data-download-url", "data-target", "data-link", "data-destination",
];

const KNOWN_STORAGE_HOSTS: &[&str] = &[
    "mediafire.com", "gofile.io", "mega.nz", "pixeldrain.com", "1fichier.com",
    "rapidgator.net", "fileboom.me", "keep2share.cc", "transfer.it",
    "drive.google.com", "dropbox.com", "github.com", "gitlab.com",
    "vikingfile.com", "vik1ngfile.site", "cyberdrop.me", "cyberdrop.to",
    "cyberfile.me", "filester.me", "iceyfile.com", "koofr.eu", "koofr.net", "k00.fr", "krakenfiles.com",
    "fileditch.com", "fileditchfiles.me", "theditch.st", "imglike.com", "imagepond.net",
    "imgbb.com", "ibb.co", "catbox.moe", "litter.catbox.moe", "files.catbox.moe", "fatbox.moe",
    "upload.ee", "bunkr.cr", "bunkr.site", "bunkr.ph", "bunkr.is", "bunkr.black", "bunkr.media", "bunkr.red",
    "anontransfer.com", "pcloud.com", "pcloud.link", "pc.cd", "e.pc.cd", "u.pc.cd",
    "1drv.ms", "onedrive.live.com", "box.com", "app.box.com", "postimg.cc", "postimg.org", "postimages.org",
    "imgbox.com", "imagebam.com", "imx.to", "imagevenue.com", "pixhost.to", "pixhost.cc", "pixhost.org",
    "imgur.com",
    "streamable.com", "sendvid.com", "whyp.it", "buzzheavier.com", "bzzhr.to",
    "pillowcase.su", "pillowcase.zip", "pillows.su", "mixdrop.co", "mixdrop.to", "mixdrop.sx",
    "doodstream.com", "dood.so", "dood.to", "streamtape.com", "streamtape.to", "voe.sx",
    "fuckingfast.co", "datanodes.to", "filekeeper.net", "filecrypt.cc", "filecrypt.co",
    "multiup.io", "multiup.org", "webmshare.com", "send.now", "giphy.com", "clyp.it", "bandcamp.com", "vipr.im",
    "wetransfer.com", "we.tl", "cloud.mail.ru", "disk.yandex.com", "disk.yandex.ru", "disk.yandex.com.tr", "yadi.sk",
    "rootz.so", "gupload.xyz", "gupload.to", "archive.org", "nova.storage", "flickr.com", "vsco.co",
    "odysee.com", "rumble.com", "dailymotion.com", "dai.ly",
    "sharemods.com", "modsbase.com", "modsfire.com", "modsfile.com", "mods.to", "modscloud.net",
    "uploadhaven.com", "megaup.net", "send.cm",
    "bowfile.com", "qiwi.gg", "simfileshare.net", "simfil.es", "modrinth.com",
    "docs.google.com", "uploadfiles.eu", "workupload.com", "filebin.net", "sendgb.com",
    "ddownload.com", "katfile.com", "turbobit.net", "nitroflare.com", "nitro.download", "hexupload.net",
    "userscloud.com", "uploadrar.com", "drop.download", "dailyuploads.net", "up-4ever.net",
    "file-upload.org", "file-upload.net", "smods.ru", "1cloudfile.com", "pixeldrain.net",
];

const KNOWN_SHORTLINK_DOMAINS: &[&str] = &[
    "ouo.io", "ouo.press", "shrink-service.it", "adshnk.com", "ashnk.com", "linkvertise.com",
    "linkvertise.net", "link-hub.net", "link-target.net", "link-center.net", "direct-link.net",
    "lootlabs.gg", "lootlinks.co", "loot-link.com", "loot-links.com", "lootdest.org", "lootdest.com",
    "lootdest.info", "bstlar.com", "boostellar.com", "boostylink.com", "adfoc.us", "work.ink", "rekonise.com",
    "sub2unlock.com", "sub2unlock.net", "sub4unlock.com", "mboost.me",
    "bit.ly", "tinyurl.com", "t.co", "goo.gl", "adf.ly", "bc.vc", "sh.st", "shorte.st",
    "festyy.com", "gestyy.com", "destyy.com", "v.gd", "is.gd", "rb.gy", "cutt.ly", "shorturl.at", "t.ly",
    "shortener.com", "cuty.io", "cutyion.com", "shrinkme.io", "shrinkme.site", "shrinkearn.com",
    "exe.io", "exey.io", "gplinks.co", "gplinks.in", "droplink.co", "shrtfly.com", "clicksfly.com",
    "fc.lc", "clk.sh", "za.gl",
];

const DIRECT_FILE_EXTENSIONS: &[&str] = &[
    ".zip", ".rar", ".7z", ".tar", ".gz", ".tgz", ".xz", ".bz2", ".iso", ".bin", ".exe", ".dmg",
    ".mp4", ".mkv", ".mp3", ".flac", ".apk", ".msi", ".deb", ".rpm", ".appimage", ".flatpak", ".pkg",
    ".001", ".002", ".003", ".004", ".005", ".r00", ".r01", ".z01", ".z02",
    ".mcpack", ".mcaddon", ".mcworld", ".mctemplate", ".scs", ".package", ".ts4script", ".jar",
    ".csv", ".tsv", ".xlsx", ".xls", ".pdb", ".pbf", ".h5", ".hdf5", ".shp", ".parquet",
    ".torrent", ".wad", ".pk3", ".pk4", ".vpk", ".bsa", ".ba2", ".omod", ".fomod", ".unitypackage",
    ".chd", ".cso", ".nsp", ".xci",
];

const HTML_PAGE_EXTS: &[&str] = &[".html", ".htm", ".php", ".asp", ".aspx", ".jsp", ".shtml", ".xhtml"];
const GIT_NON_DOWNLOAD_SEGMENTS: &[&str] = &[
    "/issues", "/pull", "/pulls", "/commits", "/commit/", "/wiki", "/discussions",
    "/actions", "/security", "/graphs", "/network", "/stargazers", "/watchers",
    "/forks", "/blob/", "/tree/", "/compare/", "/projects", "/pulse",
];
const GIT_DOWNLOAD_SEGMENTS: &[&str] = &["/releases", "/archive/", "/raw/", "/download/", "/packages/"];
const REPO_DOC_STEMS: &[&str] = &[
    "readme", "changelog", "license", "copying", "notice", "code_of_conduct", "contributing", "security",
];
const LOCALE_PATH_PREFIXES: &[&str] = &[
    "fr", "de", "es", "it", "pt", "ru", "ja", "jp", "ko", "zh", "nl", "pl", "tr",
    "vi", "id", "th", "ar", "sv", "cs", "ro", "hu", "el", "uk", "da", "fi", "no", "he",
];

fn extract_locale_prefix(path_lower: &str) -> Option<&str> {
    let seg = path_lower.trim_start_matches('/').split('/').next()?;
    if LOCALE_PATH_PREFIXES.contains(&seg) {
        Some(seg)
    } else {
        None
    }
}

const PREMIUM_UPSELL_PHRASES: &[&str] = &[
    "upgrade to premium", "buy premium", "get premium", "go premium", "go pro",
    "premium download", "premium account", "premium access", "premium membership",
    "high-speed premium", "high speed premium", "unlock fast download",
    "get allhosters", "allhosters",
];
const NON_DOWNLOAD_FORM_PATH_TOKENS: &[&str] = &[
    "/reactions", "/subscribe", "/newsletter", "/contact", "/report",
    "/comment", "/search", "/login", "/register", "/checkout",
];
const NON_DOWNLOAD_FORM_TEXT_PHRASES: &[&str] = &[
    "search form", "submit message", "add comment", "post comment", "all reactions",
];

const HIGH_INTENT_KEYWORDS: &[&str] = &[
    "download", "direct download", "mirror", "direct link", "get file",
    "save file", "file download", "download now", "click here to download",
    "telecharger", "télécharger", "descargar", "herunterladen", "download file",
    "baixar", "scarica", "scaricare", "pobierz", "indir",
    "скачать", "загрузить", "завантажити",
    "下载", "下載", "ダウンロード", "다운로드", "تحميل",
];

const SECONDARY_KEYWORDS: &[&str] = &[
    "link", "mirror 1", "mirror 2", "mirror 3", "source", "release",
    "asset", "package", "build", "installer", "setup", "portable",
];

const FILE_SERVER_LABELS: &[&str] = &[
    "cloud", "dl", "download", "downloads", "files", "file", "cdn", "storage", "mirror", "get",
];

const STORAGE_BRAND_DOMAINS: &[(&str, &str)] = &[
    ("mediafire", "mediafire.com"),
    ("meganz", "mega.nz"),
    ("mega.nz", "mega.nz"),
    ("datanodes", "datanodes.to"),
    ("terabox", "terabox.com"),
    ("pixeldrain", "pixeldrain.com"),
    ("viking", "vikingfile.com"),
    ("vikingfile", "vikingfile.com"),
    ("1fichier", "1fichier.com"),
    ("gofile", "gofile.io"),
    ("rapidgator", "rapidgator.net"),
    ("google drive", "drive.google.com"),
    ("gdrive", "drive.google.com"),
    ("dropbox", "dropbox.com"),
    ("krakenfiles", "krakenfiles.com"),
    ("catbox", "catbox.moe"),
    ("bunkr", "bunkr.cr"),
    ("buzzheavier", "buzzheavier.com"),
    ("qiwi", "qiwi.gg"),
    ("akira", "akira.to"),
    ("fuckingfast", "fuckingfast.co"),
    ("filekeeper", "filekeeper.net"),
    ("filekeeper.net", "filekeeper.net"),
    ("filecrypt", "filecrypt.cc"),
    ("multiup", "multiup.io"),
    ("onedrive", "onedrive.live.com"),
    ("rootz", "rootz.so"),
    ("sendcm", "send.now"),
    ("send.cm", "send.now"),
    ("send.now", "send.now"),
    ("ddownload", "ddownload.com"),
    ("nitroflare", "nitroflare.com"),
    ("megaup", "megaup.net"),
];

const SHARE_LINK_PREFIXES: &[&str] = &[
    "x.com/intent",
    "twitter.com/intent",
    "pinterest.com/pin/create",
    "api.whatsapp.com/send",
    "wa.me/",
    "facebook.com/sharer",
    "reddit.com/submit",
    "t.me/share",
    "telegram.me/share",
    "linkedin.com/share",
    "tumblr.com/share",
];

const UI_CHROME_BUTTON_EXACT: &[&str] = &[
    "open menu", "expand user menu", "close", "menu", "share", "reply", "replies",
    "register", "cancel", "back", "next", "previous", "collapse", "expand", "settings",
    "search", "home", "about", "help", "report", "save", "hide", "award",
    "upvote", "downvote", "vote", "comment", "comments",
];

const SOCIAL_FOLLOW_WORDS: &[&str] = &[
    "subscribe", "discord", "telegram", "tiktok", "twitter", "instagram",
    "facebook", "patreon", "ko-fi", "donate",
];

// ---------------------------------------------------------------------------
// Helpers: URL, ad detection, cosmetic rules, clickjacking
// ---------------------------------------------------------------------------

pub fn host_in_list(url_str: &str, domains: &[&str]) -> bool {
    let Ok(parsed) = url::Url::parse(url_str) else {
        return false;
    };
    let Some(host) = parsed.host_str() else {
        return false;
    };
    let h = host.to_lowercase();
    domains.iter().any(|d| h == *d || (h.len() > d.len() && h.ends_with(d) && h.as_bytes()[h.len() - d.len() - 1] == b'.'))
}

pub fn is_ad_domain(url_str: &str) -> bool {
    !url_str.is_empty() && host_in_list(url_str, EASYLIST_AD_DOMAINS)
}

pub fn is_cosmetic_ad_attribute(val: &str) -> bool {
    if val.is_empty() {
        return false;
    }
    for token in val.split_whitespace() {
        let lower = token.to_lowercase();
        let bytes = lower.as_bytes();
        for pat in COSMETIC_AD_PATTERNS {
            let mut start = 0;
            while let Some(rel) = lower[start..].find(pat) {
                let idx = start + rel;
                let end = idx + pat.len();
                let left_ok = idx == 0 || matches!(bytes[idx - 1], b'-' | b'_');
                let right_ok = end == bytes.len() || matches!(bytes[end], b'-' | b'_');
                if left_ok && right_ok {
                    return true;
                }
                start = idx + 1;
            }
        }
    }
    false
}

pub fn is_clickjacking_overlay(style: &str) -> bool {
    if style.is_empty() {
        return false;
    }
    let s: String = style.chars().filter(|c| !c.is_whitespace()).flat_map(|c| c.to_lowercase()).collect();
    let is_fullscreen = (s.contains("width:100%") || s.contains("width:100vw") || s.contains("right:0;left:0") || s.contains("inset:0"))
        && (s.contains("height:100%") || s.contains("height:100vh") || s.contains("bottom:0;top:0"));
    let is_positioned = s.contains("position:fixed") || s.contains("position:absolute");
    let has_high_z = has_high_z_index(&s);
    let is_transparent = s.contains("opacity:0") || s.contains("rgba(0,0,0,0)") || s.contains("transparent");

    is_positioned && (has_high_z || is_fullscreen) && (is_transparent || is_fullscreen)
}

fn has_high_z_index(compact_lower_style: &str) -> bool {
    let mut rest = compact_lower_style;
    while let Some(idx) = rest.find("z-index:") {
        let after = &rest[idx + 8..];
        let digits: String = after.chars().take_while(|c| c.is_ascii_digit()).collect();
        if (digits.len() >= 4 && digits.starts_with("999"))
            || (digits.len() >= 5 && !digits.starts_with('0'))
        {
            return true;
        }
        rest = after;
    }
    false
}

pub(crate) fn resolve_url(base_url: &str, raw: &str) -> String {
    if base_url.is_empty() {
        return raw.to_string();
    }
    if let Ok(base) = url::Url::parse(base_url) {
        if let Ok(joined) = base.join(raw) {
            return joined.to_string();
        }
    }
    raw.to_string()
}

pub(crate) fn percent_decode(input: &str) -> String {
    let bytes = input.as_bytes();
    let mut out = Vec::with_capacity(bytes.len());
    let mut i = 0;
    while i < bytes.len() {
        if bytes[i] == b'%' && i + 2 < bytes.len() {
            if let (Some(hi), Some(lo)) = (hex_val(bytes[i + 1]), hex_val(bytes[i + 2])) {
                out.push((hi << 4) | lo);
                i += 3;
                continue;
            }
        }
        out.push(bytes[i]);
        i += 1;
    }
    String::from_utf8_lossy(&out).into_owned()
}

fn hex_val(b: u8) -> Option<u8> {
    match b {
        b'0'..=b'9' => Some(b - b'0'),
        b'a'..=b'f' => Some(b - b'a' + 10),
        b'A'..=b'F' => Some(b - b'A' + 10),
        _ => None,
    }
}

fn parse_leading_uint(val: Option<&String>) -> Option<u32> {
    let s = val?.trim_start();
    let digits: String = s.chars().take_while(|c| c.is_ascii_digit()).collect();
    if digits.is_empty() {
        None
    } else {
        digits.parse::<u32>().ok()
    }
}

fn is_ui_img_noise(sig_lower: &str) -> bool {
    if UI_IMG_NOISE_TOKENS.iter().any(|t| sig_lower.contains(t)) {
        return true;
    }
    // thumb(?:nail)?_?(?:small|xs|sm)
    for prefix in ["thumbnail_", "thumbnail", "thumb_", "thumb"] {
        for suffix in ["small", "xs", "sm"] {
            if sig_lower.contains(&format!("{prefix}{suffix}")) {
                return true;
            }
        }
    }
    false
}

fn has_content_img_ext(src: &str) -> bool {
    let lower = src.to_lowercase();
    let base = lower.split(['?', '#']).next().unwrap_or(&lower);
    [".jpg", ".jpeg", ".png", ".webp", ".gif", ".avif"].iter().any(|ext| base.ends_with(ext))
}

fn is_content_media_img(
    src: &str,
    attrs: &BTreeMap<String, String>,
    classes: &[String],
    element_id: &str,
) -> bool {
    if src.is_empty() {
        return false;
    }
    if attrs.get("aria-hidden").is_some_and(|v| v.eq_ignore_ascii_case("true")) {
        return false;
    }
    let Ok(parsed) = url::Url::parse(src) else {
        return false;
    };
    if !matches!(parsed.scheme(), "http" | "https") {
        return false;
    }
    let Some(host) = parsed.host_str() else {
        return false;
    };
    if is_ad_domain(src) {
        return false;
    }
    let lower_path = parsed.path().to_lowercase();
    if lower_path.ends_with(".svg") || lower_path.ends_with(".ico") {
        return false;
    }
    if let Some(w) = parse_leading_uint(attrs.get("width")) {
        if w <= 64 {
            return false;
        }
    }
    if let Some(h) = parse_leading_uint(attrs.get("height")) {
        if h <= 64 {
            return false;
        }
    }
    let alt = attrs.get("alt").map(String::as_str).unwrap_or("");
    let sig = format!("{} {} {} {}", parsed.path(), classes.join(" "), element_id, alt).to_lowercase();
    if is_ui_img_noise(&sig) {
        return false;
    }
    let host_l = host.to_lowercase();
    if CONTENT_MEDIA_HOSTS
        .iter()
        .any(|mh| host_l == *mh || host_l.ends_with(&format!(".{mh}")))
    {
        return true;
    }
    has_content_img_ext(src)
}

fn media_leaf_name(url_str: &str, fallback: &str) -> String {
    if let Ok(parsed) = url::Url::parse(url_str) {
        if let Some(last) = parsed.path().rsplit('/').next() {
            let leaf = percent_decode(last).trim().to_string();
            if !leaf.is_empty() && leaf.contains('.') {
                return leaf;
            }
        }
    }
    fallback.to_string()
}

fn is_void_href(raw_href: &str) -> bool {
    if raw_href.is_empty() {
        return true;
    }
    let lower = raw_href.to_lowercase();
    lower.starts_with("javascript:")
        || lower.starts_with("data:")
        || lower.starts_with("vbscript:")
        || lower.starts_with('#')
        || lower.starts_with("void(0)")
}

fn is_void_download_cta_label(label: &str) -> bool {
    let norm: String = label.split_whitespace().collect::<Vec<_>>().join(" ");
    if norm.is_empty() || norm.len() > 64 {
        return false;
    }
    let low = norm.to_lowercase();
    const EXACT: &[&str] = &[
        "download",
        "download now",
        "download here",
        "download file",
        "download link",
        "download patch",
        "download rom",
        "download mod",
        "download pack",
        "download installer",
        "download latest",
        "download latest version",
        "start download",
        "free download",
        "direct download",
        "regular download",
        "slow download",
        "fast download",
        "mirror download",
        "get file",
        "get link",
        "get download",
        "create download link",
        "generate download link",
        "create link",
        "generate link",
        "telecharger",
        "télécharger",
        "descargar",
        "herunterladen",
        "baixar",
        "scarica",
        "scaricare",
        "pobierz",
        "indir",
        "скачать",
        "загрузить",
        "завантажити",
        "下载",
        "下載",
        "ダウンロード",
        "다운로드",
        "تحميل",
    ];
    if EXACT.contains(&low.as_str()) {
        return true;
    }
    // "mirror 1", "download mirror #2"
    if let Some(rest) = low
        .strip_prefix("download mirror")
        .or_else(|| low.strip_prefix("mirror"))
    {
        let tail = rest.trim().trim_start_matches('#').trim();
        if !tail.is_empty() && tail.len() <= 3 && tail.chars().all(|c| c.is_ascii_digit()) {
            return true;
        }
    }
    // "download (1.2 MB)", "download [zip]", "download from ...", "download server 1", "download for ..."
    if let Some(rest) = low.strip_prefix("download ") {
        let rest = rest.trim();
        if (rest.starts_with('(') && rest.ends_with(')'))
            || (rest.starts_with('[') && rest.ends_with(']'))
            || rest.starts_with("from ")
            || rest.starts_with("server ")
            || rest.starts_with("for ")
        {
            return true;
        }
        if rest.chars().next().is_some_and(|c| c.is_ascii_digit())
            && (rest.ends_with("kb")
                || rest.ends_with("mb")
                || rest.ends_with("gb")
                || rest.ends_with("tb")
                || rest.ends_with("kib")
                || rest.ends_with("mib")
                || rest.ends_with("gib")
                || rest.ends_with("bytes"))
        {
            return true;
        }
    }
    // "(start|free|direct|regular|slow|fast|mirror) download (now|here|file|link)"
    for prefix in [
        "start download ",
        "free download ",
        "direct download ",
        "regular download ",
        "slow download ",
        "fast download ",
        "mirror download ",
    ] {
        if let Some(rest) = low.strip_prefix(prefix) {
            if matches!(rest.trim(), "now" | "here" | "file" | "link") {
                return true;
            }
        }
    }
    false
}

fn is_js_placeholder_href(raw_href: &str) -> bool {
    let lower = raw_href.trim().to_lowercase();
    lower.is_empty()
        || matches!(lower.as_str(), "#" | "#!" | "#0")
        || lower.starts_with("javascript:")
        || lower.starts_with("void(0)")
}

fn is_interactive_void_anchor(
    text: &str,
    attrs: &BTreeMap<String, String>,
    element_id: &str,
    classes: &[String],
    dom_region: &str,
    raw_href: &str,
) -> bool {
    if text.trim().is_empty() {
        return false;
    }
    let has_custom_payload_attr = attrs.iter().any(|(k, v)| {
        !v.trim().is_empty()
            && !k.starts_with("aria-")
            && !matches!(
                k.as_str(),
                "href"
                    | "id"
                    | "class"
                    | "style"
                    | "title"
                    | "target"
                    | "rel"
                    | "role"
                    | "tabindex"
                    | "name"
                    | "lang"
                    | "dir"
                    | "draggable"
                    | "hidden"
            )
    });
    let js_placeholder = is_js_placeholder_href(raw_href);
    if attrs.contains_key("data-host")
        || attrs.contains_key("data-sealed-link")
        || attrs.contains_key("aria-controls")
        || attrs.contains_key("onclick")
        || attrs
            .get("target")
            .map(|v| v.trim().eq_ignore_ascii_case("_blank"))
            .unwrap_or(false)
        || attrs
            .get("role")
            .map(|v| v.trim().eq_ignore_ascii_case("button"))
            .unwrap_or(false)
        || (js_placeholder
            && classes.iter().any(|c| {
                let cl = c.to_ascii_lowercase();
                cl.contains("download") || cl.contains("mirror")
            }))
        || (!element_id.is_empty() && has_custom_payload_attr)
    {
        return true;
    }
    js_placeholder
        && !matches!(
            dom_region.to_ascii_lowercase().as_str(),
            "nav" | "header" | "footer"
        )
        && is_void_download_cta_label(text)
}

fn find_countdown_seconds_in_text(text: &str) -> Option<u64> {
    let lower = text.to_lowercase();
    const TRIGGERS: &[&str] = &[
        "please wait", "ready in", "countdown", "remaining", "timer", "wait",
    ];
    for trigger in TRIGGERS {
        let mut search_from = 0;
        while let Some(rel) = lower[search_from..].find(trigger) {
            let after_idx = search_from + rel + trigger.len();
            let mut rest = lower[after_idx..].trim_start();
            if let Some(stripped) = rest.strip_prefix("is") {
                if stripped.is_empty() || stripped.starts_with(|c: char| !c.is_ascii_alphanumeric()) {
                    rest = stripped.trim_start();
                }
            } else if let Some(stripped) = rest.strip_prefix(':') {
                rest = stripped.trim_start();
            }
            let digits: String = rest.chars().take_while(|c| c.is_ascii_digit()).collect();
            if !digits.is_empty() {
                if let Ok(val) = digits.parse::<u64>() {
                    return Some(val);
                }
            }
            search_from = after_idx;
        }
    }
    None
}

fn find_bare_countdown_number(text: &str) -> Option<u64> {
    let mut digits = String::new();
    for ch in text.chars() {
        if ch.is_ascii_digit() {
            digits.push(ch);
            if digits.len() == 4 {
                break;
            }
        } else if !digits.is_empty() {
            break;
        }
    }
    if digits.is_empty() {
        None
    } else {
        digits.parse::<u64>().ok()
    }
}

fn extract_context_filename(text: &str) -> Option<String> {
    const EXTS: &[&str] = &[
        ".rar", ".zip", ".7z", ".tar", ".gz", ".iso", ".bin", ".exe",
    ];
    for raw_tok in text.split(|c: char| c.is_whitespace() || matches!(c, '(' | ')' | '[' | ']' | '<' | '>' | '"' | '\'' | ',' | ';')) {
        let tok = raw_tok.trim_matches(|c: char| !c.is_ascii_alphanumeric() && !matches!(c, '_' | '-' | '.'));
        if tok.len() < 4 || !tok.contains('.') {
            continue;
        }
        let lower = tok.to_lowercase();
        if EXTS.iter().any(|e| lower.ends_with(e)) {
            return Some(tok.to_string());
        }
        // .7z.NNN or .NNN
        if let Some(dot) = lower.rfind('.') {
            let tail = &lower[dot + 1..];
            if tail.len() == 3 && tail.chars().all(|c| c.is_ascii_digit()) {
                return Some(tok.to_string());
            }
        }
    }
    None
}

// ---------------------------------------------------------------------------
// DOM Cleaner implementation (scraper / html5ever tree walk)
// ---------------------------------------------------------------------------

struct ActiveAnchor {
    href: String,
    raw_href: String,
    method: String,
    id: String,
    classes: Vec<String>,
    attrs: BTreeMap<String, String>,
    text_chunks: Vec<String>,
    is_ad: bool,
    reason: String,
    context_hint: String,
    dom_region: String,
    section_heading: String,
    spoiler_depth: u32,
}

const INTERACTIVE_NON_BUTTON_TAGS: &[&str] = &[
    "span", "div", "li", "label", "p", "i", "b", "strong", "em", "small",
];

fn is_trivial_onclick(raw: &str) -> bool {
    let low = raw.trim().to_ascii_lowercase();
    let trimmed = low.trim_end_matches(';').trim();
    trimmed.is_empty()
        || matches!(
            trimmed,
            "return false"
                | "return true"
                | "void(0)"
                | "javascript:void(0)"
                | "this.select()"
                | "window.print()"
                | "history.back()"
                | "history.go(-1)"
        )
}

fn is_clickable_non_button(tag_lower: &str, attrs: &BTreeMap<String, String>) -> bool {
    if !INTERACTIVE_NON_BUTTON_TAGS.contains(&tag_lower) {
        return false;
    }
    let has_button_role = attrs
        .get("role")
        .map(|r| r.trim().eq_ignore_ascii_case("button"))
        .unwrap_or(false);
    let has_onclick = attrs
        .get("onclick")
        .map(|v| !is_trivial_onclick(v))
        .unwrap_or(false);
    let has_action_attr = [
        "hx-get",
        "hx-post",
        "data-download-url",
        "data-sealed-link",
        "data-host",
    ]
    .iter()
    .any(|k| attrs.get(*k).map(|v| !v.trim().is_empty()).unwrap_or(false));
    has_button_role || has_onclick || has_action_attr
}

fn has_interactive_descendant(el_ref: scraper::ElementRef<'_>) -> bool {
    el_ref
        .descendants()
        .skip(1)
        .filter_map(scraper::ElementRef::wrap)
        .any(|node| {
            matches!(
                node.value().name().to_ascii_lowercase().as_str(),
                "a" | "button" | "form" | "input" | "select" | "textarea"
            )
        })
}

struct ActiveButton {
    target_url: String,
    method: String,
    form_inputs: BTreeMap<String, String>,
    id: String,
    classes: Vec<String>,
    attrs: BTreeMap<String, String>,
    text_chunks: Vec<String>,
    is_ad: bool,
    reason: String,
    context_hint: String,
    dom_region: String,
    section_heading: String,
    spoiler_depth: u32,
    is_synthetic: bool,
}

struct ActiveForm {
    action: String,
    method: String,
    id: String,
    classes: Vec<String>,
    attrs: BTreeMap<String, String>,
    inputs: BTreeMap<String, String>,
    text_chunks: Vec<String>,
    is_ad: bool,
    reason: String,
    context_hint: String,
    dom_region: String,
    section_heading: String,
    spoiler_depth: u32,
}

fn extract_embedded_http_url(raw: &str) -> Option<String> {
    let lower = raw.to_lowercase();
    let start = lower.find("https://").or_else(|| lower.find("http://"))?;
    let slice = &raw[start..];
    let end = slice
        .find(|c: char| c.is_whitespace() || matches!(c, '\'' | '"' | '<' | '>' | ')' | ']'))
        .unwrap_or(slice.len());
    let candidate = slice[..end].trim_end_matches(|c: char| matches!(c, '.' | ',' | ';' | ':'));
    if candidate.len() > 10 {
        Some(candidate.to_string())
    } else {
        None
    }
}

fn is_card_container_tag(tag: &str) -> bool {
    matches!(tag, "div" | "li" | "tr" | "article" | "section" | "dd")
}

fn card_child_sig(el: scraper::ElementRef) -> Option<(String, Vec<String>)> {
    let tag = el.value().name().to_ascii_lowercase();
    if !is_card_container_tag(&tag) {
        return None;
    }
    let mut child_tags: Vec<String> = Vec::new();
    for ch in el.children() {
        if let Some(ch_el) = scraper::ElementRef::wrap(ch) {
            child_tags.push(ch_el.value().name().to_ascii_lowercase());
            if child_tags.len() > 16 {
                return None;
            }
        }
    }
    if child_tags.len() < 2 {
        return None;
    }
    Some((tag, child_tags))
}

fn subtree_has_interactive(el: scraper::ElementRef) -> bool {
    let tag = el.value().name().to_ascii_lowercase();
    if matches!(tag.as_str(), "a" | "button" | "input" | "form" | "select") {
        return true;
    }
    for desc in el.descendants() {
        if let Some(d_el) = scraper::ElementRef::wrap(desc) {
            let dt = d_el.value().name().to_ascii_lowercase();
            if matches!(dt.as_str(), "a" | "button" | "input" | "form" | "select") {
                return true;
            }
        }
    }
    false
}

fn extract_card_label(el: scraper::ElementRef) -> Option<String> {
    let mut has_action = false;
    let mut label: Option<String> = None;
    for ch in el.children() {
        if let Some(ch_el) = scraper::ElementRef::wrap(ch) {
            let ct = ch_el.value().name().to_ascii_lowercase();
            if matches!(ct.as_str(), "script" | "style" | "noscript" | "svg") {
                continue;
            }
            if subtree_has_interactive(ch_el) {
                has_action = true;
            } else if label.is_none() {
                let raw: String = ch_el.text().collect::<Vec<_>>().join(" ");
                let cleaned: String = raw.split_whitespace().collect::<Vec<_>>().join(" ");
                if cleaned.len() >= 2 && cleaned.len() <= 120 {
                    label = Some(cleaned);
                }
            }
        }
    }
    if has_action { label } else { None }
}

struct DomCleanerState {
    base_url: String,
    base_href_applied: bool,
    mirror_rows: Vec<MirrorRow>,
    page_title: String,
    favicon_url: String,
    elements: Vec<CleanedElementDto>,
    stripped_ads: Vec<CleanedElementDto>,
    has_countdown_timer: bool,
    countdown_seconds: Option<u64>,
    countdown_source: String,
    countdown_parse_miss: bool,

    line_context: String,
    ad_depth: u32,
    countdown_depth: u32,
    region_stack: Vec<&'static str>,
    spoiler_depth: u32,
    in_title: bool,
    title_chunks: Vec<String>,
    in_heading: bool,
    heading_chunks: Vec<String>,
    current_heading: String,

    current_anchor: Option<ActiveAnchor>,
    current_button: Option<ActiveButton>,
    current_form: Option<ActiveForm>,
}

impl DomCleanerState {
    fn new(base_url: &str) -> Self {
        Self {
            base_url: base_url.to_string(),
            base_href_applied: false,
            mirror_rows: Vec::new(),
            page_title: String::new(),
            favicon_url: String::new(),
            elements: Vec::new(),
            stripped_ads: Vec::new(),
            has_countdown_timer: false,
            countdown_seconds: None,
            countdown_source: String::new(),
            countdown_parse_miss: false,
            line_context: String::new(),
            ad_depth: 0,
            countdown_depth: 0,
            region_stack: Vec::new(),
            spoiler_depth: 0,
            in_title: false,
            title_chunks: Vec::new(),
            in_heading: false,
            heading_chunks: Vec::new(),
            current_heading: String::new(),
            current_anchor: None,
            current_button: None,
            current_form: None,
        }
    }

    fn effective_region(&self) -> String {
        self.region_stack.last().copied().unwrap_or("").to_string()
    }

    fn walk_element(&mut self, el_ref: scraper::ElementRef<'_>) {
        let el = el_ref.value();
        let tag_lower = el.name().to_lowercase();
        // Skip non-rendered script/style/template/svg content entirely (prevents <svg><title> from overwriting page_title).
        if matches!(tag_lower.as_str(), "script" | "style" | "noscript" | "template" | "svg") {
            return;
        }

        let mut attrs: BTreeMap<String, String> = BTreeMap::new();
        for (k, v) in el.attrs() {
            attrs.insert(k.to_lowercase(), v.to_string());
        }

        let class_attr = attrs.get("class").map(String::as_str).unwrap_or("");
        let classes: Vec<String> = class_attr.split_whitespace().map(str::to_string).collect();
        let element_id = attrs.get("id").cloned().unwrap_or_default();
        let style = attrs.get("style").map(String::as_str).unwrap_or("");

        let is_landmark = matches!(tag_lower.as_str(), "html" | "body" | "main" | "article")
            || attrs.get("role").map(|r| r.eq_ignore_ascii_case("main")).unwrap_or(false)
            || element_id.eq_ignore_ascii_case("main-content");
        let has_layout_ad_mod = classes.iter().any(|c| {
            let cl = c.to_lowercase();
            cl.contains("--ads") || cl.contains("--ad") || cl.contains("has-ads") || cl.contains("with-ads") || cl.contains("layout__main")
        });

        let is_mirror_control = matches!(tag_lower.as_str(), "a" | "button")
            && (attrs.contains_key("data-host") || attrs.contains_key("data-sealed-link"));
        let mut is_ad_element = false;
        let mut reason = String::new();
        if !is_landmark && !has_layout_ad_mod && !is_mirror_control && (is_cosmetic_ad_attribute(class_attr) || is_cosmetic_ad_attribute(&element_id)) {
            is_ad_element = true;
            reason = "cosmetic_selector_match".to_string();
        } else if !is_landmark && is_clickjacking_overlay(style) {
            is_ad_element = true;
            reason = "clickjacking_overlay".to_string();
        }

        if is_ad_element {
            self.ad_depth += 1;
        }

        if self.ad_depth == 0 && matches!(tag_lower.as_str(), "p" | "li" | "tr") {
            let mut text = el_ref.text().flat_map(str::split_whitespace);
            let first = text.next().unwrap_or_default();
            if ["link", "host", "mirror"].iter().any(|word| first.eq_ignore_ascii_case(word)) {
                let label = std::iter::once(first).chain(text).take(512).collect::<Vec<_>>().join(" ");
                if label.contains(':') {
                    let links = el_ref.descendants().filter_map(scraper::ElementRef::wrap)
                        .filter(|node| node.value().name() == "a")
                        .filter_map(|node| node.value().attr("href"))
                        .map(|href| resolve_url(&self.base_url, href)).collect();
                    self.mirror_rows.push(MirrorRow { section: self.current_heading.clone(), text: label, links });
                }
            }
        }

        let cls_joined = classes.join(" ").to_lowercase();
        let id_lower = element_id.to_lowercase();

        let is_countdown_container = classes.iter().any(|c| {
            let cl = c.to_lowercase();
            cl.contains("countdown") || cl.contains("timer")
        }) || id_lower.contains("countdown");

        let region_tag: Option<&'static str> = match tag_lower.as_str() {
            "aside" => Some("aside"),
            "nav" => Some("nav"),
            "header" => Some("header"),
            "footer" => Some("footer"),
            "main" => Some("main"),
            "article" => Some("article"),
            _ if !matches!(tag_lower.as_str(), "body" | "html") => {
                let has_chrome_class = classes.iter().any(|raw_c| {
                    let c = raw_c.to_lowercase();
                    matches!(
                        c.as_str(),
                        "sidebar" | "left-sidebar" | "right-sidebar" | "widget-area"
                            | "site-footer" | "site-header" | "related-posts" | "comments-area"
                            | "comment-list" | "message-user" | "message-userdetails"
                            | "message-cell--user" | "author-box" | "post-author" | "message-signature"
                    ) || (c.contains("sidebar")
                        && !["no-sidebar", "has-sidebar", "with-sidebar", "without-sidebar", "sidebar-open", "sidebar-collapsed", "layout-"]
                            .iter()
                            .any(|neg| c.contains(neg)))
                });
                let has_chrome_id = ["widget-area", "site-footer", "site-header", "related-posts", "comments-area"]
                    .iter()
                    .any(|tok| id_lower.contains(tok))
                    || (id_lower.contains("sidebar")
                        && !["no-sidebar", "has-sidebar", "with-sidebar", "without-sidebar"]
                            .iter()
                            .any(|neg| id_lower.contains(neg)));
                if has_chrome_class || has_chrome_id {
                    Some("aside")
                } else if ["entry-content", "post-content", "article-content"]
                    .iter()
                    .any(|tok| cls_joined.contains(tok) || id_lower.contains(tok))
                {
                    Some("article")
                } else {
                    None
                }
            }
            _ => None,
        };
        if let Some(rt) = region_tag {
            self.region_stack.push(rt);
        }

        let is_spoiler = tag_lower == "details" || cls_joined.contains("su-spoiler");
        if is_spoiler {
            self.spoiler_depth += 1;
        }

        let is_heading_tag = matches!(
            tag_lower.as_str(),
            "h1" | "h2" | "h3" | "h4" | "h5" | "h6" | "summary"
        ) || cls_joined.contains("su-spoiler-title");
        if is_heading_tag {
            self.in_heading = true;
            self.heading_chunks.clear();
        }

        if is_countdown_container {
            self.has_countdown_timer = true;
            self.countdown_depth += 1;
            if self.countdown_seconds.is_none() {
                for attr_name in ["data-seconds", "data-timer", "data-countdown", "data-wait"] {
                    if let Some(raw_val) = attrs.get(attr_name) {
                        let trimmed = raw_val.trim();
                        if !trimmed.is_empty() && trimmed.chars().all(|c| c.is_ascii_digit()) {
                            if let Ok(val) = trimmed.parse::<u64>() {
                                if val > 0 {
                                    self.countdown_seconds = Some(val);
                                    self.countdown_source = format!("attribute:{attr_name}");
                                    break;
                                }
                            }
                        }
                    }
                }
            }
        }

        let mut started_title = false;
        let mut started_form = false;
        let mut started_anchor = false;
        let mut started_button = false;

        match tag_lower.as_str() {
            "title" => {
                if self.page_title.is_empty() {
                    self.in_title = true;
                    self.title_chunks.clear();
                    started_title = true;
                }
            }
            "base" => {
                if !self.base_href_applied {
                    let href = attrs.get("href").map(|s| s.trim()).unwrap_or("");
                    if !href.is_empty() {
                        self.base_url = resolve_url(&self.base_url, href);
                        self.base_href_applied = true;
                    }
                }
            }
            "link" => {
                let rel = attrs.get("rel").map(|s| s.to_lowercase()).unwrap_or_default();
                if rel.contains("icon") {
                    let href = attrs.get("href").map(|s| s.trim()).unwrap_or("");
                    if !href.is_empty() {
                        self.favicon_url = resolve_url(&self.base_url, href);
                    }
                }
            }
            "form" => {
                let raw_action = attrs.get("action").map(String::as_str).unwrap_or("");
                let action_url = resolve_url(&self.base_url, raw_action);
                let method = attrs
                    .get("method")
                    .map(|s| s.to_uppercase())
                    .unwrap_or_else(|| "GET".to_string());
                let form_reason = if !reason.is_empty() {
                    reason.clone()
                } else if self.ad_depth > 0 {
                    "ad_container_child".to_string()
                } else {
                    String::new()
                };
                self.current_form = Some(ActiveForm {
                    action: action_url,
                    method,
                    id: element_id.clone(),
                    classes: classes.clone(),
                    attrs: attrs.clone(),
                    inputs: BTreeMap::new(),
                    text_chunks: Vec::new(),
                    is_ad: self.ad_depth > 0,
                    reason: form_reason,
                    context_hint: self.line_context.clone(),
                    dom_region: self.effective_region(),
                    section_heading: self.current_heading.clone(),
                    spoiler_depth: self.spoiler_depth,
                });
                started_form = true;
            }
            "input" => {
                if let Some(name) = attrs.get("name") {
                    if !name.is_empty() {
                        let val = attrs.get("value").cloned().unwrap_or_default();
                        if let Some(ref mut form) = self.current_form {
                            form.inputs.insert(name.clone(), val);
                        }
                    }
                }
            }
            "a" => {
                let mut raw_href = attrs.get("href").map(|s| s.trim().to_string()).unwrap_or_default();
                let mut anchor_method = "GET".to_string();
                if is_void_href(&raw_href) {
                    for candidate_attr in DATA_URL_ATTRS {
                        if let Some(val) = attrs.get(*candidate_attr) {
                            let v = val.trim();
                            let vl = v.to_lowercase();
                            if !v.is_empty() && !vl.starts_with("javascript:") && !vl.starts_with('#') {
                                raw_href = v.to_string();
                                if *candidate_attr == "hx-post" {
                                    anchor_method = "POST".to_string();
                                }
                                break;
                            }
                        }
                    }
                }
                if is_void_href(&raw_href) {
                    for fallback_attr in ["title", "onclick"] {
                        if let Some(val) = attrs.get(fallback_attr) {
                            if let Some(extracted) = extract_embedded_http_url(val) {
                                raw_href = extracted;
                                break;
                            }
                        }
                    }
                }
                let target_url = if !self.base_url.is_empty() && !raw_href.is_empty() {
                    resolve_url(&self.base_url, &raw_href)
                } else {
                    raw_href.clone()
                };
                let ad_dom = is_ad_domain(&target_url);
                let a_reason = if !reason.is_empty() {
                    reason.clone()
                } else if ad_dom {
                    "ad_network_domain".to_string()
                } else if self.ad_depth > 0 {
                    "ad_container_child".to_string()
                } else {
                    String::new()
                };
                self.current_anchor = Some(ActiveAnchor {
                    href: target_url,
                    raw_href,
                    method: anchor_method,
                    id: element_id.clone(),
                    classes: classes.clone(),
                    attrs: attrs.clone(),
                    text_chunks: Vec::new(),
                    is_ad: self.ad_depth > 0 || ad_dom,
                    reason: a_reason,
                    context_hint: self.line_context.clone(),
                    dom_region: self.effective_region(),
                    section_heading: self.current_heading.clone(),
                    spoiler_depth: self.spoiler_depth,
                });
                started_anchor = true;
            }
            "button" => {
                let formaction = attrs.get("formaction").map(String::as_str).unwrap_or("");
                let data_link_key = attrs.get("data-link-key").map(String::as_str).unwrap_or("");
                let data_post_id = attrs.get("data-post-id").map(String::as_str).unwrap_or("");
                let data_shortcode_id = attrs.get("data-shortcode-id").map(String::as_str).unwrap_or("");

                let mut form_inputs: BTreeMap<String, String> = BTreeMap::new();
                let mut method = "GET".to_string();
                let mut target_url = String::new();

                if !data_link_key.is_empty() && !data_post_id.is_empty() {
                    target_url = resolve_url(&self.base_url, "/processing/");
                    method = "POST".to_string();
                    form_inputs.insert("ryuu_sl_action".into(), "process".into());
                    form_inputs.insert("post_id".into(), data_post_id.into());
                    form_inputs.insert("shortcode_id".into(), data_shortcode_id.into());
                    form_inputs.insert("link_key".into(), data_link_key.into());
                } else if !formaction.is_empty() {
                    target_url = resolve_url(&self.base_url, formaction);
                } else if let Some(ref form) = self.current_form {
                    target_url = form.action.clone();
                    method = form.method.clone();
                } else {
                    for candidate_attr in DATA_URL_ATTRS {
                        if let Some(val) = attrs.get(*candidate_attr) {
                            let v = val.trim();
                            let vl = v.to_lowercase();
                            if !v.is_empty() && !vl.starts_with("javascript:") && !vl.starts_with('#') {
                                target_url = resolve_url(&self.base_url, v);
                                if *candidate_attr == "hx-post" {
                                    method = "POST".to_string();
                                }
                                break;
                            }
                        }
                    }
                }

                let b_reason = if !reason.is_empty() {
                    reason.clone()
                } else if self.ad_depth > 0 {
                    "ad_container_child".to_string()
                } else {
                    String::new()
                };
                self.current_button = Some(ActiveButton {
                    target_url,
                    method,
                    form_inputs,
                    id: element_id.clone(),
                    classes: classes.clone(),
                    attrs: attrs.clone(),
                    text_chunks: Vec::new(),
                    is_ad: self.ad_depth > 0,
                    reason: b_reason,
                    context_hint: self.line_context.clone(),
                    dom_region: self.effective_region(),
                    section_heading: self.current_heading.clone(),
                    spoiler_depth: self.spoiler_depth,
                    is_synthetic: false,
                });
                started_button = true;
            }
            "img" => {
                let alt_text = attrs
                    .get("alt")
                    .filter(|s| !s.trim().is_empty())
                    .or_else(|| attrs.get("title").filter(|s| !s.trim().is_empty()))
                    .map(|s| s.trim().to_string())
                    .unwrap_or_default();
                if !alt_text.is_empty() {
                    if let Some(ref mut a) = self.current_anchor {
                        a.text_chunks.push(alt_text.clone());
                    }
                    if let Some(ref mut b) = self.current_button {
                        b.text_chunks.push(alt_text.clone());
                    }
                    if let Some(ref mut f) = self.current_form {
                        f.text_chunks.push(alt_text.clone());
                    }
                }
                if self.ad_depth == 0 {
                    let raw_src = attrs
                        .get("src")
                        .filter(|s| !s.trim().is_empty())
                        .or_else(|| attrs.get("data-src"))
                        .map(|s| s.trim())
                        .unwrap_or("");
                    let resolved_src = if !self.base_url.is_empty() && !raw_src.is_empty() {
                        resolve_url(&self.base_url, raw_src)
                    } else {
                        raw_src.to_string()
                    };
                    if is_content_media_img(&resolved_src, &attrs, &classes, &element_id) {
                        let dup_anchor = self
                            .current_anchor
                            .as_ref()
                            .map(|a| a.href == resolved_src)
                            .unwrap_or(false);
                        if !dup_anchor {
                            let label = if !alt_text.is_empty() {
                                alt_text
                            } else {
                                media_leaf_name(&resolved_src, "Embedded image")
                            };
                            self.elements.push(CleanedElementDto {
                                tag: "a".to_string(),
                                text: label,
                                target_url: resolved_src,
                                method: "GET".to_string(),
                                form_inputs: BTreeMap::new(),
                                element_id: element_id.clone(),
                                element_classes: classes.clone(),
                                attributes: attrs.clone(),
                                is_ad: false,
                                filter_reason: String::new(),
                                context_hint: self.line_context.clone(),
                                dom_region: self.effective_region(),
                                section_heading: self.current_heading.clone(),
                                spoiler_depth: self.spoiler_depth,
                                is_image: true,
                            });
                        }
                    }
                }
            }
            "video" | "audio" | "source" => {
                if self.ad_depth == 0 {
                    let raw_src = attrs
                        .get("src")
                        .filter(|s| !s.trim().is_empty())
                        .or_else(|| attrs.get("data-src"))
                        .map(|s| s.trim())
                        .unwrap_or("");
                    let resolved_src = if !self.base_url.is_empty() && !raw_src.is_empty() {
                        resolve_url(&self.base_url, raw_src)
                    } else {
                        raw_src.to_string()
                    };
                    if let Ok(parsed_src) = url::Url::parse(&resolved_src) {
                        if matches!(parsed_src.scheme(), "http" | "https")
                            && parsed_src.host_str().is_some()
                            && !is_ad_domain(&resolved_src)
                        {
                            let default_label = if tag_lower == "audio" {
                                "Embedded audio"
                            } else {
                                "Embedded video"
                            };
                            self.elements.push(CleanedElementDto {
                                tag: "a".to_string(),
                                text: media_leaf_name(&resolved_src, default_label),
                                target_url: resolved_src,
                                method: "GET".to_string(),
                                form_inputs: BTreeMap::new(),
                                element_id: element_id.clone(),
                                element_classes: classes.clone(),
                                attributes: attrs.clone(),
                                is_ad: false,
                                filter_reason: String::new(),
                                context_hint: self.line_context.clone(),
                                dom_region: String::new(),
                                section_heading: String::new(),
                                spoiler_depth: 0,
                                is_image: false,
                            });
                        }
                    }
                }
            }
            _ => {
                if matches!(
                    tag_lower.as_str(),
                    "br" | "p" | "tr" | "div" | "li" | "hr" | "section" | "article"
                        | "h1" | "h2" | "h3" | "h4" | "h5" | "h6"
                ) {
                    self.line_context.clear();
                }
                if self.current_anchor.is_none()
                    && self.current_button.is_none()
                    && is_clickable_non_button(&tag_lower, &attrs)
                    && !has_interactive_descendant(el_ref)
                {
                    let mut target_url = String::new();
                    let mut method = "GET".to_string();
                    for candidate_attr in DATA_URL_ATTRS {
                        if let Some(val) = attrs.get(*candidate_attr) {
                            let v = val.trim();
                            let vl = v.to_lowercase();
                            if !v.is_empty() && !vl.starts_with("javascript:") && !vl.starts_with('#') {
                                target_url = resolve_url(&self.base_url, v);
                                if *candidate_attr == "hx-post" {
                                    method = "POST".to_string();
                                }
                                break;
                            }
                        }
                    }
                    let b_reason = if !reason.is_empty() {
                        reason.clone()
                    } else if self.ad_depth > 0 {
                        "ad_container_child".to_string()
                    } else {
                        String::new()
                    };
                    self.current_button = Some(ActiveButton {
                        target_url,
                        method,
                        form_inputs: BTreeMap::new(),
                        id: element_id.clone(),
                        classes: classes.clone(),
                        attrs: attrs.clone(),
                        text_chunks: Vec::new(),
                        is_ad: self.ad_depth > 0,
                        reason: b_reason,
                        context_hint: self.line_context.clone(),
                        dom_region: self.effective_region(),
                        section_heading: self.current_heading.clone(),
                        spoiler_depth: self.spoiler_depth,
                        is_synthetic: true,
                    });
                    started_button = true;
                }
            }
        }

        // O(N) MDR sibling-tree card mining (Track #9):
        // Outside chrome/ad regions, if >= 2 direct children share an identical card structure
        // (e.g. div[div,div] or tr[td,td]) and pair a non-interactive label with an interactive
        // control, scope that card's label into `current_heading` for its descendants.
        let mut sig_counts: HashMap<(String, Vec<String>), usize> = HashMap::new();
        let allow_card_mining = self.ad_depth == 0
            && !matches!(
                self.effective_region().as_str(),
                "aside" | "nav" | "header" | "footer"
            );
        if allow_card_mining {
            for child in el_ref.children() {
                if let Some(child_el) = scraper::ElementRef::wrap(child) {
                    if let Some(sig) = card_child_sig(child_el) {
                        *sig_counts.entry(sig).or_insert(0) += 1;
                    }
                }
            }
        }

        // Recurse into children
        for child in el_ref.children() {
            match child.value() {
                Node::Text(text_node) => {
                    self.handle_text(text_node.text.as_ref());
                }
                Node::Element(_) => {
                    if let Some(child_el) = scraper::ElementRef::wrap(child) {
                        let card_label = if allow_card_mining {
                            card_child_sig(child_el)
                                .and_then(|sig| {
                                    if sig_counts.get(&sig).copied().unwrap_or(0) >= 2 {
                                        extract_card_label(child_el)
                                    } else {
                                        None
                                    }
                                })
                        } else {
                            None
                        };
                        if let Some(lbl) = card_label {
                            let prev_heading = std::mem::replace(&mut self.current_heading, lbl);
                            self.walk_element(child_el);
                            self.current_heading = prev_heading;
                        } else {
                            self.walk_element(child_el);
                        }
                    }
                }
                _ => {}
            }
        }

        // Exit element: pop scopes and finalize interactive elements
        if started_title {
            self.in_title = false;
            self.page_title = self.title_chunks.join(" ").trim().to_string();
        }

        if is_ad_element {
            self.ad_depth = self.ad_depth.saturating_sub(1);
        }
        if is_countdown_container {
            self.countdown_depth = self.countdown_depth.saturating_sub(1);
            if self.countdown_depth == 0 && self.countdown_seconds.is_none() {
                self.countdown_parse_miss = true;
            }
        }
        if region_tag.is_some() {
            self.region_stack.pop();
        }
        if is_spoiler {
            self.spoiler_depth = self.spoiler_depth.saturating_sub(1);
        }
        if is_heading_tag {
            self.in_heading = false;
            let heading_text: String = self
                .heading_chunks
                .join(" ")
                .trim()
                .chars()
                .take(160)
                .collect();
            let h_region = self.effective_region();
            let h_low = heading_text.to_ascii_lowercase();
            let is_author_meta = matches!(h_region.as_str(), "aside" | "nav" | "header" | "footer")
                || ["usertitle", "userbanner", "message-name", "author", "signature", "badge", "breadcrumb"]
                    .iter()
                    .any(|tok| cls_joined.contains(tok))
                || matches!(
                    h_low.as_str(),
                    "moderator" | "administrator" | "admin" | "staff" | "staff member"
                    | "member" | "well-known member" | "new member" | "active member"
                    | "vip" | "donator" | "guest" | "author" | "banned" | "original poster"
                );
            if !heading_text.is_empty() && !is_author_meta {
                self.current_heading = heading_text;
            }
            self.heading_chunks.clear();
        }

        if started_anchor {
            if let Some(data) = self.current_anchor.take() {
                let mut full_text = data.text_chunks.join(" ").trim().to_string();
                if full_text.is_empty() {
                    full_text = data
                        .attrs
                        .get("aria-label")
                        .or_else(|| data.attrs.get("title"))
                        .map(|s| s.trim().to_string())
                        .unwrap_or_default();
                }
                let is_void = is_void_href(&data.raw_href);
                let ad_dom = is_ad_domain(&data.href);
                let is_ad = data.is_ad || ad_dom;
                let reason = if !data.reason.is_empty() {
                    data.reason
                } else if ad_dom {
                    "ad_network_domain".to_string()
                } else {
                    String::new()
                };
                let is_interactive_mirror = is_void
                    && is_interactive_void_anchor(
                        &full_text,
                        &data.attrs,
                        &data.id,
                        &data.classes,
                        &data.dom_region,
                        &data.raw_href,
                    );
                // A void/JS placeholder ("javascript:void(0)", "#") is not a destination URL;
                // clearing target_url lets scorer, ranker, and browser follower treat it as a JS button.
                let target_url = if is_void && is_interactive_mirror {
                    String::new()
                } else {
                    data.href
                };
                let elem = CleanedElementDto {
                    tag: "a".to_string(),
                    text: full_text,
                    target_url,
                    method: data.method,
                    form_inputs: BTreeMap::new(),
                    element_id: data.id,
                    element_classes: data.classes,
                    attributes: data.attrs,
                    is_ad,
                    filter_reason: reason,
                    context_hint: data.context_hint,
                    dom_region: data.dom_region,
                    section_heading: data.section_heading,
                    spoiler_depth: data.spoiler_depth,
                    is_image: false,
                };
                if is_ad {
                    self.stripped_ads.push(elem);
                } else if !is_void || is_interactive_mirror {
                    self.elements.push(elem);
                }
            }
        }

        if started_button {
            if let Some(data) = self.current_button.take() {
                let mut full_text = data.text_chunks.join(" ").trim().to_string();
                if full_text.is_empty() {
                    full_text = data
                        .attrs
                        .get("aria-label")
                        .or_else(|| data.attrs.get("title"))
                        .map(|s| s.trim().to_string())
                        .unwrap_or_default();
                }
                let mut target_url = data.target_url;
                let mut form_inputs = data.form_inputs;
                let mut method = data.method;
                if let Some(ref form) = self.current_form {
                    for (k, v) in &form.inputs {
                        form_inputs.insert(k.clone(), v.clone());
                    }
                    method = form.method.clone();
                    if target_url.is_empty() {
                        target_url = form.action.clone();
                    }
                }
                let ad_dom = is_ad_domain(&target_url);
                let is_ad = data.is_ad || ad_dom;
                let reason = if !data.reason.is_empty() {
                    data.reason
                } else if ad_dom {
                    "ad_network_domain".to_string()
                } else {
                    String::new()
                };
                let elem = CleanedElementDto {
                    tag: "button".to_string(),
                    text: full_text,
                    target_url,
                    method,
                    form_inputs,
                    element_id: data.id,
                    element_classes: data.classes,
                    attributes: data.attrs,
                    is_ad,
                    filter_reason: reason,
                    context_hint: data.context_hint,
                    dom_region: data.dom_region,
                    section_heading: data.section_heading,
                    spoiler_depth: data.spoiler_depth,
                    is_image: false,
                };
                if data.is_synthetic && (elem.text.is_empty() || elem.text.chars().count() > 120) {
                    // Discard empty or paragraph-length synthetic clickable containers
                } else if is_ad {
                    self.stripped_ads.push(elem);
                } else {
                    self.elements.push(elem);
                }
            }
        }

        if started_form {
            if let Some(data) = self.current_form.take() {
                let mut full_text = data.text_chunks.join(" ").trim().to_string();
                if full_text.is_empty() {
                    full_text = data
                        .attrs
                        .get("aria-label")
                        .or_else(|| data.attrs.get("title"))
                        .map(|s| s.trim().to_string())
                        .unwrap_or_default();
                }
                let target_url = data.action;
                let ad_dom = is_ad_domain(&target_url);
                let is_ad = data.is_ad || ad_dom;
                let reason = if !data.reason.is_empty() {
                    data.reason
                } else if ad_dom {
                    "ad_network_domain".to_string()
                } else {
                    String::new()
                };
                let button_already_extracted = self
                    .elements
                    .iter()
                    .any(|e| e.tag == "button" && e.target_url == target_url);
                let elem = CleanedElementDto {
                    tag: "form".to_string(),
                    text: full_text,
                    target_url,
                    method: data.method,
                    form_inputs: data.inputs,
                    element_id: data.id,
                    element_classes: data.classes,
                    attributes: data.attrs,
                    is_ad,
                    filter_reason: reason,
                    context_hint: data.context_hint,
                    dom_region: data.dom_region,
                    section_heading: data.section_heading,
                    spoiler_depth: data.spoiler_depth,
                    is_image: false,
                };
                if is_ad {
                    self.stripped_ads.push(elem);
                } else if !button_already_extracted {
                    self.elements.push(elem);
                }
            }
        }
    }

    fn handle_text(&mut self, data: &str) {
        let text = data.trim();
        if text.is_empty() {
            return;
        }
        if self.in_title {
            self.title_chunks.push(text.to_string());
            return;
        }
        if self.in_heading {
            self.heading_chunks.push(text.to_string());
        }

        if let Some(secs) = find_countdown_seconds_in_text(text) {
            self.has_countdown_timer = true;
            self.countdown_seconds = Some(secs);
            if self.countdown_source.is_empty() {
                self.countdown_source = "text".to_string();
            }
        } else if self.countdown_depth > 0 && self.countdown_seconds.is_none() {
            if let Some(secs) = find_bare_countdown_number(text) {
                self.countdown_seconds = Some(secs);
                self.countdown_source = "container_text".to_string();
            }
        }

        if self.current_anchor.is_none() && self.current_button.is_none() && self.current_form.is_none() {
            if let Some(fname) = extract_context_filename(text) {
                self.line_context = fname;
            } else if self.line_context.is_empty() {
                self.line_context = text.chars().take(120).collect();
            }
        }

        if let Some(ref mut a) = self.current_anchor {
            a.text_chunks.push(text.to_string());
        }
        if let Some(ref mut b) = self.current_button {
            b.text_chunks.push(text.to_string());
        }
        if let Some(ref mut f) = self.current_form {
            f.text_chunks.push(text.to_string());
        }
    }
}

pub fn clean_dom(html: &str, base_url: &str) -> DomCleanResponse {
    let document = Html::parse_document(html);
    let mut state = DomCleanerState::new(base_url);
    state.walk_element(document.root_element());
    if state.has_countdown_timer && state.countdown_seconds.is_none() {
        state.countdown_parse_miss = true;
    }
    DomCleanResponse {
        mirror_rows: state.mirror_rows,
        page_title: state.page_title,
        favicon_url: state.favicon_url,
        elements: state.elements,
        stripped_ads: state.stripped_ads,
        has_countdown_timer: state.has_countdown_timer,
        countdown_seconds: state.countdown_seconds,
        countdown_source: state.countdown_source,
        countdown_parse_miss: state.countdown_parse_miss,
    }
}

// ---------------------------------------------------------------------------
// Element Scorer implementation (ports engine/element_scorer.py)
// ---------------------------------------------------------------------------

pub(crate) fn extract_host(url_str: &str) -> String {
    if url_str.is_empty() {
        return String::new();
    }
    let Ok(parsed) = url::Url::parse(url_str) else {
        return String::new();
    };
    let Some(host) = parsed.host_str() else {
        return String::new();
    };
    let h = host.to_lowercase();
    h.strip_prefix("www.").unwrap_or(&h).to_string()
}

pub fn is_storage_host(host: &str) -> bool {
    !host.is_empty()
        && KNOWN_STORAGE_HOSTS
            .iter()
            .any(|sh| host == *sh || host.ends_with(&format!(".{sh}")))
}

pub(crate) fn is_shortlink_host(host: &str) -> bool {
    !host.is_empty()
        && KNOWN_SHORTLINK_DOMAINS
            .iter()
            .any(|sld| host == *sld || host.ends_with(&format!(".{sld}")))
}

fn is_word_char(b: u8) -> bool {
    b.is_ascii_alphanumeric() || b == b'_'
}

fn contains_word_phrase(haystack_lower: &str, phrase: &str) -> bool {
    let h_bytes = haystack_lower.as_bytes();
    let mut start = 0;
    while let Some(rel) = haystack_lower[start..].find(phrase) {
        let idx = start + rel;
        let end = idx + phrase.len();
        let left_ok = idx == 0 || !is_word_char(h_bytes[idx - 1]);
        let right_ok = end == h_bytes.len() || !is_word_char(h_bytes[end]);
        if left_ok && right_ok {
            return true;
        }
        start = idx + 1;
    }
    false
}

pub(crate) fn detect_brand_domain(text_lower: &str) -> Option<&'static str> {
    for &(brand, domain) in STORAGE_BRAND_DOMAINS {
        if contains_word_phrase(text_lower, brand) {
            return Some(domain);
        }
    }
    None
}

pub(crate) fn is_share_link(url_str: &str) -> bool {
    let mut s = url_str.trim().to_lowercase();
    for prefix in ["https://", "http://"] {
        if let Some(rest) = s.strip_prefix(prefix) {
            s = rest.to_string();
            break;
        }
    }
    if let Some(rest) = s.strip_prefix("www.") {
        s = rest.to_string();
    }
    SHARE_LINK_PREFIXES.iter().any(|p| s.starts_with(p))
}

fn is_ui_chrome_button(raw_text: &str) -> bool {
    let lower = raw_text.trim().to_lowercase();
    if lower.is_empty() {
        return false;
    }
    if UI_CHROME_BUTTON_EXACT.contains(&lower.as_str()) {
        return true;
    }
    // log\s*in / sign\s*(in|up)
    let compact: String = lower.split_whitespace().collect();
    if matches!(compact.as_str(), "login" | "signin" | "signup") {
        return true;
    }
    // \d+\s+more\s+repl(y|ies)
    let parts: Vec<&str> = lower.split_whitespace().collect();
    if parts.len() == 3
        && parts[0].chars().all(|c| c.is_ascii_digit())
        && parts[1] == "more"
        && matches!(parts[2], "reply" | "replies")
    {
        return true;
    }
    false
}

fn is_social_follow(raw_text: &str) -> bool {
    let lower = raw_text.to_lowercase();
    if SOCIAL_FOLLOW_WORDS.iter().any(|w| contains_word_phrase(&lower, w)) {
        return true;
    }
    // Multi-word phrases: follow us, join our, join us, support us, share on
    let normalized = lower.split_whitespace().collect::<Vec<_>>().join(" ");
    ["follow us", "join our", "join us", "support us", "share on"]
        .iter()
        .any(|p| contains_word_phrase(&normalized, p))
}

const CAPTCHA_FORM_INPUT_KEYS: &[&str] = &[
    "cutcaptcha-response",
    "g-recaptcha-response",
    "h-captcha-response",
    "cf-turnstile-response",
    "pow_data",
    "pow_nonce",
    "pow_id",
    "pow_elapsed",
    "pow_pauses",
    "pow_x",
    "captcha",
    "captcha_response",
];

const SECURITY_CHECK_TEXT_PHRASES: &[&str] = &[
    "security check",
    "confirm you're not a robot",
    "confirm you\u{2019}re not a robot",
    "i am not a robot",
    "not a robot",
    "are you a robot",
    "verify you are human",
    "prove your humanity",
    "human verification",
    "complete the captcha",
];

pub(crate) fn is_captcha_form_data(tag: &str, method: &str, form_inputs: &BTreeMap<String, String>, text: &str) -> bool {
    let is_form = tag.eq_ignore_ascii_case("form") || method.eq_ignore_ascii_case("POST");
    if !is_form {
        return false;
    }
    if form_inputs.keys().any(|k| {
        let kl = k.to_lowercase();
        CAPTCHA_FORM_INPUT_KEYS.iter().any(|c| kl == *c)
    }) {
        return true;
    }
    let tl = text.to_lowercase();
    SECURITY_CHECK_TEXT_PHRASES.iter().any(|p| tl.contains(p))
}

pub(crate) fn is_mirror_cta_label(text: &str) -> bool {
    let trimmed = text.trim();
    if trimmed.is_empty() || trimmed.len() > 100 {
        return false;
    }
    let lower = trimmed.to_lowercase();
    if PREMIUM_UPSELL_PHRASES.iter().any(|p| lower.contains(p))
        || is_social_follow(trimmed)
        || is_ui_chrome_button(trimmed)
    {
        return false;
    }
    let bracket_tags = [
        "[resumable]", "[direct]", "[fast]", "[multi]", "[mirror]",
        "[instant]", "[g-drive]", "[gdrive]", "[high-speed]", "[high speed]",
    ];
    if bracket_tags.iter().any(|t| lower.contains(t)) {
        return true;
    }
    // Numbered download/mirror links: "Link 1", "Mirror 2", "Download Link 1"
    let stripped_dl = lower.strip_prefix("download ").map(str::trim_start).unwrap_or(&lower);
    if let Some(rest) = stripped_dl
        .strip_prefix("link")
        .or_else(|| stripped_dl.strip_prefix("mirror"))
    {
        let r = rest.trim_start().strip_prefix('#').unwrap_or(rest.trim_start());
        if !r.is_empty() && r.len() <= 3 && r.bytes().all(|b| b.is_ascii_digit()) {
            return true;
        }
    }
    let bytes = lower.as_bytes();
    let is_sep = |b: u8| !b.is_ascii_alphanumeric();
    let brands = [
        "filepress", "v-cloud", "vcloud", "v-drive", "vdrive",
        "vegadrive", "filebee", "gdtot", "hubcloud", "gdflix", "g-drive",
    ];
    brands.iter().any(|brand| {
        let mut from = 0;
        while let Some(pos) = lower[from..].find(brand) {
            let start = from + pos;
            let end = start + brand.len();
            let left_ok = start == 0 || is_sep(bytes[start - 1]);
            let right_ok = end == bytes.len() || is_sep(bytes[end]);
            if left_ok && right_ok {
                return true;
            }
            from = start + 1;
        }
        false
    })
}

pub(crate) fn find_size_hint(text: &str) -> Option<String> {
    let chars: Vec<(usize, char)> = text.char_indices().collect();
    let len = chars.len();
    let is_wc = |c: char| c.is_alphanumeric() || c == '_';
    let mut i = 0;
    while i < len {
        if chars[i].1.is_ascii_digit() && (i == 0 || !is_wc(chars[i - 1].1)) {
            let start_b = chars[i].0;
            while i < len && chars[i].1.is_ascii_digit() {
                i += 1;
            }
            if i + 1 < len && (chars[i].1 == '.' || chars[i].1 == ',') && chars[i + 1].1.is_ascii_digit() {
                i += 1;
                while i < len && chars[i].1.is_ascii_digit() {
                    i += 1;
                }
            }
            let mut j = i;
            while j < len && chars[j].1.is_whitespace() {
                j += 1;
            }
            let unit_start = j;
            while j < len && chars[j].1.is_alphabetic() {
                j += 1;
            }
            if j > unit_start && (j == len || !is_wc(chars[j].1)) {
                let u_start_b = chars[unit_start].0;
                let end_b = if j < len { chars[j].0 } else { text.len() };
                let unit_lower = text[u_start_b..end_b].to_lowercase();
                let valid_unit = matches!(
                    unit_lower.as_str(),
                    "kb" | "mb" | "gb" | "tb" | "kib" | "mib" | "gib" | "tib" | "bytes"
                        | "кб" | "мб" | "гб" | "тб" | "киб" | "миб" | "гиб" | "тиб"
                        | "байт" | "байта" | "байтов"
                );
                if valid_unit {
                    return Some(text[start_b..end_b].to_string());
                }
            }
        } else {
            i += 1;
        }
    }
    None
}

fn has_version_token(text: &str) -> bool {
    let bytes = text.as_bytes();
    let len = bytes.len();
    let mut i = 0;
    while i < len {
        let start = i;
        let left_ok = start == 0 || !is_word_char(bytes[start - 1]);
        if left_ok {
            let mut j = start;
            if j < len && matches!(bytes[j], b'v' | b'V') {
                j += 1;
            }
            let d1 = j;
            while j < len && bytes[j].is_ascii_digit() {
                j += 1;
            }
            if j > d1 && j < len && bytes[j] == b'.' {
                j += 1;
                let d2 = j;
                while j < len && bytes[j].is_ascii_digit() {
                    j += 1;
                }
                if j > d2 {
                    while j + 1 < len && bytes[j] == b'.' && bytes[j + 1].is_ascii_digit() {
                        j += 1;
                        while j < len && bytes[j].is_ascii_digit() {
                            j += 1;
                        }
                    }
                    if j == len || !is_word_char(bytes[j]) {
                        return true;
                    }
                }
            }
        }
        i += 1;
    }
    false
}

const FILENAME_HINT_EXTS: &[&str] = &[
    ".zip", ".rar", ".7z", ".tar", ".gz", ".iso", ".bin", ".exe",
    ".dmg", ".mp4", ".mkv", ".mp3", ".flac", ".apk", ".msi",
];

fn find_filename_hint(text: &str) -> Option<String> {
    let bytes = text.as_bytes();
    let len = bytes.len();
    let mut i = 0;
    while i < len {
        if bytes[i].is_ascii_alphanumeric() || matches!(bytes[i], b'_' | b'-' | b'.') {
            let mut start = i;
            while i < len && (bytes[i].is_ascii_alphanumeric() || matches!(bytes[i], b'_' | b'-' | b'.')) {
                i += 1;
            }
            if start > 0
                && bytes[start - 1] == b'%'
                && i >= start + 2
                && bytes[start].is_ascii_hexdigit()
                && bytes[start + 1].is_ascii_hexdigit()
            {
                start += 2;
            }
            if start >= i {
                continue;
            }
            let cand = &text[start..i];
            let lower = cand.to_lowercase();
            for ext in FILENAME_HINT_EXTS {
                if let Some(pos) = lower.find(ext) {
                    let end_pos = pos + ext.len();
                    if pos > 0 && end_pos == lower.len() {
                        return Some(cand[..end_pos].to_string());
                    }
                }
            }
        } else {
            i += 1;
        }
    }
    None
}

fn classify_file_kind(mime: Option<&str>, filename: Option<&str>, source_url: Option<&str>) -> &'static str {
    mossdl_file_types::classify(mime, filename, source_url, false)
}

struct MultiPartMatch {
    base_name: String,
    part_number: u32,
    format_type: &'static str,
    original_name: String,
}

fn detect_multipart(input: &str) -> Option<MultiPartMatch> {
    let filename = input.rsplit(['/', '\\']).next().unwrap_or(input).trim();
    if filename.is_empty() {
        return None;
    }
    let lower = filename.to_lowercase();

    // 1. ^(?P<base>.+?)[._-]part(?P<num>\d+)\.(?P<ext>rar|7z|zip)$
    for ext in [".rar", ".7z", ".zip"] {
        if lower.ends_with(ext) && lower.len() > ext.len() {
            let before_ext = &lower[..lower.len() - ext.len()];
            let digit_start = before_ext
                .rfind(|c: char| !c.is_ascii_digit())
                .map(|i| i + 1)
                .unwrap_or(0);
            let digits = &before_ext[digit_start..];
            if !digits.is_empty() && digit_start >= 5 {
                let maybe_part = &before_ext[digit_start - 4..digit_start];
                let sep = before_ext.as_bytes()[digit_start - 5];
                if maybe_part == "part" && matches!(sep, b'.' | b'_' | b'-') && digit_start - 5 > 0 {
                    if let Ok(num) = digits.parse::<u32>() {
                        return Some(MultiPartMatch {
                            base_name: filename[..digit_start - 5].to_string(),
                            part_number: num,
                            format_type: "part_archive",
                            original_name: filename.to_string(),
                        });
                    }
                }
            }
        }
    }

    // 2. ^(?P<base>.+?)\.(?P<num>\d{3})$
    if let Some(dot) = filename.rfind('.') {
        let tail = &filename[dot + 1..];
        if dot > 0 && tail.len() == 3 && tail.chars().all(|c| c.is_ascii_digit()) {
            if let Ok(num) = tail.parse::<u32>() {
                return Some(MultiPartMatch {
                    base_name: filename[..dot].to_string(),
                    part_number: num,
                    format_type: "split_binary",
                    original_name: filename.to_string(),
                });
            }
        }
        // 3. ^(?P<base>.+?)\.r(?P<num>\d{2,})$
        if dot > 0 && tail.len() >= 3 && matches!(tail.as_bytes()[0], b'r' | b'R')
            && tail[1..].chars().all(|c| c.is_ascii_digit())
        {
            if let Ok(num) = tail[1..].parse::<u32>() {
                return Some(MultiPartMatch {
                    base_name: filename[..dot].to_string(),
                    part_number: num + 2,
                    format_type: "numbered_rar",
                    original_name: filename.to_string(),
                });
            }
        }
        // 4. ^(?P<base>.+?)\.z(?P<num>\d{2,})$
        if dot > 0 && tail.len() >= 3 && matches!(tail.as_bytes()[0], b'z' | b'Z')
            && tail[1..].chars().all(|c| c.is_ascii_digit())
        {
            if let Ok(num) = tail[1..].parse::<u32>() {
                return Some(MultiPartMatch {
                    base_name: filename[..dot].to_string(),
                    part_number: num,
                    format_type: "multipart_zip",
                    original_name: filename.to_string(),
                });
            }
        }
    }
    None
}

fn normalize_package_name(base_name: &str) -> String {
    let mut s = base_name.replace(['\u{2013}', '\u{2014}', '\u{fffd}'], " - ");
    // Strip "-- site.tld --" style watermarks
    while let Some(dd) = s.find("--") {
        let rest = &s[dd + 2..];
        let trimmed = rest.trim_start_matches(['-', '_', ' ']);
        let token_end = trimmed
            .find(|c: char| !c.is_ascii_alphanumeric() && !matches!(c, '.' | '-'))
            .unwrap_or(trimmed.len());
        let token = &trimmed[..token_end];
        let looks_domain = token.contains('.')
            && token
                .rsplit('.')
                .next()
                .map(|tld| tld.len() >= 2 && tld.chars().all(|c| c.is_ascii_alphabetic()))
                .unwrap_or(false);
        if looks_domain {
            let offset_in_s = dd + 2 + (rest.len() - trimmed.len()) + token_end;
            let mut end_idx = offset_in_s;
            let after = &s[end_idx..];
            let after_trim = after.trim_start_matches(['-', '_', ' ']);
            end_idx += after.len() - after_trim.len();
            let start_idx = s[..dd].trim_end_matches(['-', '_', ' ']).len();
            s.replace_range(start_idx..end_idx, " ");
        } else {
            break;
        }
    }
    // Strip bare domain tokens like `site.com`
    let mut kept_tokens: Vec<String> = Vec::new();
    for tok in s.split_whitespace() {
        let lower = tok.to_lowercase();
        let is_site = [".com", ".org", ".site", ".net", ".to", ".cr", ".is", ".ru"]
            .iter()
            .any(|tld| lower.ends_with(tld) && lower.len() > tld.len() + 1);
        if !is_site {
            kept_tokens.push(tok.to_string());
        }
    }
    let joined = kept_tokens.join(" ").replace('_', " ");
    let mut collapsed = String::with_capacity(joined.len());
    let mut dash_run = 0;
    for ch in joined.chars() {
        if ch == '-' {
            dash_run += 1;
        } else {
            if dash_run == 1 {
                collapsed.push('-');
            } else if dash_run >= 2 {
                collapsed.push(' ');
            }
            dash_run = 0;
            collapsed.push(ch);
        }
    }
    if dash_run == 1 {
        collapsed.push('-');
    }
    let final_str = collapsed
        .split_whitespace()
        .collect::<Vec<_>>()
        .join(" ");
    let trimmed = final_str.trim_matches(|c: char| matches!(c, ' ' | '-' | '_'));
    if trimmed.is_empty() {
        base_name.to_string()
    } else {
        trimmed.to_string()
    }
}

pub(crate) fn urldefrag(u: &str) -> &str {
    u.split('#').next().unwrap_or(u)
}

fn qualify_followable(tag: &str, target_url: &str, source_url: &str, method: &str) -> (bool, Option<String>) {
    if tag != "a" {
        return (true, None);
    }
    let raw = target_url.trim();
    if raw.is_empty() {
        return (false, Some("Link has no destination URL".to_string()));
    }
    let Ok(parsed) = url::Url::parse(raw) else {
        return (false, Some("Cannot follow unknown: link".to_string()));
    };
    let scheme = parsed.scheme().to_lowercase();
    if !matches!(scheme.as_str(), "http" | "https") {
        let label = if scheme.is_empty() { "unknown" } else { &scheme };
        return (false, Some(format!("Cannot follow {label}: link")));
    }
    if parsed.host_str().is_none() {
        return (false, Some("Link has no valid host".to_string()));
    }
    if !source_url.is_empty() && method.to_uppercase() != "POST" {
        if urldefrag(source_url).trim_end_matches('/') == urldefrag(raw).trim_end_matches('/') {
            return (false, Some("Links back to the current page".to_string()));
        }
    }
    (true, None)
}

pub(crate) fn sha256_prefix16(seed: &str) -> String {
    let digest = Sha256::digest(seed.as_bytes());
    let mut hex = String::with_capacity(16);
    for b in &digest[..8] {
        use std::fmt::Write;
        let _ = write!(&mut hex, "{b:02x}");
    }
    hex
}

fn normalize_dashes(s: &str) -> String {
    s.replace(
        ['\u{2010}', '\u{2011}', '\u{2012}', '\u{2013}', '\u{2014}', '\u{2015}', '\u{2212}', '\u{fffd}'],
        "-",
    )
}

pub fn score_single_element(elem: &CleanedElementDto, source_url: &str) -> MatrixElementDto {
    let mut host = extract_host(&elem.target_url);
    let parsed_target = if elem.target_url.is_empty() {
        None
    } else {
        url::Url::parse(&elem.target_url).ok()
    };
    let target_path = parsed_target.as_ref().map(|u| u.path().to_string()).unwrap_or_default();
    let target_fragment = parsed_target
        .as_ref()
        .and_then(|u| u.fragment())
        .map(|f| percent_decode(f).trim().to_string())
        .unwrap_or_default();

    let text_lower = elem.text.to_lowercase();
    let combined_text = format!("{} {} {}", elem.text, elem.target_url, elem.context_hint)
        .trim()
        .to_string();

    let source_host = if !source_url.is_empty() { extract_host(source_url) } else { String::new() };
    let is_same_host_get = !source_host.is_empty() && host == source_host && !elem.method.eq_ignore_ascii_case("POST");
    let detected_brand_domain = if elem.method.eq_ignore_ascii_case("POST") && text_lower.trim() == "mega" {
        Some("mega.nz")
    } else if !elem.is_image && !is_same_host_get {
        detect_brand_domain(&text_lower)
    } else {
        None
    };
    if let Some(brand_domain) = detected_brand_domain {
        if host.is_empty() || elem.method.eq_ignore_ascii_case("POST") {
            host = brand_domain.to_string();
        }
    }

    let mut score: i32 = 0;
    let mut filename_hint = if !target_fragment.is_empty() && target_fragment.contains('.') {
        target_fragment.clone()
    } else {
        find_filename_hint(&combined_text).unwrap_or_default()
    };
    let mut size_hint = String::new();

    // 1. Hoster / Direct File / Classified Media Match
    let data_source = elem.attributes.get("data-source").map(String::as_str).unwrap_or("");
    let mut mime_hint: Option<&str> = elem
        .attributes
        .get("content-type")
        .map(|s| s.split(';').next().unwrap_or("").trim())
        .filter(|s| !s.is_empty());
    if mime_hint.is_none() {
        for (cls_name, inferred) in [
            ("live-image", "image/jpeg"),
            ("live-video", "video/mp4"),
            ("live-audio", "audio/mpeg"),
        ] {
            if elem.element_classes.iter().any(|c| c == cls_name) {
                mime_hint = Some(inferred);
                break;
            }
        }
    }

    let path_lower = target_path.to_lowercase();
    let frag_lower = target_fragment.to_lowercase();
    let query_lower = parsed_target
        .as_ref()
        .and_then(|u| u.query())
        .map(|q| q.to_lowercase())
        .unwrap_or_default();
    let query_has_direct_ext = DIRECT_FILE_EXTENSIONS.iter().any(|ext| query_lower.contains(ext));
    let is_html_page_url = HTML_PAGE_EXTS.iter().any(|ext| path_lower.ends_with(ext)) && !query_has_direct_ext;
    let is_git_repo_host = matches!(host.as_str(), "github.com" | "gitlab.com");
    let path_segments = path_lower.split('/').filter(|s| !s.is_empty()).count();
    let is_git_non_download = is_git_repo_host
        && (elem.method.eq_ignore_ascii_case("POST")
            || GIT_NON_DOWNLOAD_SEGMENTS.iter().any(|seg| path_lower.contains(seg))
            || (!GIT_DOWNLOAD_SEGMENTS.iter().any(|seg| path_lower.contains(seg)) && path_segments <= 2));
    let is_google_form = host == "docs.google.com" && path_lower.contains("/forms/");
    let is_direct_api_download = (path_lower.contains("/api/v1/mods/") && path_lower.ends_with("/download"))
        || (path_lower.contains("/files/") && path_lower.ends_with("/download"));
    let is_captcha_form = is_captcha_form_data(&elem.tag, &elem.method, &elem.form_inputs, &elem.text);
    let is_non_download_form = is_captcha_form
        || ((elem.method.eq_ignore_ascii_case("POST") || elem.tag == "form")
            && (NON_DOWNLOAD_FORM_PATH_TOKENS.iter().any(|tok| path_lower.contains(tok))
                || NON_DOWNLOAD_FORM_TEXT_PHRASES.iter().any(|p| text_lower.contains(p))
                || elem.form_inputs.keys().any(|k| k.eq_ignore_ascii_case("search_block_form"))
                || elem.form_inputs.get("form_id").map(|v| v.to_lowercase().contains("search")).unwrap_or(false)));
    let form_echoes_source = elem.tag == "form"
        && !source_url.is_empty()
        && urldefrag(source_url) == urldefrag(&elem.target_url)
        && is_non_download_form;
    let is_blob_viewer = path_lower.contains("/blob/");
    let is_resolve_download = path_lower.contains("/resolve/")
        || query_lower.contains("download=true")
        || elem.attributes.contains_key("download");
    let raw_text_trimmed = elem.text.trim().to_lowercase();
    let raw_text_stem = raw_text_trimmed.rsplit_once('.').map(|(s, _)| s).unwrap_or(&raw_text_trimmed);
    let is_repo_doc = REPO_DOC_STEMS.contains(&raw_text_stem);
    let source_path_lower = url::Url::parse(source_url)
        .map(|u| u.path().to_lowercase())
        .unwrap_or_default();
    let src_locale = extract_locale_prefix(&source_path_lower);
    let tgt_locale = extract_locale_prefix(&path_lower);
    let is_cross_locale_same_host = is_same_host_get
        && tgt_locale.is_some()
        && tgt_locale != src_locale;
    let is_locale_switcher = elem.attributes.contains_key("hreflang") || is_cross_locale_same_host;
    let is_premium_upsell = PREMIUM_UPSELL_PHRASES.iter().any(|p| text_lower.contains(p));

    let is_storage = !is_captcha_form
        && !is_premium_upsell
        && ((is_storage_host(&host)
            && !is_git_non_download
            && !is_google_form
            && !is_blob_viewer
            && !is_non_download_form)
            || detected_brand_domain.is_some()
            || is_direct_api_download);
    let is_direct_file = !is_html_page_url
        && !form_echoes_source
        && (DIRECT_FILE_EXTENSIONS
            .iter()
            .any(|ext| path_lower.ends_with(ext) || frag_lower.ends_with(ext))
            || query_has_direct_ext);

    let file_kind = if is_html_page_url || form_echoes_source {
        "other"
    } else {
        classify_file_kind(
            mime_hint,
            if filename_hint.is_empty() { None } else { Some(&filename_hint) },
            if elem.target_url.is_empty() { None } else { Some(&elem.target_url) },
        )
    };
    let is_checksum_sidecar = file_kind == "checksums";
    let is_direct_file = is_direct_file && !is_checksum_sidecar;
    let is_extracted_media = matches!(data_source, "live_dom" | "network_sniff" | "structured_meta")
        && file_kind != "other";

    if ((is_storage && !elem.is_image) || is_direct_file) && !is_checksum_sidecar {
        score += 40;
    }
    if is_resolve_download && !is_blob_viewer && !is_non_download_form {
        score += 20;
    }
    if is_git_non_download || is_blob_viewer || is_repo_doc {
        score -= 35;
    }
    if is_checksum_sidecar {
        score -= 45;
    }
    if is_locale_switcher {
        score -= 45;
    }
    if is_premium_upsell {
        score -= 60;
    }
    if is_non_download_form {
        score -= 50;
    }
    if is_extracted_media {
        score += 80;
    } else if file_kind == "documents" && !elem.target_url.is_empty() {
        score += 30;
    } else if elem.is_image && !elem.target_url.is_empty() {
        score += 20;
    } else if file_kind != "other" && file_kind != "checksums" && !elem.target_url.is_empty() {
        score += if is_direct_file { 35 } else { 70 };
    }

    if filename_hint.is_empty() && file_kind != "other" && !elem.target_url.is_empty() {
        let leaf_clean = target_path
            .rsplit('/')
            .next()
            .map(|s| percent_decode(s).trim().to_string())
            .unwrap_or_default();
        if !leaf_clean.is_empty() && leaf_clean.contains('.') {
            filename_hint = leaf_clean;
        } else {
            let ext = match file_kind {
                "pictures" => ".jpg",
                "video" => ".mp4",
                "audio" | "music" => ".mp3",
                _ => "",
            };
            let base_label: String = elem
                .text
                .trim()
                .chars()
                .filter(|c| c.is_ascii_alphanumeric() || matches!(c, '.' | '_' | ' ' | '-'))
                .take(60)
                .collect::<String>()
                .trim()
                .to_string();
            if !base_label.is_empty() {
                if !ext.is_empty() && !base_label.to_lowercase().ends_with(ext) {
                    filename_hint = format!("{base_label}{ext}");
                } else {
                    filename_hint = base_label;
                }
            } else if !leaf_clean.is_empty() {
                let short_leaf: String = leaf_clean.chars().take(60).collect();
                filename_hint = if !ext.is_empty() {
                    format!("{short_leaf}{ext}")
                } else {
                    short_leaf
                };
            }
        }
    }

    let raw_text = elem.text.trim();
    if elem.tag != "a" && elem.target_url.is_empty() && is_ui_chrome_button(raw_text) {
        score -= 40;
    }
    if raw_text.is_empty() && elem.target_url.is_empty() && elem.form_inputs.is_empty() {
        score -= 20;
    }

    let social_follow = !is_direct_file && is_social_follow(raw_text);
    if social_follow {
        score -= 45;
    }

    // 2. Button / Keyword Anchor (never grant download keyword boosts to page_media images)
    let is_img_elem = elem.is_image || file_kind == "pictures";
    let dom_region_lower = elem.dom_region.to_lowercase();
    let is_self_get = !source_url.is_empty() && urldefrag(source_url) == urldefrag(&elem.target_url);
    let mirror_cta = !is_img_elem
        && !social_follow
        && !is_premium_upsell
        && !is_locale_switcher
        && !is_non_download_form
        && !is_git_non_download
        && !is_blob_viewer
        && !is_repo_doc
        && !is_checksum_sidecar
        && !elem.is_ad
        && !is_ad_domain(&elem.target_url)
        && !is_share_link(&elem.target_url)
        && !matches!(dom_region_lower.as_str(), "nav" | "header" | "footer" | "aside")
        && (elem.target_url.is_empty()
            || (elem.tag == "a" && !elem.target_url.is_empty() && !is_same_host_get))
        && is_mirror_cta_label(raw_text);
    let high_intent = !is_img_elem && (HIGH_INTENT_KEYWORDS.iter().any(|kw| text_lower.contains(kw)) || mirror_cta);
    if detected_brand_domain.is_some() || high_intent {
        score += 25;
    } else if !is_img_elem && SECONDARY_KEYWORDS.iter().any(|kw| text_lower.contains(kw)) {
        score += 10;
    }

    if elem.target_url.is_empty()
        && high_intent
        && !raw_text.is_empty()
        && !social_follow
        && !is_ui_chrome_button(raw_text)
        && !matches!(dom_region_lower.as_str(), "nav" | "header" | "footer" | "aside")
    {
        score += 25;
    } else if elem.tag == "a"
        && !elem.target_url.is_empty()
        && !is_self_get
        && ((high_intent && find_size_hint(raw_text).is_some()) || mirror_cta)
        && !is_img_elem
        && !social_follow
        && !is_premium_upsell
        && !is_locale_switcher
        && !is_non_download_form
        && !is_git_non_download
        && !is_blob_viewer
        && !is_repo_doc
        && !is_checksum_sidecar
        && !elem.is_ad
        && !is_ad_domain(&elem.target_url)
        && !is_share_link(&elem.target_url)
        && matches!(dom_region_lower.as_str(), "main" | "article")
    {
        score += 25;
    }

    let host_parts: Vec<&str> = host.split('.').collect();
    if high_intent && host_parts.len() > 2 && FILE_SERVER_LABELS.contains(&host_parts[0]) {
        score += 25;
    }
    if is_share_link(&elem.target_url) {
        score -= 80;
    }

    // 3. Container & Filename Context (+15 pts)
    let size_match = find_size_hint(&combined_text);
    if let Some(ref sz) = size_match {
        size_hint = sz.clone();
    }
    let fn_match = find_filename_hint(&combined_text);
    if filename_hint.is_empty() {
        if let Some(ref fm) = fn_match {
            filename_hint = fm.clone();
        }
    }
    let has_filename_ctx = fn_match.is_some()
        || (!filename_hint.is_empty()
            && FILENAME_HINT_EXTS
                .iter()
                .any(|ext| filename_hint.to_lowercase().ends_with(ext)));
    let ver_match = has_version_token(&combined_text);
    if size_match.is_some() || has_filename_ctx || ver_match {
        score += 15;
    }

    // Multi-part detection
    let target_leaf = target_path
        .rsplit('/')
        .next()
        .map(percent_decode)
        .unwrap_or_default();
    let candidates = [
        target_fragment.clone(),
        target_leaf,
        normalize_dashes(&elem.text),
        normalize_dashes(&elem.context_hint),
        filename_hint.clone(),
    ];
    let mut best_info: Option<MultiPartMatch> = None;
    for cand in &candidates {
        let c = cand.trim();
        if !c.is_empty() {
            if let Some(det) = detect_multipart(c) {
                if det.base_name.trim_matches(|ch: char| matches!(ch, ' ' | '_' | '-' | '.')).len() > 1 {
                    best_info = Some(det);
                    break;
                } else if best_info.is_none() {
                    best_info = Some(det);
                }
            }
        }
    }
    let (is_multipart, multipart_base, multipart_part, multipart_format) = if let Some(info) = best_info {
        if filename_hint.is_empty() || filename_hint.len() < info.original_name.len() {
            filename_hint = info.original_name;
        }
        (true, info.base_name, info.part_number, info.format_type.to_string())
    } else {
        (false, String::new(), 0, String::new())
    };

    // 4. Penalties
    if elem.is_ad || is_ad_domain(&elem.target_url) {
        score -= 50;
    }
    if !source_url.is_empty() && !elem.target_url.is_empty() && elem.method != "POST" {
        if urldefrag(source_url) == urldefrag(&elem.target_url) {
            score -= 20;
        }
    }

    // 5. Form POST bonus (+15 base, +25 extra for XFileSharing/download forms)
    if elem.method == "POST" && !elem.form_inputs.is_empty() && !is_non_download_form {
        score += 15;
        let form_op = elem.form_inputs.get("op").map(|s| s.to_lowercase()).unwrap_or_default();
        let has_dl_input = matches!(form_op.as_str(), "download1" | "download2" | "download")
            || elem.form_inputs.keys().any(|k| {
                let kl = k.to_lowercase();
                kl == "method_free" || kl == "dl_token"
            });
        if has_dl_input {
            score += 25;
        }
    }

    score = score.clamp(0, 100);
    let category = if score >= 70 {
        "high_utility"
    } else if score >= 40 {
        "candidate"
    } else {
        "secondary"
    }
    .to_string();

    let is_shortlink = is_shortlink_host(&host);
    let seed = format!("{}:{}:{}:{}", elem.tag, elem.method, elem.target_url, elem.text);
    let elem_id = sha256_prefix16(&seed);

    let final_file_kind = if is_html_page_url {
        "other"
    } else {
        classify_file_kind(
            mime_hint,
            if filename_hint.is_empty() { None } else { Some(&filename_hint) },
            if elem.target_url.is_empty() { None } else { Some(&elem.target_url) },
        )
    };
    let is_interactive_js_anchor = elem.tag == "a"
        && elem.target_url.is_empty()
        && (!elem.element_id.is_empty()
            || is_interactive_void_anchor(
                &elem.text,
                &elem.attributes,
                &elem.element_id,
                &elem.element_classes,
                &elem.dom_region,
                elem.attributes.get("href").map(String::as_str).unwrap_or(""),
            ));
    let (followable, unfollowable_reason) = if matches!(final_file_kind, "pictures" | "video" | "audio" | "music")
        && !elem.target_url.is_empty()
    {
        (false, Some("Direct media file".to_string()))
    } else if is_interactive_js_anchor {
        (true, None)
    } else {
        qualify_followable(&elem.tag, &elem.target_url, source_url, &elem.method)
    };

    let fallback_label = if !host.is_empty() {
        host.clone()
    } else if elem.tag != "a" && elem.target_url.is_empty() {
        if !elem.element_id.is_empty() {
            elem.element_id.clone()
        } else if !elem.tag.is_empty() {
            elem.tag.clone()
        } else {
            "Button".to_string()
        }
    } else {
        "Download Link".to_string()
    };

    MatrixElementDto {
        id: elem_id,
        tag: elem.tag.clone(),
        text: if elem.text.is_empty() { fallback_label } else { elem.text.clone() },
        target_url: elem.target_url.clone(),
        host,
        score,
        category,
        is_shortlink,
        method: elem.method.clone(),
        form_data: if elem.form_inputs.is_empty() { None } else { Some(elem.form_inputs.clone()) },
        filename_hint,
        size_hint,
        favicon: String::new(),
        page_title: String::new(),
        is_multipart,
        multipart_base,
        multipart_part,
        multipart_total: 0,
        multipart_format,
        package_name: String::new(),
        file_kind: final_file_kind.to_string(),
        followable,
        unfollowable_reason,
        format_id: None,
        media_extractor: None,
        payload_role: String::new(),
        logical_group_id: String::new(),
        mirror_host: String::new(),
        is_best: false,
        dom_region: elem.dom_region.clone(),
        is_chrome: false,
        element_id: elem.element_id.clone(),
        element_classes: elem.element_classes.clone(),
        dom_order: -1,
        group_path: Vec::new(),
        mirrors: Vec::new(),
        host_terms: None,
    }
}

fn role_to_str(role: PayloadRole) -> &'static str {
    match role {
        PayloadRole::CorePayload => "core_payload",
        PayloadRole::UpdatePatch => "update_patch",
        PayloadRole::SelectiveLanguage => "selective_language",
        PayloadRole::OptionalBonus => "optional_bonus",
        PayloadRole::PageMedia => "page_media",
        PayloadRole::Other => "other",
    }
}

pub fn score_dom(req: &DomScoreRequest) -> DomScoreResponse {
    if !req.apply_structural_ranking {
        let elements = req
            .elements
            .iter()
            .map(|el| score_single_element(el, &req.source_url))
            .collect();
        return DomScoreResponse {
            elements,
            star_dropped: false,
            star_dropped_context: None,
            shadow_diff_context: None,
            page_answerable_prob: None,
            page_state: None,
        };
    }

    // 1. Deduplicate exact duplicate elements (target_url, method, text)
    let mut unique_elements: Vec<&CleanedElementDto> = Vec::with_capacity(req.elements.len());
    let mut seen_exact = HashSet::new();
    for el in &req.elements {
        let key = (
            el.target_url.trim().to_string(),
            el.method.to_uppercase(),
            el.text.trim().to_string(),
            &el.form_inputs,
        );
        if seen_exact.insert(key) {
            unique_elements.push(el);
        }
    }

    let mut results: Vec<MatrixElementDto> = unique_elements
        .iter()
        .map(|el| score_single_element(el, &req.source_url))
        .collect();

    // 2. Guarantee unique element IDs
    let mut seen_ids: HashSet<String> = HashSet::new();
    for item in &mut results {
        if seen_ids.contains(&item.id) {
            let mut suffix = 2u32;
            while seen_ids.contains(&format!("{}-{suffix}", item.id)) {
                suffix += 1;
            }
            item.id = format!("{}-{suffix}", item.id);
        }
        seen_ids.insert(item.id.clone());
    }

    // 3. Multi-part grouping by (host, multipart_base) with len >= 2
    let mut host_base_indices: BTreeMap<(String, String), Vec<usize>> = BTreeMap::new();
    for (idx, item) in results.iter().enumerate() {
        if item.is_multipart && !item.multipart_base.is_empty() {
            host_base_indices
                .entry((item.host.clone(), item.multipart_base.clone()))
                .or_default()
                .push(idx);
        }
    }

    for ((host, base), indices) in host_base_indices {
        if indices.len() >= 2 {
            let max_part = indices.iter().map(|&i| results[i].multipart_part).max().unwrap_or(0);
            let total_parts = (indices.len() as u32).max(max_part);
            let pkg_name = normalize_package_name(&base);
            for i in indices {
                let it = &mut results[i];
                it.multipart_total = total_parts;
                it.package_name = pkg_name.clone();
                it.mirror_host = host.clone();
                it.score = (it.score + 15).min(100);
                if it.score >= 70 {
                    it.category = "high_utility".to_string();
                }
            }
        } else {
            for i in indices {
                let it = &mut results[i];
                it.is_multipart = false;
                it.multipart_base.clear();
                it.multipart_part = 0;
                it.multipart_total = 0;
                it.multipart_format.clear();
                it.package_name.clear();
            }
        }
    }

    // 4. In-process structural ranking via explore_ranker
    let mut star_dropped = false;
    let mut star_dropped_context: Option<Value> = None;
    let mut shadow_diff_context: Option<Value> = None;
    let mut page_answerable_prob: Option<f32> = None;
    let mut page_state: Option<String> = None;
    let mut annotations_logits: HashMap<String, f32> = HashMap::new();

    if !results.is_empty() {
        let rank_inputs: Vec<ExploreElementInput> = unique_elements
            .iter()
            .zip(results.iter())
            .map(|(raw, item)| {
                let parsed_url = url::Url::parse(&item.target_url).ok();
                let url_path_low = parsed_url
                    .as_ref()
                    .map(|u| u.path().to_ascii_lowercase())
                    .unwrap_or_else(|| item.target_url.to_ascii_lowercase());
                let url_frag_low = parsed_url
                    .as_ref()
                    .and_then(|u| u.fragment())
                    .map(|f| f.to_ascii_lowercase())
                    .unwrap_or_default();
                let url_query_low = parsed_url
                    .as_ref()
                    .and_then(|u| u.query())
                    .map(|q| q.to_ascii_lowercase())
                    .unwrap_or_default();
                let url_is_html = HTML_PAGE_EXTS.iter().any(|ext| url_path_low.ends_with(ext))
                    && !DIRECT_FILE_EXTENSIONS.iter().any(|ext| url_query_low.contains(ext));
                let is_gate_form = is_captcha_form_data(&raw.tag, &raw.method, &raw.form_inputs, &raw.text);
                let url_is_direct_file = !is_gate_form
                    && !url_is_html
                    && (DIRECT_FILE_EXTENSIONS.iter().any(|ext| url_path_low.ends_with(ext))
                        || DIRECT_FILE_EXTENSIONS.iter().any(|ext| url_frag_low.ends_with(ext))
                        || DIRECT_FILE_EXTENSIONS.iter().any(|ext| url_query_low.contains(ext)));
                ExploreElementInput {
                    id: item.id.clone(),
                    url: item.target_url.clone(),
                    text: item.text.clone(),
                    host: item.host.clone(),
                    filename_hint: item.filename_hint.clone(),
                    file_kind: item.file_kind.clone(),
                    dom_region: if !raw.dom_region.is_empty() {
                        raw.dom_region.clone()
                    } else {
                        item.dom_region.clone()
                    },
                    section_heading: raw.section_heading.clone(),
                    spoiler_depth: raw.spoiler_depth,
                    is_image: raw.is_image,
                    is_direct_file: url_is_direct_file,
                    is_known_hoster: !is_gate_form && item.score > 0 && is_storage_host(&item.host),
                    size_bytes: None,
                    base_score: item.score as f64,
                    tag: item.tag.clone(),
                    method: item.method.clone(),
                    is_shortlink: item.is_shortlink,
                    size_hint: item.size_hint.clone(),
                    element_classes: raw.element_classes.clone(),
                }
            })
            .collect();

        let rank_req = ExploreRankRequest {
            page_title: req.page_title.clone(),
            source_url: req.source_url.clone(),
            goal_title: req.goal_title.clone(),
            target_os: req.target_os.clone(),
            target_arch: req.target_arch.clone(),
            elements: rank_inputs,
            host_quality: req.host_quality.clone(),
        };
        let ranked = explore_ranker::rank_explore(&rank_req);
        let v2_authoritative = ranked.v2_authoritative;
        let ranker_mode = ranked.ranker_mode.clone();
        page_answerable_prob = ranked.page_answerable_prob;
        page_state = ranked.page_state.clone();
        let annotations: HashMap<String, _> = ranked
            .element_annotations
            .into_iter()
            .map(|a| {
                if let Some(lg) = a.v2_logit {
                    annotations_logits.insert(a.id.clone(), lg);
                }
                (a.id.clone(), a)
            })
            .collect();
        let page_has_real = ranked.page_has_real_downloads;

        for (raw, item) in unique_elements.iter().zip(results.iter_mut()) {
            let is_gate_form = is_captcha_form_data(&raw.tag, &raw.method, &raw.form_inputs, &raw.text);
            if let Some(ann) = annotations.get(&item.id) {
                item.score = if is_gate_form {
                    0
                } else if v2_authoritative {
                    ann.score as i32
                } else if ann.logical_group_id.is_some() {
                    item.score.min(ann.score as i32)
                } else {
                    ann.score as i32
                };
                item.payload_role = if is_gate_form {
                    "other".to_string()
                } else {
                    role_to_str(ann.role).to_string()
                };
                item.is_chrome = ann.is_chrome;
                item.is_best = !is_gate_form && ann.is_best;
                if is_gate_form {
                    item.category = "secondary".to_string();
                }
                if let Some(ref gid) = ann.logical_group_id {
                    if !gid.is_empty() {
                        item.logical_group_id = gid.clone();
                    }
                }
                if let Some(ref pkg) = ann.package_name {
                    if !pkg.is_empty() && item.is_multipart {
                        item.package_name = pkg.clone();
                    }
                }
                if let Some(ref mh) = ann.mirror_host {
                    if !mh.is_empty() {
                        item.mirror_host = mh.clone();
                    }
                }
                let target_is_html = url::Url::parse(&item.target_url)
                    .map(|u| {
                        let pl = u.path().to_lowercase();
                        HTML_PAGE_EXTS.iter().any(|ext| pl.ends_with(ext))
                    })
                    .unwrap_or(false);
                if item.file_kind == "other"
                    && !target_is_html
                    && matches!(
                        item.payload_role.as_str(),
                        "core_payload" | "selective_language" | "optional_bonus" | "update_patch"
                    )
                {
                    item.file_kind = "archives".to_string();
                }
                if item.is_chrome || (page_has_real && item.payload_role == "page_media") {
                    item.category = "secondary".to_string();
                } else if item.score >= 70 {
                    item.category = "high_utility".to_string();
                } else if item.score >= 40 {
                    item.category = "candidate".to_string();
                } else {
                    item.category = "secondary".to_string();
                }
            }
        }

        // Drop star if starred set scores below another non-chrome download
        let starred_max = results.iter().filter(|i| i.is_best).map(|i| i.score).max();
        if let Some(s_max) = starred_max {
            let top_other = results
                .iter()
                .filter(|i| !i.is_best && !i.is_chrome)
                .map(|i| i.score)
                .max()
                .unwrap_or(0);
            if s_max < top_other {
                star_dropped = true;
                star_dropped_context = Some(serde_json::json!({
                    "starred_score": s_max,
                    "top_other_score": top_other,
                }));
                for item in &mut results {
                    item.is_best = false;
                }
            }
        }
        // Shadow-mode telemetry: record top-1 disagreement between legacy and V2 ensemble.
        if !v2_authoritative && ranker_mode == "shadow" {
            let legacy_top = results
                .iter()
                .filter(|i| !i.is_chrome)
                .max_by_key(|i| (u8::from(i.is_best), u8::from(i.payload_role == "core_payload"), i.score));
            let v2_top = results
                .iter()
                .filter(|i| !i.is_chrome)
                .filter_map(|i| annotations.get(&i.id).and_then(|a| a.v2_score.map(|s| (i, a, s))))
                .max_by_key(|(_, _, s)| *s);
            if let (Some(lt), Some((vt, va, vs))) = (legacy_top, v2_top) {
                if lt.id != vt.id && vs >= 35 {
                    shadow_diff_context = Some(serde_json::json!({
                        "mode": ranker_mode,
                        "url": req.source_url,
                        "legacy_top_id": lt.id,
                        "legacy_top_score": lt.score,
                        "legacy_top_text": lt.text.chars().take(60).collect::<String>(),
                        "v2_top_id": vt.id,
                        "v2_top_score": vs,
                        "v2_top_role": va.v2_role,
                        "v2_top_text": vt.text.chars().take(60).collect::<String>(),
                    }));
                }
            }
        }
    }

    // 5. Sort descending: starred core payload first, then integer score, then exact float V7 logit
    //    (breaks 100==100 saturation ties cleanly without falling back to DOM order!), then part order.
    let logit_by_id: HashMap<String, f32> = if !unique_elements.is_empty() {
        annotations_logits
    } else {
        HashMap::new()
    };
    results.sort_by(|a, b| {
        let la = logit_by_id.get(&a.id).copied().unwrap_or(f32::NEG_INFINITY);
        let lb = logit_by_id.get(&b.id).copied().unwrap_or(f32::NEG_INFINITY);
        let ka = (
            u8::from(a.is_best),
            u8::from(a.payload_role == "core_payload"),
            a.score,
        );
        let kb = (
            u8::from(b.is_best),
            u8::from(b.payload_role == "core_payload"),
            b.score,
        );
        kb.cmp(&ka)
            .then_with(|| lb.total_cmp(&la))
            .then_with(|| a.multipart_part.cmp(&b.multipart_part))
    });

    DomScoreResponse {
        elements: results,
        star_dropped,
        star_dropped_context,
        shadow_diff_context,
        page_answerable_prob,
        page_state,
    }
}

// ---------------------------------------------------------------------------
// Unit tests
// ---------------------------------------------------------------------------

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn ad_domain_cosmetic_and_clickjacking_detection() {
        assert!(is_ad_domain("https://popads.net/serve?id=123"));
        assert!(is_ad_domain("https://sub.adsterra.com/click"));
        assert!(!is_ad_domain("https://mediafire.com/file/abc"));

        assert!(is_cosmetic_ad_attribute("download-ad-banner"));
        assert!(is_cosmetic_ad_attribute("fake-download-btn"));
        assert!(is_cosmetic_ad_attribute("monetag_slot"));
        assert!(!is_cosmetic_ad_attribute("btn btn-primary download-link"));
        assert!(!is_cosmetic_ad_attribute("mediafire-download-box"));

        assert!(is_clickjacking_overlay(
            "position: fixed; top: 0; left: 0; width: 100%; height: 100%; z-index: 99999; opacity: 0;"
        ));
        assert!(is_clickjacking_overlay(
            "position: absolute; inset: 0; z-index: 100000; background: transparent;"
        ));
        assert!(!is_clickjacking_overlay(
            "position: relative; display: inline-block; padding: 10px 20px;"
        ));
    }

    #[test]
    fn clean_dom_strips_ads_scripts_styles_and_marks_nav() {
        let html = r#"
        <!DOCTYPE html>
        <html>
        <head>
            <title>Archive Download Portal</title>
            <link rel="icon" href="/favicon.png" />
            <style>.ad-banner { display: block; }</style>
            <script>var fake = "<a href='https://evil.example/js'>ignore</a>"; var wait = "ready in 99 seconds";</script>
        </head>
        <body>
            <nav><a href="/home">Home</a></nav>
            <div class="ad-banner">
                <a href="https://adsterra.com/click?fake=1"><img alt="Download AD" /></a>
            </div>
            <main>
                <div class="fake-download-wrapper">
                    <a href="https://clickadu.com/redirect">Fast Free Download</a>
                </div>
                <a class="btn" href="/downloads/ubuntu-24.04.iso">Direct Download</a>
                <a href="https://mediafire.com/file/12345/ubuntu.iso">Mirror 1 (MediaFire)</a>
                <div style="position: fixed; width: 100vw; height: 100vh; z-index: 999999; opacity: 0;">
                    <a href="https://monetag.com/pop">Click Me</a>
                </div>
            </main>
        </body>
        </html>
        "#;

        let resp = clean_dom(html, "https://distro-portal.org/page1");
        assert_eq!(resp.page_title, "Archive Download Portal");
        assert_eq!(resp.favicon_url, "https://distro-portal.org/favicon.png");
        assert!(!resp.has_countdown_timer, "script text must not trigger countdown");
        assert!(resp.stripped_ads.len() >= 3);

        let urls: Vec<&str> = resp.elements.iter().map(|e| e.target_url.as_str()).collect();
        assert!(urls.contains(&"https://distro-portal.org/downloads/ubuntu-24.04.iso"));
        assert!(urls.contains(&"https://mediafire.com/file/12345/ubuntu.iso"));
        assert!(!urls.iter().any(|u| u.contains("adsterra") || u.contains("clickadu") || u.contains("monetag") || u.contains("evil.example")));

        let nav_link = resp.elements.iter().find(|e| e.text == "Home").expect("nav link extracted");
        assert_eq!(nav_link.dom_region, "nav");
    }

    #[test]
    fn clean_dom_extracts_form_tokens_safelink_buttons_and_countdown() {
        let html = r#"
        <html><body>
            <div class="timer-box"><p>Your download link will be ready in 15 seconds...</p></div>
            <form method="POST" action="/get-file" id="dl-form">
                <input type="hidden" name="csrf_token" value="abc998877" />
                <input type="hidden" name="file_id" value="88219" />
                <button type="submit">Generate Download Link</button>
            </form>
            <button data-link-key="1a_1" data-post-id="130735" data-shortcode-id="ryuu1">Mediafire</button>
        </body></html>
        "#;

        let resp = clean_dom(html, "https://vikingfile.com");
        assert!(resp.has_countdown_timer);
        assert_eq!(resp.countdown_seconds, Some(15));
        assert_eq!(resp.elements.len(), 2);

        let form_btn = &resp.elements[0];
        assert_eq!(form_btn.method, "POST");
        assert_eq!(form_btn.target_url, "https://vikingfile.com/get-file");
        assert_eq!(form_btn.form_inputs.get("csrf_token").map(String::as_str), Some("abc998877"));
        assert_eq!(form_btn.form_inputs.get("file_id").map(String::as_str), Some("88219"));

        let sl_btn = &resp.elements[1];
        assert_eq!(sl_btn.method, "POST");
        assert_eq!(sl_btn.target_url, "https://vikingfile.com/processing/");
        assert_eq!(sl_btn.form_inputs.get("link_key").map(String::as_str), Some("1a_1"));
    }

    #[test]
    fn clean_dom_handles_malformed_html_gracefully() {
        let malformed = "<title>Broken Page</title><p>Unclosed<div class='ad-box'><a href='https://popads.net/x'>Ad</div><a href='https://mega.nz/file/abc'>Real &amp; File";
        let resp = clean_dom(malformed, "https://example.com");
        assert_eq!(resp.page_title, "Broken Page");
        let real = resp
            .elements
            .iter()
            .find(|e| e.target_url == "https://mega.nz/file/abc")
            .expect("real link extracted from malformed HTML");
        assert_eq!(real.text, "Real & File");
        assert!(!resp.elements.iter().any(|e| e.target_url.contains("popads.net")));
    }

    #[test]
    fn score_dom_signals_multipart_and_chrome_demotion() {
        let html = r#"
        <html>
        <head><title>Awesome Game v1.2</title></head>
        <body>
            <nav><a href="https://example.org/home">Home</a></nav>
            <main>
                <a href="https://mega.nz/file/p1">Awesome_Game.part1.rar</a>
                <a href="https://mega.nz/file/p2">Awesome_Game.part2.rar</a>
                <a href="https://ouo.io/abc">Click here to download</a>
                <a href="https://x.com/intent/post?text=Awesome+Game+download">Share on X</a>
            </main>
        </body>
        </html>
        "#;
        let cleaned = clean_dom(html, "https://example.org/post");
        let scored = score_dom(&DomScoreRequest {
            elements: cleaned.elements,
            source_url: "https://example.org/post".into(),
            page_title: cleaned.page_title,
            apply_structural_ranking: true,
            host_quality: HashMap::new(),
            ..Default::default()
        });

        let mega_parts: Vec<&MatrixElementDto> = scored
            .elements
            .iter()
            .filter(|e| e.host == "mega.nz" && e.is_multipart)
            .collect();
        assert_eq!(mega_parts.len(), 2);
        assert_eq!(mega_parts[0].multipart_total, 2);
        assert_eq!(mega_parts[0].package_name, "Awesome Game");
        assert_eq!(mega_parts[0].category, "high_utility");

        let shortlink = scored.elements.iter().find(|e| e.host == "ouo.io").unwrap();
        assert!(shortlink.is_shortlink);

        let share = scored.elements.iter().find(|e| e.host == "x.com").unwrap();
        assert_eq!(share.category, "secondary");
        assert!(share.score <= 15, "share link should stay demoted, got {}", share.score);

        let nav_home = scored.elements.iter().find(|e| e.text == "Home").unwrap();
        assert!(nav_home.is_chrome);
        assert_eq!(nav_home.category, "secondary");
    }

    #[test]
    fn rpc_entrypoints_roundtrip_json() {
        let clean_res = handle_dom_clean(&serde_json::json!({
            "html": "<a href='https://mediafire.com/file/xyz/game.iso'>Download (1.2 GB)</a>",
            "base_url": "https://forum.org/threads/1"
        }))
        .expect("dom_clean ok");
        let elements = clean_res["elements"].clone();
        let score_res = handle_dom_score(&serde_json::json!({
            "elements": elements,
            "source_url": "https://forum.org/threads/1",
            "page_title": "Game Thread"
        }))
        .expect("dom_score ok");
        let scored = score_res["elements"].as_array().expect("elements array");
        assert_eq!(scored.len(), 1);
        assert_eq!(scored[0]["category"], "high_utility");
        assert_eq!(scored[0]["size_hint"], "1.2 GB");
        assert_eq!(scored[0]["filename_hint"], "game.iso");
    }

    #[test]
    fn explore_preserves_multilingual_aside_and_sealed_mirrors_and_demotes_decorative_imgs() {
        let html = r##"
          <main>
            <img src="https://files.catbox.moe/deco.png" aria-hidden="true" alt="deco" />
            <img src="https://img.glitchify.net/shot.png" alt="screenshot" />
            <button id="ru-dl">Скачать</button>
            <button id="pt-dl">Baixar</button>
            <button id="zh-dl">下载</button>
          </main>
          <aside class="game-sidebar">
            <button class="download-accordion-trigger" aria-expanded="false" aria-controls="downloadPanel">Download</button>
            <a href="#" class="format-download-btn mirror download-ad-trigger mirror-mocha" data-host="mocha" data-sealed-link>Mocha</a>
          </aside>
        "##;
        let clean = handle_dom_clean(&serde_json::json!({
            "html": html,
            "base_url": "https://gog-rev.com/games/silksong/"
        }))
        .expect("clean ok");
        let els = clean["elements"].as_array().unwrap();
        assert!(!els.iter().any(|e| e["target_url"] == "https://files.catbox.moe/deco.png"), "aria-hidden img stripped");
        assert!(els.iter().any(|e| e["text"] == "Mocha"), "download-ad-trigger sealed mirror preserved");

        let score = handle_dom_score(&serde_json::json!({
            "elements": clean["elements"],
            "source_url": "https://gog-rev.com/games/silksong/",
            "page_title": "Hollow Knight: Silksong"
        }))
        .expect("score ok");
        let scored = score["elements"].as_array().unwrap();
        for id in ["ru-dl", "pt-dl", "zh-dl"] {
            let b = scored.iter().find(|e| e["element_id"] == id).expect(id);
            assert!(b["score"].as_u64().unwrap() >= 50, "{id} score={}", b["score"]);
        }
        let aside_btn = scored.iter().find(|e| e["text"] == "Download").unwrap();
        assert!(!aside_btn["is_chrome"].as_bool().unwrap(), "aside download accordion not demoted to chrome");
        let shot = scored.iter().find(|e| e["target_url"] == "https://img.glitchify.net/shot.png").unwrap();
        assert!(shot["score"].as_u64().unwrap() < 70, "screenshot must not be high_utility: {}", shot["score"]);
    }

    #[test]
    fn percent_encoded_direct_zip_url_decodes_full_filename_hint() {
        let html = r#"
          <main>
            <p>If your download didn't start, please
              <a href="https://downloads.consoleroms.com/roms/God%20of%20War%20-%20Chains%20of%20Olympus%20%28USA%29.zip" rel="nofollow">click here</a>.
            </p>
          </main>
        "#;
        let clean = handle_dom_clean(&serde_json::json!({
            "html": html,
            "base_url": "https://www.consoleroms.com/roms/psp/god-of-war-chains-of-olympus/download"
        }))
        .expect("clean ok");
        let score = handle_dom_score(&serde_json::json!({
            "elements": clean["elements"],
            "source_url": "https://www.consoleroms.com/roms/psp/god-of-war-chains-of-olympus/download",
            "page_title": "Download God Of War - Chains Of Olympus ROM - ConsoleRoms"
        }))
        .expect("score ok");
        let scored = score["elements"].as_array().unwrap();
        let dl = scored
            .iter()
            .find(|e| e["text"] == "click here")
            .expect("download link present");
        assert_eq!(
            dl["filename_hint"].as_str(),
            Some("God of War - Chains of Olympus (USA).zip")
        );
    }
}
