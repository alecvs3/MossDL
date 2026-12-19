//! Zero-copy split-volume reader (`name.7z.001`, `name.zip.001`, `name.tar.gz.001`, ...).
//!
//! Presents numbered `.001`, `.002`, ... volumes as a single continuous `Read + Seek` stream
//! using binary search (`partition_point`), avoiding multi-GB concatenation copies on disk.

use std::fs::{self, File};
use std::io::{self, Read, Seek, SeekFrom};
use std::path::{Path, PathBuf};

/// Object-safe `Read + Seek` alias for plain files and chained split volumes.
pub trait ReadSeek: Read + Seek {}
impl<T: Read + Seek> ReadSeek for T {}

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

/// Discovers all contiguous parts of a `.001` split set in order (`.001`, `.002`, ...).
/// Non-split paths return a single-element vector containing `path`.
pub fn volume_set(first: &Path) -> Vec<PathBuf> {
    let Some(name) = first.file_name().and_then(|n| n.to_str()) else {
        return vec![first.to_path_buf()];
    };
    let Some((base, _num)) = split_number(name) else {
        return vec![first.to_path_buf()];
    };
    let dir = first.parent().unwrap_or(Path::new(""));
    let width = name.len() - base.len() - 1;
    let mut out = Vec::new();
    for i in 1..100_000u32 {
        let candidate = dir.join(format!("{base}.{i:0width$}"));
        if candidate.is_file() {
            out.push(candidate);
        } else {
            break;
        }
    }
    if out.is_empty() {
        out.push(first.to_path_buf());
    }
    out
}

struct PartHandle {
    file: File,
    len: u64,
    cursor: u64,
}

/// Zero-copy `Read + Seek` reader chained across split volume files.
pub struct VolumeReader {
    parts: Vec<PartHandle>,
    /// Cumulative byte start offset of each part.
    starts: Vec<u64>,
    total: u64,
    pos: u64,
}

impl VolumeReader {
    pub fn open(paths: &[PathBuf]) -> io::Result<Self> {
        if paths.is_empty() {
            return Err(io::Error::new(
                io::ErrorKind::InvalidInput,
                "volume set is empty",
            ));
        }
        let mut parts = Vec::with_capacity(paths.len());
        let mut starts = Vec::with_capacity(paths.len());
        let mut total = 0u64;
        for path in paths {
            let file = File::open(path)?;
            let len = file.metadata()?.len();
            starts.push(total);
            total = total.checked_add(len).ok_or_else(|| {
                io::Error::new(io::ErrorKind::InvalidData, "split archive size overflow")
            })?;
            parts.push(PartHandle {
                file,
                len,
                cursor: 0,
            });
        }
        Ok(Self {
            parts,
            starts,
            total,
            pos: 0,
        })
    }

    #[allow(dead_code)]
    pub fn total_len(&self) -> u64 {
        self.total
    }
}

impl Read for VolumeReader {
    fn read(&mut self, buf: &mut [u8]) -> io::Result<usize> {
        if buf.is_empty() || self.pos >= self.total {
            return Ok(0);
        }
        // Last part whose start <= self.pos (naturally skips zero-length parts).
        let idx = self.starts.partition_point(|&s| s <= self.pos) - 1;
        let part = &mut self.parts[idx];
        let off = self.pos - self.starts[idx];
        let want = buf.len().min((part.len - off) as usize);
        if want == 0 {
            return Ok(0);
        }
        if part.cursor != off {
            part.file.seek(SeekFrom::Start(off))?;
            part.cursor = off;
        }
        let n = part.file.read(&mut buf[..want])?;
        part.cursor += n as u64;
        self.pos += n as u64;
        Ok(n)
    }
}

impl Seek for VolumeReader {
    fn seek(&mut self, from: SeekFrom) -> io::Result<u64> {
        let next = match from {
            SeekFrom::Start(n) => n as i128,
            SeekFrom::End(d) => self.total as i128 + d as i128,
            SeekFrom::Current(d) => self.pos as i128 + d as i128,
        };
        if next < 0 {
            return Err(io::Error::new(
                io::ErrorKind::InvalidInput,
                "invalid seek to a negative position",
            ));
        }
        self.pos = next as u64;
        Ok(self.pos)
    }
}

/// Opens a plain file or a zero-copy `VolumeReader` when `path` is a `.001` volume.
pub fn open_source(path: &Path) -> io::Result<Box<dyn ReadSeek>> {
    if is_first_part(path) {
        let set = volume_set(path);
        return Ok(Box::new(VolumeReader::open(&set)?));
    }
    Ok(Box::new(File::open(path)?))
}

/// Total on-disk byte length of the archive (sum of all parts for a `.001` split set).
pub fn source_len(path: &Path) -> io::Result<u64> {
    if is_first_part(path) {
        let mut total = 0u64;
        for part in volume_set(path) {
            total = total.saturating_add(fs::metadata(part)?.len());
        }
        return Ok(total);
    }
    Ok(fs::metadata(path)?.len())
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::{AtomicUsize, Ordering};

    fn tmp_dir(tag: &str) -> PathBuf {
        static N: AtomicUsize = AtomicUsize::new(0);
        let dir = std::env::temp_dir().join(format!(
            "mossdl-vol-{tag}-{}-{}",
            std::process::id(),
            N.fetch_add(1, Ordering::Relaxed)
        ));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        dir
    }

    #[test]
    fn splits_and_discovers_contiguous_volumes() {
        assert_eq!(split_number("pack.7z.001"), Some(("pack.7z", 1)));
        assert_eq!(split_number("pack.tar.zst.0002"), Some(("pack.tar.zst", 2)));
        assert_eq!(split_number("pack.01"), None);
        assert_eq!(split_number(".001"), None);

        let dir = tmp_dir("set");
        let p1 = dir.join("data.zip.001");
        let p2 = dir.join("data.zip.002");
        let p3 = dir.join("data.zip.003");
        let p5 = dir.join("data.zip.005");
        fs::write(&p1, b"AAAA").unwrap();
        fs::write(&p2, b"").unwrap(); // empty middle part
        fs::write(&p3, b"BBBBBB").unwrap();
        fs::write(&p5, b"GAP").unwrap();

        let set = volume_set(&p1);
        assert_eq!(set, vec![p1.clone(), p2, p3]);
        assert!(is_first_part(&p1));
        assert_eq!(source_len(&p1).unwrap(), 10);

        let mut reader = VolumeReader::open(&set).unwrap();
        assert_eq!(reader.total_len(), 10);
        let mut all = Vec::new();
        reader.read_to_end(&mut all).unwrap();
        assert_eq!(all, b"AAAABBBBBB");

        // Random seeks across part boundaries
        assert_eq!(reader.seek(SeekFrom::End(-4)).unwrap(), 6);
        let mut tail = [0u8; 4];
        reader.read_exact(&mut tail).unwrap();
        assert_eq!(&tail, b"BBBB");

        assert_eq!(reader.seek(SeekFrom::Start(2)).unwrap(), 2);
        let mut cross = [0u8; 4];
        reader.read_exact(&mut cross).unwrap();
        assert_eq!(&cross, b"AABB");

        assert!(reader.seek(SeekFrom::Current(-100)).is_err());
        let _ = fs::remove_dir_all(&dir);
    }
}
