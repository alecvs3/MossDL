//! Explore V7.2 Track R1 — 16 Multi-Route, Anti-Loop & Anti-Trap O(n) Features.
//!
//! Exact parity with `engine/explore_features_route.py`.

use std::collections::HashSet;
use url::Url;

use crate::explore_features::ExploreFeatureCandidate;

pub const ROUTE_FEATURE_COUNT: usize = 16;

pub const ROUTE_FEATURE_NAMES: [&str; ROUTE_FEATURE_COUNT] = [
    "is_self_url",
    "is_site_root_url",
    "path_depth_advances",
    "is_help_guide_faq_legal",
    "is_deliverable_payload_ext",
    "is_nondeliverable_asset_ext",
    "is_source_archive_url",
    "is_release_hub_route",
    "cta_acquire_verb",
    "is_interactive_disclosure",
    "is_empty_or_badge_link",
    "url_product_token_overlap",
    "is_footer_or_aside_trap",
    "page_has_deliverable_ext",
    "page_route_signal_ratio",
    "bbox_prominence_rank",
];

const TRACKING_QS: [&str; 6] = ["utm_", "fbclid", "gclid", "mc_cid", "mc_eid", "ref"];
const LOCALE_ROOTS: [&str; 24] = [
    "", "/", "/en", "/en/", "/de", "/de/", "/fr", "/fr/", "/es", "/es/",
    "/it", "/it/", "/pt", "/pt/", "/ru", "/ru/", "/ja", "/ja/", "/zh", "/zh/",
    "/ko", "/ko/", "/home", "/home/",
];
const DELIVERABLE_EXTS: [&str; 46] = [
    ".zip", ".rar", ".7z", ".tar.gz", ".tgz", ".tar.xz", ".tar.bz2", ".xz", ".bz2", ".gz",
    ".exe", ".msi", ".msix", ".dmg", ".pkg", ".deb", ".rpm", ".appimage", ".apk", ".ipa",
    ".iso", ".img", ".bin", ".run", ".jar", ".mcpack", ".mcaddon", ".scs", ".wad", ".pk3",
    ".mkv", ".mp4", ".webm", ".avi", ".mov", ".m4v", ".mp3", ".flac", ".wav", ".ogg", ".m4a",
    ".epub", ".cbz", ".cbr", ".torrent", ".001",
];
const NONDELIVERABLE_EXTS: [&str; 21] = [
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".ico", ".bmp", ".avif",
    ".json", ".xml", ".rss", ".atom", ".css", ".js", ".mjs", ".map", ".txt", ".md", ".yaml", ".yml",
];
const SOURCE_ARCHIVE_URL_HINTS: [&str; 11] = [
    "/zipball/", "/tarball/", "/archive/refs/", "/archive/v", "/archive/master",
    "/archive/main", "/-/archive/", "source.zip", "src.zip", "-src.tar", "_src.tar",
];
const SOURCE_ARCHIVE_TEXT_HINTS: [&str; 6] = [
    "source code", "source .zip", "source (zip)", "source (tar", "source tarball", "source archive",
];
const HELP_TEXT_HINTS: [&str; 29] = [
    "how to download", "how to install", "install guide", "installation guide", "user guide",
    "tutorial", "faq", "frequently asked", "documentation", "changelog", "release notes",
    "privacy policy", "terms of service", "terms of use", "cookie policy", "contact us",
    "about us", "report abuse", "dmca", "cc by", "creative commons", "open data", "rss feed",
    "sign in", "log in", "login", "register", "create account", "forgot password",
];
const HELP_URL_HINTS: [&str; 27] = [
    "/faq", "/guide", "/tutorial", "/how-to", "/howto", "/blog/", "/wiki/", "/docs/",
    "/documentation", "/license", "/licenses/", "/privacy", "/terms", "/about", "/contact",
    "/search", "/forum", "/forums", "/changelog", "/support", "/help", "/dmca", "/login",
    "/signin", "/register", "/signup", "/account",
];
const BADGE_HOSTS: [&str; 22] = [
    "producthunt.com", "creativecommons.org", "twitter.com", "x.com", "facebook.com",
    "instagram.com", "linkedin.com", "discord.gg", "discord.com", "reddit.com",
    "youtube.com", "youtu.be", "twitch.tv", "patreon.com", "ko-fi.com",
    "opencollective.com", "buymeacoffee.com", "t.me", "tiktok.com", "pinterest.com",
    "mastodon.social", "bsky.app",
];
const RELEASE_HUB_HOSTS: [&str; 15] = [
    "github.com", "gitlab.com", "codeberg.org", "sourceforge.net", "modrinth.com",
    "curseforge.com", "flathub.org", "itch.io", "nexusmods.com", "gamebanana.com",
    "pypi.org", "crates.io", "f-droid.org", "apkmirror.com", "fosshub.com",
];
const RELEASE_HUB_BAD_SUBPATHS: &[&str] = &[
    "/issues", "/pull", "/pulls", "/commit", "/commits", "/blob/", "/tree/", "/wiki",
    "/discussions", "/actions", "/security", "/stargazers", "/forks", "/sponsors", "/login",
    "/reactions", "/notifications",
];
const RELEASE_HUB_PATHS: [&str; 21] = [
    "/download", "/downloads", "/release", "/releases", "/files", "/builds", "/get-it",
    "/get/", "/setup", "/mirror", "/mirrors", "/getfile", "/addons", "/mods", "/blueprints",
    "/software", "/packages", "/installer", "/installers", "/nightly", "/stable",
];
const CTA_ACQUIRE_HINTS: [&str; 27] = [
    "download", "get it", "get set up", "get ", "install", "installer", "grab",
    "releases", "latest", "stable", "nightly", "mirror", "continue", "proceed",
    "next step", "unlock", "skip ad", "no thanks", "direct link", "free download",
    "create download", "generate link", "get link", "assets", "setup", "builds", "files",
];
const FOOTER_ASIDE_REGIONS: [&str; 5] = ["footer", "aside", "sidebar", "comments", "related"];
const URL_SLUG_STOP: &[&str] = &[
    "www", "com", "org", "net", "io", "co", "uk", "de", "fr", "ru", "jp", "app", "dev",
    "site", "info", "me", "gg", "tv", "cc", "to", "st", "download", "downloads", "free",
    "get", "soft", "software", "index", "home", "page", "html", "htm", "php", "en", "us",
    "token", "num", "id", "file", "files", "view", "show", "posts", "post", "blog",
];

fn strip_www(host: &str) -> String {
    let h = host.trim().to_ascii_lowercase();
    if let Some(rest) = h.strip_prefix("www.") {
        if h.bytes().filter(|&b| b == b'.').count() >= 2 {
            return rest.to_string();
        }
    }
    h
}

fn split_url(raw: &str) -> (String, String, String) {
    let s = raw.trim();
    if s.is_empty() {
        return (String::new(), String::new(), String::new());
    }
    let Ok(u) = Url::parse(s) else {
        return (String::new(), String::new(), String::new());
    };
    let host = strip_www(u.host_str().unwrap_or(""));
    let mut path = u.path().to_ascii_lowercase();
    if path.is_empty() {
        path = "/".to_string();
    } else if path.len() > 1 && path.ends_with('/') {
        path.pop();
    }
    let mut pairs: Vec<(String, String)> = u
        .query_pairs()
        .filter_map(|(k, v)| {
            let kl = k.to_ascii_lowercase();
            if TRACKING_QS.iter().any(|p| kl.starts_with(p)) {
                None
            } else {
                Some((kl, v.to_ascii_lowercase()))
            }
        })
        .collect();
    pairs.sort();
    let qs = pairs
        .into_iter()
        .map(|(k, v)| format!("{k}={v}"))
        .collect::<Vec<_>>()
        .join("&");
    (host, path, qs)
}

fn tokenize_alnum(s: &str) -> HashSet<String> {
    let mut out = HashSet::new();
    let mut cur = String::new();
    for ch in s.chars() {
        if ch.is_ascii_alphanumeric() {
            cur.push(ch.to_ascii_lowercase());
        } else if cur.len() >= 2 {
            out.insert(std::mem::take(&mut cur));
        } else {
            cur.clear();
        }
    }
    if cur.len() >= 2 {
        out.insert(cur);
    }
    out
}

fn url_product_tokens(page_url: &str) -> HashSet<String> {
    let (host, path, _) = split_url(page_url);
    let mut out = HashSet::new();
    for tok in tokenize_alnum(&format!("{host} {path}")) {
        if !URL_SLUG_STOP.contains(&tok.as_str()) && !tok.bytes().all(|b| b.is_ascii_digit()) {
            if tok.starts_with("get") && tok.len() >= 7 {
                out.insert(tok[3..].to_string());
            }
            out.insert(tok);
        }
    }
    out
}

fn has_any_ext(s: &str, exts: &[&str]) -> bool {
    let l = s.to_ascii_lowercase();
    exts.iter().any(|ext| {
        l.ends_with(ext)
            || l.contains(&format!("{ext}?"))
            || l.contains(&format!("{ext}&"))
            || l.contains(&format!("{ext} "))
    })
}

fn is_locale_root(path: &str) -> bool {
    LOCALE_ROOTS.contains(&path) || path == "/index.html" || path == "/index.php"
}

pub fn extract_route_features(
    candidates: &[ExploreFeatureCandidate],
    source_url: &str,
) -> Vec<[f64; ROUTE_FEATURE_COUNT]> {
    let n = candidates.len();
    if n == 0 {
        return Vec::new();
    }
    let (p_host, p_path, p_qs) = split_url(source_url);
    let prod_tokens = url_product_tokens(source_url);

    let mut raw_rows: Vec<[f64; 13]> = Vec::with_capacity(n);
    let mut areas: Vec<f64> = Vec::with_capacity(n);
    let mut any_bbox = false;

    for c in candidates {
        let raw_l = c.url.trim().to_ascii_lowercase();
        let is_js = raw_l.starts_with("javascript:");
        let (ch, cp, cq) = if !c.url.trim().is_empty() && !is_js {
            split_url(&c.url)
        } else {
            let hh = strip_www(&c.host);
            let p = if hh.is_empty() { String::new() } else { "/".to_string() };
            (hh, p, String::new())
        };
        let has_real_target = !ch.is_empty() && !is_js;
        let text_raw = c.text.trim();
        let text_l = text_raw.to_ascii_lowercase();
        let fn_l = c.filename_hint.trim().to_ascii_lowercase();
        let tag_l = c.tag.trim().to_ascii_lowercase();
        let method_u = c.method.trim().to_ascii_uppercase();
        let reg_l = c.dom_region.trim().to_ascii_lowercase();

        let area = (c.bbox_width * c.bbox_height).max(0.0);
        if area > 1.0 {
            any_bbox = true;
        }
        areas.push(if c.is_visible { area } else { 0.0 });

        let is_self = if has_real_target && !p_host.is_empty() && ch == p_host && cp == p_path && cq == p_qs { 1.0 } else { 0.0 };
        let is_root = if has_real_target && is_locale_root(&cp) && cq.is_empty() { 1.0 } else { 0.0 };
        let same_host = !p_host.is_empty() && ch == p_host;
        let p_prefix = if p_path.is_empty() || p_path == "/" { "/".to_string() } else { format!("{p_path}/") };
        let depth_adv = if same_host && has_real_target && is_self == 0.0 && cp.starts_with(&p_prefix) && cp.len() > p_prefix.len() { 1.0 } else { 0.0 };

        let is_help = if HELP_TEXT_HINTS.iter().any(|h| text_l.contains(h))
            || HELP_URL_HINTS.iter().any(|h| cp.contains(h))
            || cp.contains("/rss")
            || cp.contains("/feed")
            || ch == "creativecommons.org"
        { 1.0 } else { 0.0 };

        let is_nondeliv = if has_any_ext(&cp, &NONDELIVERABLE_EXTS) || has_any_ext(&fn_l, &NONDELIVERABLE_EXTS) { 1.0 } else { 0.0 };
        let is_deliv = if is_nondeliv == 0.0
            && (has_any_ext(&cp, &DELIVERABLE_EXTS) || has_any_ext(&fn_l, &DELIVERABLE_EXTS) || has_any_ext(&text_l, &DELIVERABLE_EXTS)
                || cp.ends_with(".r00") || cp.ends_with(".part1.rar"))
        { 1.0 } else { 0.0 };

        let is_src = if SOURCE_ARCHIVE_URL_HINTS.iter().any(|h| cp.contains(h))
            || SOURCE_ARCHIVE_TEXT_HINTS.iter().any(|h| text_l.contains(h))
            || fn_l.contains("-src.") || fn_l.contains("_src.") || fn_l.contains("source.zip") || fn_l.contains("source.tar")
        { 1.0 } else { 0.0 };

        let bad_hub = RELEASE_HUB_BAD_SUBPATHS.iter().any(|bp| cp.contains(bp));
        let hub_host = RELEASE_HUB_HOSTS.contains(&ch.as_str()) && !bad_hub && is_src == 0.0;
        let hub_path = RELEASE_HUB_PATHS.iter().any(|rp| cp.contains(rp)) && !bad_hub;
        let is_rel_hub = if (hub_host || hub_path) && is_self == 0.0 && is_help == 0.0 { 1.0 } else { 0.0 };

        let cta_verb = if is_help == 0.0 && CTA_ACQUIRE_HINTS.iter().any(|k| text_l.contains(k)) { 1.0 } else { 0.0 };

        let meaningful = text_raw.chars().count() >= 2 && !matches!(text_raw, "×" | "x" | "X" | "✕" | "☰" | "≡");
        let is_inter = if c.is_visible && !c.is_disabled && meaningful
            && (tag_l == "button" || tag_l == "summary" || method_u == "POST" || is_js || (!has_real_target && cta_verb > 0.5))
        { 1.0 } else { 0.0 };

        let is_badge_host = BADGE_HOSTS.iter().any(|bh| ch == *bh || ch.ends_with(&format!(".{bh}")));
        let is_empty_badge = if (text_raw.chars().count() <= 1 && fn_l.is_empty()) || is_badge_host { 1.0 } else { 0.0 };

        let ov = if prod_tokens.is_empty() {
            0.0
        } else {
            let ctoks = tokenize_alnum(&format!("{text_l} {ch} {cp} {fn_l}"));
            let inter = prod_tokens.intersection(&ctoks).count() as f64;
            (inter / prod_tokens.len() as f64).min(1.0)
        };

        let is_foot_aside = if FOOTER_ASIDE_REGIONS.contains(&reg_l.as_str()) { 1.0 } else { 0.0 };

        raw_rows.push([
            is_self, is_root, depth_adv, is_help, is_deliv, is_nondeliv,
            is_src, is_rel_hub, cta_verb, is_inter, is_empty_badge, ov, is_foot_aside,
        ]);
    }

    let page_has_deliv = if raw_rows.iter().enumerate().any(|(i, r)| {
        r[4] > 0.5 && r[6] == 0.0 && r[12] == 0.0 && candidates[i].is_visible
    }) { 1.0 } else { 0.0 };

    let mut order: Vec<usize> = (0..n).collect();
    order.sort_by(|&a, &b| candidates[b].base_score.partial_cmp(&candidates[a].base_score).unwrap_or(std::cmp::Ordering::Equal));
    let top_n = order.len().min(10);
    let route_top_cnt = order[..top_n]
        .iter()
        .filter(|&&i| (raw_rows[i][7] > 0.5 || raw_rows[i][9] > 0.5) && raw_rows[i][4] == 0.0)
        .count();
    let page_route_ratio = if top_n > 0 { route_top_cnt as f64 / top_n as f64 } else { 0.0 };

    let bbox_ranks: Vec<f64> = if any_bbox && n > 1 {
        let mut sorted = areas.clone();
        sorted.sort_by(|a, b| a.partial_cmp(b).unwrap_or(std::cmp::Ordering::Equal));
        areas.iter().map(|&a| {
            let lt = sorted.iter().filter(|&&x| x < a - 1e-6).count() as f64;
            let eq = sorted.iter().filter(|&&x| (x - a).abs() <= 1e-6).count() as f64;
            (lt + 0.5 * (eq - 1.0)) / ((n - 1) as f64)
        }).collect()
    } else {
        vec![0.5; n]
    };

    raw_rows.into_iter().enumerate().map(|(i, r)| {
        [
            r[0], r[1], r[2], r[3], r[4], r[5], r[6], r[7],
            r[8], r[9], r[10], r[11], r[12],
            page_has_deliv, page_route_ratio, bbox_ranks[i],
        ]
    }).collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn mk(url: &str, text: &str, tag: &str, region: &str) -> ExploreFeatureCandidate {
        let mut c = ExploreFeatureCandidate::default();
        c.url = url.to_string();
        c.text = text.to_string();
        c.tag = tag.to_string();
        c.dom_region = region.to_string();
        c.is_visible = true;
        c
    }

    #[test]
    fn r1_route_features_catch_self_loops_traps_and_release_hubs() {
        let cands = vec![
            mk("https://pcsx2.net/downloads/", "Download", "a", "nav"),
            mk("https://pcsx2.net/downloads/nightly", "Latest Stable", "button", "main"),
            mk("https://i.imgur.com/LuBpp.png", "here", "a", "main"),
            mk("https://sanet.st/faq/show/1", "How to download", "a", "aside"),
            mk("https://github.com/org/pcsx2/releases", "Get PCSX2 Releases", "a", "main"),
            mk("https://github.com/org/pcsx2/zipball/master", "Download Source .zip", "a", "aside"),
        ];
        let feats = extract_route_features(&cands, "https://pcsx2.net/downloads/");
        // Self-loop detected on [0]
        assert_eq!(feats[0][0], 1.0);
        // Child path advances + interactive button on [1]
        assert_eq!(feats[1][2], 1.0);
        assert_eq!(feats[1][9], 1.0);
        // Non-deliverable PNG flagged on [2], NOT deliverable
        assert_eq!(feats[2][4], 0.0);
        assert_eq!(feats[2][5], 1.0);
        // FAQ/help + aside flagged on [3]
        assert_eq!(feats[3][3], 1.0);
        assert_eq!(feats[3][12], 1.0);
        // Release hub + product overlap ("pcsx2") on [4]
        assert_eq!(feats[4][7], 1.0);
        assert!(feats[4][11] > 0.4);
        // Source zipball caught on [5]
        assert_eq!(feats[5][6], 1.0);
        // Page has NO real non-source deliverable file -> page_has_deliverable_ext == 0
        assert_eq!(feats[0][13], 0.0);
    }
}
