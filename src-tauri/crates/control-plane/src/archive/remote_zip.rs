//! Some files out of a ZIP on the web, without downloading the rest. They are put into a small ZIP of their own,
//! which `archive-worker` unpacks like any other: it checks names, sizes and checksums.

use super::ask::{self, Refused};
use super::contents::{zip_members, Source, Trouble, ZipMember};
use super::ranges::{Budget, Remote, Way, Web};
use super::STAGING_PREFIX;
use serde_json::{json, Value};
use std::collections::{BTreeMap, HashSet};
use std::fs::{self, File};
use std::io::{BufWriter, Write};
use std::path::{Path, PathBuf};
use std::time::Duration;

const PIECE: u64 = 8 * 1024 * 1024;
const BIG: u64 = 0xFFFF_FFFF;

fn plain(path: &str) -> String {
    path.replace('\\', "/").trim_start_matches('/').to_owned()
}

/// Copies one member as it is and returns where it starts in the new ZIP.
fn copy(source: &dyn Source, member: &ZipMember, to: &mut impl Write, at: &mut u64) -> Result<(), String> {
    let text = |e: Trouble| if e.code == "no_partial" { format!("the server does not send parts of a file ({})", e.detail) } else { e.detail };
    let head = source.read_at(member.offset, PIECE.min(member.packed + 4096)).map_err(text)?;
    if !head.starts_with(b"PK\x03\x04") || head.len() < 30 {
        return Err(format!("{} is not where the list says", member.entry.path));
    }
    let two = |i: usize| u64::from(u16::from_le_bytes([head[i], head[i + 1]]));
    let mut left = 30 + two(26) + two(28) + member.packed;
    let mut offset = member.offset;
    let mut piece = head;
    loop {
        piece.truncate(left.min(PIECE) as usize);
        if piece.is_empty() {
            return Err("the ZIP ends too early".into());
        }
        to.write_all(&piece).map_err(|e| e.to_string())?;
        (left, offset, *at) = (left - piece.len() as u64, offset + piece.len() as u64, *at + piece.len() as u64);
        if left == 0 {
            return Ok(());
        }
        piece = source.read_at(offset, left.min(PIECE)).map_err(text)?;
    }
}

/// The member's line for the new list, with its new place. Sizes and places over 4 GB go into the ZIP64 field.
fn record(member: &ZipMember, offset: u64) -> Vec<u8> {
    let old = &member.record;
    let two = |i: usize| usize::from(u16::from_le_bytes([old[i], old[i + 1]]));
    let (name, extra) = (two(28), two(30));
    let (mut fields, mut rest) = (Vec::new(), &old[46 + name..46 + name + extra]);
    while rest.len() >= 4 {
        let length = (4 + usize::from(u16::from_le_bytes([rest[2], rest[3]]))).min(rest.len());
        if rest[..2] != [1, 0] {
            fields.extend_from_slice(&rest[..length]);
        }
        rest = &rest[length..];
    }
    let mut line = old[..46 + name].to_vec();
    let mut big = Vec::new();
    for (place, value) in [(24, member.entry.size), (20, member.packed), (42, offset)] {
        let short = value.min(BIG) as u32;
        line[place..place + 4].copy_from_slice(&short.to_le_bytes());
        if value >= BIG {
            big.extend_from_slice(&value.to_le_bytes());
        }
    }
    if !big.is_empty() {
        fields.extend_from_slice(&[1, 0, big.len() as u8, 0]);
        fields.extend_from_slice(&big);
    }
    line[30..32].copy_from_slice(&(fields.len() as u16).to_le_bytes());
    line.extend_from_slice(&fields);
    line.extend_from_slice(&old[46 + name + extra..]);
    line
}

fn write_zip(source: &dyn Source, members: &[&ZipMember], path: &Path) -> Result<(), String> {
    let fail = |e: std::io::Error| e.to_string();
    let mut file = BufWriter::new(File::create(path).map_err(fail)?);
    let (mut at, mut list) = (0, Vec::new());
    for member in members {
        let start = at;
        copy(source, member, &mut file, &mut at)?;
        list.extend_from_slice(&record(member, start));
    }
    let (count, length) = (members.len() as u64, list.len() as u64);
    file.write_all(&list).map_err(fail)?;
    if count >= 0xFFFF || at >= BIG || length >= BIG {
        let mut end = b"PK\x06\x06".to_vec();
        end.extend_from_slice(&44u64.to_le_bytes());
        end.extend_from_slice(&[45, 0, 45, 0, 0, 0, 0, 0, 0, 0, 0, 0]);
        for value in [count, count, length, at] {
            end.extend_from_slice(&value.to_le_bytes());
        }
        end.extend_from_slice(b"PK\x06\x07\0\0\0\0");
        end.extend_from_slice(&(at + length).to_le_bytes());
        end.extend_from_slice(&1u32.to_le_bytes());
        file.write_all(&end).map_err(fail)?;
    }
    let mut end = b"PK\x05\x06\0\0\0\0".to_vec();
    for _ in 0..2 {
        end.extend_from_slice(&(count.min(0xFFFF) as u16).to_le_bytes());
    }
    end.extend_from_slice(&(length.min(BIG) as u32).to_le_bytes());
    end.extend_from_slice(&(at.min(BIG) as u32).to_le_bytes());
    end.extend_from_slice(&[0, 0]);
    file.write_all(&end).and_then(|()| file.flush()).map_err(fail)
}

/// Every file below a folder, as paths relative to it.
fn files_below(root: &Path, below: &Path, found: &mut Vec<PathBuf>) -> std::io::Result<()> {
    for entry in fs::read_dir(root.join(below))? {
        let entry = entry?;
        let path = below.join(entry.file_name());
        if entry.file_type()?.is_dir() {
            files_below(root, &path, found)?;
        } else {
            found.push(path);
        }
    }
    Ok(())
}

/// The full paths of every file below a folder; none when it cannot be read.
pub(crate) fn files_in(root: &Path) -> Vec<PathBuf> {
    let mut found = Vec::new();
    match files_below(root, Path::new(""), &mut found) {
        Ok(()) => found.into_iter().map(|file| root.join(file)).collect(),
        Err(e) => {
            eprintln!("[FOLDER_UNREADABLE] {}: {e}", root.display());
            Vec::new()
        }
    }
}

/// Moves the files over; one that is there already is replaced.
pub(crate) fn move_in(from: &Path, to: &Path) -> Result<usize, String> {
    let mut files = Vec::new();
    files_below(from, Path::new(""), &mut files).map_err(|e| e.to_string())?;
    for file in &files {
        let target = to.join(file);
        let folder = target.parent().unwrap_or(to);
        fs::create_dir_all(folder).and_then(|()| fs::rename(from.join(file), &target)).map_err(|e| format!("{}: {e}", target.display()))?;
    }
    Ok(files.len())
}

pub(crate) fn extract(worker: &Path, way: Way, url: &str, target: &Path, chosen: &[&str]) -> Result<Value, String> {
    let wanted: HashSet<String> = chosen.iter().filter(|p| !p.trim().is_empty()).map(|p| plain(p)).collect();
    if wanted.is_empty() {
        return Err("No archive entries selected for extraction".into());
    }
    let (web, budget) = (Web::new(way)?, Budget::new(usize::MAX, Duration::from_secs(24 * 3600)));
    let remote = Remote::open(&web, &budget, url.to_owned(), BTreeMap::new(), Duration::from_secs(300)).map_err(|e| match e.code {
        "no_partial" => format!("the server does not send parts of a file ({})", e.detail),
        _ => e.detail,
    })?;
    let members = zip_members(&remote).map_err(|e| e.detail)?;
    let files: Vec<&ZipMember> = members.iter().filter(|m| !m.entry.directory).collect();
    let mut kept: Vec<&ZipMember> = files.iter().copied().filter(|m| wanted.contains(&plain(&m.entry.path))).collect();
    kept.sort_by_key(|m| m.offset);
    fs::create_dir_all(target).map_err(|e| e.to_string())?;
    if !kept.is_empty() {
        let work = target.join(format!("{STAGING_PREFIX}zip-{}", crate::control_plane::wave4_rpc::new_uuid_v4()?));
        let done = fs::create_dir(&work).map_err(|e| e.to_string())
            .and_then(|()| write_zip(&remote, &kept, &work.join("part.zip")))
            .and_then(|()| {
                let params = json!({ "path": work.join("part.zip"), "output_directory": work.join("files") });
                ask::ask(worker, "extract", params, Duration::from_secs(3600)).map_err(|e: Refused| e.to_string())
            })
            .and_then(|_| move_in(&work.join("files"), target));
        if let Err(e) = fs::remove_dir_all(&work) {
            eprintln!("[ARCHIVE_STAGING_LEFT] {}: {e}", work.display());
        }
        done?;
    }
    Ok(json!({
        "extracted": kept.len(), "skipped": files.len() - kept.len(), "bytes_fetched": budget.bytes.get(),
        "total_archive_bytes": remote.size(), "requests": budget.requests.get(),
    }))
}
