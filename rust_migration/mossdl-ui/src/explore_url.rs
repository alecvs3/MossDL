//! Reading addresses: hosts, sites, file names and whether a link is a file.

use crate::i18n::tn;
use mossdl_file_types as file_types;
use url::Url;

/// "3 files" in the user's language, for the things Explore counts.
pub fn plural(count: usize, word: &str) -> String {
    let key = match word {
        "file" => "exploreExt.exploreFileCount",
        "site" => "exploreExt.exploreSiteCount",
        "page" => "exploreExt.rowPageCount",
        "step" => "exploreExt.activityShortlinkSteps",
        "link" => "native.linkCount",
        "part" => "native.partCount",
        "mirror" => "native.mirrorCount",
        "row" => "native.rowCount",
        _ => "common.itemCount",
    };
    tn(key, count)
}

pub fn is_http(url: &str) -> bool {
    Url::parse(url.trim()).is_ok_and(|u| matches!(u.scheme(), "http" | "https"))
}

pub fn host_of(url: &str) -> String {
    let host = Url::parse(url).ok().and_then(|u| u.host_str().map(str::to_string)).unwrap_or_default();
    host.strip_prefix("www.").map(str::to_string).unwrap_or(host)
}

/// The registrable domain: "rutrk.org" for "v3.rutrk.org", three labels for "a.co.uk".
pub fn site_of(url: &str) -> String {
    let host = host_of(url);
    let labels: Vec<&str> = if host.is_empty() { url } else { &host }.split('.').filter(|l| !l.is_empty()).collect();
    if labels.len() <= 2 {
        return labels.join(".");
    }
    let (second, top) = (labels[labels.len() - 2], labels[labels.len() - 1]);
    let two_level = top.len() == 2 && ["co", "com", "net", "org", "ac", "gov", "edu", "ne", "or"].contains(&second);
    labels[labels.len() - if two_level { 3 } else { 2 }..].join(".")
}

pub fn short_url(url: &str) -> String {
    let rest = url.strip_prefix("https://").or(url.strip_prefix("http://")).unwrap_or(url);
    rest.strip_prefix("www.").unwrap_or(rest).to_string()
}

pub fn extension_of(name: &str) -> String {
    let leaf = name.split(['?', '#']).next().unwrap_or("").rsplit('/').next().unwrap_or("");
    let ext = leaf.rsplit_once('.').map_or("", |(_, ext)| ext);
    let valid = (1..=8).contains(&ext.len()) && ext.bytes().all(|b| b.is_ascii_alphanumeric());
    if valid { ext.to_ascii_lowercase() } else { String::new() }
}

/// File name from the path of an address, or "" when the path has none.
pub fn leaf_name(url: &str) -> String {
    let path = Url::parse(url).map(|u| u.path().to_string()).unwrap_or_else(|_| url.split(['?', '#']).next().unwrap_or("").into());
    let raw = path.split('/').filter(|p| !p.is_empty()).next_back().unwrap_or("");
    let query = format!("x={}", raw.replace('+', "%2B").replace('&', "%26"));
    let leaf = url::form_urlencoded::parse(query.as_bytes()).next().map(|(_, v)| v.into_owned()).unwrap_or_default();
    if extension_of(&leaf).is_empty() { String::new() } else { leaf }
}

/// The category shown for an engine category; "" and unknown ones are "other".
pub fn display_kind(category: &str) -> String {
    crate::file_kind::kind_named(category).id.to_string()
}

/// Hosts whose links hold a file, with the name of the picture shipped for them.
const FILE_HOSTS: &[(&str, &str)] = &[
    ("youtube.com", "youtube"), ("youtu.be", "youtube"), ("github.com", "github"), ("raw.githubusercontent.com", "github"),
    ("drive.google.com", "google-drive"), ("docs.google.com", "google-drive"), ("dropbox.com", "dropbox"),
    ("steamstatic.com", "steam"), ("steampowered.com", "steam"), ("steamcommunity.com", "steam"),
    ("transfer.it", "transfer.it"), ("mega.nz", "mega"), ("mega.co.nz", "mega"), ("mediafire.com", "mediafire"),
    ("pixeldrain.com", "pixeldrain"), ("1fichier.com", "1fichier"), ("krakenfiles.com", "krakenfiles"),
    ("cyberdrop.me", "cyberdrop"), ("cyberdrop.to", "cyberdrop"), ("vikingfile.com", "vikingfile"),
    ("vik1ngfile.site", "vikingfile"), ("datanodes.to", "datanodes"), ("fuckingfast.co", "fuckingfast"),
    ("megaup.net", "megaup"), ("ddownload.com", "ddownload"), ("ddl.to", "ddownload"), ("akirabox.to", "akirabox"),
    ("akirabox.com", "akirabox"), ("rapidgator.net", "rapidgator"), ("rg.to", "rapidgator"), ("nitroflare.com", "nitroflare"),
    ("nitro.download", "nitroflare"), ("filekeeper.net", "filekeeper"), ("filekeeper.to", "filekeeper"), ("filekeeper.com", "filekeeper"),
];

pub fn file_host(host: &str) -> Option<&'static str> {
    let inside = |site: &str| host == site || host.strip_suffix(site).is_some_and(|rest| rest.ends_with('.'));
    FILE_HOSTS.iter().find(|(site, _)| inside(site)).map(|(_, picture)| *picture)
}

/// A file or file-host link, not a page to look at.
pub fn looks_like_file(url: &str) -> bool {
    let Ok(parsed) = Url::parse(url) else { return false };
    let ext = extension_of(parsed.path());
    let volume = ext.len() >= 3 && ext[1..].bytes().all(|b| b.is_ascii_digit()) && ext.starts_with(['r', 'z', '0']);
    let plain = format!("{}://{}{}", parsed.scheme(), parsed.host_str().unwrap_or("x"), parsed.path());
    let named = file_types::is_file_link(&plain) && file_types::classify(None, None, Some(&plain), false) != "code_data";
    volume || named || file_host(&host_of(url)).is_some()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn addresses_are_read_like_the_current_app() {
        assert_eq!(site_of("https://v3.rutrk.org/x"), "rutrk.org");
        assert_eq!(site_of("https://a.b.co.uk/"), "b.co.uk");
        assert_eq!(host_of("https://www.Example.com:8080/a"), "example.com");
        assert_eq!(leaf_name("https://h.test/a/My%20File+1.zip?x=1"), "My File+1.zip");
        assert_eq!(leaf_name("https://h.test/a/page"), "");
        assert_eq!(leaf_name("https://h.test"), "", "a host is not a file name");
        for (url, file) in [
            ("https://h.test/a.zip", true),
            ("https://h.test/a.r01", true),
            ("https://h.test/index.html", false),
            ("https://h.test/index.php", false),
            ("https://h.test/v1.2", false),
            ("https://mega.nz/file/x", true),
            ("https://notmega.nz/file/x", false),
        ] {
            assert_eq!(looks_like_file(url), file, "{url}");
        }
    }
}
