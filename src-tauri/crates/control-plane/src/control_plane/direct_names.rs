//! Which file names a native download may take, and which of them the engine unpacks afterwards.
use regex::Regex;
use std::sync::OnceLock;

/// Kept equal to `MultiPartDetector.SINGLE_ARCHIVE_SUFFIXES` by a test.
const ARCHIVES: &[&str] = &[".tar.gz", ".tgz", ".tar.xz", ".txz", ".tar.bz2", ".tbz2", ".tbz", ".tar.zst", ".tzst", ".rar", ".zip", ".7z", ".tar", ".gz", ".xz", ".bz2", ".zst"];

fn suffix_of(name: &str) -> Option<&'static str> {
    let lower = name.to_ascii_lowercase();
    ARCHIVES.iter().copied().find(|suffix| lower.ends_with(suffix) && lower.len() > suffix.len())
}

/// One part of a set. Parts are grouped, repaired and unpacked together by the engine.
pub(crate) fn is_volume(name: &str) -> bool {
    static PART: OnceLock<Regex> = OnceLock::new();
    PART.get_or_init(|| Regex::new(r"(?i)(?:[._-]part\d+\.(?:rar|7z|zip)|\.\d{3}|\.[rz]\d{2,}|\.par2)$").expect("volume pattern")).is_match(name)
}

pub(crate) fn is_archive(name: &str) -> bool {
    !is_volume(name) && suffix_of(name).is_some()
}

/// The name without its archive ending.
pub(crate) fn stem(name: &str) -> &str {
    suffix_of(name).filter(|_| !is_volume(name)).map_or(name, |suffix| &name[..name.len() - suffix.len()])
}

/// A name that is one plain file in one folder on every system, whatever its type.
pub(crate) fn safe(name: &str) -> bool {
    let stem = name.split('.').next().unwrap_or_default().trim_end().to_ascii_uppercase();
    let device = matches!(stem.as_str(), "CON" | "PRN" | "AUX" | "NUL")
        || (stem.len() == 4 && (stem.starts_with("COM") || stem.starts_with("LPT")) && stem.ends_with(|c: char| c.is_ascii_digit()));
    !name.is_empty()
        && name.len() <= 240
        && !device
        && !name.ends_with(['.', ' '])
        && !name.contains(['/', '\\', ':', '<', '>', '"', '|', '?', '*'])
        && !name.chars().any(char::is_control)
}

/// Lists of pieces rather than the file itself; the engine's media tools put those together.
pub(crate) fn is_playlist(name: &str) -> bool {
    let lower = name.to_ascii_lowercase();
    [".m3u8", ".m3u", ".mpd"].iter().any(|end| lower.ends_with(end))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn archives_are_the_ones_the_engine_unpacks() {
        let source = include_str!("../../../../../engine/archive_joiner.py");
        let from = source.find("SINGLE_ARCHIVE_SUFFIXES").unwrap();
        let block = &source[from..from + source[from..].find("\n    )").unwrap()];
        let theirs: Vec<&str> = Regex::new(r#"\("(\.[a-z0-9.]+)""#).unwrap().captures_iter(block).map(|c| c.get(1).unwrap().as_str()).collect();
        assert_eq!(theirs, ARCHIVES);
    }

    #[test]
    fn parts_and_odd_names_are_told_apart() {
        for part in ["a.part1.rar", "a_part02.7z", "movie.001", "a.r00", "a.z01", "a.vol0+1.par2"] {
            assert!(is_volume(part) && !is_archive(part), "{part}");
        }
        for whole in ["a.rar", "Department.zip", "a.tar.gz"] {
            assert!(!is_volume(whole) && is_archive(whole), "{whole}");
        }
        for bad in ["", "..", "a/b", "..\\x", "nul.zip", "COM1", "a.", "a:b"] {
            assert!(!safe(bad), "{bad}");
        }
        assert!(safe("Mod v1.2 [x].scs") && safe("console.zip"));
    }
}
