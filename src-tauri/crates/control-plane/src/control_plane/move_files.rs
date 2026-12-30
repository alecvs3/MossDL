//! The files of a download on their way to another folder, without the list.
//!
//! On one drive they are renamed. To another drive they are first copied under names of their own; the old ones go
//! only once the new ones are complete. Every step can be repeated, so a start after a crash ends what was begun.

use std::fs::{self, File, OpenOptions};
use std::io::{Read, Seek, SeekFrom, Write};
use std::path::{Path, PathBuf};
use std::time::UNIX_EPOCH;

use serde::{Deserialize, Serialize};
use serde_json::{json, Value};

pub(crate) const PART: &str = ".part";
pub(crate) const JOURNAL: &str = ".part.ranges.json";
const BLOCK: usize = 4 * 1024 * 1024;
/// How often the copy waits for the drive, so that the progress shown is real and Cancel is quick.
const FLUSH_EVERY: u64 = 64 * 1024 * 1024;

/// What is moved. It is kept in the database until all of it is done.
#[derive(Serialize, Deserialize, Clone, Debug, PartialEq, Default)]
pub(crate) struct Move {
    pub from: String,
    pub to: String,
    /// The data first, then the record of what of it is saved.
    pub names: Vec<String>,
    /// Marks the copies as those of this download.
    pub mark: String,
    /// To another drive.
    pub copied: bool,
    /// The list has the new folder; from here on it only goes forward.
    #[serde(default)]
    pub switched: bool,
    /// `start`, `queue` or nothing: what the download does afterwards.
    #[serde(default)]
    pub then: String,
    /// The list keeps the path of the file itself, as the engine does for its own downloads.
    #[serde(default)]
    pub to_file: bool,
    /// The stage and its detail to go back to.
    #[serde(default)]
    pub stage: Value,
    #[serde(default)]
    pub detail: Value,
}

#[derive(Debug, PartialEq)]
pub(crate) enum Stopped {
    Canceled,
    Failed(String),
}

fn failed(what: &str, path: &Path, error: impl std::fmt::Display) -> Stopped {
    Stopped::Failed(format!("{what} {}: {error}", path.display()))
}

fn exists(path: &Path) -> bool {
    path.symlink_metadata().is_ok()
}

/// The saved pieces of a part, or all of a file that has no such record.
fn pieces(folder: &Path, name: &str) -> Result<Vec<(u64, u64)>, Stopped> {
    let file = folder.join(name);
    let length = file.metadata().map_err(|e| failed("could not read", &file, e))?.len();
    let whole = vec![(0, length)];
    let Some(stem) = name.strip_suffix(PART) else { return Ok(whole) };
    let Ok(raw) = fs::read(folder.join(format!("{stem}{JOURNAL}"))) else { return Ok(whole) };
    let Ok(journal) = serde_json::from_slice::<Value>(&raw) else { return Ok(whole) };
    let ranges = serde_json::from_value::<Vec<(u64, u64)>>(journal["ranges"].clone());
    // One that does not fit the file is not trusted by the downloader either.
    Ok(ranges.ok().filter(|all| all.iter().all(|(start, end)| start <= end && *end <= length)).unwrap_or(whole))
}

/// Lets the holes of a part take no room. A drive that cannot do that fills them, which is only slower.
#[cfg(windows)]
pub(crate) fn allow_holes(file: &File) {
    use std::os::windows::io::AsRawHandle;
    use windows_sys::Win32::System::{Ioctl::FSCTL_SET_SPARSE, IO::DeviceIoControl};
    let mut returned = 0;
    let none = std::ptr::null_mut();
    unsafe { DeviceIoControl(file.as_raw_handle(), FSCTL_SET_SPARSE, std::ptr::null(), 0, none, 0, &mut returned, none.cast()) };
}
#[cfg(not(windows))]
pub(crate) fn allow_holes(_: &File) {}

impl Move {
    pub fn old(&self, name: &str) -> PathBuf {
        Path::new(&self.from).join(name)
    }

    pub fn new_path(&self, name: &str) -> PathBuf {
        Path::new(&self.to).join(name)
    }

    fn copy_of(&self, at: usize) -> PathBuf {
        Path::new(&self.to).join(format!("{}-{at}.moving", self.mark))
    }

    /// How many bytes there are to copy.
    pub fn bytes(&self) -> Result<u64, Stopped> {
        let mut all = 0;
        for name in &self.names {
            all += pieces(Path::new(&self.from), name)?.iter().map(|(start, end)| end - start).sum::<u64>();
        }
        Ok(all)
    }

    /// Copies everything beside its place in the new folder. `go_on` hears how much is copied and may end it.
    pub fn copy(&self, go_on: &mut dyn FnMut(u64) -> bool) -> Result<(), Stopped> {
        let mut done = 0;
        for (at, name) in self.names.iter().enumerate() {
            self.copy_one(name, &self.copy_of(at), &mut done, go_on)?;
        }
        Ok(())
    }

    fn copy_one(&self, name: &str, copy: &Path, done: &mut u64, go_on: &mut dyn FnMut(u64) -> bool) -> Result<(), Stopped> {
        let old = self.old(name);
        let ranges = pieces(Path::new(&self.from), name)?;
        let mut from = File::open(&old).map_err(|e| failed("could not read", &old, e))?;
        let about = from.metadata().map_err(|e| failed("could not read", &old, e))?;
        let wrong = |e: std::io::Error| failed("could not write", copy, e);
        let mut to = OpenOptions::new().write(true).create(true).truncate(true).open(copy).map_err(wrong)?;
        if ranges != [(0, about.len())] {
            allow_holes(&to);
        }
        let mut block = vec![0; BLOCK];
        let mut unflushed = 0;
        for (start, end) in ranges {
            from.seek(SeekFrom::Start(start)).map_err(|e| failed("could not read", &old, e))?;
            to.seek(SeekFrom::Start(start)).map_err(wrong)?;
            let mut left = end - start;
            while left > 0 {
                if !go_on(*done) {
                    return Err(Stopped::Canceled);
                }
                let size = left.min(BLOCK as u64) as usize;
                from.read_exact(&mut block[..size]).map_err(|e| failed("could not read", &old, e))?;
                to.write_all(&block[..size]).map_err(wrong)?;
                (left, unflushed) = (left - size as u64, unflushed + size as u64);
                if unflushed >= FLUSH_EVERY {
                    to.sync_data().map_err(wrong)?;
                    unflushed = 0;
                }
                *done += size as u64;
            }
        }
        to.set_len(about.len()).map_err(wrong)?;
        self.copy_origin(&old, copy);
        if let Ok(time) = about.modified() {
            // Only the date shown in the folder; some drives cannot keep it.
            let _ = to.set_modified(time);
        }
        to.sync_all().map_err(wrong)?;
        if go_on(*done) { Ok(()) } else { Err(Stopped::Canceled) }
    }

    /// Windows' note that the file came from the internet.
    fn copy_origin(&self, old: &Path, copy: &Path) {
        if cfg!(windows) {
            let note = |path: &Path| PathBuf::from(format!("{}:Zone.Identifier", path.display()));
            if let Ok(origin) = fs::read(note(old)) {
                if let Err(error) = fs::write(note(copy), origin) {
                    eprintln!("[ControlPlane] {} lost its origin mark: {error}", copy.display());
                }
            }
        }
    }

    /// Gives everything its place. Whatever fails, all is as before.
    /// `Ok(false)`: it cannot be renamed because this is another drive.
    pub fn settle(&self) -> Result<bool, String> {
        let mut made: Vec<(PathBuf, PathBuf)> = Vec::new();
        let result = self.names.iter().enumerate().try_for_each(|(at, name)| {
            let source = if self.copied { self.copy_of(at) } else { self.old(name) };
            let new = self.new_path(name);
            match (exists(&source), exists(&new)) {
                (true, false) => {}
                // Done before MossDL ended.
                (false, true) => return Ok(()),
                (true, true) => return Err(Some(format!("a file named {name} already exists in {}", self.to))),
                (false, false) => return Err(Some(format!("{} is gone", source.display()))),
            }
            fs::rename(&source, &new).map_err(|error| {
                let other_drive = error.kind() == std::io::ErrorKind::CrossesDevices && !self.copied;
                (!other_drive).then(|| format!("could not move {} to {}: {error}", source.display(), new.display()))
            })?;
            made.push((source, new));
            Ok(())
        });
        let result = result.and_then(|()| self.renew_journal().map_err(Some));
        let Err(problem) = result else { return Ok(true) };
        for (source, new) in made.iter().rev() {
            if let Err(error) = fs::rename(new, source) {
                eprintln!("[ControlPlane] {} could not go back: {error}", new.display());
            }
        }
        problem.map_or(Ok(false), Err)
    }

    /// The downloader knows its part by the time it was created, which a copy does not share.
    fn renew_journal(&self) -> Result<(), String> {
        let [part, journal] = &self.names[..] else { return Ok(()) };
        let path = self.new_path(journal);
        let wrong = |error: &dyn std::fmt::Display| format!("could not renew {}: {error}", path.display());
        let raw = fs::read(&path).map_err(|e| wrong(&e))?;
        // One it cannot read is no use to the downloader either; it starts over, as it would have.
        let Ok(mut record) = serde_json::from_slice::<Value>(&raw) else { return Ok(()) };
        if record.get("created_ns").is_none() {
            return Ok(());
        }
        let made = self.new_path(part).metadata().and_then(|about| about.created());
        let Some(made) = made.ok().and_then(|time| time.duration_since(UNIX_EPOCH).ok()) else { return Ok(()) };
        let made = json!(made.as_nanos() as u64);
        if record["created_ns"] == made {
            return Ok(());
        }
        record["created_ns"] = made;
        let fresh = self.new_path(&format!("{journal}.tmp"));
        fs::write(&fresh, record.to_string()).and_then(|()| fs::rename(&fresh, &path)).map_err(|e| wrong(&e))
    }

    /// Removes what was copied, when the new files are in place. Returns what could not be removed.
    pub fn remove_old(&self) -> Vec<String> {
        let gone = |path: PathBuf| match fs::remove_file(&path) {
            Err(error) if error.kind() != std::io::ErrorKind::NotFound => Some(format!("{}: {error}", path.display())),
            _ => None,
        };
        let there = self.copied && self.names.iter().all(|name| exists(&self.new_path(name)));
        if there { self.names.iter().filter_map(|name| gone(self.old(name))).collect() } else { Vec::new() }
    }

    /// Removes copies that are not used.
    pub fn remove_copies(&self) -> Vec<String> {
        (0..self.names.len())
            .map(|at| self.copy_of(at))
            .filter_map(|copy| match fs::remove_file(&copy) {
                Err(error) if error.kind() != std::io::ErrorKind::NotFound => Some(format!("{}: {error}", copy.display())),
                _ => None,
            })
            .collect()
    }

    /// Whether everything is still where it was.
    pub fn old_complete(&self) -> bool {
        self.names.iter().all(|name| exists(&self.old(name)))
    }
}

#[cfg(test)]
#[path = "move_files_tests.rs"]
mod tests;
