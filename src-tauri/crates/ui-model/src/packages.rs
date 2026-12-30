//! Archive parts and collections as one package. Same rules as `src/lib/multipart.ts`,
//! shared by Downloads, History and the Add window.

use regex::Regex;
use std::collections::{HashMap, HashSet};
use std::sync::LazyLock;

macro_rules! pattern {
    ($name:ident, $text:expr) => {
        static $name: LazyLock<Regex> = LazyLock::new(|| Regex::new($text).expect("constant pattern"));
    };
}

/// Base name and number of an archive part, from a name, a path or a link.
pub fn archive_part(name_or_url: &str) -> Option<(String, u32)> {
    pattern!(PART, r"(?i)^(.+?)[._-]part(\d+)\.(?:rar|7z|zip)$");
    pattern!(NUMBER, r"^(.+?)\.(\d{3})$");
    pattern!(RAR, r"(?i)^(.+?)\.r(\d{2,})$");
    pattern!(ZIP, r"(?i)^(.+?)\.z(\d{2,})$");
    pattern!(LOOSE, r"(?i)^(.+?)[._-]part[._-]?(\d+)\.(?:rar|7z|zip|tar|iso)$");
    let whole = name_or_url.trim();
    let leaf = whole.rsplit(['/', '\\']).next().unwrap_or(whole);
    let name = if leaf.len() < whole.len() { leaf.split(['?', '#']).next().unwrap_or(leaf) } else { leaf };
    // Lists ask this for every row on every frame; most names end here.
    let (stem, ending) = name.rsplit_once('.')?;
    let split = ["rar", "7z", "zip", "tar", "iso"].iter().any(|e| ending.eq_ignore_ascii_case(e))
        && stem.as_bytes().windows(4).any(|word| word.eq_ignore_ascii_case(b"part"));
    if !split && !ending.trim_start_matches(['r', 'R', 'z', 'Z']).bytes().all(|b| b.is_ascii_digit()) {
        return None;
    }
    // ".r00" is the second volume: the first one ends in ".rar".
    [(&*PART, 0), (&*NUMBER, 0), (&*RAR, 2), (&*ZIP, 0), (&*LOOSE, 0)].into_iter().find_map(|(pattern, offset)| {
        let found = pattern.captures(name)?;
        Some((found[1].to_string(), found[2].parse::<u32>().ok()?.checked_add(offset)?))
    })
}

/// A readable name: without site tags, underscores and doubled dashes.
pub fn readable_name(base: &str) -> String {
    pattern!(DASHES, r"[\x{2010}-\x{2015}\x{2212}\x{fffd}]+");
    pattern!(SITE_TAG, r"(?i)[-_ ]*--[-_ ]*(?:www\.)?[a-z0-9-]+(?:\.[a-z0-9-]+)*\.[a-z]{2,}(?:[-_ ]*--)?[-_ ]*");
    pattern!(SITE, r"(?i)(?:[-_ ]+)?(?:www\.)?[a-z0-9-]+\.(?:com|org|site|net|to|cr|is|ru|su|co)(?:[-_ ]+)?");
    pattern!(BREAKS, r"_+|-{2,}");
    let text = DASHES.replace_all(base, " - ");
    let text = SITE_TAG.replace_all(&text, " ");
    let text = SITE.replace_all(&text, " ");
    let text = BREAKS.replace_all(&text, " ");
    let name = text.trim_matches(['-', '_', ' ']);
    if name.is_empty() { base.to_string() } else { name.to_string() }
}

/// The folder an archive part goes into, or `None` for a file that is not a part.
pub fn package_folder(name_or_url: &str) -> Option<String> {
    Some(folder_name(&readable_name(&archive_part(name_or_url)?.0)))
}

fn folder_name(name: &str) -> String {
    pattern!(DOTS, r"\.{2,}");
    let name = name.replace(['\0', '/', '\\', ':', '*', '?', '"', '<', '>', '|'], "_");
    let name = DOTS.replace_all(&name, ".").trim_matches(['.', ' ']).to_string();
    if name.is_empty() { "Package".into() } else { name }
}

/// One file as the grouping sees it.
#[derive(Debug, Clone, Copy, Default)]
pub struct File<'a> {
    pub name: &'a str,
    pub url: &'a str,
    pub provider: &'a str,
    pub folder: &'a str,
    /// The engine's package key, when it has one.
    pub key: Option<&'a str>,
    /// The package's own title, such as an album's.
    pub title: Option<&'a str>,
    pub number: Option<i64>,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Package {
    pub key: String,
    pub name: String,
    /// Archive parts, not an album, playlist or folder.
    pub archive: bool,
    /// Positions in the list that was grouped, in part order.
    pub items: Vec<usize>,
}

struct Bucket {
    key: String,
    base: String,
    collection: bool,
    keyed: bool,
    bases: HashSet<String>,
    items: Vec<(i64, usize)>,
}

/// Packages of two or more files, and the files that stand alone. `related` also takes in files next to
/// the parts, such as "Film.nfo" beside "Film.part1.rar".
pub fn group(files: &[File], related: bool) -> (Vec<Package>, Vec<usize>) {
    let mut buckets: Vec<Bucket> = Vec::new();
    let mut known: HashMap<String, usize> = HashMap::new();
    let mut alone = Vec::new();
    for (at, file) in files.iter().enumerate() {
        let part = archive_part(file.name).or_else(|| archive_part(file.url));
        let engine_key = file.key.map(str::trim).filter(|key| !key.is_empty());
        let (key, base) = match (engine_key, &part) {
            (Some(key), _) => (key.to_string(), None),
            (None, Some((base, _))) => {
                let name = readable_name(base);
                (format!("{}::{}", provider_of(file), name.to_lowercase()), Some(name))
            }
            (None, None) => {
                alone.push(at);
                continue;
            }
        };
        let slot = *known.entry(key.clone()).or_insert_with(|| {
            let collection = is_collection(&key);
            buckets.push(Bucket { base: base.unwrap_or_default(), collection, keyed: engine_key.is_some(), key, bases: HashSet::new(), items: Vec::new() });
            buckets.len() - 1
        });
        let bucket = &mut buckets[slot];
        if let Some((base, _)) = part.as_ref().filter(|_| !bucket.collection) {
            bucket.bases.insert(base.to_lowercase());
        }
        bucket.items.push((file.number.or(part.map(|(_, n)| n.into())).unwrap_or(i64::MAX), at));
    }

    let mut packages = Vec::new();
    let mut homes = Vec::new();
    for mut bucket in buckets {
        if bucket.items.len() < 2 {
            alone.extend(bucket.items.iter().map(|(_, at)| at));
            continue;
        }
        bucket.items.sort_by_key(|(number, _)| *number);
        let items: Vec<usize> = bucket.items.iter().map(|(_, at)| *at).collect();
        let own_title = items.iter().find_map(|at| files[*at].title.map(str::trim).filter(|t| !t.is_empty()));
        if let Some(title) = own_title {
            bucket.base = title.to_string();
        } else if bucket.keyed {
            bucket.base = name_of_key(&bucket.key, items.iter().map(|at| files[*at].folder));
        }
        bucket.bases.insert(bucket.base.to_lowercase());
        let folder = folder_name(&bucket.base).to_lowercase();
        let folders: HashSet<String> = items
            .iter()
            .map(|at| trimmed(files[*at].folder))
            .filter(|dir| leaf(dir).is_some_and(|leaf| leaf == folder || bucket.bases.contains(leaf)))
            .collect();
        let name = if bucket.collection || own_title.is_some() {
            bucket.base
        } else {
            title(&items.iter().map(|at| files[*at].name).collect::<Vec<_>>(), &bucket.base)
        };
        homes.push((provider_of(&files[items[0]]), bucket.bases, folders));
        packages.push(Package { key: bucket.key, name, archive: !bucket.collection, items });
    }
    alone.sort_unstable();
    if related && !packages.is_empty() {
        alone.retain(|at| {
            let file = &files[*at];
            let (name, folder, provider) = (file.name.trim().to_lowercase(), trimmed(file.folder), provider_of(file));
            let home = homes.iter().zip(&packages).position(|((host, bases, folders), package)| {
                folders.contains(&folder)
                    || package.archive
                        && *host == provider
                        && bases.iter().any(|base| {
                            !base.is_empty() && name.strip_prefix(base.as_str()).is_some_and(|rest| rest.starts_with(['.', '_', '-', ' ']))
                        })
            });
            if let Some(home) = home {
                packages[home].items.push(*at);
            }
            home.is_none()
        });
    }
    (packages, alone)
}

fn provider_of(file: &File) -> String {
    if matches!(file.provider, "" | "generic") { "direct".into() } else { file.provider.to_lowercase() }
}

fn trimmed(folder: &str) -> String {
    folder.trim_end_matches(['/', '\\']).to_lowercase()
}

fn leaf(folder: &str) -> Option<&str> {
    folder.rsplit(['/', '\\']).next().filter(|leaf| !leaf.is_empty())
}

fn is_collection(key: &str) -> bool {
    key.get(..11).is_some_and(|start| start.eq_ignore_ascii_case("collection:"))
}

/// "collection:album:1a2b3c4d:my-album" is "my album", "host.test:my.film" is "my film", or the save folder's spelling of it.
fn name_of_key<'a>(key: &str, folders: impl Iterator<Item = &'a str>) -> String {
    let spaced = |text: &str, marks: &[char]| text.split(marks).filter(|word| !word.is_empty()).collect::<Vec<_>>().join(" ").trim().to_string();
    let name = if is_collection(key) {
        let body = &key[11..];
        let parts: Vec<&str> = body.splitn(3, ':').collect();
        const KINDS: &[&str] = &["album", "playlist", "series", "gallery", "folder", "feed", "collection"];
        let hashed = parts.len() == 3
            && KINDS.iter().any(|kind| parts[0].eq_ignore_ascii_case(kind))
            && parts[1].len() == 8
            && parts[1].bytes().all(|b| b.is_ascii_hexdigit());
        if hashed {
            spaced(parts[2], &['-', '_'])
        } else if let Some((artist, album)) = body.split_once("::") {
            [artist.trim(), album.trim()].into_iter().filter(|s| !s.is_empty()).collect::<Vec<_>>().join(" — ")
        } else {
            spaced(body, &['.', '_', '-'])
        }
    } else {
        let bytes = key.as_bytes();
        let drive = bytes.len() > 2 && bytes[0].is_ascii_alphabetic() && bytes[1] == b':' && matches!(bytes[2], b'/' | b'\\');
        let body = key.split_once(':').filter(|(host, _)| !host.is_empty() && !drive).map_or(key, |(_, rest)| rest);
        spaced(body, &['.', '_', '-'])
    };
    for folder in folders {
        if let Some(leaf) = leaf(folder.trim_end_matches(['/', '\\'])).filter(|leaf| leaf.to_lowercase() == name.to_lowercase()) {
            return leaf.to_string();
        }
    }
    if name.is_empty() { key.to_string() } else { name }
}

/// The better of the package's own name and what its files' names share.
fn title(names: &[&str], base: &str) -> String {
    pattern!(PART_END, r"(?i)[._-]?(?:part\.?\d+|\d{2,3}|r\d{2,}|z\d{2,})\.[a-z0-9]{1,5}$");
    pattern!(ENDING, r"(?i)\.[a-z0-9]{2,5}$");
    let mut stems = names.iter().map(|name| {
        // Only one of them: "My.Film.part1.rar" is "My.Film", not "My".
        let pattern = if PART_END.is_match(name) { &*PART_END } else { &*ENDING };
        pattern.replace(name, "").trim().to_string()
    });
    let mut shared = stems.next().unwrap_or_default();
    for stem in stems {
        while !stem.starts_with(&shared) {
            shared.pop();
        }
    }
    let shared = shared.trim_end_matches(['-', '_', '.', ' ']).trim_start();
    let plain = |text: &str| text.chars().filter(|c| c.is_alphanumeric()).flat_map(char::to_lowercase).collect::<String>();
    // Keys are in lower case, so the same name is better taken from the files.
    let from_files = shared.chars().count() >= 4 && (plain(shared) == plain(base) || score(shared) + 15 > score(base) + 30);
    let name = readable_name(if from_files { shared } else { base });
    name.split_whitespace().collect::<Vec<_>>().join(" ")
}

/// How much a text looks like a title, as `src/lib/titleScorer.ts` counts it.
fn score(text: &str) -> i32 {
    pattern!(VERSION, r"(?i)\bv?\d+\.\d+(?:\.\d+)*\b|\b(?:19|20)\d{2}\b");
    const GENERIC: &[&str] = &[
        "download", "file", "archive", "attachment", "stream", "get", "fetch", "resource", "index", "temp", "tmp", "data", "unknown",
        "unnamed", "untitled", "media",
    ];
    let mut score = 0;
    if text.bytes().all(|b| b.is_ascii_digit()) {
        score -= 45;
    } else if text.len() >= 16 && text.bytes().all(|b| b.is_ascii_hexdigit() || b == b'-') {
        score -= 40;
    }
    if GENERIC.iter().any(|word| text.eq_ignore_ascii_case(word)) {
        score -= 35;
    }
    if text.contains('%') || text.starts_with('?') {
        score -= 25;
    }
    if text.chars().filter(char::is_ascii_alphabetic).count() * 5 >= text.chars().count() * 2 {
        score += 20;
    }
    if VERSION.is_match(text) {
        score += 15;
    }
    let titled = |word: &str| word.chars().count() > 1 && word.starts_with(char::is_uppercase) && word.chars().any(char::is_lowercase);
    if text.split([' ', '_', '.', '-']).any(titled) {
        score += 10;
    }
    score
}

#[cfg(test)]
mod tests {
    use super::*;

    fn file<'a>(name: &'a str, key: Option<&'a str>) -> File<'a> {
        File { name, key, ..Default::default() }
    }

    #[test]
    fn archive_parts_are_recognised() {
        for (name, part) in [
            ("Film.part01.rar", Some(("Film", 1))),
            ("https://h.test/d/Game.7z.002?x=1", Some(("Game.7z", 2))),
            ("Old.r00", Some(("Old", 2))),
            ("Old.z01", Some(("Old", 1))),
            ("Set_part.3.iso", Some(("Set", 3))),
            ("été.part1.rar", Some(("été", 1))),
            ("party.rar", None),
            ("notes.pdf", None),
            ("https://h.test/", None),
        ] {
            assert_eq!(archive_part(name), part.map(|(base, n)| (base.to_string(), n)), "{name}");
        }
        assert_eq!(package_folder("My_Film--2020.part1.rar").as_deref(), Some("My Film 2020"));
        assert_eq!(package_folder("Rune_Wilds_--_example-repacks.test_--_.part1.rar").as_deref(), Some("Rune Wilds"));
        assert_eq!(package_folder("a:b.part1.rar").as_deref(), Some("a_b"));
    }

    #[test]
    fn parts_become_one_package_with_or_without_a_key() {
        // The engine leaves the number of parts empty, so it must not be asked for.
        for key in [Some("h.test:my.film"), None] {
            let (packages, alone) = group(&[file("My.Film.part10.rar", key), file("x.bin", None), file("My.Film.part2.rar", key)], true);
            assert_eq!((packages.len(), packages[0].name.as_str()), (1, "My.Film"), "{key:?}");
            assert_eq!((packages[0].items.as_slice(), alone.as_slice()), (&[2, 0][..], &[1][..]));
        }
    }

    #[test]
    fn one_file_is_no_package() {
        let (packages, alone) = group(&[file("Film.part1.rar", Some("h.test:film")), file("a.zip", None)], true);
        assert!(packages.is_empty());
        assert_eq!(alone, [0, 1]);
    }

    #[test]
    fn files_beside_the_parts_join_them_when_asked() {
        let mut files = vec![file("Film.part1.rar", None), file("Film.part2.rar", None), file("Film.nfo", None), file("Filmic.zip", None), file("readme.txt", None)];
        for at in [0, 1, 4] {
            files[at].folder = "D:\\Files\\Film\\";
        }
        let (packages, alone) = group(&files, true);
        assert_eq!((packages[0].items.as_slice(), alone.as_slice()), (&[0, 1, 2, 4][..], &[3][..]));
        assert_eq!(group(&files, false).1, [2, 3, 4]);
    }

    #[test]
    fn collections_keep_their_own_name_and_strangers_out() {
        let key = Some("collection:album:1a2b3c4d:best-of");
        let (packages, alone) = group(&[file("Best of - 01.mp3", key), file("Best of - 02.mp3", key), file("Best of.zip", None)], true);
        assert_eq!((packages[0].name.as_str(), packages[0].archive), ("best of", false));
        assert_eq!(alone, [2]);
        let mut titled = [file("a.mp3", key), file("b.mp3", key)];
        titled[1].title = Some("Best Of (2020)");
        assert_eq!(group(&titled, true).0[0].name, "Best Of (2020)");
        assert_eq!(name_of_key("collection:Band::Album", std::iter::empty()), "Band — Album");
    }

    #[test]
    fn names_that_say_nothing_give_way_to_the_files() {
        assert_eq!(title(&["Great Game v1.2.part1.rar", "Great Game v1.2.part2.rar"], "download"), "Great Game v1.2");
        assert_eq!(title(&["a.rar", "b.rar"], "my film"), "my film");
        assert_eq!(name_of_key("h.test:my.film", ["D:\\My Film\\"].into_iter()), "My Film");
    }
}
