//! Turns a request and a list of links or files into the numbers the picker's trees read.
//! Column order is fixed by training; `explore_pick_cases.json` checks every value against it.

use std::collections::{HashMap, HashSet};
use std::sync::LazyLock;

use regex::Regex;

use super::text::*;

pub struct Link<'a> {
    pub url: &'a str,
    pub text: &'a str,
}

pub struct FileSeen<'a> {
    pub name: &'a str,
    pub url: &'a str,
    pub text: &'a str,
    /// The page the link was on.
    pub page: &'a str,
    /// How likely the search thought this link was, page chance included.
    pub value: f64,
}

pub const MATCH_COLUMNS: usize = 21;
const COMPARED_WITH_BEST: [usize; 5] = [0, 2, 4, 7, 9];

static NO_INSTALLER: LazyLock<Regex> = LazyLock::new(|| re(r"(?i)no installer"));
static ANGLE: LazyLock<Regex> = LazyLock::new(|| re(r"<\w+>"));
static HUB: LazyLock<Regex> =
    LazyLock::new(|| re(r"(?i)^(downloads?|download-app|get-app|getit|get|install|releases?)(\.(html?|php|aspx?))?$"));
static BUTTON: LazyLock<Regex> = LazyLock::new(|| re(r"(?i)download|release|get|install|version|archive|files?\b"));
static UNFINISHED: LazyLock<Regex> =
    LazyLock::new(|| re(r"(?i)alpha|beta|\brc\d*\b|nightly|preview|canary|insider|\bdev\b|debug|symbols|src|source"));
static NUMBERS: LazyLock<Regex> = LazyLock::new(|| re(r"[\d.]+"));
static EDITIONS: LazyLock<Vec<Regex>> = LazyLock::new(|| {
    [r"portable|\bport\b", r"setup|install", r"\bfree\b|lite", r"\bpro\b|premium", r"server|cli\b", r"source|\bsrc\b|tarball"]
        .iter().map(|p| re(&format!("(?i){p}"))).collect()
});
static TYPES: LazyLock<Vec<(String, Regex)>> = LazyLock::new(|| {
    ["exe", "msi", "zip", "dmg", "pkg", "deb", "rpm", "appimage", "apk", "tar", "7z", "iso", "jar"]
        .iter().map(|t| (format!(".{t}"), re(&format!(r"\b{t}\b")))).collect()
});

fn on(b: bool) -> f64 {
    f64::from(u8::from(b))
}

fn shares(a: &HashSet<&'static str>, b: &HashSet<&'static str>) -> bool {
    !a.is_disjoint(b)
}

fn starts_same(a: &Version, b: &Version) -> bool {
    a.starts_with(b) || b.starts_with(a)
}

/// True when no word naming the product appears in the file's name, link text or address.
pub fn never_mentioned(goal: &str, file: &FileSeen) -> bool {
    let plain = |s: &str| s.to_lowercase().chars().filter(char::is_ascii_alphanumeric).collect::<String>();
    let seen = plain(&format!("{}{}{}", file.name, file.text, file.url));
    let mut wanted = wanted_words(goal).into_iter().filter(|w| w.chars().count() > 2).peekable();
    wanted.peek().is_some() && !wanted.any(|w| seen.contains(&plain(&w)))
}

/// Request words against each link: name, version, system, chip, form and where it leads.
pub fn match_rows(goal: &str, links: &[Link], here: &str) -> Vec<Vec<f64>> {
    let wanted_text = wanted_part(goal);
    let (want, bad) = (wanted_words(goal), unwanted_words(goal));
    let g_ver = versions(wanted_text);
    let (g_sys, g_chip, g_kind) = (SYSTEM.hits(wanted_text), CHIP.hits(wanted_text), KIND.hits(wanted_text));
    let g_form = FORM.hits(&NO_INSTALLER.replace_all(wanted_text, "portable"));
    let strict: HashSet<&'static str> = g_form.iter().copied().filter(|f| *f != "installer").collect();
    let cover = |set: &HashSet<String>| {
        let n = want.iter().filter(|w| set.contains(*w) || (w.chars().count() > 4 && set.iter().any(|x| x.starts_with(w.as_str())))).count();
        n as f64 / want.len().max(1) as f64
    };
    struct Row { own: String, all: String, own_words: HashSet<String>, all_words: HashSet<String>, file: bool, versions: HashSet<Version>, cover: f64 }
    let rows: Vec<Row> = links.iter().map(|l| {
        let path = unquote(&ANGLE.replace_all(split_address(l.url).path, " "));
        let pieces: Vec<&str> = path.trim_matches('/').split('/').collect();
        let tail = pieces[pieces.len().saturating_sub(2)..].join(" ");
        let own = format!("{} {}", l.text, path.rsplit('/').next().unwrap_or("").replace('_', " "));
        let all = format!("{own} {tail} ").replace('_', " ");
        let all_words: HashSet<String> = words(&all).into_iter().collect();
        let mut v = versions(&own);
        if v.is_empty() { v = versions(&all); }
        Row { own_words: words(&own).into_iter().collect(), cover: cover(&all_words), file: is_file_path(&path), versions: v, own, all, all_words }
    }).collect();
    let top = rows.iter().map(|r| r.cover).fold(0.0, f64::max);
    let here_key = page_key(here);
    let hub: Vec<bool> = links.iter().map(|l| {
        let path = split_address(l.url).path;
        l.url.starts_with("http") && site_of(l.url) == site_of(here) && !is_file_path(path)
            && HUB.is_match(path.trim_end_matches('/').rsplit('/').next().unwrap_or("")) && page_key(l.url) != here_key
    }).collect();
    let any_hub = hub.iter().any(|h| *h);
    rows.iter().enumerate().map(|(i, r)| {
        let highest = r.versions.iter().max();
        let peer_top = rows.iter().filter(|p| (p.cover - r.cover).abs() < 0.26).filter_map(|p| p.versions.iter().max()).max();
        let mut sys = SYSTEM.hits(&r.own);
        if sys.is_empty() { sys = SYSTEM.hits(&r.all); }
        let (chip, kind, form) = (CHIP.hits(&r.own), KIND.hits(&r.all), FORM.hits(&r.own));
        let extra = r.own_words.iter().filter(|w| {
            !want.contains(w) && !STOP.contains(w.as_str()) && !is_number(w) && w.chars().count() > 2
                && SYSTEM.hits(w).is_empty() && !["arm", "bit", "win", "mac", "amd", "aarch"].contains(&w.as_str())
        }).count();
        let same = r.versions.iter().any(|a| g_ver.iter().any(|b| starts_same(a, b)));
        let sys_wrong = !g_sys.is_empty() && !sys.is_empty() && !shares(&g_sys, &sys);
        let chip_wrong = !g_chip.is_empty() && !chip.is_empty() && !shares(&g_chip, &chip);
        let other_version = !g_ver.is_empty() && !r.versions.is_empty() && !same;
        let form_wrong = (!strict.is_empty() && r.file && !shares(&strict, &form)) || (g_form.contains("installer") && form.contains("portable"));
        let url = links[i].url;
        let http = url.starts_with("http");
        vec![
            r.cover, on(top > 0.0 && r.cover >= top - 1e-9), cover(&r.own_words), extra.min(8) as f64 / 8.0,
            on(!g_ver.is_empty() && same), on(other_version), on(g_ver.is_empty() && highest.is_some() && highest < peer_top),
            on(shares(&g_sys, &sys)), on(sys_wrong), on(shares(&g_chip, &chip)), on(chip_wrong),
            on(shares(&g_form, &form)), on(form_wrong), on(kind.difference(&g_kind).next().is_some()),
            on(!bad.is_disjoint(&r.all_words)), on(r.file),
            on(hub[i]), on(any_hub && !hub[i]), on(http && page_key(url) == here_key && !split_address(url).has_fragment),
            on(!http), on(r.file && (sys_wrong || chip_wrong || other_version || form_wrong)),
        ]
    }).collect()
}

fn column_max(rows: &[Vec<f64>], c: usize) -> f64 {
    rows.iter().map(|r| r[c]).fold(f64::NEG_INFINITY, f64::max)
}

/// One row per link on a page, for "does this lead to the file?".
pub fn link_rows(goal: &str, links: &[Link], here: &str, start: &str) -> Vec<Vec<f64>> {
    let short: Vec<Link> = links.iter().map(|l| Link { url: l.url, text: first_chars(l.text, 200) }).collect();
    let base = match_rows(goal, &short, here);
    let best = COMPARED_WITH_BEST.map(|c| column_max(&base, c));
    let want = wanted_words(goal);
    let page = unquote(here).to_lowercase();
    let on_page = if want.is_empty() { 0.0 } else { want.iter().filter(|w| page.contains(w.as_str())).count() as f64 / want.len() as f64 };
    let files: Vec<bool> = links.iter().map(|l| is_file_path(split_address(l.url).path)).collect();
    let (any_file, count, start_site, here_site) = (on(files.iter().any(|f| *f)), links.len(), site_of(start), site_of(here));
    base.into_iter().zip(links).enumerate().map(|(i, (mut row, l))| {
        for (k, c) in COMPARED_WITH_BEST.iter().enumerate() { row.push(row[*c] - best[k]); }
        let (path, site) = (split_address(l.url).path, site_of(l.url));
        row.extend([
            on(BUTTON.is_match(l.text)), on(BUTTON.is_match(path)), on(site != start_site), on(site == here_site),
            path.trim_matches('/').split('/').count() as f64, l.text.split_whitespace().count().min(12) as f64,
            on(l.text.is_empty()), i as f64 / count as f64, on_page, any_file, count.min(200) as f64,
        ]);
        row
    }).collect()
}

/// One row per file, comparing the files with each other.
pub fn file_rows(goal: &str, files: &[FileSeen], start: &str) -> Vec<Vec<f64>> {
    let links: Vec<Link> = files.iter().map(|f| Link { url: f.url, text: first_chars(f.text, 200) }).collect();
    let base = match_rows(goal, &links, start);
    let best: Vec<f64> = (0..MATCH_COLUMNS).map(|c| column_max(&base, c)).collect();
    let (low, g_ver) = (goal.to_lowercase(), versions(wanted_part(goal)));
    let value: Vec<f64> = files.iter().map(|f| (f.value + 1e-4).ln()).collect();
    let top_value = value.iter().copied().fold(f64::NEG_INFINITY, f64::max);
    let label: Vec<String> = files.iter().map(|f| format!("{} {}", unquote(f.name), f.text)).collect();
    let ver: Vec<Option<Version>> = files.iter().zip(&label).map(|(f, l)| main_version(l).or_else(|| main_version(&unquote(f.url)))).collect();
    let newest = ver.iter().flatten().max();
    let family: Vec<String> = files.iter().map(|f| NUMBERS.replace_all(&f.name.to_lowercase(), "#").into_owned()).collect();
    let mut family_top: HashMap<&str, &Version> = HashMap::new();
    for (f, v) in family.iter().zip(&ver) {
        if let Some(v) = v { family_top.entry(f).and_modify(|t| *t = (*t).max(v)).or_insert(v); }
    }
    let want = wanted_words(goal);
    let sets: Vec<HashSet<String>> = label.iter().map(|l| words(l).into_iter().collect()).collect();
    let mut seen_in: HashMap<&str, usize> = HashMap::new();
    for w in sets.iter().flatten() { *seen_in.entry(w).or_default() += 1; }
    let asked_types: Vec<bool> = TYPES.iter().map(|(_, r)| r.is_match(&low)).collect();
    let any_type = asked_types.iter().any(|t| *t);
    let start_site = site_of(&format!("https://{start}"));
    let open = g_ver.is_empty();
    base.into_iter().enumerate().map(|(i, mut row)| {
        for c in 0..MATCH_COLUMNS { row.push(row[c] - best[c]); }
        let v = ver[i].as_ref();
        row.push(match v { Some(_) if open => on(v == newest), _ => 0.5 });
        row.push(on(open && v.is_some_and(|v| family_top.get(family[i].as_str()).is_some_and(|t| v < *t))));
        row.push(on(v.is_some_and(|v| g_ver.contains(v))));
        row.push(on(UNFINISHED.is_match(&label[i])) - on(UNFINISHED.is_match(&low)));
        for e in EDITIONS.iter() { row.push(on(e.is_match(&label[i])) * if e.is_match(&low) { 1.0 } else { -1.0 }); }
        let kind = TYPES.iter().position(|(ext, _)| files[i].name.ends_with(ext.as_str()));
        row.push(match kind { Some(k) if any_type => if asked_types[k] { 1.0 } else { -0.5 }, _ => 0.0 });
        row.push(want.iter().filter(|w| sets[i].contains(*w)).map(|w| 1.0 / seen_in[w.as_str()] as f64).sum());
        row.push(sets[i].iter().filter(|w| seen_in[w.as_str()] == 1 && !want.contains(w) && !is_number(w)).count() as f64 / 5.0);
        row.push(on(site_of(files[i].url) == start_site));
        row.extend([value[i], value[i] - top_value, i as f64]);
        row
    }).collect()
}
