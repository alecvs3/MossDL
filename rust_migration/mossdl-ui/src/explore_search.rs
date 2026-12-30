//! Explore's search language, as in src/figma/pages/explore/exploreSearch.ts. Words match
//! anything a row shows; filters narrow by one property. Everything must match, "-" excludes,
//! quotes keep words together: `ubuntu iso -beta host:archive.org size:>500mb "release candidate"`.

use std::collections::HashSet;
use std::sync::LazyLock;

use regex::Regex;

use crate::explore_node::*;
use crate::file_kind::kind_named;
use crate::i18n::t;

/// Filters offered in the search bar's help menu: what to insert, and an example.
/// What each entry types, and its example or the key of its explanation.
pub const SEARCH_HELP: &[(&str, &str)] = &[
    ("type:", "type:video, type:archives"),
    ("ext:", "native.searchExt"),
    ("host:", "host:gofile.io"),
    ("size:>", "size:>500mb, size:<2gb, size:10-50mb"),
    ("match:>", "native.searchMatch"),
    ("url:", "native.searchUrl"),
    ("via:", "native.searchVia"),
    ("added:<", "added:<2h, added:>3d"),
    ("is:", "is:best, new, queued, selected, file, page, link, failed, low"),
    ("-", "native.searchExclude"),
    ("\"\"", "native.searchExact"),
];

/// Facts about a row the tree does not hold itself.
#[derive(Clone, Debug, Default)]
pub struct Probe {
    pub queued: HashSet<String>,
    pub selected: HashSet<String>,
    pub fresh: HashSet<String>,
    pub now_ms: f64,
}

type Test = Box<dyn Fn(&Node, &Probe) -> bool>;

pub struct Search {
    tests: Vec<(bool, Test)>,
    /// Names the row itself, so what lies under a matching page stays visible.
    pub text_only: bool,
}

const MB: f64 = 1024.0 * 1024.0;
const UNITS: &[(&str, f64)] = &[
    ("", MB), ("b", 1.0), ("k", 1024.0), ("kb", 1024.0), ("m", MB), ("mb", MB),
    ("g", 1024.0 * MB), ("gb", 1024.0 * MB), ("t", MB * MB), ("tb", MB * MB),
];
const AGES: &[(&str, f64)] = &[("", 3.6e6), ("m", 6e4), ("min", 6e4), ("h", 3.6e6), ("d", 8.64e7), ("w", 6.048e8)];
const PLAIN: &[(&str, f64)] = &[("", 1.0)];

type Units = &'static [(&'static str, f64)];

/// "500mb" to bytes. Without a unit, sizes are megabytes and ages are hours.
fn amount(text: &str, units: Units) -> Option<f64> {
    let split = text.find(|c: char| c.is_ascii_alphabetic()).unwrap_or(text.len());
    let (number, unit) = text.split_at(split);
    let plain = number.starts_with(|c: char| c.is_ascii_digit()) && number.ends_with(|c: char| c.is_ascii_digit());
    let scale = units.iter().find(|(name, _)| *name == unit)?.1;
    plain.then(|| number.parse::<f64>().ok()).flatten().map(|n| n * scale)
}

/// ">80", "<=2gb", "10-50mb" or a bare value (meaning "at least").
fn range(text: &str, units: Units) -> Option<Box<dyn Fn(f64) -> bool>> {
    for (op, test) in [
        (">=", (|v, l| v >= l) as fn(f64, f64) -> bool),
        ("<=", |v, l| v <= l),
        (">", |v, l| v > l),
        ("<", |v, l| v < l),
        ("=", |v, l| v == l),
    ] {
        if let Some(body) = text.strip_prefix(op) {
            let limit = amount(body.trim(), units)?;
            return Some(Box::new(move |v| test(v, limit)));
        }
    }
    if let Some((low, high)) = text.split_once('-') {
        let own_unit = low.contains(|c: char| c.is_ascii_alphabetic());
        let unit = high.find(|c: char| c.is_ascii_alphabetic()).map_or("", |at| &high[at..]);
        let low = amount(&format!("{low}{}", if own_unit { "" } else { unit }), units)?;
        let high = amount(high, units)?;
        return Some(Box::new(move |v| v >= low && v <= high));
    }
    let limit = amount(text, units)?;
    Some(Box::new(move |v| v >= limit))
}

fn searchable(n: &Node) -> String {
    let kind = if n.kind.is_empty() { "" } else { kind_named(&n.kind).label };
    let tag = n.tag.as_ref().map_or("", |(_, text)| text);
    let via = if n.via.is_empty() { "" } else { t(via_key(n.via)) };
    [&n.label, &n.url, &n.host, &n.sub, &n.meta, &n.ext, kind, tag, n.via, via].join("\n").to_lowercase()
}

fn is_test(value: &str) -> Option<Test> {
    Some(match value {
        "best" => Box::new(|n, _| n.best),
        "new" => Box::new(|n, p| p.fresh.contains(&n.id)),
        "queued" => Box::new(|n, p| p.queued.contains(&n.id)),
        "selected" => Box::new(|n, p| p.selected.contains(&n.id)),
        "file" => Box::new(|n, _| n.is(NodeType::File)),
        "page" => Box::new(|n, _| n.is_header()),
        "folder" => Box::new(|n, _| n.is(NodeType::Folder)),
        "link" => Box::new(|n, _| matches!(n.kind_of_row, NodeType::Link | NodeType::Button | NodeType::Step)),
        "failed" => Box::new(|n, _| matches!(n.tag, Some((Tone::Danger, _)))),
        "low" => Box::new(|n, _| n.low),
        _ => return None,
    })
}

/// The word for how a site came to be listed; the value itself stays as the search knows it.
pub fn via_key(via: &str) -> &'static str {
    match via {
        "Captured" => "native.viaCaptured",
        "Pasted" => "native.viaPasted",
        _ => "native.viaExplored",
    }
}

fn came_via(n: &Node) -> &'static str {
    match n.origin {
        _ if !n.via.is_empty() => n.via,
        Origin::Crawl(_) | Origin::Matrix { .. } => "explored",
        Origin::Capture { .. } => "captured",
        Origin::Entry { .. } => "pasted",
        Origin::None => "",
    }
}

/// A filter's test, or None when the text is not a usable filter.
fn filter(key: &str, value: &str) -> Option<Test> {
    if value.is_empty() {
        return None;
    }
    let text = value.to_string();
    let any: Vec<String> = value.split(',').filter(|v| !v.is_empty()).map(str::to_string).collect();
    Some(match key {
        "type" | "kind" => Box::new(move |n, _| {
            !n.kind.is_empty() && any.iter().any(|v| n.kind.starts_with(v) || kind_named(&n.kind).label.to_lowercase().starts_with(v))
        }),
        "ext" => Box::new(move |n, _| any.iter().any(|v| n.ext.eq_ignore_ascii_case(v.trim_start_matches('.')))),
        "host" | "site" => Box::new(move |n, _| any.iter().any(|v| n.host.to_lowercase().contains(v))),
        "url" => Box::new(move |n, _| n.url.to_lowercase().contains(&text)),
        "name" => Box::new(move |n, _| n.label.to_lowercase().contains(&text)),
        "via" => Box::new(move |n, _| any.iter().any(|v| came_via(n).to_lowercase().starts_with(v))),
        "is" => return is_test(value),
        "size" => {
            let test = range(value, UNITS)?;
            Box::new(move |n, _| n.size.is_some_and(|size| test(size as f64)))
        }
        "match" => {
            let test = range(value.trim_end_matches('%'), PLAIN)?;
            Box::new(move |n, _| n.score.is_some_and(|score| test(score as f64)))
        }
        "added" => {
            let test = range(value, AGES)?;
            Box::new(move |n, p| n.added_at.is_some_and(|at| test(p.now_ms - at)))
        }
        _ => return None,
    })
}

impl Search {
    pub fn new(query: &str) -> Self {
        static TOKEN: LazyLock<Regex> = LazyLock::new(|| Regex::new(r#"-?(?:[a-z]+:)?"[^"]*"?|\S+"#).unwrap());
        let mut search = Self { tests: vec![], text_only: true };
        for token in TOKEN.find_iter(&query.to_lowercase()) {
            let token = token.as_str();
            let not = token.len() > 1 && token.starts_with('-');
            let body = if not { &token[1..] } else { token };
            let clean = |s: &str| {
                let s = s.strip_prefix('"').unwrap_or(s);
                s.strip_suffix('"').unwrap_or(s).to_string()
            };
            let split = body.split_once(':').filter(|(key, _)| !key.is_empty() && key.bytes().all(|b| b.is_ascii_lowercase()));
            let named = split.and_then(|(key, value)| filter(key, &clean(value)));
            // A half-typed filter ("size:>") must not blank the list.
            if named.is_none() && split.is_some_and(|(_, value)| value.bytes().all(|b| b"<>=".contains(&b))) {
                continue;
            }
            let text = clean(body);
            if named.is_none() && text.is_empty() {
                continue;
            }
            search.text_only &= named.is_none() && !not;
            search.tests.push((not, named.unwrap_or_else(|| Box::new(move |n, _| searchable(n).contains(&text)))));
        }
        search
    }

    pub fn is_empty(&self) -> bool {
        self.tests.is_empty()
    }

    pub fn matches(&self, n: &Node, probe: &Probe) -> bool {
        self.tests.iter().all(|(not, test)| test(n, probe) != *not)
    }
}

/// A single pasted address: Enter explores it instead of searching for it.
pub fn as_url(query: &str) -> Option<&str> {
    let query = query.trim();
    let lower = query.to_ascii_lowercase();
    let web = lower.starts_with("http://") || lower.starts_with("https://");
    (web && !query.contains(char::is_whitespace) && query.len() > 8).then_some(query)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn every_operator_narrows() {
        let file = Node {
            kind: "video".into(), ext: "mkv".into(), host: "gofile.io".into(), url: "https://gofile.io/d/AbC".into(),
            size: Some(700 * 1024 * 1024), score: Some(90), best: true, added_at: Some(0.0),
            ..Node::new("f", NodeType::File, "Big Buck Bunny.mkv", Origin::Entry { id: "1".into() })
        };
        let probe = Probe { selected: HashSet::from(["f".into()]), now_ms: 2.0 * 3.6e6, ..Default::default() };
        for (query, hit) in [
            ("bunny big", true), ("\"buck big\"", false), ("\"big buck\"", true), ("bunny -mkv", false), ("-\"big buck\"", false),
            ("type:video", true), ("type:archives,video", true), ("type:audio", false), ("ext:.mkv,zip", true), ("host:gofile", true),
            ("-host:gofile", false), ("url:/d/abc", true), ("size:>500mb", true), ("size:>500", true), ("size:<500mb", false),
            ("size:0.5-1gb", true), ("size:10-50mb", false), ("match:>80", true), ("match:>=95%", false), ("via:pasted", true),
            ("via:explored", false), ("added:<3h", true), ("added:>1d", false), ("is:best", true), ("is:selected", true),
            ("is:queued", false), ("is:page", false), ("size:>", true), ("foo:bar", false), ("", true), ("https://gofile.io/d/abc", true),
        ] {
            assert_eq!(Search::new(query).matches(&file, &probe), hit, "{query}");
        }
        assert!(Search::new("size:>").is_empty());
        assert!(Search::new("bunny").text_only && !Search::new("bunny is:best").text_only);
    }

    #[test]
    fn only_one_address_is_an_address() {
        assert_eq!(as_url(" https://a.test/x "), Some("https://a.test/x"));
        assert_eq!(as_url("https://a.test b"), None);
        assert_eq!(as_url("bunny"), None);
    }
}
