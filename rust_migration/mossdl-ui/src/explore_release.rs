//! A file its host only knows by a generated id is shown under the release name of its page.
//! Same rules as src/lib/randomName.ts and releaseNames.ts.

use std::collections::{HashMap, HashSet};
use std::sync::{Arc, LazyLock};

use regex::Regex;

use crate::explore_node::*;

fn re(pattern: &str) -> Regex {
    Regex::new(pattern).expect("the pattern is valid")
}

static UUID: LazyLock<Regex> = LazyLock::new(|| re(r"(?i)^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"));
// The ending must survive a rename, or a split archive no longer unpacks: ".part1.rar", ".7z.001".
static ENDING: LazyLock<Regex> = LazyLock::new(|| re(r"(?i)^(.+?)((?:[._-]part\d+)?(?:\.(?:tar|7z|zip|rar))?\.[a-z0-9]{1,8})$"));
static PART: LazyLock<Regex> = LazyLock::new(|| re(r"(?i)[._-]part\d+\.|\.(?:\d{3}|[rz]\d{2,})$"));
static SPLIT: LazyLock<Regex> = LazyLock::new(|| re(r"\s+[»|–—·-]\s+"));
static DOWNLOAD: LazyLock<Regex> = LazyLock::new(|| re(r"(?i)\b(?:free\s+)?download\b"));
static NOT_A_RELEASE: LazyLock<Regex> = LazyLock::new(|| re(r"(?i)^(?:just a moment|index|home|error|access denied|\d{3}\b)"));

pub fn split_ending(name: &str) -> (String, String) {
    match ENDING.captures(name.trim()) {
        Some(found) => (found[1].to_string(), found[2].to_string()),
        None => (name.trim().to_string(), String::new()),
    }
}

/// Strict on purpose: a short code, a version or a date is a name.
pub fn is_random_name(name: &str) -> bool {
    let (stem, _) = split_ending(name);
    let bytes = stem.as_bytes();
    if UUID.is_match(&stem) {
        return true;
    }
    if bytes.len() >= 16 && bytes.iter().all(u8::is_ascii_hexdigit) {
        return bytes.iter().any(u8::is_ascii_digit) && bytes.iter().any(u8::is_ascii_alphabetic);
    }
    let switches = bytes.windows(2).filter(|w| w[0].is_ascii_digit() != w[1].is_ascii_digit()).count();
    bytes.len() >= 20
        && bytes.iter().all(u8::is_ascii_alphanumeric)
        && bytes.iter().any(u8::is_ascii_lowercase)
        && bytes.iter().any(u8::is_ascii_uppercase)
        && switches >= 8
}

/// The release a page is about, or "" when its title only names the site.
pub fn release_of(title: &str, url: &str) -> String {
    if url::Url::parse(url).map_or(true, |u| u.path() == "/") {
        return String::new();
    }
    let letters = |text: &str| text.to_lowercase().chars().filter(char::is_ascii_alphanumeric).collect::<String>();
    let site = letters(site_of(url).split('.').next().unwrap_or(""));
    let mut text = title.to_string();
    for (code, mark) in [("&#187;", "»"), ("&raquo;", "»"), ("&#8211;", "–"), ("&ndash;", "–"), ("&amp;", "&"), ("&#39;", "'"), ("&#039;", "'"), ("&#8217;", "'")] {
        text = text.replace(code, mark);
    }
    let first = SPLIT.split(&text).find(|part| site.is_empty() || !letters(part).contains(&site)).unwrap_or("");
    let clean = DOWNLOAD.replace_all(first, " ").replace(['\\', '/', ':', '*', '?', '"', '<', '>', '|'], " ");
    let words = clean.split_whitespace().collect::<Vec<_>>().join(" ");
    let name: String = words.trim_end_matches(['.', ' ']).chars().take(120).collect();
    let worded = name.as_bytes().windows(2).any(|w| w.iter().all(u8::is_ascii_alphabetic));
    if worded && !is_random_name(&name) && !NOT_A_RELEASE.is_match(&name) { name } else { String::new() }
}

/// For each look-up, the nearest page that names a release. A link protector's page never does.
fn releases(crawls: &[Crawl]) -> HashMap<&str, String> {
    let mut found = HashMap::new();
    for start in crawls {
        let mut seen = HashSet::new();
        let mut next = Some(start);
        while let Some(crawl) = next.filter(|c| seen.insert(&c.id)) {
            let page = crawl.page.as_ref().filter(|p| !p.tier_used.starts_with("protector"));
            let release = page.map(|p| release_of(&p.title, crawl.page_url())).unwrap_or_default();
            if !release.is_empty() {
                found.insert(start.id.as_str(), release);
                break;
            }
            next = crawl.parent.as_ref().and_then(|row| crawls.iter().find(|c| row.starts_with(&format!("m:{}:", c.id))));
        }
    }
    found
}

/// Renames in place. Parts of a set get the same base, and two different files never share a name.
pub fn name_by_release(tree: &mut [Arc<Node>], crawls: &[Crawl]) {
    let release = releases(crawls);
    if release.is_empty() {
        return;
    }
    let of = |n: &Node| match &n.origin {
        Origin::Matrix { crawl, .. } => release.get(crawl.as_str()).map(|name| (crawl.clone(), name.clone())),
        _ => None,
    };
    let mut random: Vec<(String, String, String, String)> = Vec::new(); // stem, ending, crawl, name
    walk(tree, &mut |n, _| {
        if let Some((crawl, name)) = of(n).filter(|_| n.is(NodeType::File) && is_random_name(&n.label)) {
            let (stem, ending) = split_ending(&n.label);
            random.push((stem, ending, crawl, name));
        }
    });
    let in_parts: HashSet<&String> = random.iter().filter(|r| PART.is_match(&r.1)).map(|r| &r.0).collect();
    // Parts of one release may come from several pages; anything else is compared within its page.
    let group = |stem: &String, crawl: &str, name: &str| if in_parts.contains(stem) { name.to_string() } else { format!("{crawl}|{name}") };
    let mut owner: HashMap<String, &String> = HashMap::new();
    let mut clashing = HashSet::new();
    for (stem, ending, crawl, name) in &random {
        let group = group(stem, crawl, name);
        if owner.insert(format!("{group}|{}", ending.to_lowercase()), stem).is_some_and(|other| other != stem) {
            clashing.insert(group);
        }
    }
    let mut bases: HashMap<String, String> = HashMap::new();
    for (stem, _, crawl, name) in &random {
        let clash = clashing.contains(&group(stem, crawl, name));
        let short: String = stem.chars().take(8).collect();
        bases.insert(stem.clone(), if clash { format!("{name} [{short}]") } else { name.clone() });
    }
    walk_mut(tree, &mut |n| {
        let random = is_random_name(&n.label);
        let (stem, ending) = split_ending(&n.label);
        if n.is(NodeType::Folder) && random {
            if let Some(base) = bases.get(&n.label).or(bases.get(&stem)) {
                n.host_name = std::mem::replace(&mut n.label, base.clone());
            }
        } else if let Some((_, name)) = of(n) {
            if n.is(NodeType::File) && random {
                let base = bases.get(&stem).cloned().unwrap_or(name);
                n.host_name = std::mem::replace(&mut n.label, format!("{base}{ending}"));
                n.release = base;
            } else if !n.is(NodeType::File) || n.link_text {
                n.release = name;
            }
        }
    });
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn generated_names_are_told_from_real_ones() {
        for (name, random) in [
            ("0f8fad5b-d9cb-469f-a165-70867728950e.zip", true),
            ("a1b2c3d4e5f60718.part1.rar", true),
            ("ubuntu-26.04-desktop.iso", false),
            ("20261227.zip", false),
        ] {
            assert_eq!(is_random_name(name), random, "{name}");
        }
        assert_eq!(split_ending("x.part1.rar"), ("x".into(), ".part1.rar".into()));
    }

    #[test]
    fn a_page_title_gives_the_release() {
        assert_eq!(release_of("Big Buck Bunny Free Download - Example", "https://example.com/bbb"), "Big Buck Bunny");
        assert_eq!(release_of("Example", "https://example.com/bbb"), "");
        assert_eq!(release_of("Big Buck Bunny", "https://example.com/"), "");
    }
}
