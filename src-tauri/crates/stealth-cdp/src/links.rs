//! Which addresses a solve may trust: advert hosts, direct file links, and whether a captured link
//! belongs to the file that was asked for. Ports `browser_solver.py` and `dom_cleaner.py`.

use url::Url;

/// Advert and tracking hosts. Same table as `EASYLIST_AD_DOMAINS` in `engine/dom_cleaner.py`.
pub const AD_DOMAINS: &[&str] = &[
    "adsterra.com", "popads.net", "popcash.net", "propellerads.com", "exoclick.com", "monetag.com",
    "hilltopads.com", "adcash.com", "clickadu.com", "trafficjunky.net", "juicyads.com", "admaven.com",
    "bidgear.com", "yllix.com", "revenuehits.com", "mgid.com", "taboola.com", "outbrain.com",
    "revcontent.com", "criteo.com", "doubleclick.net", "googlesyndication.com", "googleadservices.com",
    "adskeeper.co.uk", "adskeeper.com", "adrecover.com", "zergnet.com", "onclickprediction.com",
    "alwingulla.com", "whomeeno.com", "shoptonten.club", "highcpmrevenuenetwork.com", "directrev.com",
    "adtrue.com", "ad-maven.com", "clicksor.com", "infolinks.com", "adclx.com", "adnxs.com",
    "rubiconproject.com", "openx.net", "casalemedia.com", "pubmatic.com", "bidswitch.net",
    "smartadserver.com", "yieldmo.com", "sovrn.com", "contextweb.com", "exponential.com", "adblade.com",
    "inmobi.com", "applovin.com", "ironsrc.com", "unityads.unity3d.com", "startapp.com", "vungle.com",
    "chartboost.com", "leadbolt.com", "airpush.com", "tapjoy.com", "fyber.com", "dlhaven.com",
    "dlhaven.net", "linkpoi.me", "doubleverify.com", "adsrvr.org", "imasdk.googleapis.com",
    "fundingchoicesmessages.google.com", "privacymanager.io", "cookielaw.org", "onetrust.com",
    "consentmanager.net", "quantcast.com", "googletagservices.com", "googletagmanager.com",
    "google-analytics.com", "trafficbass.com", "amazon-adsystem.com", "2mdn.net", "scorecardresearch.com",
];
/// Real media hosts whose embeds only cost time on a file host's page.
const BLOCKED_EMBEDS: &[&str] = &["youtube.com", "youtu.be", "googlevideo.com", "ytimg.com"];
const STORAGE_HOSTS: &[&str] = &[
    "s3.amazonaws.com", "r2.cloudflarestorage.com", "storage.googleapis.com", "blob.core.windows.net",
    "backblazeb2.com", "b-cdn.net", "wasabisys.com", "digitaloceanspaces.com", "cloudfront.net",
    "objects.githubusercontent.com", "release-assets.githubusercontent.com",
];
const SIGNED_KEYS: &[&str] = &["x-amz-signature", "signature", "sig", "token", "expires", "x-goog-signature"];
const FILE_EXTENSIONS: &[&str] = &[
    "zip", "rar", "7z", "tar", "gz", "tgz", "bz2", "xz", "iso", "img", "bin", "exe", "msi", "dmg", "pkg",
    "appimage", "jar", "apk", "ipa", "deb", "rpm", "pdf", "epub", "mp4", "mkv", "webm", "avi", "mov", "mp3",
    "flac", "wav", "ogg", "m4a", "torrent", "m3u8", "scs",
];
const PAGE_EXTENSIONS: &[&str] = &["html", "htm", "php", "asp", "aspx", "jsp"];
const ASSET_EXTENSIONS: &[&str] = &["css", "js", "mjs", "png", "jpg", "jpeg", "gif", "webp", "svg", "ico", "woff", "woff2", "json", "vtt"];

pub fn host_of(url: &str) -> String {
    Url::parse(url).ok().and_then(|u| u.host_str().map(str::to_ascii_lowercase)).unwrap_or_default()
}

pub fn host_is(host: &str, domain: &str) -> bool {
    host == domain || host.strip_suffix(domain).is_some_and(|rest| rest.ends_with('.'))
}

/// One host is the other's, or a subdomain of it (ignoring www).
pub fn same_site(a: &str, b: &str) -> bool {
    let (a, b) = (a.trim_start_matches("www."), b.trim_start_matches("www."));
    !a.is_empty() && !b.is_empty() && (host_is(a, b) || host_is(b, a))
}

pub fn is_ad_url(url: &str) -> bool {
    let host = host_of(url);
    !host.is_empty() && AD_DOMAINS.iter().any(|d| host_is(&host, d))
}

pub fn is_blocked_embed(url: &str) -> bool {
    let host = host_of(url);
    !host.is_empty() && BLOCKED_EMBEDS.iter().any(|d| host_is(&host, d))
}

fn extension(path: &str) -> Option<String> {
    let leaf = path.rsplit('/').next()?;
    leaf.rsplit_once('.').map(|(_, e)| e.to_ascii_lowercase())
}

/// Whether the address alone shows a file: its extension, a storage host, or a signature.
pub fn is_direct_file_url(url: &str) -> bool {
    let Ok(u) = Url::parse(url.trim()) else { return false };
    if !matches!(u.scheme(), "http" | "https") {
        return false;
    }
    if let Some(ext) = extension(u.path()) {
        if ASSET_EXTENSIONS.contains(&ext.as_str()) || PAGE_EXTENSIONS.contains(&ext.as_str()) {
            return false;
        }
        if FILE_EXTENSIONS.contains(&ext.as_str()) {
            return true;
        }
    }
    let host = u.host_str().unwrap_or_default().to_ascii_lowercase();
    STORAGE_HOSTS.iter().any(|d| host_is(&host, d))
        || (u.path().len() > 1 && u.query_pairs().any(|(k, _)| SIGNED_KEYS.contains(&k.to_ascii_lowercase().as_str())))
}

/// Why a captured address cannot be the file, or `None` when it can.
pub fn reject_reason(page_url: &str, candidate: &str) -> Option<&'static str> {
    let Ok(u) = Url::parse(candidate.trim()) else { return Some("not an address") };
    if !matches!(u.scheme(), "http" | "https") {
        return Some("not a web address");
    }
    if is_ad_url(candidate) {
        return Some("advert host");
    }
    let bare = |s: &str| s.split('#').next().unwrap_or_default().trim_end_matches('/').to_owned();
    if bare(candidate) == bare(page_url) {
        return Some("the page itself");
    }
    if matches!(u.path().trim_end_matches('/'), "" | "/download" | "/f" | "/file") && u.query().is_none() {
        return Some("a page, not a file");
    }
    if extension(u.path()).is_some_and(|e| ASSET_EXTENSIONS.contains(&e.as_str())) {
        return Some("part of the page");
    }
    if !names_match(page_url, candidate) {
        return Some("belongs to a different file");
    }
    None
}

fn leaf_name(url: &str) -> String {
    let Ok(u) = Url::parse(url) else { return String::new() };
    let raw = u.path().rsplit('/').next().unwrap_or_default().to_owned();
    percent_decode(&raw).trim().to_lowercase()
}

/// False when both addresses name a file and the names differ. A solve that read another download's page gets a
/// valid link for the wrong part, which no later size or checksum check can notice.
pub fn names_match(requested: &str, direct: &str) -> bool {
    let mut wanted = leaf_name(requested);
    if let Some((stem, ext)) = wanted.rsplit_once('.') {
        if PAGE_EXTENSIONS.contains(&ext) {
            wanted = stem.to_owned(); // "archive.rar.html" is the page about archive.rar
        }
    }
    let got = leaf_name(direct);
    let named = |s: &str| extension(s).is_some_and(|e| FILE_EXTENSIONS.contains(&e.as_str()));
    if !named(&wanted) || !named(&got) {
        return true;
    }
    // Hosts rewrite spaces and brackets in names, so only letters and digits are compared.
    let plain = |s: &str| s.chars().filter(|c| c.is_alphanumeric()).collect::<String>();
    let (wanted, got) = (plain(&wanted), plain(&got));
    wanted == got || got.ends_with(&wanted) || wanted.ends_with(&got)
}

pub fn percent_decode(raw: &str) -> String {
    let bytes = raw.as_bytes();
    let (mut out, mut i) = (Vec::with_capacity(bytes.len()), 0);
    while i < bytes.len() {
        let hex = (bytes[i] == b'%').then(|| raw.get(i + 1..i + 3)).flatten().and_then(|h| u8::from_str_radix(h, 16).ok());
        out.push(hex.unwrap_or(bytes[i]));
        i += if hex.is_some() { 3 } else { 1 };
    }
    String::from_utf8_lossy(&out).into_owned()
}

/// The referrer a browser sends when a link on `source` opens `target`.
pub fn referer_for(source: &str, target: &str) -> Option<String> {
    let (src, dst) = (Url::parse(source).ok()?, Url::parse(target).ok()?);
    if !matches!(src.scheme(), "http" | "https") || (src.scheme() == "https" && dst.scheme() == "http") {
        return None;
    }
    if src.origin() != dst.origin() {
        return Some(format!("{}/", src.origin().ascii_serialization()));
    }
    let mut page = src;
    page.set_fragment(None);
    let _ = page.set_username("");
    let _ = page.set_password(None);
    Some(page.to_string())
}
