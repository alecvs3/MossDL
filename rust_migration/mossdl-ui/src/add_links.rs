//! Reading pasted text for the Add window: which links it holds.

use std::sync::LazyLock;

use mossdl_ui_model::packages::package_folder;
use regex::Regex;

macro_rules! pattern {
    ($name:ident, $text:literal) => {
        static $name: LazyLock<Regex> = LazyLock::new(|| Regex::new($text).unwrap());
    };
}

pattern!(SCHEME, r"(?i)https?://|magnet:\?");
pattern!(BARE, r"(?i)^((?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+([a-z]{2,24}|xn--[a-z0-9-]+))(:\d{1,5})?([/?#][^\s<>\x22']*)?$");

/// Endings that name a file as often as a site; they need a path, a port or "www." to count as a link.
const FILE_LIKE: &[&str] = &[
    "zip", "mov", "py", "sh", "rs", "md", "pl", "ps", "ai", "cc", "sx", "gz", "tv", "so", "bz", "js", "cs", "ts", "go", "pm",
    "rb", "php", "exe", "app", "dev", "cat", "bat", "cab", "mp", "ms", "gg", "java", "map", "mp4", "mkv", "avi", "webm", "mp3",
    "flac", "wav", "ogg", "m4a", "opus", "rar", "7z", "tar", "xz", "bz2", "txt", "log", "json", "yaml", "yml", "toml", "xml",
    "html", "htm", "css", "scss", "jsx", "tsx", "cpp", "hpp", "sql", "csv", "ini", "cfg", "conf", "env", "lock", "png", "jpg",
    "jpeg", "gif", "svg", "webp", "pdf", "doc", "docx", "xls", "xlsx", "ppt", "pptx", "dmg", "msi", "apk", "deb", "rpm", "dll",
    "dylib",
];

/// The distinct links in pasted text, in order. Same rules as `src/lib/pageLinks.ts`.
pub fn split_links(text: &str) -> Vec<String> {
    let mut links: Vec<String> = Vec::new();
    let mut keep = |link: &str| {
        if !link.is_empty() && !links.iter().any(|known| known == link) {
            links.push(link.to_string());
        }
    };
    for run in text.split(|c: char| c.is_whitespace() || matches!(c, '<' | '>' | '"' | '\'')) {
        // "…/a.ziphttps://…" is two links, but "?url=https://…" and "/go/https://…" are one.
        let starts: Vec<usize> = SCHEME
            .find_iter(run)
            .map(|found| found.start())
            .filter(|at| !run[..*at].ends_with(['=', '/', '?', '&', '%']))
            .collect();
        for (n, start) in starts.iter().enumerate() {
            let end = starts.get(n + 1).copied().unwrap_or(run.len());
            keep(run[*start..end].trim_end_matches([')', ',', '.', ';', '!', '?']));
        }
    }
    if links.is_empty() {
        let mut keep = |link: &str| {
            if !links.iter().any(|known| known == link) {
                links.push(link.to_string());
            }
        };
        text.split_whitespace().map(|t| t.trim_end_matches([')', ',', ';', '!', '?'])).filter(|t| is_bare_link(t)).for_each(&mut keep);
    }
    links
}

fn is_bare_link(token: &str) -> bool {
    if token.contains('@') || token.contains("..") || !token.bytes().all(|b| b.is_ascii_graphic()) {
        return false;
    }
    let Some(found) = BARE.captures(token) else { return false };
    let host = found[1].to_ascii_lowercase();
    let path = found.get(4).is_some_and(|rest| rest.as_str().starts_with('/'));
    !FILE_LIKE.contains(&found[2].to_ascii_lowercase().as_str()) || path || found.get(3).is_some() || host.starts_with("www.")
}

/// The save folder for one file: archive parts get their package's folder, never twice.
pub fn destination(folder: &str, name_or_url: &str, own_folder: bool) -> String {
    let base = folder.trim_end_matches(['/', '\\']);
    match package_folder(name_or_url).filter(|_| own_folder) {
        Some(package) => {
            let separator = if base.contains('\\') { '\\' } else { '/' };
            let nested = format!("{separator}{package}");
            if base.to_lowercase().ends_with(&nested.to_lowercase()) { base.into() } else { format!("{base}{nested}") }
        }
        None => folder.to_string(),
    }
}

#[cfg(test)]
mod tests {
    use super::{destination, split_links};

    #[test]
    fn links_are_found_like_in_the_current_app() {
        for (text, links) in [
            ("https://a.test/x.zip https://b.test/y", vec!["https://a.test/x.zip", "https://b.test/y"]),
            ("https://a.test/x.ziphttps://b.test/y", vec!["https://a.test/x.zip", "https://b.test/y"]),
            ("https://s.test/?url=https://b.test/y", vec!["https://s.test/?url=https://b.test/y"]),
            ("https://s.test/go/https://b.test/y", vec!["https://s.test/go/https://b.test/y"]),
            ("See (https://a.test/x), then https://a.test/x.", vec!["https://a.test/x"]),
            ("<a href=\"https://a.test/x\">", vec!["https://a.test/x"]),
            ("magnet:?xt=urn:btih:abc", vec!["magnet:?xt=urn:btih:abc"]),
            ("pixeldrain.com/u/abc and www.site.zip", vec!["pixeldrain.com/u/abc", "www.site.zip"]),
            ("service.py#L6575 notes.md me@site.com a..b.com hello", vec![]),
            ("été https://a.test/é", vec!["https://a.test/é"]),
        ] {
            assert_eq!(split_links(text), links, "{text}");
        }
    }

    #[test]
    fn archive_parts_get_their_folder_once() {
        assert_eq!(destination("D:\\Files\\", "Film.part1.rar", true), "D:\\Files\\Film");
        assert_eq!(destination("D:\\Files\\film", "Film.part1.rar", true), "D:\\Files\\film");
        assert_eq!(destination("/files", "Film.part1.rar", false), "/files");
        assert_eq!(destination("/files", "Film.rar", true), "/files");
    }
}
