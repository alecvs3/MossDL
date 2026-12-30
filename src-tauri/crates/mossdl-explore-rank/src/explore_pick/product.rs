//! Does anything tie a file to the product that was asked for? Its name, label, address, page or site may.
//! Short forms count: 7z2606 for 7-Zip, AGS for Adventure Game Studio. A file without any tie is held at a low chance.

use std::collections::HashSet;
use std::sync::LazyLock;

use regex::Regex;

use super::clues::FileSeen;
use super::text::*;

fn set(words: &'static str) -> HashSet<&'static str> {
    words.split_whitespace().collect()
}

/// Words for what kind of thing or which build is wanted, not which product.
static GENERIC: LazyLock<HashSet<&'static str>> = LazyLock::new(|| set("a an the and or for of on to in with without from by its my your this that which not no one only any
app apps application software program tool tools utility client desktop mobile edition version versions release releases latest newest current stable official published
free full portable installer install setup download downloads file files package build builds source tarball zip exe msi dmg pkg deb rpm appimage apk tar gz xz bz2 jar iso archive binary
windows win mac macos osx apple silicon intel amd linux android ios ubuntu debian fedora bit 32bit 64bit x64 x86 arm arm64 chip chips series computer pc system regular single please want need
editor viewer player manager converter browser server driver drivers plugin extension add addon theme pack mod game suite studio pro lite plus cli gui
beta alpha nightly preview legacy old new get here now using m1 m2 m3 m4"));
/// Kinds of thing that are part of a name when capitalised: "Theme Converter".
static KINDS: LazyLock<HashSet<&'static str>> =
    LazyLock::new(|| set("editor viewer player manager converter browser server driver plugin extension theme pack mod game suite studio"));
static GAP: LazyLock<Regex> = LazyLock::new(|| re(r"[\s/]+"));
static POSSESSIVE: LazyLock<Regex> = LazyLock::new(|| re(r"['’]s$"));
static NUMBER: LazyLock<Regex> = LazyLock::new(|| re(r"^v?\d+(\.\d+)*$"));
static NUMBER_NAME: LazyLock<Regex> = LazyLock::new(|| re(r"^\d+-([a-z]+)$"));
static TOKEN: LazyLock<Regex> = LazyLock::new(|| re(r"[a-z0-9]+"));
static WORD: LazyLock<Regex> = LazyLock::new(|| re(r"[A-Za-z0-9]+"));
static CAMEL: LazyLock<Regex> = LazyLock::new(|| re(r"\b(?:[A-Z][a-z]+){3,}\b"));
static LEAD: LazyLock<Regex> = LazyLock::new(|| re(r"^\d*[a-z]+"));

fn squash(s: &str) -> String {
    s.to_lowercase().chars().filter(char::is_ascii_alphanumeric).collect()
}

fn tokens(s: &str) -> Vec<String> {
    TOKEN.find_iter(&unquote(s).to_lowercase()).map(|m| m.as_str().to_string()).collect()
}

/// WordCraft -> word, craft; HTMLEditor -> html, editor.
fn pieces(s: &str) -> Vec<String> {
    let c: Vec<char> = s.chars().collect();
    let run = |from: usize, f: fn(&char) -> bool| c[from..].iter().take_while(|x| f(x)).count();
    let (mut out, mut i) = (Vec::new(), 0);
    while i < c.len() {
        let upper = run(i, char::is_ascii_uppercase);
        let mut n = if upper <= 1 { run(i + upper, char::is_ascii_lowercase) } else { 0 };
        if n > 0 { n += upper; }
        if n == 0 && upper > 0 { n = if c.get(i + upper).is_some_and(char::is_ascii_lowercase) { upper - 1 } else { upper }; }
        if n == 0 { n = c[i..].iter().take_while(|x| x.is_numeric()).count(); }
        if n > 1 { out.push(c[i..i + n].iter().collect::<String>().to_lowercase()); }
        i += n.max(1);
    }
    out
}

struct Key {
    word: String,
    pieces: Vec<String>,
}

/// The distinctive words of the request.
fn keys(goal: &str) -> Vec<Key> {
    let mut out: Vec<Key> = Vec::new();
    for raw in GAP.split(wanted_part(goal)) {
        let t = raw.trim_matches(|c| ".,;:()[]'\"!?".contains(c));
        let t = POSSESSIVE.replace(t, "");
        let (w, low) = (squash(&t), t.to_lowercase());
        let named = KINDS.contains(w.as_str()) && t.chars().next().is_some_and(char::is_uppercase);
        let generic = |x: &str| GENERIC.contains(x) && !(named && KINDS.contains(x));
        let digits = |x: &str| !x.is_empty() && is_number(x);
        let all_generic = low.split(['-', '_']).all(|p| generic(p) || digits(p));
        let number_name = NUMBER_NAME.captures(&low).is_some_and(|c| !c[1].starts_with("bit"));
        if w.len() < 2 || digits(&w) || generic(&w) || NUMBER.is_match(&low) || (all_generic && !number_name) || out.iter().any(|k| k.word == w) {
            continue;
        }
        out.push(Key { word: w, pieces: pieces(&t) });
    }
    out
}

/// Short forms a file may use for the whole name.
fn initials(goal: &str) -> HashSet<String> {
    let w: Vec<&str> = WORD.find_iter(wanted_part(goal)).map(|m| m.as_str()).collect();
    let mut out = HashSet::new();
    for i in 0..w.len() {
        if GENERIC.contains(w[i].to_lowercase().as_str()) { continue; }
        for j in i + 3..=(i + 6).min(w.len()) {
            out.insert(w[i..j].iter().map(|x| &x[..1]).collect::<String>().to_lowercase());
        }
    }
    out.extend(CAMEL.find_iter(goal).map(|m| m.as_str().chars().filter(char::is_ascii_uppercase).collect::<String>().to_lowercase()));
    out
}

/// One letter added, dropped or changed.
fn near(a: &str, b: &str) -> bool {
    if a.len().abs_diff(b.len()) > 1 { return false; }
    let i = a.bytes().zip(b.bytes()).take_while(|(x, y)| x == y).count();
    let from = |s: &str, at: usize| s.get(at..).unwrap_or("").to_string();
    from(a, i + 1) == from(b, i + 1) || from(a, i + 1) == from(b, i) || from(a, i) == from(b, i + 1)
}

/// Is the word there, or an abbreviation or near spelling of it?
fn has(key: &Key, squashed: &str, tokens: &[String]) -> bool {
    let word = key.word.as_str();
    if squashed.contains(word) && (word.len() > 2 || tokens.iter().any(|t| t == word)) { return true; }
    if key.pieces.len() > 1 && key.pieces.iter().all(|p| squashed.contains(p.as_str())) && key.pieces.iter().any(|p| p.len() > 2) { return true; }
    tokens.iter().filter(|t| t.len() > 1 && !GENERIC.contains(t.as_str())).any(|t| {
        let a = LEAD.find(t).map_or("", |m| m.as_str());
        (a.len() >= 2 && !GENERIC.contains(a) && word.starts_with(a)
            && (a.len() >= 4 || a.bytes().any(|c| c.is_ascii_digit()) || a.len() as f64 >= 0.6 * word.len() as f64))
            || (word.len() >= 6 && t.len() >= 6 && (word.len() - 1..=word.len() + 1).any(|n| near(word, &t[..n.min(t.len())])))
    })
}

fn seen_in(keys: &[Key], text: &str) -> bool {
    let (squashed, tokens) = (squash(text), tokens(text));
    keys.iter().any(|k| has(k, &squashed, &tokens))
}

/// For each file, whether anything ties it to the product. True for all when the request names no product.
pub fn tied(goal: &str, files: &[FileSeen], start: &str) -> Vec<bool> {
    let keys = keys(goal);
    if keys.is_empty() { return vec![true; files.len()]; }
    let short: Vec<String> = initials(goal).into_iter().filter(|x| x.len() >= 3).collect();
    let host = start.split('/').next().unwrap_or("");
    let site_names_it = seen_in(&keys, host.rsplit_once('.').map_or(host, |(h, _)| h));
    let start_site = site_of(&format!("https://{start}"));
    files.iter().map(|f| {
        let address = f.url.split_once("://").map_or(f.url, |(_, r)| r).split('#').next().unwrap_or("");
        let own = format!("{} {} {}", unquote(f.name), first_chars(f.text, 200), unquote(address));
        let page = unquote(&page_key(f.page));
        let shortened = || {
            let (own, name) = (tokens(&own), tokens(&unquote(f.name)));
            short.iter().any(|x| own.contains(x) || name.iter().any(|t| t.starts_with(x.as_str())))
        };
        seen_in(&keys, &own) || seen_in(&keys, &page) || shortened()
            || (site_names_it && (site_of(f.url) == start_site || site_of(f.page) == start_site))
    }).collect()
}
