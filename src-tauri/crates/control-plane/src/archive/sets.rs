//! The volumes of a split archive and what belongs together. Follows `MultiPartDetector` in `engine/archive_joiner.py`.

use crate::control_plane::direct_transfer::direct_names as names;
use regex::Regex;
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::OnceLock;

/// Where the closing `.zip` of a `.z01` set is sorted.
pub(super) const LAST_ZIP: u64 = 999_999;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub(super) enum Kind {
    PartArchive,
    SplitBinary,
    NumberedRar,
    MultipartZip,
}

impl Kind {
    pub fn name(self) -> &'static str {
        match self {
            Self::PartArchive => "part_archive",
            Self::SplitBinary => "split_binary",
            Self::NumberedRar => "numbered_rar",
            Self::MultipartZip => "multipart_zip",
        }
    }
}

/// (name of the set, number of this volume, kind), or None for a file that is no volume.
pub(super) fn detect(file: &str) -> Option<(String, u64, Kind)> {
    static PATTERNS: OnceLock<[(Regex, Kind); 4]> = OnceLock::new();
    let patterns = PATTERNS.get_or_init(|| {
        let of = |pattern: &str, kind| (Regex::new(pattern).expect("volume pattern"), kind);
        [
            of(r"(?i)^(.+?)[._-]part(\d+)\.(?:rar|7z|zip)$", Kind::PartArchive),
            of(r"(?i)^(.+?)\.(\d{3})$", Kind::SplitBinary),
            of(r"(?i)^(.+?)\.r(\d{2,})$", Kind::NumberedRar),
            of(r"(?i)^(.+?)\.z(\d{2,})$", Kind::MultipartZip),
        ]
    });
    patterns.iter().find_map(|(pattern, kind)| {
        let found = pattern.captures(file)?;
        // `.rar` is the first volume and `.r00` the second.
        let number = found[2].parse::<u64>().ok()? + if *kind == Kind::NumberedRar { 2 } else { 0 };
        Some((found[1].to_owned(), number, *kind))
    })
}

/// A `.001` set the worker can read as one archive; other sets of this kind are joined by the engine.
pub(super) fn reads_as_one(base: &str) -> bool {
    names::is_archive(base) && !base.to_ascii_lowercase().ends_with(".rar")
}

/// The volumes of a set in this folder, by number.
pub(super) fn volumes(dir: &Path, base: &str, kind: Kind) -> Result<Vec<(u64, PathBuf)>, String> {
    let mut found: Vec<(u64, PathBuf)> = fs::read_dir(dir)
        .map_err(|e| e.to_string())?
        .flatten()
        .filter(|entry| entry.path().is_file())
        .filter_map(|entry| {
            let (name, number, its) = detect(&entry.file_name().to_string_lossy())?;
            (its == kind && name.to_lowercase() == base.to_lowercase()).then(|| (number, entry.path()))
        })
        .collect();
    let closing = match kind {
        Kind::NumberedRar if found.iter().all(|(n, _)| *n != 1) => Some((1, format!("{base}.rar"))),
        Kind::MultipartZip => Some((LAST_ZIP, format!("{base}.zip"))),
        _ => None,
    };
    if let Some((number, name)) = closing.filter(|(_, name)| dir.join(name).is_file()) {
        found.push((number, dir.join(name)));
    }
    found.sort();
    Ok(found)
}

/// Numbers of the volumes that are not there.
pub(super) fn missing(volumes: &[(u64, PathBuf)], kind: Kind) -> Vec<u64> {
    let has = |n: u64| volumes.iter().any(|(number, _)| *number == n);
    let last = volumes.iter().map(|(n, _)| *n).filter(|n| *n != LAST_ZIP).max().unwrap_or(0);
    let mut missing: Vec<u64> = (1..=last).filter(|n| !has(*n)).collect();
    if kind == Kind::MultipartZip && !has(LAST_ZIP) {
        missing.push(last + 1);
    }
    missing
}

/// All files of the archive this one opens, itself included.
pub(super) fn all_files(input: &Path) -> Result<Vec<PathBuf>, String> {
    let name = input.file_name().unwrap_or_default().to_string_lossy();
    let dir = input.parent().ok_or("the archive is in no folder")?;
    let set = detect(&name).or_else(|| {
        // `name.rar` and `name.zip` may open a set whose other volumes are named differently.
        let (base, ending) = name.rsplit_once('.')?;
        let kind = match ending.to_ascii_lowercase().as_str() {
            "rar" => Kind::NumberedRar,
            "zip" => Kind::MultipartZip,
            _ => return None,
        };
        Some((base.to_owned(), 0, kind))
    });
    let mut files = match set {
        Some((base, _, kind)) => volumes(dir, &base, kind)?.into_iter().map(|(_, path)| path).collect(),
        None => Vec::new(),
    };
    if !files.iter().any(|path| path == input) {
        files.push(input.to_path_buf());
    }
    Ok(files)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn volumes_are_told_apart_and_counted() {
        for (file, base, number, kind) in [
            ("Game.part01.rar", "Game", 1, Kind::PartArchive), ("Game_part2.7z", "Game", 2, Kind::PartArchive),
            ("a.7z.003", "a.7z", 3, Kind::SplitBinary), ("a.r00", "a", 2, Kind::NumberedRar), ("a.Z02", "a", 2, Kind::MultipartZip),
        ] {
            assert_eq!(detect(file), Some((base.into(), number, kind)), "{file}");
        }
        assert_eq!(detect("a.rar"), None);
        assert!(reads_as_one("a.7z") && !reads_as_one("movie.mkv") && !reads_as_one("a.rar"));

        let dir = std::env::temp_dir().join(format!("mossdl-sets-{}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        for name in ["a.z01", "a.z03", "A.zip", "b.rar", "b.r00", "c.zip"] {
            fs::write(dir.join(name), b"x").unwrap();
        }
        let zip = volumes(&dir, "a", Kind::MultipartZip).unwrap();
        // `A.zip` closes the set only where the disk takes it for `a.zip` (Windows, most Macs).
        let same_name = dir.join("a.zip").is_file();
        assert_eq!(missing(&zip, Kind::MultipartZip), if same_name { vec![2] } else { vec![2, 4] });
        assert_eq!(all_files(&dir.join("b.rar")).unwrap(), [dir.join("b.rar"), dir.join("b.r00")]);
        assert_eq!(all_files(&dir.join("c.zip")).unwrap(), [dir.join("c.zip")]);
        fs::remove_dir_all(dir).unwrap();
    }
}
