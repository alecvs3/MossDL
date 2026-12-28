//! Unified multi-volume & split-archive I/O layer.
//!
//! Combines:
//! - Windows `\\?\` long-path support and OS sequential read-ahead hints (`platform::open_read`)
//! - `SeekBuf`: buffered reader that preserves its buffer across nearby seeks (critical for ZIP)
//! - RAR multi-volume naming (`.part01.rar`, `.r00`) and part-chaining `Files`
//! - Zero-copy numbered splits (`.001`, `.002`, ...) and spanned ZIPs (`.z01`, ..., `.zip`)
//! - Shared `VolumeReader` / `Joined` / `open_source` / `source_len` for `archive-worker`

use std::fs::{self, File};
use std::io::{self, BufReader, Read, Seek, SeekFrom};
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex};

use crate::platform::{long_path, open_read};

/// A piece of a member's packed data inside one RAR volume.
#[derive(Clone, Debug)]
pub(crate) struct Part {
    pub vol: u32,
    pub offset: u64,
    pub size: u64,
}

/// How the volumes of a RAR set are named.
pub(crate) enum Naming {
    /// `name.part1.rar`, `name.part2.rar`, ... (digits zero-padded to `width`).
    Parts { prefix: String, width: usize, ext: String },
    /// `name.rar`, `name.r00`, `name.r01`, ...
    Old { base: String, ext: String },
}

impl Naming {
    /// The naming of the set `given` belongs to, and which volume (0-based) it is.
    pub(crate) fn of(given: &Path) -> Option<(Naming, PathBuf, usize)> {
        let dir = given.parent().map(Path::to_path_buf).unwrap_or_default();
        let name = given.file_name()?.to_str()?;
        let lower = name.to_ascii_lowercase();
        if lower.ends_with(".rar") {
            let stem = &name[..name.len() - 4];
            let ext = name[name.len() - 4..].to_string();
            let lstem = stem.to_ascii_lowercase();
            if let Some(i) = lstem.rfind(".part") {
                let digits = &stem[i + 5..];
                if !digits.is_empty() && digits.bytes().all(|b| b.is_ascii_digit()) {
                    let n: usize = digits.parse().ok()?;
                    let naming = Naming::Parts {
                        prefix: stem[..i + 5].to_string(),
                        width: digits.len(),
                        ext,
                    };
                    return Some((naming, dir, n.checked_sub(1)?));
                }
            }
            return Some((Naming::Old { base: stem.to_string(), ext }, dir, 0));
        }
        let (base, ext) = name.rsplit_once('.')?;
        let d = ext.strip_prefix(['r', 'R'])?;
        if d.len() == 2 && d.bytes().all(|b| b.is_ascii_digit()) {
            let n: usize = d.parse().ok()?;
            let rar = if ext.starts_with('R') { ".RAR" } else { ".rar" };
            return Some((Naming::Old { base: base.to_string(), ext: rar.to_string() }, dir, n + 1));
        }
        None
    }

    /// File name of volume `k` (0-based).
    pub(crate) fn name(&self, k: usize) -> String {
        match self {
            Naming::Parts { prefix, width, ext } => format!("{prefix}{:0width$}{ext}", k + 1),
            Naming::Old { base, ext } if k == 0 => format!("{base}{ext}"),
            Naming::Old { base, ext } => {
                let r = if ext.starts_with(".R") { 'R' } else { 'r' };
                format!("{base}.{r}{:02}", k - 1)
            }
        }
    }
}

/// One worker's lazily opened RAR volume files.
pub(crate) struct Files {
    paths: Vec<PathBuf>,
    open: Vec<Option<(BufReader<File>, u64)>>,
}

impl Files {
    pub(crate) fn new(paths: &[PathBuf]) -> Files {
        Files {
            paths: paths.to_vec(),
            open: (0..paths.len()).map(|_| None).collect(),
        }
    }

    fn get(&mut self, vol: u32) -> io::Result<&mut (BufReader<File>, u64)> {
        let i = vol as usize;
        let slot = self
            .open
            .get_mut(i)
            .ok_or_else(|| io::Error::new(io::ErrorKind::NotFound, "missing volume"))?;
        if slot.is_none() {
            *slot = Some((BufReader::with_capacity(1 << 20, open_read(&self.paths[i])?), 0));
        }
        Ok(slot.as_mut().unwrap())
    }

    /// Reads `parts` back to back.
    pub(crate) fn reader<'a>(&'a mut self, parts: &'a [Part]) -> PartsRead<'a> {
        PartsRead {
            files: self,
            parts,
            next: 0,
            left: 0,
            vol: 0,
        }
    }
}

pub(crate) struct PartsRead<'a> {
    files: &'a mut Files,
    parts: &'a [Part],
    next: usize,
    left: u64,
    vol: u32,
}

impl Read for PartsRead<'_> {
    fn read(&mut self, buf: &mut [u8]) -> io::Result<usize> {
        while self.left == 0 {
            let Some(p) = self.parts.get(self.next) else {
                return Ok(0);
            };
            self.next += 1;
            let (f, pos) = self.files.get(p.vol)?;
            if *pos != p.offset {
                if *pos == u64::MAX {
                    f.seek(SeekFrom::Start(p.offset))?;
                } else {
                    f.seek_relative(p.offset as i64 - *pos as i64)?;
                }
                *pos = p.offset;
            }
            self.left = p.size;
            self.vol = p.vol;
        }
        let (f, pos) = self.files.get(self.vol)?;
        let want = buf.len().min(self.left.min(usize::MAX as u64) as usize);
        let n = f.read(&mut buf[..want])?;
        if n == 0 {
            return Err(io::ErrorKind::UnexpectedEof.into());
        }
        *pos += n as u64;
        self.left -= n as u64;
        Ok(n)
    }
}

/// Object-safe `Read + Seek` alias for plain files and chained split volumes.
pub trait ReadSeek: Read + Seek {}
impl<T: Read + Seek> ReadSeek for T {}

/// Opens `paths` as one continuous buffered stream.
pub(crate) fn open_concat(paths: &[PathBuf]) -> io::Result<Box<dyn ReadSeek>> {
    Joined::new(paths)?.open(256 << 10)
}

/// Files making up one logical archive, read as one continuous stream.
pub(crate) struct Joined {
    parts: Arc<[(PathBuf, u64, u64)]>,
    short: Mutex<Option<SeekBuf<Concat>>>,
}

const SHORT: u64 = 256 << 10;

impl Clone for Joined {
    fn clone(&self) -> Joined {
        Joined {
            parts: self.parts.clone(),
            short: Mutex::new(None),
        }
    }
}

impl Joined {
    pub(crate) fn new(paths: &[PathBuf]) -> io::Result<Joined> {
        let mut parts = Vec::with_capacity(paths.len());
        let mut start = 0u64;
        for p in paths {
            let len = fs::metadata(long_path(p))?.len();
            parts.push((p.clone(), start, len));
            start = start.checked_add(len).ok_or_else(|| {
                io::Error::new(io::ErrorKind::InvalidData, "split archive size overflow")
            })?;
        }
        Ok(Joined {
            parts: parts.into(),
            short: Mutex::new(None),
        })
    }

    /// A buffered reader over the whole archive.
    pub(crate) fn open(&self, buffer: usize) -> io::Result<Box<dyn ReadSeek>> {
        if let [(path, ..)] = &self.parts[..] {
            return Ok(Box::new(SeekBuf::new(open_read(path)?, buffer)));
        }
        Ok(Box::new(SeekBuf::new(self.concat(), buffer)))
    }

    /// The `size` bytes starting at `at`.
    pub(crate) fn stream(&self, at: u64, size: u64) -> io::Result<Box<dyn Read + Send>> {
        if size <= SHORT {
            let mut f = self.short.lock().unwrap_or_else(|p| p.into_inner());
            let f = f.get_or_insert_with(|| SeekBuf::new(self.concat(), SHORT as usize));
            f.seek(SeekFrom::Start(at))?;
            let mut b = Vec::with_capacity(size as usize);
            f.take(size).read_to_end(&mut b)?;
            return Ok(Box::new(io::Cursor::new(b)));
        }
        fn part<R: Read + Seek + Send + 'static>(
            f: R,
            at: u64,
            size: u64,
        ) -> io::Result<Box<dyn Read + Send>> {
            let mut f = BufReader::with_capacity(1 << 20, f);
            f.seek(SeekFrom::Start(at))?;
            Ok(Box::new(f.take(size)))
        }
        match &self.parts[..] {
            [(path, ..)] => part(open_read(path)?, at, size),
            _ => part(self.concat(), at, size),
        }
    }

    fn concat(&self) -> Concat {
        Concat {
            total: self.parts.last().map_or(0, |(_, start, len)| start + len),
            parts: self.parts.clone(),
            pos: 0,
            cur: None,
        }
    }
}

/// A buffered reader whose seeks retain the buffer whenever the target lies inside it.
pub struct SeekBuf<R> {
    inner: R,
    buf: Vec<u8>,
    filled: usize,
    at: usize,
    base: u64,
}

impl<R: Read + Seek> SeekBuf<R> {
    pub fn new(inner: R, capacity: usize) -> Self {
        SeekBuf {
            inner,
            buf: vec![0; capacity.max(4096)],
            filled: 0,
            at: 0,
            base: 0,
        }
    }
}

impl<R: Read + Seek> Read for SeekBuf<R> {
    fn read(&mut self, out: &mut [u8]) -> io::Result<usize> {
        if self.at == self.filled {
            if out.len() >= self.buf.len() {
                let pos = self.base + self.filled as u64;
                let n = self.inner.read(out)?;
                self.base = pos + n as u64;
                self.filled = 0;
                self.at = 0;
                return Ok(n);
            }
            self.base += self.filled as u64;
            self.filled = self.inner.read(&mut self.buf)?;
            self.at = 0;
        }
        let n = out.len().min(self.filled - self.at);
        out[..n].copy_from_slice(&self.buf[self.at..self.at + n]);
        self.at += n;
        Ok(n)
    }
}

impl<R: Read + Seek> Seek for SeekBuf<R> {
    fn seek(&mut self, to: SeekFrom) -> io::Result<u64> {
        let cur = self.base + self.at as u64;
        let target = match to {
            SeekFrom::Start(x) => Some(x),
            SeekFrom::Current(d) => cur.checked_add_signed(d),
            SeekFrom::End(_) => None,
        };
        if let Some(t) = target {
            if t >= self.base && t <= self.base + self.filled as u64 {
                self.at = (t - self.base) as usize;
                return Ok(t);
            }
        }
        let pos = match to {
            SeekFrom::Current(d) => self.inner.seek(SeekFrom::Start(
                cur.checked_add_signed(d).ok_or(io::ErrorKind::InvalidInput)?,
            ))?,
            other => self.inner.seek(other)?,
        };
        self.base = pos;
        self.filled = 0;
        self.at = 0;
        Ok(pos)
    }
}

/// Several files read as one continuous stream using binary search (`partition_point`).
pub struct Concat {
    parts: Arc<[(PathBuf, u64, u64)]>,
    total: u64,
    pos: u64,
    cur: Option<(usize, File, u64)>,
}

impl Concat {
    pub fn open(paths: &[PathBuf]) -> io::Result<Self> {
        if paths.is_empty() {
            return Err(io::Error::new(io::ErrorKind::InvalidInput, "volume set is empty"));
        }
        let mut parts = Vec::with_capacity(paths.len());
        let mut start = 0u64;
        for p in paths {
            let len = fs::metadata(long_path(p))?.len();
            parts.push((p.clone(), start, len));
            start = start.checked_add(len).ok_or_else(|| {
                io::Error::new(io::ErrorKind::InvalidData, "split archive size overflow")
            })?;
        }
        Ok(Self {
            parts: parts.into(),
            total: start,
            pos: 0,
            cur: None,
        })
    }

    pub fn total_len(&self) -> u64 {
        self.total
    }
}

impl Read for Concat {
    fn read(&mut self, buf: &mut [u8]) -> io::Result<usize> {
        if self.pos >= self.total || buf.is_empty() {
            return Ok(0);
        }
        // Binary search to last part whose start <= self.pos (skips empty parts).
        let i = self.parts.partition_point(|&(_, s, _)| s <= self.pos).saturating_sub(1);
        let (ref path, start, len) = self.parts[i];
        let at = self.pos - start;
        if at >= len {
            self.pos = start + len;
            return if i + 1 < self.parts.len() {
                self.read(buf)
            } else {
                Ok(0)
            };
        }
        if self.cur.as_ref().is_none_or(|c| c.0 != i) {
            self.cur = Some((i, open_read(path)?, 0));
        }
        let (_, f, fpos) = self.cur.as_mut().unwrap();
        if *fpos != at {
            f.seek(SeekFrom::Start(at))?;
            *fpos = at;
        }
        let want = buf.len().min((len - at).min(usize::MAX as u64) as usize);
        let n = f.read(&mut buf[..want])?;
        *fpos += n as u64;
        self.pos += n as u64;
        Ok(n)
    }
}

impl Seek for Concat {
    fn seek(&mut self, to: SeekFrom) -> io::Result<u64> {
        let p = match to {
            SeekFrom::Start(p) => p as i128,
            SeekFrom::End(d) => self.total as i128 + d as i128,
            SeekFrom::Current(d) => self.pos as i128 + d as i128,
        };
        if p < 0 {
            return Err(io::Error::new(io::ErrorKind::InvalidInput, "seek before start"));
        }
        self.pos = p as u64;
        Ok(self.pos)
    }
}

/// If `name` ends with `.NNN` (3 or more ASCII digits), returns `(base, number)`.
pub fn split_number(name: &str) -> Option<(&str, u32)> {
    let dot = name.rfind('.')?;
    let (base, digits) = (&name[..dot], &name[dot + 1..]);
    if dot == 0 || digits.len() < 3 || !digits.bytes().all(|b| b.is_ascii_digit()) {
        return None;
    }
    Some((base, digits.parse().ok()?))
}

/// Whether `path` is the first volume of a numbered split set (`*.001`).
pub fn is_first_part(path: &Path) -> bool {
    path.file_name()
        .and_then(|n| n.to_str())
        .and_then(split_number)
        .is_some_and(|(_, n)| n == 1)
}

/// Numbered split parts `name.001`, `name.002`, ... starting from part 1.
pub fn numbered_parts(given: &Path) -> Option<Vec<PathBuf>> {
    let name = given.file_name()?.to_str()?;
    let (base, _num) = split_number(name)?;
    let width = name.len() - base.len() - 1;
    let dir = given.parent().map(Path::to_path_buf).unwrap_or_default();
    let mut out = Vec::new();
    for k in 1..100_000u32 {
        let p = dir.join(format!("{base}.{k:0width$}"));
        if !long_path(&p).is_file() {
            break;
        }
        out.push(p);
    }
    (!out.is_empty()).then_some(out)
}

/// Discovers all contiguous `.001` split parts, or returns `[first]` for non-split files.
pub fn volume_set(first: &Path) -> Vec<PathBuf> {
    numbered_parts(first).unwrap_or_else(|| vec![first.to_path_buf()])
}

/// Opens a plain file or a zero-copy `Concat` split reader when `path` is a `.001` volume.
pub fn open_source(path: &Path) -> io::Result<Box<dyn ReadSeek>> {
    if is_first_part(path) {
        let set = volume_set(path);
        return Ok(Box::new(Concat::open(&set)?));
    }
    Ok(Box::new(open_read(path)?))
}

/// Total on-disk byte length of the archive (sum of all parts for a `.001` split set).
pub fn source_len(path: &Path) -> io::Result<u64> {
    if is_first_part(path) {
        let mut total = 0u64;
        for part in volume_set(path) {
            total = total.saturating_add(fs::metadata(long_path(&part))?.len());
        }
        return Ok(total);
    }
    Ok(fs::metadata(long_path(path))?.len())
}

/// The disks of a spanned ZIP set (`x.z01`, `x.z02`, ..., `x.zip`).
pub(crate) fn spanned_parts(last: &Path, disks: u32) -> Option<Vec<PathBuf>> {
    let name = last.file_name()?.to_str()?;
    let (base, ext) = name.rsplit_once('.')?;
    let z = if ext.starts_with('Z') { 'Z' } else { 'z' };
    let dir = last.parent().map(Path::to_path_buf).unwrap_or_default();
    let mut out: Vec<PathBuf> = (1..disks)
        .map(|k| dir.join(format!("{base}.{z}{k:02}")))
        .collect();
    out.push(last.to_path_buf());
    out.iter().all(|p| long_path(p).exists()).then_some(out)
}

/// The last part (`x.zip`) of a spanned ZIP set given `x.z01`, `x.z02`, ...
pub(crate) fn spanned_last(part: &Path) -> Option<PathBuf> {
    let (base, ext) = part.file_name()?.to_str()?.rsplit_once('.')?;
    let n = ext.strip_prefix(['z', 'Z'])?;
    if n.len() < 2 || !n.bytes().all(|b| b.is_ascii_digit()) {
        return None;
    }
    let last = part.with_file_name(format!(
        "{base}.{}",
        if ext.starts_with('Z') { "ZIP" } else { "zip" }
    ));
    long_path(&last).exists().then_some(last)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::Cursor;

    #[test]
    fn volume_names_and_splits() {
        let (n, _, k) = Naming::of(Path::new("x/Film.part03.rar")).unwrap();
        assert_eq!(
            (n.name(0), n.name(9), k),
            ("Film.part01.rar".to_string(), "Film.part10.rar".to_string(), 2)
        );
        assert_eq!(split_number("pack.7z.001"), Some(("pack.7z", 1)));
        assert_eq!(split_number("pack.tar.zst.0002"), Some(("pack.tar.zst", 2)));
        assert_eq!(split_number(".001"), None);
    }

    #[test]
    fn concat_and_seekbuf_match_cursor() {
        let dir = std::env::temp_dir().join(format!("mossdl-vol-concat-{}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        let p1 = dir.join("data.zip.001");
        let p2 = dir.join("data.zip.002");
        let p3 = dir.join("data.zip.003");
        fs::write(&p1, b"AAAA").unwrap();
        fs::write(&p2, b"").unwrap();
        fs::write(&p3, b"BBBBBB").unwrap();

        assert_eq!(source_len(&p1).unwrap(), 10);
        let mut r = open_source(&p1).unwrap();
        let mut all = Vec::new();
        r.read_to_end(&mut all).unwrap();
        assert_eq!(all, b"AAAABBBBBB");

        let data: Vec<u8> = (0..65_536u32).map(|i| (i.wrapping_mul(2654435761) >> 7) as u8).collect();
        let mut sb = SeekBuf::new(Cursor::new(data.clone()), 4096);
        sb.seek(SeekFrom::Start(1234)).unwrap();
        let mut slice = [0u8; 512];
        sb.read_exact(&mut slice).unwrap();
        assert_eq!(&slice[..], &data[1234..1234 + 512]);
        let _ = fs::remove_dir_all(&dir);
    }
}
