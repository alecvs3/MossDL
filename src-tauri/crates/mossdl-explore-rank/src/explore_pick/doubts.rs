//! Counts what speaks against a file: wrong system, chip or package, a beta, an old version, a press kit.
//! The file trees and the "none of these" chance both read this count, so changing a rule means retraining.
//! Patterns bounded by letters consume the neighbouring character, which is the same thing for a yes/no question.

use std::collections::{BTreeSet, HashSet};
use std::sync::LazyLock;

use regex::Regex;

use super::clues::FileSeen;
use super::text::*;

/// `p` with no letter directly before or after it.
fn whole(p: &str) -> String {
    format!("(?:^|[^a-z])(?:{p})(?:[^a-z]|$)")
}

type Names = Vec<(&'static str, Regex)>;

fn names(rows: &[(&'static str, String)]) -> Names {
    rows.iter().map(|(k, p)| (*k, re(p))).collect()
}

fn found(text: &str, table: &Names) -> HashSet<&'static str> {
    table.iter().filter(|(_, p)| p.is_match(text)).map(|(k, _)| *k).collect()
}

static EXTENSION: LazyLock<Regex> = LazyLock::new(|| re(r"\.(tar\.(?:gz|xz|bz2|zst)|[a-z0-9]{2,8})$"));
static RULED_OUT: LazyLock<Regex> = LazyLock::new(|| re(r"\b(?:not|no|without|non)[- ]+(?:the |a |an )?[a-z]+"));
static UNFINISHED: LazyLock<Regex> = LazyLock::new(|| {
    re(r"(?:^|[^a-z])((?:alpha|beta|nightly|preview)s?|(?:rc|dev|pre)[-_.]?\d*)(?:[^a-z]|$)|(\d\.\d+b)(?:[^a-z0-9]|$)")
});
static OLD: LazyLock<Regex> =
    LazyLock::new(|| re(&whole("previous|old|older|oldversions?|archives?|legacy|deprecated|obsolete|history")));
/// GitHub and GitLab serve current source code from ".../archive/...", which is not a folder of old versions.
static SOURCE_ARCHIVE: LazyLock<Regex> = LazyLock::new(|| re(r"/(?:-/)?archive(?:/refs/(?:tags|heads))?(/|$)"));
static ANCIENT: LazyLock<Regex> = LazyLock::new(|| {
    re(r"(?:^|[^a-z])win(?:dows)?[- ]?(?:3\.\d|9x|95|98|me|nt|2000|xp|vista)(?:[^a-z0-9]|$)|\bms-?dos\b|powerpc|\bppc\b|win(?:dows)?[-_ ]?7(?:[^\d.]|$)|el[-_ ]?capitan")
});
static CHIP_NAMED: LazyLock<Names> = LazyLock::new(|| {
    names(&[
        ("arm", format!("arm64|aarch64|armv\\d|armhf|{}|apple[- _]?silicon", whole("arm"))),
        ("x64", format!("x64|x86[_-]64|amd64|{}|win64|64[- _]?bit", whole("intel"))),
        ("x86", r"32[- _]?bit|i[36]86|win32".into()),
    ])
});
static X86: LazyLock<Regex> = LazyLock::new(|| re(r"(?:^|[^a-z0-9])x86"));
static THEN_64: LazyLock<Regex> = LazyLock::new(|| re(r"^[_-]?64"));
static CHIP_ASKED: LazyLock<Names> = LazyLock::new(|| {
    names(&[
        ("arm", r"arm64|aarch64|\barm\b|apple silicon|\bm[1-9]\b|m-series".into()),
        ("x64", r"x64|x86[_-]64|amd64|\bintel\b|\bamd\b|64[- ]?bit".into()),
        ("x86", r"\bx86\b|32[- ]?bit".into()),
    ])
});
static LINUX_NAMES: LazyLock<Regex> =
    LazyLock::new(|| re(r"debian|ubuntu|\bmint\b|fedora|red ?hat|\brhel\b|opensuse|raspberry"));
static DISTRO: LazyLock<Names> = LazyLock::new(|| {
    names(&[("deb", r"debian|ubuntu|\bmint\b|raspberry".into()), ("rpm", r"fedora|red ?hat|\brhel\b|opensuse".into())])
});
static NOT_THE_PROGRAM: LazyLock<Regex> = LazyLock::new(|| {
    re(r"(?:^|[^a-z])((?:press|media)[-_ ]?kit|(?:user[-_ ]?)?(?:manual|guide)|(?:documentation|wallpapers?|checksums?|debug[-_ ]?symbols|soundtrack))(?:[^a-z]|$)")
});
static SPOKEN: LazyLock<Names> = LazyLock::new(|| {
    let rows = [
        ("en", "english"), ("de", "german|deutsch"), ("fr", "french|français|francais"), ("es", "spanish|español|espanol"),
        ("it", "italian|italiano"), ("pt", "portuguese|português|portugues"), ("ru", "russian|русский"), ("pl", "polish|polski"),
        ("nl", "dutch|nederlands"), ("ja", "japanese|日本語"), ("ko", "korean|한국어"), ("zh", "chinese|中文"),
    ];
    names(&rows.map(|(k, w)| (k, format!(r"(?:^|[\W\d_])(?:{w})(?:[\W\d_]|$)"))))
});
static NAME_LANGUAGE: LazyLock<Regex> = LazyLock::new(|| re(r"[-_.]([a-z]{2})(?:[-_][a-z]{2})?$"));
static DAY_FIRST: LazyLock<Regex> = LazyLock::new(|| re(r"(?:^|\D)(\d{1,2})-(\d{1,2})-((?:19|20)\d\d)(?:\D|$)"));
static DOTTED: LazyLock<Regex> = LazyLock::new(|| re(r"\d+(?:[._]\d+)+"));
static DIGITS: LazyLock<Regex> = LazyLock::new(|| re(r"\d+"));
static LETTERS: LazyLock<Regex> = LazyLock::new(|| re(r"[a-z]+"));
static PORTABLE: LazyLock<Regex> = LazyLock::new(|| re(r"portable|no[- ]installer|standalone"));
static PORTABLE_ASKED: LazyLock<Regex> = LazyLock::new(|| re(r"portable|no[- ]installer"));
static SETUP: LazyLock<Regex> = LazyLock::new(|| re(r"setup|install"));
static SETUP_ASKED: LazyLock<Regex> = LazyLock::new(|| re(r"installer|\bsetup\b"));
static ARCHIVE_ASKED: LazyLock<Regex> = LazyLock::new(|| re(&whole("archive")));
/// Not when joined to a name: "7-Zip" and "7zip" do not ask for a .zip.
static PACKAGE_ASKED: LazyLock<Names> = LazyLock::new(|| {
    names(&["msi", "exe", "zip", "7z", "dmg", "appimage", "deb", "rpm", "apk", "iso", "jar"].map(|x| (x, format!(r"(?:^|[^a-z0-9\-]|(?:^|\W)-)(?:{x})(?:[^a-z]|$)"))))
});

fn system_of(extension: &str) -> Option<&'static str> {
    Some(match extension {
        "exe" | "msi" => "windows",
        "dmg" | "pkg" => "mac",
        "deb" | "rpm" | "appimage" => "linux",
        "apk" | "xapk" => "android",
        _ => return None,
    })
}

/// File name without its extension, and the extension.
fn split_name(name: &str) -> (&str, &str) {
    EXTENSION.captures(name).map_or((name, ""), |c| (&name[..c.get(0).unwrap().start()], c.get(1).unwrap().as_str()))
}

fn numbers(text: &str) -> Version {
    DIGITS.find_iter(text).map(|m| m.as_str().parse().unwrap_or(u64::MAX)).collect()
}

/// Dates written day-month-year or month-day-year compare as year, month, day.
fn in_order(v: Version) -> Version {
    match v[..] {
        [a, b, y] if (1990..=2100).contains(&y) && a <= 31 && b <= 31 => if b > 12 { vec![y, a, b] } else { vec![y, b, a] },
        _ => v,
    }
}

/// Digit groups of the file name, else a dotted number in its label, else in its folders. Empty when there is none.
fn version_of(stem: &str, label: &str, folder: &str) -> Version {
    for (i, s) in [stem, label, folder].into_iter().enumerate() {
        if let Some(c) = DAY_FIRST.captures(s) {
            return in_order((1..=3).map(|n| c[n].parse().unwrap_or(0)).collect());
        }
        let longest = DOTTED.find_iter(s).map(|m| m.as_str()).fold("", |a, b| if b.chars().count() > a.chars().count() { b } else { a });
        let v = if !longest.is_empty() { numbers(longest) } else if i == 0 { numbers(s) } else { Version::new() };
        if !v.is_empty() {
            return if matches!(v[..], [32] | [64] | [86]) { Version::new() } else { in_order(v) };
        }
    }
    Version::new()
}

fn without_stage(stem: &str) -> String {
    let (mut out, mut from) = (String::new(), 0);
    while let Some(c) = UNFINISHED.captures_at(stem, from) {
        let m = c.get(1).or_else(|| c.get(2)).unwrap();
        out.push_str(&stem[from..m.start()]);
        out.push(' ');
        from = m.end();
    }
    out + &stem[from..]
}

/// Names that differ only in numbers and release stage, with the same extension.
fn family(stem: &str, extension: &str) -> (BTreeSet<String>, String) {
    let words = LETTERS.find_iter(&without_stage(stem)).map(|m| m.as_str().to_string())
        .filter(|w| w.len() > 1 && !["win", "mac", "bit", "ver", "rc"].contains(&w.as_str())).collect();
    (words, extension.to_string())
}

/// The request names a kind of package and this file is plainly another one.
fn wrong_package(asked: &str, name: &str, ext: &str, label: &str) -> bool {
    let portable = PORTABLE.is_match(name) || PORTABLE.is_match(label);
    let setup = SETUP.is_match(name);
    if ARCHIVE_ASKED.is_match(asked) && matches!(ext, "exe" | "msi") {
        return true;
    }
    if let Some((x, _)) = PACKAGE_ASKED.iter().find(|(_, p)| p.is_match(asked)) {
        return ext != *x && !(*x == "zip" && matches!(ext, "7z" | "rar"));
    }
    if PORTABLE_ASKED.is_match(asked) {
        return setup && !portable || ext == "msi";
    }
    SETUP_ASKED.is_match(asked) && (portable || (matches!(ext, "zip" | "7z" | "rar") || ext.starts_with("tar")) && !setup)
}

/// Whole numbers in a request such as "version 7", leaving out "64-bit" and parts of longer names.
fn plain_numbers(text: &str) -> HashSet<u64> {
    let joins = |c: char| c.is_alphanumeric() || "_.-".contains(c);
    DIGITS.find_iter(text).filter(|m| {
        let rest = &text[m.end()..];
        let after = rest.strip_prefix(' ').unwrap_or(rest);
        m.as_str().chars().count() <= 4 && !text[..m.start()].ends_with(joins) && !rest.starts_with(joins)
            && !after.strip_prefix('-').unwrap_or(after).starts_with("bit")
    }).filter_map(|m| m.as_str().parse().ok()).filter(|n| ![32, 64, 86].contains(n)).collect()
}

struct Asked {
    text: String,
    versions: HashSet<Version>,
    major: HashSet<u64>,
    system: HashSet<&'static str>,
    chip: HashSet<&'static str>,
    distro: HashSet<&'static str>,
    language: HashSet<&'static str>,
    unfinished: bool,
    old: bool,
}

fn asked(goal: &str) -> Asked {
    let low = goal.to_lowercase();
    let text = RULED_OUT.replace_all(wanted_part(&low), " ").into_owned();
    let versions = versions(&text);
    let mut system = SYSTEM.hits(&text);
    if LINUX_NAMES.is_match(&text) { system.insert("linux"); }
    Asked {
        major: plain_numbers(&text), system, chip: found(&text, &CHIP_ASKED), distro: found(&text, &DISTRO), language: found(&text, &SPOKEN),
        unfinished: UNFINISHED.is_match(&text), old: OLD.is_match(&text) || ANCIENT.is_match(&text) || !versions.is_empty(), versions, text,
    }
}

fn chips_in(text: &str) -> HashSet<&'static str> {
    let mut chips = found(text, &CHIP_NAMED);
    if X86.find_iter(text).any(|m| !THEN_64.is_match(&text[m.end()..])) { chips.insert("x86"); }
    chips
}

struct Seen {
    version: Version,
    family: (BTreeSet<String>, String),
    unfinished: bool,
    system: bool,
    chip: bool,
    others: usize,
}

/// What was found out about each file: how many things speak against it, and whether it is no program at all.
pub struct Doubts {
    pub count: Vec<f64>,
    pub not_the_program: Vec<bool>,
    /// Shows a version, and it is not the one asked for.
    pub another_version: Vec<bool>,
}

pub fn doubts(goal: &str, files: &[FileSeen]) -> Doubts {
    let a = asked(goal);
    let mut not_the_program = Vec::new();
    let mut another_version = Vec::new();
    let seen: Vec<Seen> = files.iter().map(|f| {
        let name = f.name.to_lowercase();
        let low = f.text.to_lowercase();
        let label = first_chars(&low, 200);
        let path = unquote(split_address(f.url).path).to_lowercase();
        let folder = path.rsplit_once('/').map_or(path.as_str(), |(p, _)| p);
        let own = format!("{name} {label}");
        let (stem, ext) = split_name(&name);
        let system = system_of(ext).map(|s| HashSet::from([s])).unwrap_or_else(|| {
            let named = SYSTEM.hits(&name.replace('_', " "));
            if named.is_empty() { SYSTEM.hits(label) } else { named }
        });
        let mut chip = chips_in(&name);
        if chip.is_empty() { chip = chips_in(label); }
        if chip.contains("x64") { chip.remove("x86"); }
        let version = version_of(stem, label, folder);
        let mut language = found(label, &SPOKEN);
        if let Some(c) = NAME_LANGUAGE.captures(stem) {
            language.extend(SPOKEN.iter().map(|(k, _)| *k).find(|k| *k == &c[1]));
        }
        let other = NOT_THE_PROGRAM.captures(&own).is_some_and(|c| !a.text.contains(&c[1]));
        not_the_program.push(other);
        let same_version = |w: &Version| a.versions.iter().any(|d| w.starts_with(d) || d.starts_with(w));
        let place = format!("{own} {path}");
        let shown = versions(&place);
        // "mc1.21" is not read as a version, but it does name the one asked for.
        let written = a.versions.iter().any(|v| place.contains(&v.iter().map(u64::to_string).collect::<Vec<_>>().join(".")));
        another_version.push(!a.versions.is_empty() && !shown.is_empty() && !shown.iter().any(same_version) && !written);
        let others = [
            !a.old && (OLD.is_match(&own) || OLD.is_match(&SOURCE_ARCHIVE.replace_all(folder, "$1"))),
            !a.old && ANCIENT.is_match(&own),
            chip.len() == 1 && chip.contains("arm") && a.chip.is_empty() && (a.system.contains("windows") || a.system.contains("linux")),
            !a.distro.is_empty() && matches!(ext, "deb" | "rpm") && !a.distro.contains(ext),
            other,
            !a.language.is_empty() && !language.is_empty() && a.language.is_disjoint(&language),
            wrong_package(&a.text, &name, ext, label),
            !a.major.is_empty() && version.first().is_some_and(|v| !a.major.contains(v)),
            !a.versions.is_empty() && !shown.iter().any(same_version)
                && (version.is_empty() || !same_version(&version)),
        ].into_iter().filter(|b| *b).count();
        Seen {
            family: family(stem, ext), unfinished: UNFINISHED.is_match(&own) && !a.unfinished,
            system: !a.system.is_empty() && !system.is_empty() && a.system.is_disjoint(&system),
            chip: !a.chip.is_empty() && !chip.is_empty() && a.chip.is_disjoint(&chip), version, others,
        }
    }).collect();
    let count = seen.iter().map(|d| {
        let newer = a.versions.is_empty() && a.major.is_empty() && !d.version.is_empty() && seen.iter().any(|x| {
            x.family == d.family && x.version > d.version && (x.version.len() > 1) == (d.version.len() > 1)
                && x.unfinished <= d.unfinished && x.system <= d.system && x.chip <= d.chip
        });
        (d.others + [newer, d.unfinished, d.system, d.chip].into_iter().filter(|b| *b).count()) as f64
    }).collect();
    Doubts { count, not_the_program, another_version }
}
