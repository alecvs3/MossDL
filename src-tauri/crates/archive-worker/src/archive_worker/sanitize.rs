//! Archive path sanitization, Windows long-path prefixing, AV-safe rename retries,
//! and 7z reparse-point symlink detection.

use std::fs;
use std::io;
use std::path::{Component, Path, PathBuf};
use std::time::Duration;

/// Win32 `FILE_ATTRIBUTE_REPARSE_POINT` (symlinks, junctions, mount points).
pub const REPARSE_POINT: u32 = 0x400;

/// Returns true if a 7z entry carries the Windows reparse-point attribute.
pub fn is_sevenz_reparse_point(entry: &sevenz_rust2::ArchiveEntry) -> bool {
    entry.has_windows_attributes && (entry.windows_attributes & REPARSE_POINT) != 0
}

/// Checks whether a path component's stem is a reserved Windows DOS device name
/// (`CON`, `PRN`, `AUX`, `NUL`, `CONIN$`, `CONOUT$`, `COM1`..`COM9`, `LPT1`..`LPT9`,
/// including Win32 superscript variants `¹`/`²`/`³`).
pub fn is_windows_reserved(comp: &str) -> bool {
    let base = comp
        .split('.')
        .next()
        .unwrap_or("")
        .trim_end_matches(' ')
        .to_ascii_uppercase();
    matches!(
        base.as_str(),
        "CON" | "PRN" | "AUX" | "NUL" | "CONIN$" | "CONOUT$"
    ) || ((base.starts_with("COM") || base.starts_with("LPT"))
        && base.len() == 4
        && matches!(base.as_bytes()[3], b'1'..=b'9'))
        || ((base.starts_with("COM") || base.starts_with("LPT"))
            && ["¹", "²", "³"].iter().any(|s| base[3..] == **s))
}

/// Appends `_` to the base name of reserved Windows device names (`NUL.txt` -> `NUL_.txt`,
/// `CON` -> `CON_`) so extraction never vanishes into a device handle or fails on Win32.
pub fn windows_safe(comp: &str) -> String {
    if !is_windows_reserved(comp) {
        return comp.to_string();
    }
    match comp.find('.') {
        Some(i) => format!("{}_{}", &comp[..i], &comp[i..]),
        None => format!("{comp}_"),
    }
}

/// Replaces characters illegal on Win32 (`< > " | ? *`, control characters) and trailing
/// dots/spaces (which Win32 silently strips) with `_`.
pub fn legal_chars(comp: &str) -> String {
    let mut out: String = comp
        .chars()
        .map(|c| {
            if matches!(c, '<' | '>' | ':' | '"' | '|' | '?' | '*') || c.is_control() {
                '_'
            } else {
                c
            }
        })
        .collect();
    let kept = out.trim_end_matches(['.', ' ']).len();
    if kept < out.len() {
        let tail = out.len() - kept;
        out.truncate(kept);
        out.push_str(&"_".repeat(tail));
    }
    out
}

/// Validates and sanitizes an archive member path into a safe relative `PathBuf`.
///
/// Rejects:
/// - empty paths, leading `/` or `\`, drive/ADS colons `:`, and NUL `\0` bytes
/// - `..` traversal components and dot/space-only components (`".. "`, `"..."`, `" . "`)
/// - paths deeper than `max_depth`
///
/// Sanitizes illegal Win32 characters, trailing dots/spaces, and Windows reserved device names.
pub fn safe_relative(name: &str, max_depth: u32) -> Result<PathBuf, String> {
    if name.is_empty() || name.contains('\0') {
        return Err(format!("unsafe archive path: {name}"));
    }
    let normalized = name.replace('\\', "/");
    if normalized.starts_with('/') || normalized.contains(':') {
        return Err(format!("unsafe archive path: {name}"));
    }
    let mut output = PathBuf::new();
    let mut depth = 0u32;
    for part in normalized.split('/') {
        if part.is_empty() || part == "." {
            continue;
        }
        if part == ".." {
            return Err(format!("archive path traversal rejected: {name}"));
        }
        // Win32 strips trailing dots/spaces, so ".. " resolves to "..".
        if part.trim_end_matches(['.', ' ']).is_empty() {
            return Err(format!(
                "unsafe archive path (dot/space component rejected): {name}"
            ));
        }
        depth += 1;
        if depth > max_depth {
            return Err("archive nesting-depth limit exceeded".into());
        }
        let cleaned = windows_safe(&legal_chars(part));
        if cleaned.is_empty() || cleaned == "." || cleaned == ".." {
            return Err(format!("unsafe archive path: {name}"));
        }
        output.push(cleaned);
    }
    if output.as_os_str().is_empty() {
        return Err(format!("empty archive path: {name}"));
    }
    for component in output.components() {
        if matches!(
            component,
            Component::ParentDir | Component::RootDir | Component::Prefix(_)
        ) {
            return Err(format!("unsafe archive path: {name}"));
        }
    }
    Ok(output)
}

/// Case-insensitive collision key on Windows, exact on case-sensitive platforms.
pub fn entry_key(path: &Path) -> String {
    let value = path.to_string_lossy().replace('\\', "/");
    if cfg!(windows) {
        value.to_lowercase()
    } else {
        value
    }
}

/// Detects file-vs-directory collisions inside one archive (e.g., file `a`
/// followed by entry `a/b`, or directory `a/` followed by file `a`) so
/// conflicting members can be skipped with telemetry instead of aborting the
/// entire extraction.
#[derive(Default)]
pub struct PathConflictTracker {
    files: std::collections::HashSet<String>,
    dirs: std::collections::HashSet<String>,
    pub skipped_conflicts: u64,
}

impl PathConflictTracker {
    /// Returns `true` when `rel` conflicts with a previously recorded member.
    /// Otherwise records `rel` (and its parent directories) and returns `false`.
    pub fn check_and_record(&mut self, rel: &Path, is_dir: bool) -> bool {
        let key = entry_key(rel);
        // Any ancestor that was previously recorded as a regular file blocks this entry.
        for anc in rel.ancestors().skip(1) {
            if anc.as_os_str().is_empty() {
                break;
            }
            if self.files.contains(&entry_key(anc)) {
                self.skipped_conflicts += 1;
                return true;
            }
        }
        if is_dir {
            if self.files.contains(&key) {
                self.skipped_conflicts += 1;
                return true;
            }
            self.dirs.insert(key);
        } else {
            if self.dirs.contains(&key) {
                self.skipped_conflicts += 1;
                return true;
            }
            for anc in rel.ancestors().skip(1) {
                if anc.as_os_str().is_empty() {
                    break;
                }
                self.dirs.insert(entry_key(anc));
            }
            self.files.insert(key);
        }
        false
    }
}

/// Adds the Win32 extended-length prefix (`\\?\` or `\\?\UNC\`) to absolute paths on Windows
/// so deeply nested paths exceeding `MAX_PATH` (260 chars) succeed. No-op on non-Windows.
#[cfg(windows)]
pub fn long_path(path: &Path) -> PathBuf {
    if !path.is_absolute() {
        return path.to_path_buf();
    }
    let raw = path.to_string_lossy().replace('/', "\\");
    if raw.starts_with(r"\\?\") {
        return PathBuf::from(raw);
    }
    if let Some(unc) = raw.strip_prefix(r"\\") {
        PathBuf::from(format!(r"\\?\UNC\{unc}"))
    } else {
        PathBuf::from(format!(r"\\?\{raw}"))
    }
}

#[cfg(not(windows))]
pub fn long_path(path: &Path) -> PathBuf {
    path.to_path_buf()
}

/// Renames `from` to `to`, retrying transient Windows `ERROR_SHARING_VIOLATION` (32) and
/// `ERROR_ACCESS_DENIED` (5) errors caused by real-time AV scanners holding freshly closed files.
pub fn rename_with_retry(from: &Path, to: &Path) -> io::Result<()> {
    let src = long_path(from);
    let dst = long_path(to);
    let mut tries = 0u32;
    loop {
        match fs::rename(&src, &dst) {
            Ok(()) => return Ok(()),
            Err(e)
                if cfg!(windows)
                    && matches!(e.raw_os_error(), Some(5 | 32))
                    && tries < 10 =>
            {
                tries += 1;
                std::thread::sleep(Duration::from_millis(50));
            }
            Err(e) => return Err(e),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn rejects_traversal_nul_colons_and_dot_space_components() {
        assert!(safe_relative("../escape.txt", 32).is_err());
        assert!(safe_relative("a/../../b", 32).is_err());
        assert!(safe_relative("/etc/passwd", 32).is_err());
        assert!(safe_relative(r"\windows\system32", 32).is_err());
        assert!(safe_relative("C:/temp/a.txt", 32).is_err());
        assert!(safe_relative("file.txt:stream", 32).is_err());
        assert!(safe_relative("foo\0bar.txt", 32).is_err());
        assert!(safe_relative(".. /escape.txt", 32).is_err());
        assert!(safe_relative("a/.. /b.txt", 32).is_err());
        assert!(safe_relative("a/.../b.txt", 32).is_err());
        assert!(safe_relative("a/   /b.txt", 32).is_err());
        assert!(safe_relative("a/ . /b.txt", 32).is_err());
        assert!(safe_relative("", 32).is_err());
        assert!(safe_relative("./", 32).is_err());
    }

    #[test]
    fn enforces_depth_and_sanitizes_reserved_and_illegal_names() {
        assert!(safe_relative("a/b/c/d.txt", 3).is_err());
        assert_eq!(
            safe_relative("a/b/c.txt", 3).unwrap(),
            PathBuf::from("a").join("b").join("c.txt")
        );

        assert_eq!(safe_relative("CON", 32).unwrap(), PathBuf::from("CON_"));
        assert_eq!(safe_relative("nul.txt", 32).unwrap(), PathBuf::from("nul_.txt"));
        assert_eq!(safe_relative("dir/COM1.log", 32).unwrap(), PathBuf::from("dir").join("COM1_.log"));
        assert_eq!(safe_relative("lpt9", 32).unwrap(), PathBuf::from("lpt9_"));
        assert_eq!(safe_relative("aux.tar.gz", 32).unwrap(), PathBuf::from("aux_.tar.gz"));

        assert_eq!(safe_relative("bad<name>?.txt", 32).unwrap(), PathBuf::from("bad_name__.txt"));
        assert_eq!(safe_relative("trailing. ", 32).unwrap(), PathBuf::from("trailing__"));
    }

    #[test]
    fn path_conflict_tracker_skips_file_dir_collisions() {
        let mut tracker = PathConflictTracker::default();
        assert!(!tracker.check_and_record(Path::new("a"), false));
        assert!(tracker.check_and_record(Path::new("a/b.txt"), false));
        assert!(tracker.check_and_record(Path::new("a/sub"), true));
        assert!(!tracker.check_and_record(Path::new("dir/file.txt"), false));
        assert!(tracker.check_and_record(Path::new("dir"), false));
        assert_eq!(tracker.skipped_conflicts, 3);
    }

    #[test]
    fn long_path_prefixes_windows_paths() {
        #[cfg(windows)]
        {
            assert_eq!(
                long_path(Path::new(r"C:\foo\bar")),
                PathBuf::from(r"\\?\C:\foo\bar")
            );
            assert_eq!(
                long_path(Path::new(r"\\server\share\file.bin")),
                PathBuf::from(r"\\?\UNC\server\share\file.bin")
            );
            assert_eq!(
                long_path(Path::new(r"\\?\C:\already")),
                PathBuf::from(r"\\?\C:\already")
            );
            assert_eq!(long_path(Path::new("relative/path")), PathBuf::from("relative/path"));
        }
        #[cfg(not(windows))]
        {
            assert_eq!(long_path(Path::new("/tmp/foo")), PathBuf::from("/tmp/foo"));
        }
    }
}
