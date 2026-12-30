//! Which downloads and links "Preview contents" works on, and the parts it needs, in reading order.
//! Same rules as `src/figma/archivePreview.ts`.

use std::collections::HashSet;

use mossdl_ui_model::packages::archive_part;

fn is_archive(name: &str) -> bool {
    let Some((stem, ending)) = name.rsplit_once('.') else { return false };
    let ending = ending.to_ascii_lowercase();
    let digits = |text: &str, count| text.len() == count && text.bytes().all(|b| b.is_ascii_digit());
    !stem.is_empty()
        && (["zip", "rar", "7z", "cbz", "cbr", "cb7"].contains(&ending.as_str())
            || digits(&ending, 3)
            || ending.strip_prefix(['r', 'z']).is_some_and(|rest| digits(rest, 2)))
}

/// The archive's file name among what is known about a link: its label or its address.
pub(crate) fn archive_name(known: &[&str]) -> Option<String> {
    known.iter().find_map(|text| {
        let leaf = text.split(['?', '#']).next()?.rsplit(['/', '\\']).next()?.trim();
        is_archive(leaf).then(|| leaf.to_string())
    })
}

/// "game.rar" of a game.r00 set and "game.part1.rar" both belong to "game".
fn set_of(name: &str) -> String {
    archive_part(name).map_or_else(|| name.rsplit_once('.').map_or(name, |(stem, _)| stem).to_lowercase(), |(base, _)| base.to_lowercase())
}

/// One part of several was all there was to read.
pub(crate) fn is_lone_part(name: &str, parts: u64) -> bool {
    parts == 1 && archive_part(name).is_some()
}

/// The parts of the one archive these items hold, in reading order; `None` when they are not one archive.
pub(crate) fn one_archive<T>(items: Vec<T>, name_of: impl Fn(&T) -> Option<String>) -> Option<Vec<T>> {
    let mut named = items.into_iter().map(|item| name_of(&item).map(|name| (item, name))).collect::<Option<Vec<_>>>()?;
    let first = set_of(&named.first()?.1);
    let many = named.len() > 1;
    if named.iter().any(|(_, name)| set_of(name) != first) || (many && named.iter().all(|(_, name)| archive_part(name).is_none())) {
        return None;
    }
    // The .zip of a .z01 set is its last part; the .rar of an .r00 set is its first.
    named.sort_by_key(|(_, name)| {
        let last = many && name.to_ascii_lowercase().ends_with(".zip");
        archive_part(name).map_or(if last { u32::MAX } else { 1 }, |(_, number)| number)
    });
    let mut seen = HashSet::new();
    Some(named.into_iter().filter(|(_, name)| seen.insert(name.to_lowercase())).map(|(item, _)| item).collect())
}

/// Whether two names are parts of the same archive.
pub(crate) fn same_set(a: &str, b: &str) -> bool {
    set_of(a) == set_of(b)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn order(names: &[&str]) -> Option<Vec<String>> {
        one_archive(names.iter().map(|n| n.to_string()).collect(), |name| archive_name(&[name]))
    }

    #[test]
    fn parts_come_in_reading_order() {
        assert_eq!(order(&["g.part2.rar", "g.part1.rar"]).unwrap(), ["g.part1.rar", "g.part2.rar"]);
        assert_eq!(order(&["g.zip", "g.z02", "g.z01"]).unwrap(), ["g.z01", "g.z02", "g.zip"]);
        assert_eq!(order(&["g.r00", "g.rar", "g.r01"]).unwrap(), ["g.rar", "g.r00", "g.r01"]);
        assert_eq!(order(&["g.7z.001", "G.7z.001"]).unwrap(), ["g.7z.001"]);
    }

    #[test]
    fn only_one_archive_at_a_time() {
        assert_eq!(order(&["a.zip", "b.zip"]), None);
        assert_eq!(order(&["a.zip", "a.rar"]), None);
        assert_eq!(order(&["a.zip", "notes.txt"]), None);
        assert_eq!(order(&[]), None);
    }

    #[test]
    fn a_link_is_known_by_its_label_or_address() {
        assert_eq!(archive_name(&["Download", "https://a.test/x/game.7z?key=1"]).as_deref(), Some("game.7z"));
        assert_eq!(archive_name(&["page", "https://a.test/view"]), None);
        assert!(is_lone_part("g.part1.rar", 1) && !is_lone_part("g.part1.rar", 3) && !is_lone_part("g.zip", 1));
    }
}
