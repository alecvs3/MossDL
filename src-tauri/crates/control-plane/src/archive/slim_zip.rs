//! Unpacks the wanted files of a program's ZIP, from a file or straight from the web without the rest.
//! Unlike `archive-worker` it keeps links inside the folder, which programs for macOS need.

use super::ahead::Ahead;
use super::contents::{trouble, zip_members, Source, Trouble, ZipMember};
use super::ranges::{Budget, Remote, Way, Web};
use std::cell::RefCell;
use std::collections::BTreeMap;
use std::fs::{self, File};
use std::io::{Read, Seek, SeekFrom};
use std::path::{Component, Path, PathBuf};
use std::time::Duration;

/// Stretches closer than this are fetched as one.
const GAP: u64 = 128 * 1024;
/// A file's own header may be longer than its line in the list.
const PAD: u64 = 4096;

pub(crate) struct Slim<'a> {
    pub skip: &'a dyn Fn(&str) -> bool,
    /// Another name for what is kept.
    pub rename: Option<&'a str>,
    /// Bytes fetched and bytes to fetch, files kept and left out.
    pub progress: &'a dyn Fn(u64, u64, usize, usize),
}

#[derive(Debug, Default, Clone, Copy)]
pub(crate) struct Unpacked {
    pub kept: usize,
    pub skipped: usize,
    pub fetched: u64,
    pub whole: u64,
}

pub(crate) enum NotUnpacked {
    /// The server only sends the whole file.
    NoParts(String),
    Failed(String),
}

impl From<Trouble> for NotUnpacked {
    fn from(why: Trouble) -> Self {
        if why.code == "no_partial" { Self::NoParts(why.detail) } else { Self::Failed(why.detail) }
    }
}

struct Local(RefCell<File>, u64);

impl Source for Local {
    fn size(&self) -> u64 {
        self.1
    }

    fn read_at(&self, offset: u64, length: u64) -> Result<Vec<u8>, Trouble> {
        let mut file = self.0.borrow_mut();
        let mut data = vec![0; length.min(self.1.saturating_sub(offset)) as usize];
        file.seek(SeekFrom::Start(offset)).and_then(|_| file.read_exact(&mut data)).map_err(|e| trouble("unreadable", e.to_string()))?;
        Ok(data)
    }
}

pub(crate) fn from_file(path: &Path, target: &Path, slim: &Slim) -> Result<Unpacked, String> {
    let file = File::open(path).map_err(|e| e.to_string())?;
    let size = file.metadata().map_err(|e| e.to_string())?.len();
    let source = Local(RefCell::new(file), size);
    let members = zip_members(&source).map_err(|e| e.detail)?;
    let (kept, skipped) = wanted(&members, slim);
    for member in &kept {
        unpack(&source, member, target, slim.rename)?;
    }
    Ok(Unpacked { kept: kept.len(), skipped, fetched: size, whole: size })
}

pub(crate) fn from_web(way: &Way, url: &str, target: &Path, slim: &Slim) -> Result<Unpacked, NotUnpacked> {
    let (web, budget) = (Web::new(way.clone()).map_err(NotUnpacked::Failed)?, Budget::new(usize::MAX, Duration::from_secs(600)));
    let remote = Remote::open(&web, &budget, url.to_owned(), BTreeMap::new(), Duration::from_secs(60))?;
    let members = zip_members(&remote)?;
    let (kept, skipped) = wanted(&members, slim);
    let stretches = stretches(&members, &kept, remote.size());
    let planned = stretches.iter().map(|(from, to)| to - from).sum::<u64>().max(1);
    let done = std::cell::Cell::new(0);
    let progress = |fetched: u64| (slim.progress)(fetched, planned, done.get(), skipped);
    let source = Ahead::new(way, url, remote.size(), &stretches, &progress);
    for member in &kept {
        unpack(&source, member, target, slim.rename).map_err(NotUnpacked::Failed)?;
        done.set(done.get() + 1);
    }
    Ok(Unpacked { kept: kept.len(), skipped, fetched: planned + budget.bytes.get(), whole: remote.size() })
}

fn wanted<'m>(members: &'m [ZipMember], slim: &Slim) -> (Vec<&'m ZipMember>, usize) {
    let files: Vec<&ZipMember> = members.iter().filter(|m| !m.entry.directory).collect();
    let mut kept: Vec<&ZipMember> = files.iter().copied().filter(|m| !(slim.skip)(&m.entry.path)).collect();
    kept.sort_by_key(|m| m.offset);
    (kept.clone(), files.len() - kept.len())
}

/// The parts of the ZIP that hold the wanted files, near ones joined.
fn stretches(all: &[ZipMember], kept: &[&ZipMember], size: u64) -> Vec<(u64, u64)> {
    let mut starts: Vec<u64> = all.iter().map(|m| m.offset).collect();
    starts.sort_unstable();
    let mut out: Vec<(u64, u64)> = Vec::new();
    for member in kept {
        let next = starts.get(starts.partition_point(|&start| start <= member.offset)).copied().unwrap_or(size);
        let end = next.min(member.offset + member.packed + member.entry.path.len() as u64 + PAD).min(size);
        match out.last_mut() {
            Some((_, last)) if member.offset <= *last + GAP => *last = end.max(*last),
            _ => out.push((member.offset, end)),
        }
    }
    out
}

/// Only inside the folder: no drive, no root, no way up.
pub(crate) fn inside(target: &Path, name: &str) -> Result<PathBuf, String> {
    let path = PathBuf::from(name.replace('\\', "/"));
    let plain = path.components().all(|part| matches!(part, Component::Normal(_) | Component::CurDir)) && !name.contains(':');
    if plain && path.file_name().is_some() { Ok(target.join(path)) } else { Err(format!("Unsafe archive member path: {name}")) }
}

/// Whether a link at `name` stays inside the folder.
#[cfg(any(test, unix))]
pub(crate) fn link_stays(name: &str, to: &str) -> bool {
    let mut depth = Path::new(name).components().count() as i64 - 1;
    Path::new(to).components().all(|part| {
        match part {
            Component::Normal(_) => depth += 1,
            Component::ParentDir => depth -= 1,
            Component::CurDir => {}
            _ => return false,
        }
        depth >= 0
    })
}

fn unpack(source: &dyn Source, member: &ZipMember, target: &Path, rename: Option<&str>) -> Result<(), String> {
    let name = member.entry.path.as_str();
    let told = |why: &str| format!("{name}: {why}");
    let head = source.read_at(member.offset, 30).map_err(|e| told(&e.detail))?;
    let two = |data: &[u8], at: usize| u64::from(u16::from_le_bytes([data[at], data[at + 1]]));
    if head.len() < 30 || !head.starts_with(b"PK\x03\x04") {
        return Err(told("is not where the list says"));
    }
    let packed = source.read_at(member.offset + 30 + two(&head, 26) + two(&head, 28), member.packed).map_err(|e| told(&e.detail))?;
    let (method, checksum) = (two(&member.record, 10), u32::from_le_bytes(member.record[16..20].try_into().unwrap_or_default()));
    let data = match method {
        0 => packed,
        8 => {
            // One byte more than promised is enough to notice a lie.
            let mut data = Vec::with_capacity(member.entry.size.min(1 << 30) as usize);
            flate2::read::DeflateDecoder::new(&packed[..]).take(member.entry.size + 1).read_to_end(&mut data).map_err(|e| told(&e.to_string()))?;
            data
        }
        other => return Err(told(&format!("packing method {other} is not known"))),
    };
    let mut sum = flate2::Crc::new();
    sum.update(&data);
    if data.len() as u64 != member.entry.size || sum.sum() != checksum {
        return Err(told("is damaged"));
    }
    let to = inside(target, rename.unwrap_or(name))?;
    fs::create_dir_all(to.parent().unwrap_or(target)).map_err(|e| told(&e.to_string()))?;
    let mode = u32::from_le_bytes(member.record[38..42].try_into().unwrap_or_default()) >> 16;
    write(&to, rename.unwrap_or(name), &data, mode).map_err(|e| told(&e))
}

#[cfg(unix)]
fn write(to: &Path, name: &str, data: &[u8], mode: u32) -> Result<(), String> {
    use std::os::unix::fs::PermissionsExt;
    if mode & 0o170000 == 0o120000 {
        let link = std::str::from_utf8(data).map_err(|e| e.to_string())?;
        if !link_stays(name, link) {
            return Err(format!("Unsafe symlink target: {link}"));
        }
        return std::os::unix::fs::symlink(link, to).map_err(|e| e.to_string());
    }
    fs::write(to, data).map_err(|e| e.to_string())?;
    if mode & 0o777 != 0 {
        fs::set_permissions(to, fs::Permissions::from_mode(mode & 0o777)).map_err(|e| e.to_string())?;
    }
    Ok(())
}

#[cfg(not(unix))]
fn write(to: &Path, _: &str, data: &[u8], _: u32) -> Result<(), String> {
    fs::write(to, data).map_err(|e| e.to_string())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn nothing_is_written_outside_the_folder() {
        for bad in ["../a", "a/../../b", "/etc/a", "C:/a", r"..\a", "a:b", ""] {
            assert!(inside(Path::new("root"), bad).is_err(), "{bad}");
        }
        assert_eq!(inside(Path::new("root"), "a/b.txt").unwrap(), Path::new("root").join("a/b.txt"));
        assert!(link_stays("App/Versions/Current", "A") && link_stays("App/lib", "Versions/Current/lib") && link_stays("a/b/c", "../d"));
        assert!(!link_stays("App/lib", "../../x") && !link_stays("lib", "/usr/lib") && !link_stays("a/b", "c/../../../d"));
    }
}
