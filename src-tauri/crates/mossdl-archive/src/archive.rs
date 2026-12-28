//! Unified MossDL archive container orchestration (RAR 5/7, RAR 1.5–4.x, 7z, ZIP).
//!
//! Features:
//! - Single-open container reader with Windows `\\?\` long-path support and OS read-ahead
//! - First-class cooperative cancellation across PBKDF2/SHA-256 KDF, block pipelines, and workers
//! - Zero `.unwrap()` mutex poisoning panics
//! - Memory-budgeted parallel extraction (`extract_parallel_with_options`)
//! - Zero-disk-write single-file ZIP span verification (`verify_zip_with_spans`)

use std::fs::File;
use std::io::{BufReader, Read};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Condvar, Mutex};

use crate::codecs::{
    blake2sp, crypto, rar4, sevenz,
    unpack5::{self, Member, MemberSink, Unpack5},
    zip,
};
use crate::entry::{Entry, Redirect};
use crate::error::{Error, Result};
use crate::platform::{Priority, apply_priority, long_path, memory_budget, open_read, threads};
use crate::volume;

const SIG5: &[u8; 8] = b"Rar!\x1a\x07\x01\x00";
const SIG4: &[u8; 7] = b"Rar!\x1a\x07\x00";
/// A RAR 5 base header is at most 2 MiB (three vint bytes).
const MAX_HEADER: u64 = 2 << 20;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Format {
    Rar5,
    Rar4,
    Zip,
    SevenZ,
}

/// Configuration for parallel extraction.
#[derive(Clone, Debug)]
pub struct ExtractOptions {
    pub threads: usize,
    pub priority: Priority,
    pub memory_budget: u64,
    pub cancel: Option<Arc<AtomicBool>>,
}

impl Default for ExtractOptions {
    fn default() -> Self {
        Self {
            threads: threads(),
            priority: Priority::default(),
            memory_budget: memory_budget(),
            cancel: None,
        }
    }
}

/// One damaged entry reported by `verify_zip_with_spans`.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct DamagedZipEntry {
    pub name: String,
    pub start: u64,
    pub end: u64,
    pub reason: String,
}

/// Result of zero-disk-write single-file ZIP integrity verification.
#[derive(Clone, Debug)]
pub struct ZipVerifyReport {
    pub valid: bool,
    pub checked_entries: u64,
    pub expanded_bytes: u64,
    pub damaged_entries: Vec<DamagedZipEntry>,
    pub damaged_spans: Vec<(u64, u64)>,
}

/// Receives extracted bytes, member by member.
pub trait Sink {
    /// Called before a member's data. Return `false` to skip it (solid streams still decode
    /// preceding members into the window as required).
    fn begin(&mut self, entry: &Entry) -> std::io::Result<bool>;
    /// Next chunk of decoded bytes (empty slice while skipping solid predecessors).
    fn data(&mut self, bytes: &[u8]) -> std::io::Result<()>;
    /// Called after the member's checksum passed.
    fn end(&mut self, entry: &Entry) -> std::io::Result<()>;
}

pub struct Archive {
    path: PathBuf,
    volumes: Vec<PathBuf>,
    format: Format,
    entries: Vec<Entry>,
    solid: bool,
    volume: bool,
    priority: Priority,
    memory_budget: u64,
    password: Option<Vec<u8>>,
    keys: Mutex<Vec<([u8; 16], u8, Arc<crypto::Keys>)>>,
    folders: Vec<sevenz::Folder>,
    sz_keys: sevenz::KeyCache,
    rar4: Option<Box<rar4::Shared>>,
    /// ZIP central directory start offset (for single-file span verification).
    zip_cd_start: u64,
}

impl Archive {
    pub fn open(path: impl AsRef<Path>) -> Result<Archive> {
        Self::open_with_password(path, None)
    }

    pub fn open_with_password(path: impl AsRef<Path>, password: Option<&str>) -> Result<Archive> {
        Self::open_cancellable(path, password, None)
    }

    pub fn open_cancellable(
        path: impl AsRef<Path>,
        password: Option<&str>,
        cancel: Option<&AtomicBool>,
    ) -> Result<Archive> {
        check_cancel(cancel)?;
        let path = path.as_ref().to_path_buf();
        let mut f = BufReader::with_capacity(64 << 10, open_read(&path)?);
        let mut sig = [0u8; 8];
        let n = f.read(&mut sig)?;
        let mut a = Archive {
            volumes: vec![path.clone()],
            path,
            format: Format::Rar5,
            entries: Vec::new(),
            solid: false,
            volume: false,
            priority: Priority::default(),
            memory_budget: memory_budget(),
            password: password.filter(|p| !p.is_empty()).map(|p| p.as_bytes().to_vec()),
            keys: Mutex::new(Vec::new()),
            folders: Vec::new(),
            sz_keys: Mutex::new(Vec::new()),
            rar4: None,
            zip_cd_start: 0,
        };
        if n >= 6 && &sig[..6] == sevenz::SIGNATURE {
            drop(f);
            if let Some(parts) = volume::numbered_parts(&a.path).filter(|p| p[0] == a.path) {
                a.volumes = parts;
            }
            let src = volume::Joined::new(&a.volumes)?;
            let d = sevenz::read_directory(&src, password.filter(|p| !p.is_empty()), &a.sz_keys)?;
            a.format = Format::SevenZ;
            let (mut entries, data): (Vec<Entry>, Vec<Entry>) =
                d.entries.into_iter().partition(|e| e.folder.is_none());
            entries.extend(data);
            a.solid = entries
                .windows(2)
                .any(|w| w[0].folder.is_some() && w[0].folder == w[1].folder);
            a.entries = entries;
            a.folders = d.folders;
            return Ok(a);
        }
        if n < 8 || &sig != SIG5 {
            if n >= 7 && sig[..7] == SIG4[..] {
                let o = rar4::open(&a.path, a.password.as_deref())?;
                a.format = Format::Rar4;
                (a.entries, a.solid, a.volume, a.volumes, a.path) =
                    (o.entries, o.solid, o.volume, o.volumes, o.path);
                a.rar4 = Some(Box::new(o.shared));
                return Ok(a);
            }
            if n >= 4 && &sig[..4] == b"RE~^" {
                return Err(Error::OldFormat);
            }
            drop(f);
            a.format = Format::Zip;
            if let Some(last) = volume::spanned_last(&a.path) {
                return Self::open_cancellable(last, password, cancel);
            }
            if let Some(parts) = volume::numbered_parts(&a.path) {
                if parts[0] != a.path {
                    return Self::open_cancellable(&parts[0], password, cancel);
                }
                a.volumes = parts;
            }
            let mut src = volume::open_concat(&a.volumes)?;
            let mut d = zip::read_directory(&mut *src, None)?;
            if d.volume && d.disk > 0 {
                if let Some(disks) = volume::spanned_parts(&a.path, d.disk + 1) {
                    let mut bases = Vec::with_capacity(disks.len());
                    let mut at = 0u64;
                    for p in &disks {
                        bases.push(at);
                        at += std::fs::metadata(long_path(p))?.len();
                    }
                    let mut src = volume::open_concat(&disks)?;
                    d = zip::read_directory(&mut *src, Some(&bases))?;
                    a.volumes = disks;
                } else if d.elsewhere {
                    return Err(Error::Corrupt("a volume of the set is missing"));
                }
            }
            a.entries = d.entries;
            a.volume = d.volume;
            a.zip_cd_start = d.cd_start;
            return Ok(a);
        }
        let mut more = a.read_volume(&mut f, 0, cancel)?;
        if a.volume {
            if let Some((naming, dir, k)) = volume::Naming::of(&a.path) {
                if k != 0 {
                    let first = dir.join(naming.name(0));
                    let mut f = open_rar5(&first)
                        .map_err(|_| Error::Corrupt("the first volume of the set is missing"))?;
                    a.entries.clear();
                    a.path = first.clone();
                    a.volumes = vec![first];
                    more = a.read_volume(&mut f, 0, cancel)?;
                }
                let mut k = 1;
                while more {
                    check_cancel(cancel)?;
                    let p = dir.join(naming.name(k));
                    let Ok(mut f) = open_rar5(&p) else { break };
                    a.volumes.push(p);
                    more = a.read_volume(&mut f, k as u32, cancel)?;
                    k += 1;
                }
            }
        }
        Ok(a)
    }

    fn read_volume(
        &mut self,
        f: &mut BufReader<File>,
        vol: u32,
        cancel: Option<&AtomicBool>,
    ) -> Result<bool> {
        let mut pos = 8u64;
        let mut body = Vec::new();
        let mut header_key: Option<Arc<crypto::Keys>> = None;
        loop {
            check_cancel(cancel)?;
            let Some(used) = read_header(f, header_key.as_deref(), &mut body)? else {
                return Ok(false);
            };
            pos += used;
            let size = body.len() as u64;
            let mut c = Cursor { b: &body, i: 0 };
            let kind = c.vint()?;
            let flags = c.vint()?;
            let extra_size = if flags & 1 != 0 { c.vint()? } else { 0 };
            let data_size = if flags & 2 != 0 { c.vint()? } else { 0 };
            let extra_start = size
                .checked_sub(extra_size)
                .ok_or(Error::Corrupt("extra area size"))? as usize;
            match kind {
                1 => {
                    let aflags = c.vint()?;
                    self.volume |= aflags & 1 != 0;
                    self.solid |= aflags & 4 != 0;
                }
                2 => {
                    let mut e = parse_file(&mut c, &body[extra_start..])?;
                    let part = volume::Part {
                        vol,
                        offset: pos,
                        size: data_size,
                    };
                    e.packed_size = data_size;
                    e.data_offset = pos;
                    e.split_after = flags & 0x10 != 0;
                    let continued = flags & 8 != 0;
                    match self
                        .entries
                        .last_mut()
                        .filter(|p| continued && p.split_after && p.name == e.name)
                    {
                        Some(prev) => {
                            prev.parts.push(part);
                            prev.packed_size += data_size;
                            prev.split_after = e.split_after;
                            if !e.split_after {
                                prev.crc32 = e.crc32;
                                prev.blake2sp = e.blake2sp;
                                if let (Some(p), Some(last)) = (&mut prev.crypt, &e.crypt) {
                                    p.mac_checksums = last.mac_checksums;
                                }
                            }
                        }
                        None => {
                            e.split_before = continued;
                            e.parts = vec![part];
                            self.entries.push(e);
                        }
                    }
                }
                3 => {}
                4 => {
                    if c.vint()? != 0 {
                        return Err(Error::Unsupported("encryption version"));
                    }
                    let eflags = c.vint()?;
                    let kdf_log = c.take(1)?[0];
                    let salt: [u8; 16] = c.take(16)?.try_into().unwrap();
                    let check = if eflags & 1 != 0 {
                        Some(c.take(12)?.try_into().unwrap())
                    } else {
                        None
                    };
                    let p = crypto::Params {
                        kdf_log,
                        salt,
                        iv: [0; 16],
                        check,
                        mac_checksums: false,
                    };
                    header_key = Some(self.keys_for(&p, cancel)?);
                }
                5 => return Ok(c.vint().unwrap_or(0) & 1 != 0),
                _ => {
                    if flags & 4 == 0 {
                        return Err(Error::Unsupported("unknown header type"));
                    }
                }
            }
            if data_size > 0 {
                f.seek_relative(data_size as i64)?;
                pos += data_size;
            }
        }
    }

    pub fn format(&self) -> Format {
        self.format
    }

    pub fn entries(&self) -> &[Entry] {
        &self.entries
    }

    pub fn is_solid(&self) -> bool {
        self.solid
    }

    pub fn is_volume(&self) -> bool {
        self.volume
    }

    pub fn set_priority(&mut self, p: Priority) {
        self.priority = p;
    }

    pub fn set_memory_budget(&mut self, bytes: u64) {
        self.memory_budget = bytes;
    }

    pub fn can_extract(&self) -> bool {
        self.unsupported().is_none()
    }

    /// Returns the first unsupported/incomplete member and the exact reason.
    pub fn unsupported(&self) -> Option<(&Entry, Error)> {
        self.entries.iter().find_map(|e| {
            let why = match self.format {
                Format::Rar5 | Format::Rar4 if !e.has_data() => None,
                Format::Rar5 | Format::Rar4 if e.encrypted && e.crypt.is_none() => {
                    Some(Error::Unsupported("old RAR encryption"))
                }
                Format::Rar5 | Format::Rar4 if e.split_before || e.split_after => {
                    Some(Error::MissingVolume(e.name.clone()))
                }
                Format::Rar4 if !rar4::supported(e) => {
                    Some(Error::Unsupported("RAR compression method"))
                }
                Format::Zip if self.volume => Some(Error::Unsupported("ZIP volume set")),
                Format::Zip if !zip::supported(e) => {
                    Some(Error::Unsupported("ZIP compression or encryption method"))
                }
                Format::SevenZ
                    if !e
                        .folder
                        .is_none_or(|f| self.folders.get(f as usize).is_some_and(|f| f.supported())) =>
                {
                    Some(Error::Unsupported("7z coder"))
                }
                _ => None,
            };
            why.map(|w| (e, w))
        })
    }

    pub fn needs_password(&self) -> bool {
        self.entries.iter().any(|e| e.encrypted)
    }

    fn keys_for(
        &self,
        p: &crypto::Params,
        cancel: Option<&AtomicBool>,
    ) -> Result<Arc<crypto::Keys>> {
        let pw = self.password.as_deref().ok_or(Error::NeedPassword)?;
        let cached = self
            .keys
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .iter()
            .find(|(s, l, _)| *s == p.salt && *l == p.kdf_log)
            .map(|(_, _, k)| k.clone());
        let k = match cached {
            Some(k) => k,
            None => {
                let k = Arc::new(crypto::derive_cancellable(pw, &p.salt, p.kdf_log, cancel)?);
                self.keys
                    .lock()
                    .unwrap_or_else(|e| e.into_inner())
                    .push((p.salt, p.kdf_log, k.clone()));
                k
            }
        };
        if p.check.is_some_and(|c| !k.matches(&c)) {
            return Err(Error::BadPassword);
        }
        Ok(k)
    }

    pub fn verify_password(&self) -> Result<()> {
        self.verify_password_cancellable(None)
    }

    pub fn verify_password_cancellable(&self, cancel: Option<&AtomicBool>) -> Result<()> {
        check_cancel(cancel)?;
        if self.format == Format::SevenZ {
            let encrypted = self
                .entries
                .iter()
                .filter(|e| e.encrypted)
                .filter_map(|e| Some((e.folder?, self.folders.get(e.folder? as usize)?)));
            let Some((fi, f)) = encrypted
                .filter(|(_, f)| f.supported())
                .min_by_key(|(_, f)| f.size())
            else {
                return Ok(());
            };
            let sizes: Vec<u64> = self
                .entries
                .iter()
                .filter(|e| e.folder == Some(fi))
                .map(|e| e.size)
                .collect();
            let first = self.entries.iter().find(|e| e.folder == Some(fi));
            let pw = self.password_str()?;
            let ctx = sevenz::Ctx {
                threads: 1,
                priority: self.priority,
                budget: 0,
                cancel: None,
            };
            return sevenz::decode_folder(
                &volume::Joined::new(&self.volumes)?,
                f,
                pw,
                &self.sz_keys,
                &ctx,
                &sizes[..1.min(sizes.len())],
                |_, r| {
                    let mut h = crc32fast::Hasher::new();
                    let mut buf = vec![0u8; 64 << 10];
                    loop {
                        check_cancel(cancel)?;
                        let n = r.read(&mut buf).map_err(|_| Error::BadPassword)?;
                        if n == 0 {
                            break;
                        }
                        h.update(&buf[..n]);
                    }
                    if first.and_then(|e| e.crc32).is_some_and(|c| c != h.finalize()) {
                        return Err(Error::BadPassword);
                    }
                    Ok(true)
                },
            )
            .map_err(|e| if matches!(e, Error::Corrupt(_)) { Error::BadPassword } else { e });
        }
        if self.format == Format::Zip {
            return match self
                .entries
                .iter()
                .find(|e| e.encrypted && !e.is_dir && zip::supported(e))
            {
                Some(e) => {
                    let mut src = volume::open_concat(&self.volumes)?;
                    zip::verify(&mut *src, e, self.password.as_deref())
                }
                None => Ok(()),
            };
        }
        if self.rar4.is_some() {
            if self.password.is_none() && self.needs_password() {
                return Err(Error::NeedPassword);
            }
            let Some(c) = self
                .chains()
                .into_iter()
                .filter(|c| {
                    self.entries[c.start].encrypted
                        && !self.entries[c.start].is_dir
                        && self.entries[c.start].size > 0
                })
                .min_by_key(|c| self.entries[c.start].size)
            else {
                return Ok(());
            };
            struct Discard;
            impl Sink for Discard {
                fn begin(&mut self, _: &Entry) -> std::io::Result<bool> {
                    Ok(true)
                }
                fn data(&mut self, _: &[u8]) -> std::io::Result<()> {
                    Ok(())
                }
                fn end(&mut self, _: &Entry) -> std::io::Result<()> {
                    Ok(())
                }
            }
            self.prepare_keys(1, cancel)?;
            let mut r = Reader::new(&self.volumes);
            return self
                .extract_chain(&mut r, c.start..c.start + 1, &mut Discard, 0, None)
                .map_err(|e| {
                    if matches!(e, Error::Corrupt(_) | Error::BadChecksum(_)) {
                        Error::BadPassword
                    } else {
                        e
                    }
                });
        }
        match self.entries.iter().find_map(|e| e.crypt.as_deref()) {
            Some(p) => self.keys_for(p, cancel).map(|_| ()),
            None => Ok(()),
        }
    }

    fn prepare_keys(&self, n_threads: usize, cancel: Option<&AtomicBool>) -> Result<()> {
        if let Some(sh) = &self.rar4 {
            return sh.prepare_keys(&self.entries, n_threads, self.priority, cancel);
        }
        let mut todo: Vec<&crypto::Params> = Vec::new();
        for p in self.entries.iter().filter_map(|e| e.crypt.as_deref()) {
            if !todo.iter().any(|q| q.salt == p.salt && q.kdf_log == p.kdf_log) {
                todo.push(p);
            }
        }
        if todo.len() < 2 || self.password.is_none() {
            return Ok(());
        }
        let next = std::sync::atomic::AtomicUsize::new(0);
        let failed = Mutex::new(None);
        std::thread::scope(|s| {
            for _ in 0..n_threads.clamp(1, todo.len()) {
                s.spawn(|| {
                    apply_priority(self.priority);
                    while let Some(p) = todo.get(next.fetch_add(1, Ordering::Relaxed)) {
                        if cancel.is_some_and(|c| c.load(Ordering::Relaxed)) {
                            let mut slot = failed.lock().unwrap_or_else(|e| e.into_inner());
                            slot.get_or_insert(Error::Canceled);
                            return;
                        }
                        if let Err(e) = self.keys_for(p, cancel) {
                            failed.lock().unwrap_or_else(|e| e.into_inner()).get_or_insert(e);
                            return;
                        }
                    }
                });
            }
        });
        match failed.into_inner().unwrap_or_else(|e| e.into_inner()) {
            Some(e) => Err(e),
            None => Ok(()),
        }
    }

    fn group_memory(&self, c: &std::ops::Range<usize>, parsers: usize) -> u64 {
        if self.format == Format::Zip {
            return 1 << 20;
        }
        if self.format == Format::SevenZ {
            let f = self.entries[c.start].folder;
            return f
                .and_then(|f| self.folders.get(f as usize))
                .map_or(1 << 20, |f| f.memory());
        }
        if self.format == Format::Rar4 {
            return rar4::group_memory(
                self.rar4.as_deref().expect("RAR 4 state"),
                &self.entries[c.clone()],
            );
        }
        let entries = &self.entries[c.clone()];
        let size: u64 = entries.iter().filter(|e| !e.is_dir).map(|e| e.size).sum();
        let reach = entries.iter().map(|e| e.dict_size).max().unwrap_or(0).min(size);
        let pipe = if parsers > 1 {
            parsers as u64 * 8 * (256 << 10)
        } else {
            0
        };
        Unpack5::window_bytes(reach, size) + pipe
    }

    pub fn extract(&self, sink: &mut dyn Sink) -> Result<()> {
        self.prepare_keys(threads(), None)?;
        let mut r = Reader::new(&self.volumes);
        let parsers = threads().saturating_sub(1);
        for c in self.chains() {
            self.extract_chain(&mut r, c, sink, parsers, None)?;
        }
        Ok(())
    }

    pub fn extract_parallel<S: Sink + Send>(
        &self,
        n_threads: usize,
        make_sink: impl Fn() -> S + Sync,
    ) -> Result<()> {
        self.extract_parallel_with_options(
            &ExtractOptions {
                threads: n_threads,
                priority: self.priority,
                memory_budget: self.memory_budget,
                cancel: None,
            },
            make_sink,
        )
    }

    /// Parallel extraction with full cancellation, priority, and memory-budget control.
    pub fn extract_parallel_with_options<S: Sink + Send>(
        &self,
        opts: &ExtractOptions,
        make_sink: impl Fn() -> S + Sync,
    ) -> Result<()> {
        let cancel_ref = opts.cancel.as_deref();
        check_cancel(cancel_ref)?;
        self.prepare_keys(opts.threads, cancel_ref)?;
        let packed = |c: &std::ops::Range<usize>| {
            self.entries[c.clone()]
                .iter()
                .map(|e| e.packed_size)
                .sum::<u64>()
        };
        let (mut chains, small): (Vec<_>, Vec<_>) =
            self.chains().into_iter().partition(|c| packed(c) >= SMALL);
        chains.sort_by_key(|c| std::cmp::Reverse(packed(c)));
        let big = chains.len();
        chains.extend(small);
        let total = chains.iter().map(packed).sum::<u64>().max(1);
        let n_threads = opts.threads.max(1);
        let format = self.format;
        let parsers_for = |c: &std::ops::Range<usize>| -> usize {
            if format == Format::Zip || format == Format::Rar4 {
                return 0;
            }
            let share = packed(c) as f64 / total as f64;
            ((share * n_threads as f64 * 2.0).round() as usize).min(n_threads)
        };
        let worker_count = n_threads.clamp(1, chains.len().max(1));
        let next = Mutex::new(0usize);
        let take = || {
            let mut next = next.lock().unwrap_or_else(|e| e.into_inner());
            let at = *next;
            let left = chains.len() - at;
            *next += if at < big {
                1
            } else {
                (left / (worker_count * 4)).clamp(1, 64).min(left)
            };
            at..*next
        };
        let budget = Budget {
            used: Mutex::new(0),
            freed: Condvar::new(),
            max: opts.memory_budget,
        };
        let failed = Mutex::new(None::<Error>);
        std::thread::scope(|s| {
            for _ in 0..worker_count {
                s.spawn(|| {
                    apply_priority(opts.priority);
                    let work = || -> Result<()> {
                        let mut r = Reader::new(&self.volumes);
                        let mut sink = make_sink();
                        let mut mine = 0..0;
                        loop {
                            if mine.is_empty() {
                                mine = take();
                            }
                            let Some(c) = mine.next().map(|i| &chains[i]) else {
                                return Ok(());
                            };
                            if cancel_ref.is_some_and(|f| f.load(Ordering::Relaxed)) {
                                return Err(Error::Canceled);
                            }
                            if failed.lock().unwrap_or_else(|e| e.into_inner()).is_some() {
                                return Ok(());
                            }
                            let parsers = parsers_for(c);
                            let need = self.group_memory(c, parsers);
                            if !budget.take(need, cancel_ref) {
                                return Err(Error::Canceled);
                            }
                            let res = self.extract_chain(
                                &mut r,
                                c.clone(),
                                &mut sink,
                                parsers,
                                opts.cancel.clone(),
                            );
                            r.dec.release_window_over(KEEP_WINDOW);
                            budget.give(need);
                            res?;
                        }
                    };
                    if let Err(e) = work() {
                        failed.lock().unwrap_or_else(|p| p.into_inner()).get_or_insert(e);
                        budget.wake_all();
                    }
                });
            }
        });
        match failed.into_inner().unwrap_or_else(|e| e.into_inner()) {
            Some(e) => Err(e),
            None => Ok(()),
        }
    }

    fn chains(&self) -> Vec<std::ops::Range<usize>> {
        if self.format == Format::SevenZ {
            let mut out: Vec<std::ops::Range<usize>> = Vec::new();
            for (i, e) in self.entries.iter().enumerate() {
                match out.last_mut() {
                    Some(r) if e.folder.is_some() && self.entries[r.start].folder == e.folder => {
                        r.end = i + 1;
                    }
                    _ => out.push(i..i + 1),
                }
            }
            return out;
        }
        let mut out = Vec::new();
        let mut start = 0;
        for (i, e) in self.entries.iter().enumerate() {
            if i > start && e.has_data() && !e.solid {
                out.push(start..i);
                start = i;
            }
        }
        if start < self.entries.len() {
            out.push(start..self.entries.len());
        }
        out
    }

    fn extract_chain(
        &self,
        r: &mut Reader,
        chain: std::ops::Range<usize>,
        sink: &mut dyn Sink,
        parsers: usize,
        cancel: Option<Arc<AtomicBool>>,
    ) -> Result<()> {
        let entries = &self.entries[chain];
        if self.format == Format::Zip {
            return self.extract_zip(r, entries, sink, cancel.as_deref());
        }
        if self.format == Format::SevenZ {
            return self.extract_7z(r, entries, sink, parsers, cancel);
        }
        if let Some(sh) = &self.rar4 {
            return rar4::extract_chain(sh, entries, &mut r.files, &mut r.rar4, sink);
        }
        let reach = entries
            .iter()
            .map(|e| e.dict_size)
            .max()
            .unwrap_or(0)
            .min(entries.iter().map(|e| e.size).sum());
        let mut keys = Vec::with_capacity(entries.len());
        for e in entries {
            keys.push(match &e.crypt {
                Some(p) if !e.is_dir => Some(self.keys_for(p, cancel.as_deref())?),
                _ => None,
            });
        }
        for e in entries.iter().filter(|e| e.has_data()) {
            if e.encrypted && e.crypt.is_none() {
                return Err(Error::Unsupported("encryption method"));
            }
            if e.split_before || e.split_after {
                return Err(Error::MissingVolume(e.name.clone()));
            }
        }
        let mut wanted = next_wanted(entries, 0, sink)?;
        let Some(first) = wanted else { return Ok(()) };
        r.dec
            .set_group_size(entries.iter().filter(|e| !e.is_dir).map(|e| e.size).sum());
        let packed: u64 = entries.iter().map(|e| e.packed_size).sum();
        if parsers > 1
            && reach < unpack5::PIPELINE_MAX_DIST
            && packed >= pipe_min()
            && entries.iter().any(|e| e.has_data() && e.method != 0)
        {
            let members: Vec<Member> = entries
                .iter()
                .enumerate()
                .map(|(i, e)| Member {
                    parts: e.parts.clone(),
                    size: e.size,
                    stored: e.method == 0,
                    solid: e.solid,
                    algo: e.algo,
                    is_dir: !e.has_data(),
                    crypt: e
                        .crypt
                        .as_ref()
                        .zip(keys[i].as_ref())
                        .map(|(p, k)| (k.key, p.iv)),
                })
                .collect();
            let mut a = Adapt {
                entries,
                keys: &keys,
                sink,
                wanted: first,
                want: false,
                crc: Check::new(&entries[0]),
            };
            return unpack5::decode_chain(
                &self.volumes,
                &members,
                reach,
                parsers,
                self.priority,
                cancel.as_deref(),
                &mut r.dec,
                &mut a,
            );
        }
        let (files, dec) = (&mut r.files, &mut r.dec);
        for (i, e) in entries.iter().enumerate().filter(|(_, e)| e.has_data()) {
            check_cancel(cancel.as_deref())?;
            let Some(w) = wanted else { break };
            let want = i == w;
            let raw = files.reader(&e.parts);
            let mut src: Box<dyn Read + '_> = match (&e.crypt, &keys[i]) {
                (Some(p), Some(k)) => Box::new(crypto::DecryptReader::new(raw, &k.key, &p.iv)),
                _ => Box::new(raw),
            };
            let mut crc = Check::new(e);
            let mut out = |d: &[u8]| -> Result<()> {
                crc.update(d);
                sink.data(if want { d } else { &[] })?;
                Ok(())
            };
            let r = if e.method == 0 {
                unpack5::copy_stored(&mut src, e.size, &mut out)
            } else {
                dec.decode_file(&mut src, e.size, reach, e.algo, e.solid, false, &mut out)
            };
            r.map_err(|x| wrong_password(e, x))?;
            drop(src);
            check_crc(e, keys[i].as_deref(), crc)?;
            if want {
                sink.end(e)?;
                wanted = next_wanted(entries, i + 1, sink)?;
            }
        }
        Ok(())
    }

    fn password_str(&self) -> Result<Option<&str>> {
        match &self.password {
            None => Ok(None),
            Some(p) => std::str::from_utf8(p)
                .map(Some)
                .map_err(|_| Error::BadPassword),
        }
    }

    fn extract_7z(
        &self,
        r: &mut Reader,
        entries: &[Entry],
        sink: &mut dyn Sink,
        parsers: usize,
        cancel: Option<Arc<AtomicBool>>,
    ) -> Result<()> {
        let Some(fi) = entries[0].folder else {
            for e in entries {
                if e.is_anti_item {
                    continue;
                }
                if sink.begin(e)? || e.is_dir {
                    sink.end(e)?;
                }
            }
            return Ok(());
        };
        let folder = self
            .folders
            .get(fi as usize)
            .ok_or(Error::Corrupt("7z folder"))?;
        if !folder.supported() {
            return Err(Error::Unsupported("7z coder"));
        }
        let mut wanted = next_wanted(entries, 0, sink)?;
        if wanted.is_none() {
            return Ok(());
        }
        let sizes: Vec<u64> = entries.iter().map(|e| e.size).collect();
        let encrypted = entries.iter().any(|e| e.encrypted);
        let mut buf = vec![0u8; 256 << 10];
        let ctx = sevenz::Ctx {
            threads: parsers,
            priority: self.priority,
            budget: self.memory_budget,
            cancel: cancel.clone(),
        };
        if r.sz_src.is_none() {
            r.sz_src = Some(volume::Joined::new(&self.volumes)?);
        }
        let src = r.sz_src.as_ref().unwrap();
        sevenz::decode_folder(
            src,
            folder,
            self.password_str()?,
            &self.sz_keys,
            &ctx,
            &sizes,
            |i, reader| {
                check_cancel(cancel.as_deref())?;
                let e = &entries[i];
                let want = wanted == Some(i);
                let mut crc = crc32fast::Hasher::new();
                let mut got = 0u64;
                loop {
                    check_cancel(cancel.as_deref())?;
                    let n = reader
                        .read(&mut buf)
                        .map_err(|x| sevenz::map_io(x, encrypted))?;
                    if n == 0 {
                        break;
                    }
                    if !want {
                        sink.data(&[])?;
                        continue;
                    }
                    got += n as u64;
                    crc.update(&buf[..n]);
                    sink.data(&buf[..n])?;
                }
                if !want {
                    return Ok(true);
                }
                if got != e.size {
                    return Err(if encrypted {
                        Error::BadPassword
                    } else {
                        Error::Corrupt("7z data ends early")
                    });
                }
                if e.crc32.is_some_and(|c| c != crc.finalize()) {
                    return Err(if encrypted {
                        Error::BadPassword
                    } else {
                        Error::BadChecksum(e.name.clone())
                    });
                }
                sink.end(e)?;
                wanted = next_wanted(entries, i + 1, sink)?;
                Ok(wanted.is_some())
            },
        )
    }

    fn extract_zip(
        &self,
        r: &mut Reader,
        entries: &[Entry],
        sink: &mut dyn Sink,
        cancel: Option<&AtomicBool>,
    ) -> Result<()> {
        for e in entries {
            check_cancel(cancel)?;
            let want = sink.begin(e)?;
            if e.is_dir {
                sink.end(e)?;
                continue;
            }
            if !want {
                continue;
            }
            if !zip::supported(e) {
                return Err(Error::Unsupported("ZIP compression or encryption method"));
            }
            let st = r.zip.get_or_insert_with(zip::State::new);
            let mut crc = crc32fast::Hasher::new();
            if r.zip_src.is_none() {
                r.zip_src = Some(volume::open_concat(&self.volumes)?);
            }
            let src = r.zip_src.as_deref_mut().unwrap();
            zip::decode(src, e, st, self.password.as_deref(), &mut |d| {
                check_cancel(cancel)?;
                crc.update(d);
                sink.data(d)?;
                Ok(())
            })?;
            if e.crc32.is_some_and(|c| c != crc.finalize()) {
                return Err(Error::BadChecksum(e.name.clone()));
            }
            sink.end(e)?;
        }
        Ok(())
    }

    /// Zero-disk-write streaming integrity verification for a single-file ZIP archive,
    /// reporting exact damaged byte spans `[start, end)` for partial HTTP range repair.
    pub fn verify_zip_with_spans(
        path: &Path,
        password: Option<&str>,
        cancel: Option<&AtomicBool>,
    ) -> Result<ZipVerifyReport> {
        let file_len = std::fs::metadata(long_path(path))?.len();
        let archive = Self::open_cancellable(path, password, cancel)?;
        if archive.format != Format::Zip {
            return Err(Error::NotArchive);
        }
        let entries = &archive.entries;
        let count = entries.len();
        let cd_start = archive.zip_cd_start.min(file_len);

        let mut offsets: Vec<(usize, u64)> = entries
            .iter()
            .enumerate()
            .map(|(i, e)| (i, e.data_offset))
            .collect();
        offsets.sort_by_key(|&(_, off)| off);
        let mut end_by_index = vec![cd_start; count];
        for pair in offsets.windows(2) {
            let (idx, _) = pair[0];
            let (_, next_off) = pair[1];
            end_by_index[idx] = next_off.min(file_len);
        }

        let mut src = volume::open_concat(&archive.volumes)?;
        let mut st = zip::State::new();
        let mut checked = 0u64;
        let mut expanded = 0u64;
        let mut damaged = Vec::new();

        for (i, e) in entries.iter().enumerate() {
            check_cancel(cancel)?;
            if e.is_dir {
                continue;
            }
            let start = e.data_offset.min(file_len);
            let end = end_by_index[i].max(start);
            checked += 1;
            if !zip::supported(e) {
                damaged.push(DamagedZipEntry {
                    name: e.name.clone(),
                    start,
                    end,
                    reason: "unsupported ZIP compression or encryption method".into(),
                });
                continue;
            }
            let mut crc = crc32fast::Hasher::new();
            let mut entry_bytes = 0u64;
            let res = zip::decode(&mut *src, e, &mut st, archive.password.as_deref(), &mut |d| {
                check_cancel(cancel)?;
                crc.update(d);
                entry_bytes = entry_bytes.saturating_add(d.len() as u64);
                Ok(())
            });
            match res {
                Ok(()) => {
                    if e.crc32.is_some_and(|c| c != crc.finalize()) {
                        damaged.push(DamagedZipEntry {
                            name: e.name.clone(),
                            start,
                            end,
                            reason: format!("checksum mismatch: {}", e.name),
                        });
                    }
                    expanded = expanded.saturating_add(entry_bytes);
                }
                Err(Error::Canceled) => return Err(Error::Canceled),
                Err(err) => {
                    damaged.push(DamagedZipEntry {
                        name: e.name.clone(),
                        start,
                        end,
                        reason: err.to_string(),
                    });
                    expanded = expanded.saturating_add(entry_bytes);
                }
            }
        }

        let spans = merge_spans(damaged.iter().map(|d| (d.start, d.end)).collect());
        Ok(ZipVerifyReport {
            valid: damaged.is_empty(),
            checked_entries: checked,
            expanded_bytes: expanded,
            damaged_entries: damaged,
            damaged_spans: spans,
        })
    }
}

fn check_cancel(cancel: Option<&AtomicBool>) -> Result<()> {
    if cancel.is_some_and(|c| c.load(Ordering::Relaxed)) {
        Err(Error::Canceled)
    } else {
        Ok(())
    }
}

fn merge_spans(mut spans: Vec<(u64, u64)>) -> Vec<(u64, u64)> {
    spans.retain(|&(s, e)| e > s);
    spans.sort_unstable();
    let mut merged: Vec<(u64, u64)> = Vec::new();
    for (s, e) in spans {
        if let Some(last) = merged.last_mut() {
            if s <= last.1 {
                last.1 = last.1.max(e);
                continue;
            }
        }
        merged.push((s, e));
    }
    merged
}

pub(crate) fn next_wanted(
    entries: &[Entry],
    from: usize,
    sink: &mut dyn Sink,
) -> Result<Option<usize>> {
    for (i, e) in entries.iter().enumerate().skip(from) {
        if e.is_anti_item || e.redirect.is_some() {
            continue;
        }
        let want = sink.begin(e)?;
        if e.is_dir {
            sink.end(e)?;
        } else if want {
            return Ok(Some(i));
        }
    }
    Ok(None)
}

fn pipe_min() -> u64 {
    static V: std::sync::OnceLock<u64> = std::sync::OnceLock::new();
    *V.get_or_init(|| {
        std::env::var("MOSSDL_ARCHIVE_PIPE_MIN")
            .or_else(|_| std::env::var("RARCHIVE_PIPE_MIN"))
            .ok()
            .and_then(|v| v.parse().ok())
            .unwrap_or(4 << 20)
    })
}

const SMALL: u64 = 256 << 10;
const KEEP_WINDOW: usize = 8 << 20;

struct Budget {
    used: Mutex<u64>,
    freed: Condvar,
    max: u64,
}

impl Budget {
    fn take(&self, need: u64, cancel: Option<&AtomicBool>) -> bool {
        let mut used = self.used.lock().unwrap_or_else(|e| e.into_inner());
        while *used > 0 && *used + need > self.max {
            if cancel.is_some_and(|c| c.load(Ordering::Relaxed)) {
                return false;
            }
            used = self.freed.wait(used).unwrap_or_else(|e| e.into_inner());
        }
        if cancel.is_some_and(|c| c.load(Ordering::Relaxed)) {
            return false;
        }
        *used += need;
        true
    }
    fn give(&self, need: u64) {
        let mut used = self.used.lock().unwrap_or_else(|e| e.into_inner());
        *used = used.saturating_sub(need);
        self.freed.notify_all();
    }
    fn wake_all(&self) {
        let _guard = self.used.lock().unwrap_or_else(|e| e.into_inner());
        self.freed.notify_all();
    }
}

fn check_crc(e: &Entry, keys: Option<&crypto::Keys>, check: Check) -> Result<()> {
    let mac = match (&e.crypt, keys) {
        (Some(p), Some(k)) if p.mac_checksums => Some(k),
        _ => None,
    };
    let ok = match (check.b2, e.blake2sp) {
        (Some(h), Some(stored)) => {
            let d = h.finish();
            mac.map_or(d, |k| k.mac_hash(&d)) == stored
        }
        _ => match e.crc32 {
            Some(stored) => {
                let c = check.crc.finalize();
                mac.map_or(c, |k| k.mac_crc(c)) == stored
            }
            None => true,
        },
    };
    if !ok {
        return Err(wrong_password(e, Error::BadChecksum(e.name.clone())));
    }
    Ok(())
}

pub(crate) struct Check {
    crc: crc32fast::Hasher,
    b2: Option<blake2sp::Hasher>,
}

impl Check {
    fn new(e: &Entry) -> Check {
        static PREFER: std::sync::OnceLock<bool> = std::sync::OnceLock::new();
        let prefer = *PREFER.get_or_init(|| {
            std::env::var_os("RARCHIVE_PREFER_BLAKE2").is_some_and(|v| v != "0")
        });
        let b2 = e.blake2sp.is_some() && (e.crc32.is_none() || prefer);
        Check {
            crc: crc32fast::Hasher::new(),
            b2: b2.then(blake2sp::Hasher::new),
        }
    }

    pub(crate) fn update(&mut self, d: &[u8]) {
        match &mut self.b2 {
            Some(h) => h.update(d),
            None => self.crc.update(d),
        }
    }
}

fn wrong_password(e: &Entry, err: Error) -> Error {
    match (&e.crypt, &err) {
        (Some(p), Error::Corrupt(_) | Error::BadChecksum(_)) if p.check.is_none() => {
            Error::BadPassword
        }
        _ => err,
    }
}

fn open_rar5(p: &Path) -> Result<BufReader<File>> {
    let mut f = BufReader::with_capacity(64 << 10, open_read(p)?);
    let mut sig = [0u8; 8];
    f.read_exact(&mut sig)?;
    if &sig != SIG5 {
        return Err(Error::Corrupt("volume is not a RAR 5 file"));
    }
    Ok(f)
}

fn read_header(
    f: &mut BufReader<File>,
    key: Option<&crypto::Keys>,
    body: &mut Vec<u8>,
) -> Result<Option<u64>> {
    let Some(key) = key else {
        let mut crc = [0u8; 4];
        match f.read(&mut crc[..1])? {
            0 => return Ok(None),
            _ => f.read_exact(&mut crc[1..])?,
        }
        let (size, size_bytes) = read_vint_io(f)?;
        if size == 0 || size > MAX_HEADER {
            return Err(Error::Corrupt("header size"));
        }
        body.clear();
        body.resize(size as usize, 0);
        f.read_exact(body)?;
        let mut h = crc32fast::Hasher::new();
        h.update(&size_bytes.0[..size_bytes.1]);
        h.update(body);
        if h.finalize() != u32::from_le_bytes(crc) {
            return Err(Error::Corrupt("header checksum"));
        }
        return Ok(Some(4 + size_bytes.1 as u64 + size));
    };
    let mut iv = [0u8; 16];
    match f.read(&mut iv[..1])? {
        0 => return Ok(None),
        _ => f.read_exact(&mut iv[1..])?,
    }
    let mut dec = crypto::Decrypt::new(&key.key, &iv);
    let mut first = [0u8; 16];
    f.read_exact(&mut first)?;
    dec.apply(&mut first);
    let mut c = Cursor { b: &first[4..], i: 0 };
    let size = c.vint().map_err(|_| Error::BadPassword)?;
    let head = 4 + c.i;
    if size == 0 || size > MAX_HEADER || c.i > 3 {
        return Err(Error::BadPassword);
    }
    let total = head + size as usize;
    let padded = total.div_ceil(16) * 16;
    let mut all = first.to_vec();
    all.resize(padded, 0);
    f.read_exact(&mut all[16..])?;
    dec.apply(&mut all[16..]);
    if crc32fast::hash(&all[4..total]) != u32::from_le_bytes(all[..4].try_into().unwrap()) {
        return Err(Error::BadPassword);
    }
    body.clear();
    body.extend_from_slice(&all[head..total]);
    Ok(Some(16 + padded as u64))
}

struct Adapt<'a> {
    entries: &'a [Entry],
    keys: &'a [Option<Arc<crypto::Keys>>],
    sink: &'a mut dyn Sink,
    wanted: usize,
    want: bool,
    crc: Check,
}

impl MemberSink for Adapt<'_> {
    fn begin(&mut self, i: usize) -> Result<()> {
        self.want = i == self.wanted;
        self.crc = Check::new(&self.entries[i]);
        Ok(())
    }
    fn data(&mut self, d: &[u8]) -> Result<()> {
        self.crc.update(d);
        self.sink.data(if self.want { d } else { &[] })?;
        Ok(())
    }
    fn end(&mut self, i: usize) -> Result<bool> {
        let e = &self.entries[i];
        if !e.has_data() {
            return Ok(true);
        }
        let crc = std::mem::replace(&mut self.crc, Check::new(e));
        check_crc(e, self.keys[i].as_deref(), crc)?;
        if self.want {
            self.sink.end(e)?;
            let Some(w) = next_wanted(self.entries, i + 1, self.sink)? else {
                return Ok(false);
            };
            self.wanted = w;
        }
        Ok(true)
    }
}

struct Reader {
    files: volume::Files,
    dec: Unpack5,
    zip: Option<zip::State>,
    zip_src: Option<Box<dyn volume::ReadSeek>>,
    sz_src: Option<volume::Joined>,
    rar4: Option<Box<rar4::Decoder>>,
}

impl Reader {
    fn new(volumes: &[PathBuf]) -> Reader {
        Reader {
            files: volume::Files::new(volumes),
            dec: Unpack5::new(),
            zip: None,
            zip_src: None,
            sz_src: None,
            rar4: None,
        }
    }
}

fn parse_file(c: &mut Cursor, extra: &[u8]) -> Result<Entry> {
    let fflags = c.vint()?;
    let size = c.vint()?;
    let attributes = c.vint()?;
    let mtime = if fflags & 2 != 0 {
        Some(unix_time(c.u32()? as u64, 0))
    } else {
        None
    };
    let crc32 = if fflags & 4 != 0 {
        Some(c.u32()?)
    } else {
        None
    };
    let comp = c.vint()?;
    let host_os = c.vint()?;
    let name_len = c.vint()? as usize;
    let name_bytes = c.take(name_len)?;
    let algo = (comp & 0x3f) as u8;
    let mut dict_size = 0x20000u64 << ((comp >> 10) & 0x1f).min(23);
    if algo == 1 {
        dict_size += dict_size / 32 * ((comp >> 15) & 0x1f);
    }
    // RAR 5 host_os == 1 indicates Unix POSIX mode bits in `attributes`.
    let unix_mode = (host_os == 1).then_some(attributes as u32);
    let mut e = Entry {
        name: String::from_utf8_lossy(name_bytes).into_owned(),
        raw_name: name_bytes.to_vec(),
        is_dir: fflags & 1 != 0,
        size: if fflags & 8 != 0 { u64::MAX } else { size },
        packed_size: 0,
        attributes,
        unix_mode,
        mtime,
        dos_time: None,
        crc32,
        blake2sp: None,
        encrypted: false,
        is_link: false,
        is_anti_item: false,
        redirect: None,
        method: ((comp >> 7) & 7) as u16,
        algo,
        solid: comp & 0x40 != 0,
        dict_size,
        split_before: false,
        split_after: false,
        data_offset: 0,
        crypt: None,
        parts: Vec::new(),
        zip: None,
        folder: None,
    };
    let mut x = Cursor { b: extra, i: 0 };
    while x.i < extra.len() {
        let rsize = x.vint()? as usize;
        let start = x.i;
        let end = start
            .checked_add(rsize)
            .filter(|&e| e <= extra.len())
            .ok_or(Error::Corrupt("extra record"))?;
        let rtype = x.vint()?;
        match rtype {
            1 => {
                e.encrypted = true;
                if x.vint()? == 0 {
                    let fl = x.vint()?;
                    let kdf_log = x.take(1)?[0];
                    let salt = x.take(16)?.try_into().unwrap();
                    let iv = x.take(16)?.try_into().unwrap();
                    let check = if fl & 1 != 0 {
                        Some(x.take(12)?.try_into().unwrap())
                    } else {
                        None
                    };
                    e.crypt = Some(Box::new(crypto::Params {
                        kdf_log,
                        salt,
                        iv,
                        check,
                        mac_checksums: fl & 2 != 0,
                    }));
                }
            }
            5 => {
                e.is_link = true;
                let kind = x.vint()?;
                let _flags = x.vint()?;
                let len = x.vint()? as usize;
                e.redirect = Some(Redirect {
                    kind,
                    target: x.take(len)?.to_vec(),
                });
            }
            3 => {
                let tflags = x.vint()?;
                if tflags & 2 != 0 {
                    e.mtime = Some(if tflags & 1 != 0 {
                        let secs = x.u32()? as u64;
                        let mut nanos = 0;
                        if tflags & 0x10 != 0 {
                            let skip = 4
                                * ((tflags & 4 != 0) as usize + (tflags & 8 != 0) as usize);
                            let mut y = Cursor {
                                b: x.b,
                                i: x.i + skip,
                            };
                            nanos = y.u32()?.min(999_999_999);
                        }
                        unix_time(secs, nanos)
                    } else {
                        filetime(u64::from_le_bytes(x.take(8)?.try_into().unwrap()))
                    });
                }
            }
            2 => {
                if x.vint()? == 0 {
                    let h = x.take(32)?;
                    e.blake2sp = Some(h.try_into().unwrap());
                }
            }
            _ => {}
        }
        x.i = end;
    }
    if e.size == u64::MAX && !e.is_dir {
        return Err(Error::Unsupported("members of unknown size"));
    }
    Ok(e)
}

pub(crate) fn unix_time(secs: u64, nanos: u32) -> std::time::SystemTime {
    std::time::UNIX_EPOCH + std::time::Duration::new(secs, nanos)
}

pub(crate) fn filetime(t: u64) -> std::time::SystemTime {
    const UNIX_OFFSET: u64 = 116_444_736_000_000_000;
    if t >= UNIX_OFFSET {
        std::time::UNIX_EPOCH + std::time::Duration::from_nanos((t - UNIX_OFFSET).saturating_mul(100))
    } else {
        std::time::UNIX_EPOCH - std::time::Duration::from_nanos((UNIX_OFFSET - t).saturating_mul(100))
    }
}

struct Cursor<'a> {
    b: &'a [u8],
    i: usize,
}

impl<'a> Cursor<'a> {
    fn vint(&mut self) -> Result<u64> {
        let mut v = 0u64;
        for k in 0..10 {
            let byte = *self
                .b
                .get(self.i)
                .ok_or(Error::Corrupt("truncated header"))?;
            self.i += 1;
            v |= u64::from(byte & 0x7f) << (7 * k);
            if byte & 0x80 == 0 {
                return Ok(v);
            }
        }
        Err(Error::Corrupt("bad number"))
    }
    fn u32(&mut self) -> Result<u32> {
        Ok(u32::from_le_bytes(self.take(4)?.try_into().unwrap()))
    }
    fn take(&mut self, n: usize) -> Result<&'a [u8]> {
        let end = self
            .i
            .checked_add(n)
            .filter(|&e| e <= self.b.len())
            .ok_or(Error::Corrupt("truncated header"))?;
        let s = &self.b[self.i..end];
        self.i = end;
        Ok(s)
    }
}

fn read_vint_io(r: &mut dyn Read) -> Result<(u64, ([u8; 3], usize))> {
    let mut raw = [0u8; 3];
    let mut v = 0u64;
    for k in 0..3 {
        let mut b = [0u8; 1];
        r.read_exact(&mut b)?;
        raw[k] = b[0];
        v |= u64::from(b[0] & 0x7f) << (7 * k);
        if b[0] & 0x80 == 0 {
            return Ok((v, (raw, k + 1)));
        }
    }
    Err(Error::Corrupt("header size"))
}
