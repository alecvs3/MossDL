//! How much a link is worth beyond what the link trees say: copies in other languages and unrelated sites count for less.

use std::collections::HashSet;
use std::sync::LazyLock;

use super::clues::{never_mentioned, FileSeen};
use super::text::{is_file_path, site_of, split_address};

const UNRELATED_SITE: f64 = 0.25;
const OTHER_LANGUAGE: f64 = 0.2;
/// A profile or home page on another site.
const FRONT_PAGE_ELSEWHERE: f64 = 0.25;

static LANGUAGES: LazyLock<HashSet<&'static str>> = LazyLock::new(|| {
    "ar be bg bn bs ca cs cy da de el es et eu fa fi fr gl he hi hr hu hy id is it ja jp ka kk km ko kr lt lv mk ms nb nl no pl pt ro ru sk sl sq sr sv sw th tl tr uk ua ur uz vi zh cn tw cz br"
        .split(' ').collect()
});

fn folders(url: &str) -> impl Iterator<Item = &str> {
    split_address(url).path.split('/').filter(|s| !s.is_empty())
}

/// Language code among the first three folders; None for English or unmarked.
fn language(url: &str) -> Option<String> {
    folders(url).take(3).find_map(|s| {
        let low = s.to_ascii_lowercase();
        let (code, region) = low.split_once(['-', '_']).unwrap_or((&low, "xx"));
        let plain = (2..=4).contains(&region.len()) && region.bytes().all(|c| c.is_ascii_lowercase());
        (plain && LANGUAGES.contains(code)).then(|| code.to_string())
    })
}

/// `start` is the full address of the page the search began on.
pub fn weight(goal: &str, start: &str, url: &str, text: &str) -> f64 {
    let elsewhere = site_of(url) != site_of(start);
    let mut w = 1.0;
    if elsewhere && never_mentioned(goal, &FileSeen { name: "", url, text, page: "", value: 0.0 }) {
        w *= UNRELATED_SITE;
    }
    if is_file_path(split_address(url).path) { return w; }
    let lang = language(url);
    if lang.is_some() && lang != language(start) { w *= OTHER_LANGUAGE; }
    if elsewhere && folders(url).count() <= 2 { w *= FRONT_PAGE_ELSEWHERE; }
    w
}
