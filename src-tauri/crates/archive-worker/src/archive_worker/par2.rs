//! Repairs an archive's volumes from the PAR2 files next to it.
//!
//! PAR2 files come from the same stranger as the archive, so nothing in them is trusted:
//! only volumes of the archive being extracted are ever written, names must be plain file
//! names, sizes and memory are capped, and a rebuilt block is written only once its
//! checksum matches. Intact blocks are never touched.

use super::sanitize::{entry_key, is_windows_reserved, rename_with_retry};
use super::staging::{fs2_free, ProgressReporter};
use mossdl_archive::volume::split_number;
use rust_par2::recovery::{RecoveryBudget, RecoveryReader};
use rust_par2::{Par2File, Par2FileSet, Repair, SliceHasher};
use std::collections::HashSet;
use std::fs::{self, File, OpenOptions};
use std::io::{self, BufReader, Read, Seek, SeekFrom, Write};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;

const MAX_SLICE_BYTES: u64 = 256 * 1024 * 1024;
/// The PAR2 specification's own limit on input blocks.
const MAX_SLICES: u64 = 32_768;
/// Recovery data held in memory; solving needs about twice this.
const MAX_ROW_BYTES: u64 = 1024 * 1024 * 1024;
const BATCH_BYTES: u64 = 32 * 1024 * 1024;
const MAX_PAR2_FILES: usize = 2_000;

#[derive(Debug, Default, serde::Serialize)]
pub struct Par2Report {
    /// `no_par2`, `unusable` (the PAR2 files, not the archive), `intact`, `repaired` or `unrepairable`.
    pub status: &'static str,
    pub reason: Option<String>,
    pub repaired_files: Vec<String>,
    /// The repaired files that did not exist before.
    pub created_files: Vec<String>,
    pub repaired_blocks: usize,
}

impl Par2Report {
    fn unrepairable(reason: String) -> Self {
        Self { status: "unrepairable", reason: Some(reason), ..Self::default() }
    }
}

/// Refuses relative seeks backwards: a forged packet length would otherwise loop forever.
struct ForwardOnly(BufReader<File>);

impl Read for ForwardOnly {
    fn read(&mut self, buf: &mut [u8]) -> io::Result<usize> {
        self.0.read(buf)
    }
}

impl Seek for ForwardOnly {
    fn seek(&mut self, to: SeekFrom) -> io::Result<u64> {
        match to {
            SeekFrom::Current(n) if n < 0 => Err(io::Error::new(io::ErrorKind::InvalidData, "invalid packet length")),
            _ => self.0.seek(to),
        }
    }
    fn stream_position(&mut self) -> io::Result<u64> {
        self.0.stream_position()
    }
}

/// What the volumes of one archive share: `pack` for `pack.part01.rar`, `pack.rar` and `pack.r00`,
/// `movie.mkv` for `movie.mkv.001`. `None` when the name is not an archive volume.
fn family(name: &str) -> Option<String> {
    let lower = name.to_lowercase();
    if let Some((base, _)) = split_number(&lower) {
        return Some(base.to_string());
    }
    let (stem, ext) = lower.rsplit_once('.')?;
    let old_volume = ext.len() == 3
        && matches!(ext.as_bytes()[0], b'r'..=b'z')
        && ext.bytes().skip(1).all(|b| b.is_ascii_digit());
    if !old_volume && !matches!(ext, "rar" | "zip" | "7z" | "tar" | "tgz" | "gz" | "xz" | "bz2" | "zst") {
        return None;
    }
    match stem.rsplit_once(".part") {
        Some((base, digits)) if !digits.is_empty() && digits.bytes().all(|b| b.is_ascii_digit()) => Some(base.into()),
        _ => Some(stem.into()),
    }
}

fn plain_name(name: &str) -> bool {
    !name.is_empty()
        && name.len() <= 255
        && !name.ends_with(['.', ' '])
        && !name.chars().any(|c| c.is_control() || r#"/\:<>"|?*"#.contains(c))
        && !is_windows_reserved(name)
}

/// The set's files in block order, or why the set cannot be used.
fn checked_files(set: &Par2FileSet) -> Result<Vec<&Par2File>, String> {
    if set.slice_size == 0 || set.slice_size % 4 != 0 || set.slice_size > MAX_SLICE_BYTES {
        return Err(format!("unsupported PAR2 block size {}", set.slice_size));
    }
    let mut names = HashSet::new();
    let mut files = Vec::new();
    let mut slices = 0u64;
    for id in &set.file_order {
        let file = set.files.get(id).ok_or("the PAR2 file list is incomplete")?;
        if !plain_name(&file.filename) {
            return Err("the PAR2 files describe an unsafe file name".into());
        }
        if !names.insert(entry_key(Path::new(&file.filename))) {
            return Err("the PAR2 files describe the same file twice".into());
        }
        let count = file.size.div_ceil(set.slice_size);
        if file.slices.len() as u64 != count {
            return Err("the PAR2 checksums are incomplete".into());
        }
        slices = slices.saturating_add(count);
        files.push(file);
    }
    if files.is_empty() || slices > MAX_SLICES {
        return Err("the PAR2 file list is not valid".into());
    }
    Ok(files)
}

fn par2_files(folder: &Path) -> Result<Vec<PathBuf>, String> {
    let mut found: Vec<(u64, PathBuf)> = fs::read_dir(folder)
        .map_err(|e| e.to_string())?
        .flatten()
        .filter(|e| e.path().extension().is_some_and(|x| x.eq_ignore_ascii_case("par2")))
        .filter_map(|e| e.metadata().ok().filter(|m| m.is_file()).map(|m| (m.len(), e.path())))
        .collect();
    // Smallest first: the index comes before the recovery volumes.
    found.sort();
    found.truncate(MAX_PAR2_FILES);
    Ok(found.into_iter().map(|(_, path)| path).collect())
}

/// The first usable set that covers a volume of this archive.
fn find_set(candidates: &[PathBuf], base: &str) -> Result<Option<Par2FileSet>, String> {
    let mut problem = None;
    for path in candidates {
        let parsed = File::open(path).and_then(|f| Ok((f.metadata()?.len(), f))).map_err(|e| e.to_string());
        let set = parsed.and_then(|(len, file)| {
            rust_par2::parse_par2_reader(&mut ForwardOnly(BufReader::new(file)), len).map_err(|e| e.to_string())
        });
        let failure = match set {
            Ok(set) if !set.files.values().any(|f| family(&f.filename).as_deref() == Some(base)) => continue,
            Ok(set) => match checked_files(&set).map(|_| ()) {
                Ok(()) => return Ok(Some(set)),
                Err(reason) => reason,
            },
            Err(reason) => reason,
        };
        eprintln!(
            "{}",
            serde_json::json!({"subsystem": "archive:par2", "event": "file_skipped",
                "file": path.file_name().map(|n| n.to_string_lossy()), "reason": failure})
        );
        problem = Some(failure);
    }
    problem.map_or(Ok(None), Err)
}

struct Progress<'a> {
    done: u64,
    reporter: Option<Arc<ProgressReporter>>,
    cancel: &'a AtomicBool,
}

impl Progress<'_> {
    fn add(&mut self, bytes: u64) -> Result<(), String> {
        if self.cancel.load(Ordering::Relaxed) {
            return Err("archive extraction canceled".into());
        }
        self.done += bytes;
        if let Some(reporter) = &self.reporter {
            reporter.report(self.done, 0, false);
        }
        Ok(())
    }
}

fn slice_len(file: &Par2File, index: usize, slice_size: u64) -> usize {
    (file.size - index as u64 * slice_size).min(slice_size) as usize
}

fn read_slice(handle: &mut File, file: &Par2File, index: usize, slice_size: u64, buf: &mut Vec<u8>) -> io::Result<()> {
    buf.resize(slice_len(file, index, slice_size), 0);
    handle.seek(SeekFrom::Start(index as u64 * slice_size))?;
    handle.read_exact(buf)
}

pub fn repair(
    archive: &Path,
    cancel: &AtomicBool,
    reporter: impl FnOnce(u64) -> Option<Arc<ProgressReporter>>,
) -> Result<Par2Report, String> {
    let folder = archive.parent().ok_or("archive has no folder")?;
    let base = archive.file_name().and_then(|n| n.to_str()).and_then(family);
    let candidates = par2_files(folder)?;
    let (Some(base), false) = (base, candidates.is_empty()) else {
        return Ok(Par2Report { status: "no_par2", ..Par2Report::default() });
    };
    let set = match find_set(&candidates, &base) {
        Ok(Some(set)) => set,
        Ok(None) => return Ok(Par2Report { status: "no_par2", ..Par2Report::default() }),
        Err(reason) => return Ok(Par2Report { status: "unusable", reason: Some(reason), ..Par2Report::default() }),
    };
    let files = checked_files(&set)?;
    let slice_size = set.slice_size;
    let total_bytes: u64 = files.iter().map(|f| f.size).sum();
    let mut progress = Progress { done: 0, reporter: reporter(total_bytes * 2), cancel };
    if let Some(reporter) = &progress.reporter {
        reporter.report(0, 0, true);
    }
    let mut buf = Vec::new();

    // Find every block that is missing or fails its checksum.
    let mut slices: Vec<(usize, usize)> = Vec::new(); // (file, block within it), by global index
    let mut missing: Vec<usize> = Vec::new();
    let mut to_write: HashSet<usize> = HashSet::new();
    let mut absent: HashSet<usize> = HashSet::new();
    for (at, file) in files.iter().enumerate() {
        let path = folder.join(&file.filename);
        let ours = family(&file.filename).as_deref() == Some(base.as_str());
        let mut handle = match fs::symlink_metadata(&path) {
            Ok(meta) if meta.is_file() => {
                if ours && meta.len() != file.size {
                    to_write.insert(at);
                }
                Some(File::open(&path).map_err(|e| format!("{}: {e}", file.filename))?)
            }
            Ok(_) => return Ok(Par2Report::unrepairable(format!("{} is not a regular file", file.filename))),
            Err(e) if e.kind() == io::ErrorKind::NotFound => {
                absent.insert(at);
                None
            }
            Err(e) => return Err(format!("{}: {e}", file.filename)),
        };
        for index in 0..file.slices.len() {
            let good = handle.as_mut().is_some_and(|handle| {
                read_slice(handle, file, index, slice_size, &mut buf).is_ok()
                    && file.slice_matches(index, &buf, slice_size)
            });
            if !good {
                missing.push(slices.len());
                if ours {
                    to_write.insert(at);
                }
            }
            slices.push((at, index));
            progress.add(slice_len(file, index, slice_size) as u64)?;
        }
    }
    if to_write.is_empty() {
        return Ok(Par2Report { status: "intact", ..Par2Report::default() });
    }
    if missing.len() as u64 * slice_size > MAX_ROW_BYTES {
        return Ok(Par2Report::unrepairable("too much is damaged to repair in memory".into()));
    }

    let mut reader = RecoveryReader::new(set.recovery_set_id, slice_size)
        .with_max_volume_bytes(u64::MAX)
        .with_budget(RecoveryBudget::rows(missing.len()));
    for path in &candidates {
        if reader.kept() == missing.len() {
            break;
        }
        progress.add(0)?;
        let file = File::open(path).map_err(|e| e.to_string())?;
        reader.read_volume(BufReader::with_capacity(1024 * 1024, file));
    }
    if reader.kept() < missing.len() {
        return Ok(Par2Report::unrepairable(format!(
            "{} blocks are damaged or missing and the PAR2 files can restore {}",
            missing.len(),
            reader.kept()
        )));
    }

    let mut rebuilt = Vec::new();
    if !missing.is_empty() {
        let mut solver =
            Repair::new_owning(reader.into_blocks(), slice_size as usize, slices.len()).map_err(|e| e.to_string())?;
        let batch = (BATCH_BYTES / slice_size).clamp(1, 24) as usize;
        let skip: HashSet<usize> = missing.iter().copied().collect();
        let present: Vec<usize> = (0..slices.len()).filter(|i| !skip.contains(i)).collect();
        let mut open: Option<(usize, File)> = None;
        for group in present.chunks(batch) {
            let mut data = Vec::with_capacity(group.len());
            for &global in group {
                let (at, index) = slices[global];
                if open.as_ref().is_none_or(|(current, _)| *current != at) {
                    let handle = File::open(folder.join(&files[at].filename)).map_err(|e| e.to_string())?;
                    open = Some((at, handle));
                }
                let mut block = Vec::new();
                if let Some((_, handle)) = open.as_mut() {
                    read_slice(handle, files[at], index, slice_size, &mut block).map_err(|e| e.to_string())?;
                }
                progress.add(block.len() as u64)?;
                data.push((global, block));
            }
            let fed: Vec<(usize, &[u8])> = data.iter().map(|(i, b)| (*i, b.as_slice())).collect();
            solver.feed_batch(&fed).map_err(|e| e.to_string())?;
        }
        let mut solved = match solver.solve(&missing) {
            Ok(solved) => solved,
            Err(e) => return Ok(Par2Report::unrepairable(e.to_string())),
        };
        // Check everything before writing anything.
        for &global in &missing {
            let (at, index) = slices[global];
            let block = solved.remove(&global).ok_or("a rebuilt block is missing")?;
            if SliceHasher::checksum(&block, slice_size) != files[at].slices[index] {
                return Ok(Par2Report::unrepairable("the PAR2 data does not match these files".into()));
            }
            rebuilt.push((at, index, block));
        }
    }

    let needed: u64 = absent.intersection(&to_write).map(|&at| files[at].size).sum();
    if needed > 0 && fs2_free(folder).is_ok_and(|free| free < needed) {
        return Ok(Par2Report::unrepairable("not enough free disk space to restore the missing files".into()));
    }
    let mut report = Par2Report { status: "repaired", ..Par2Report::default() };
    for (at, file) in files.iter().enumerate().filter(|(at, _)| to_write.contains(at)) {
        let blocks = rebuilt.iter().filter(|(owner, ..)| *owner == at);
        report.repaired_blocks += write_file(folder, file, absent.contains(&at), slice_size, blocks)
            .map_err(|e| format!("{}: {e}", file.filename))?;
        report.repaired_files.push(file.filename.clone());
        if absent.contains(&at) {
            report.created_files.push(file.filename.clone());
        }
    }
    Ok(report)
}

/// Write the rebuilt blocks of one file; a file that was missing appears only once it is whole.
fn write_file<'a>(
    folder: &Path,
    file: &Par2File,
    create: bool,
    slice_size: u64,
    blocks: impl Iterator<Item = &'a (usize, usize, Vec<u8>)>,
) -> io::Result<usize> {
    let target = folder.join(&file.filename);
    let path = if create { folder.join(format!(".{}.repairing", file.filename)) } else { target.clone() };
    let mut count = 0;
    let written = (|| {
        let mut out = OpenOptions::new().write(true).create(create).truncate(create).open(&path)?;
        out.set_len(file.size)?;
        for (_, index, block) in blocks {
            out.seek(SeekFrom::Start(*index as u64 * slice_size))?;
            out.write_all(&block[..slice_len(file, *index, slice_size)])?;
            count += 1;
        }
        out.sync_all()?;
        drop(out);
        if !create {
            return Ok(());
        }
        if fs::symlink_metadata(&target).is_ok() {
            return Err(io::Error::new(io::ErrorKind::AlreadyExists, "a file with this name appeared"));
        }
        rename_with_retry(&path, &target)
    })();
    if written.is_err() && create {
        let _ = fs::remove_file(&path);
    }
    written.map(|()| count)
}

#[cfg(test)]
#[path = "par2_tests.rs"]
mod tests;
