//! File names, extensions and MIME types, read from `engine/file_types.json`.
//!
//! The Python twin is `engine/file_types.py` with `engine/file_classifier.py`;
//! `tests/file_type_cases.json` runs the same cases through both.

use serde_json::Value;
use std::{
    collections::{HashMap, HashSet},
    sync::OnceLock,
};

struct Table {
    extensions: HashMap<&'static str, &'static str>,
    file_names: HashMap<&'static str, &'static str>,
    mime: HashMap<&'static str, &'static str>,
    generic: HashSet<&'static str>,
    pages: HashSet<&'static str>,
    domain_like: HashSet<&'static str>,
    unfinished: HashSet<&'static str>,
    uncategorized: HashSet<&'static str>,
}

fn table() -> &'static Table {
    static JSON: OnceLock<Value> = OnceLock::new();
    static TABLE: OnceLock<Table> = OnceLock::new();
    TABLE.get_or_init(|| {
        let json = JSON.get_or_init(|| {
            serde_json::from_str(include_str!("../../../../engine/file_types.json"))
                .expect("embedded engine/file_types.json must be valid JSON")
        });
        let words = |key: &str| json[key].as_str().unwrap_or_default().split(' ').collect();
        let list = |key: &str| json[key].as_array().into_iter().flatten().filter_map(Value::as_str).collect();
        let pairs = |key: &str| {
            json[key]
                .as_object()
                .into_iter()
                .flatten()
                .filter_map(|(k, v)| Some((k.as_str(), v.as_str()?)))
                .collect::<HashMap<_, _>>()
        };
        let mut extensions = HashMap::new();
        for (category, names) in pairs("categories") {
            for name in names.split(' ') {
                extensions.insert(name, category);
            }
        }
        Table {
            extensions,
            file_names: pairs("file_names"),
            mime: pairs("mime"),
            generic: list("mime_generic"),
            pages: list("mime_pages"),
            domain_like: words("domain_like"),
            unfinished: words("unfinished"),
            uncategorized: words("uncategorized"),
        }
    })
}

fn split(name: &str) -> (&str, &str) {
    match name.rsplit_once('.') {
        Some((stem, suffix)) if !stem.is_empty() && !suffix.is_empty() => (stem, suffix),
        _ => (name, ""),
    }
}

fn digits(s: &str) -> bool {
    !s.is_empty() && s.bytes().all(|b| b.is_ascii_digit())
}

/// `.r00`, `.z01`, `.7z.0001` and `.001`, but not the end of a version (`app-1.250`).
fn is_split_volume(lower: &str) -> bool {
    let (stem, suffix) = split(lower);
    if let Some(number) = suffix.strip_prefix(['r', 'z']) {
        return digits(number) && matches!(number.len(), 2 | 3);
    }
    if !digits(suffix) || !(2..=4).contains(&suffix.len()) {
        return false;
    }
    let inner = split(stem).1;
    if matches!(table().extensions.get(inner), Some(&("archives" | "disk_images"))) {
        return true;
    }
    suffix.len() == 3 && suffix.starts_with('0') && !digits(inner)
}

fn without_copy_number(name: &str) -> &str {
    if let Some((stem, number)) = name.strip_suffix(')').and_then(|n| n.rsplit_once('(')) {
        if digits(number) && number.len() <= 3 {
            return stem.trim_end();
        }
    }
    name
}

/// The last path part, without a copy number or an unfinished-download suffix.
fn clean_name(value: &str) -> &str {
    let leaf = value.trim().rsplit(['/', '\\']).next().unwrap_or_default();
    let mut name = without_copy_number(leaf.trim_end_matches(['.', ' ']));
    loop {
        let (stem, suffix) = split(name);
        if !table().unfinished.contains(suffix.to_lowercase().as_str()) || name_category(stem).is_none() {
            return name;
        }
        name = stem;
    }
}

pub fn name_category(name: &str) -> Option<&'static str> {
    let lower = name.to_lowercase();
    let t = table();
    t.file_names
        .get(lower.as_str())
        .or_else(|| t.extensions.get(split(&lower).1))
        .copied()
        .or_else(|| is_split_volume(&lower).then_some("archives"))
}

pub fn extension_category(ext: &str) -> Option<&'static str> {
    table().extensions.get(ext.to_ascii_lowercase().as_str()).copied()
}

pub fn is_domain_like(name: &str) -> bool {
    let lower = name.to_ascii_lowercase();
    let suffix = split(&lower).1;
    !suffix.is_empty() && table().domain_like.contains(suffix)
}

fn suffix_of(name: &str) -> String {
    split(name).1.to_lowercase()
}

fn decode(value: &str) -> String {
    // form_urlencoded reads "+" as a space; a path or fragment does not.
    url::form_urlencoded::parse(format!("={}", value.replace('+', "%2B").replace('&', "%26")).as_bytes())
        .next()
        .map(|(_, v)| v.into_owned())
        .unwrap_or_default()
}

fn url_names(value: &str, hints: bool) -> Vec<String> {
    let Ok(parsed) = url::Url::parse(value) else { return Vec::new() };
    if !matches!(parsed.scheme(), "http" | "https" | "ftp" | "ftps" | "file") {
        return Vec::new();
    }
    let segments: Vec<String> = parsed.path().split('/').filter(|p| !p.is_empty()).map(decode).collect();
    let mut names: Vec<String> = segments.last().cloned().into_iter().collect();
    if let Some(fragment) = parsed.fragment().filter(|f| f.contains('.')) {
        if names.first().is_none_or(|n| split(n).1.is_empty()) {
            names.push(decode(fragment.trim()));
        }
    }
    if hints {
        let query: HashMap<String, String> =
            parsed.query_pairs().map(|(k, v)| (k.to_lowercase(), v.into_owned())).collect();
        for key in ["filename", "file", "file_name", "fname", "name", "fn", "title"] {
            names.extend(query.get(key).filter(|v| v.contains('.')).cloned());
        }
        if segments.len() > 1 {
            names.push(segments[segments.len() - 2].clone());
        }
    }
    names.iter().map(|n| clean_name(n).to_owned()).filter(|n| !n.is_empty()).collect()
}

fn mime_category(mime: &str) -> Option<&'static str> {
    if let Some(ext) = table().mime.get(mime) {
        return table().extensions.get(ext).copied();
    }
    match mime.split('/').next()? {
        "video" => Some("video"),
        "audio" => Some("audio"),
        "image" => Some("pictures"),
        "font" => Some("fonts"),
        "model" => Some("models_3d"),
        "text" => Some("documents"),
        _ => None,
    }
}

/// Preferred `.ext` for a MIME type from `engine/file_types.json`, or `""` when unknown.
pub fn extension_for_mime(mime: &str) -> &'static str {
    let base = mime.split(';').next().unwrap_or("").trim().to_ascii_lowercase();
    table().mime.get(base.as_str()).copied().unwrap_or("")
}

/// Whether a link's address itself ends in a downloadable file's name.
///
/// Text formats are left out: sites serve pages under .md, .txt or .js names.
pub fn is_file_link(url: &str) -> bool {
    let Some(name) = url_names(url, false).into_iter().next() else { return false };
    let suffix = suffix_of(&name);
    table().uncategorized.contains(suffix.as_str())
        || matches!(suffix.as_str(), "pdf" | "docx" | "xlsx" | "pptx")
        || name_category(&name).is_some_and(|c| !matches!(c, "code_data" | "documents" | "checksums" | "torrents"))
            && !table().domain_like.contains(suffix.as_str())
}

/// Category of a file. See `classify_file` in `engine/file_classifier.py` for the rules.
pub fn classify(mime: Option<&str>, filename: Option<&str>, source_url: Option<&str>, link_hints: bool) -> &'static str {
    let mime = mime.map(|m| m.split(';').next().unwrap_or("").trim().to_lowercase()).unwrap_or_default();
    let useful = Some(mime.as_str()).filter(|m| !m.is_empty() && !table().generic.contains(m));
    let link_names = source_url.map(|u| url_names(u, false)).unwrap_or_default();

    let mut found = None;
    if let Some(value) = filename.filter(|f| !f.is_empty()) {
        let names = if value.contains("://") { url_names(value, false) } else { vec![clean_name(value).to_owned()] };
        found = names.iter().find_map(|name| {
            let category = name_category(name)?;
            let suffix = suffix_of(name);
            let site_name = useful.is_none()
                && table().domain_like.contains(suffix.as_str())
                && !link_names.iter().any(|n| suffix_of(n) == suffix);
            (!site_name).then_some(category)
        });
    }
    found = found.or_else(|| link_names.iter().find_map(|n| name_category(n)));
    if found.is_none() && link_hints {
        found = source_url.and_then(|u| url_names(u, true).iter().find_map(|n| name_category(n)));
    }

    let Some(mime) = useful else { return found.unwrap_or("other") };
    if table().pages.contains(mime) {
        return if found.is_some() { "other" } else { "documents" };
    }
    let from_mime = mime_category(mime);
    let Some(category) = found else { return from_mime.unwrap_or("other") };
    let media = matches!(mime.split('/').next(), Some("video" | "audio" | "image" | "font" | "model"));
    // Pairs (by MIME, by name) where the name says more; see `_NAME_IS_FINER` in Python.
    let name_is_finer = |m| {
        matches!((m, category), ("audio" | "video", "music") | ("music", "audio") | ("music" | "video", "subtitles"))
    };
    match from_mime {
        Some(m) if media && table().mime.contains_key(mime) && m != category && !name_is_finer(m) => m,
        _ => category,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn shared_cases() {
        let cases: Vec<Value> =
            serde_json::from_str(include_str!("../../../../tests/file_type_cases.json")).unwrap();
        assert!(cases.len() > 40);
        for case in &cases {
            let got = classify(
                case["mime"].as_str(),
                case["filename"].as_str(),
                case["url"].as_str(),
                case["hints"].as_bool().unwrap_or(false),
            );
            assert_eq!(got, case["kind"].as_str().unwrap(), "{case}");
        }
    }

    #[test]
    fn every_extension_has_one_category() {
        let raw: Value = serde_json::from_str(include_str!("../../../../engine/file_types.json")).unwrap();
        let listed: usize =
            raw["categories"].as_object().unwrap().values().map(|v| v.as_str().unwrap().split(' ').count()).sum();
        assert_eq!(listed, table().extensions.len());
    }
}
