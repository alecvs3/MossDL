//! Rich archive member metadata shared across RAR 5/7, RAR 1.5–4.x, 7z, and ZIP.

use crate::codecs::{crypto, zip};
use crate::volume;

/// Win32 `FILE_ATTRIBUTE_REPARSE_POINT` (symlinks, junctions, mount points).
pub const WIN_ATTR_REPARSE_POINT: u64 = 0x400;

/// Redirection record of a RAR 5 member stored as a link or deduplicated copy.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Redirect {
    /// 1 Unix symlink, 2 Windows symlink, 3 junction, 4 hard link, 5 file copy.
    pub kind: u64,
    /// UTF-8 target path. For kinds 4 and 5, the archive member holding the content.
    pub target: Vec<u8>,
}

impl Redirect {
    /// True for WinRAR intra-archive deduplication records (hard link or file copy).
    pub fn is_intra_archive_duplicate(&self) -> bool {
        matches!(self.kind, 4 | 5)
    }
}

/// One member inside an archive.
#[derive(Clone, Debug)]
pub struct Entry {
    /// Path inside the archive, `/`-separated.
    pub name: String,
    /// Raw path bytes as stored (useful for legacy OEM codepage decoding in ZIP/RAR).
    pub raw_name: Vec<u8>,
    pub is_dir: bool,
    pub size: u64,
    pub packed_size: u64,
    /// Format-specific external attributes (Windows attributes / DOS / POSIX packed).
    pub attributes: u64,
    /// POSIX permission bits (e.g. `0o755` / `0o644`) when stored by the creating OS.
    pub unix_mode: Option<u32>,
    /// Last modification time, when stored as an absolute timestamp.
    pub mtime: Option<std::time::SystemTime>,
    /// MS-DOS date/time (ZIP) in local creating time.
    pub dos_time: Option<u32>,
    pub crc32: Option<u32>,
    pub blake2sp: Option<[u8; 32]>,
    pub encrypted: bool,
    /// Symbolic link, junction, reparse point, or redirection record.
    pub is_link: bool,
    /// 7z anti-item (marks deletion of an existing file; never extracted as data).
    pub is_anti_item: bool,
    /// RAR 5 link/copy redirection record.
    pub redirect: Option<Redirect>,
    /// Compression method in the format's native numbering.
    pub method: u16,
    /// Compression algorithm version (RAR 5: 0, RAR 7: 1; RAR 1.5–4: 15/20/26/29/36).
    pub algo: u8,
    /// Continues the previous member's compression dictionary/state.
    pub solid: bool,
    pub dict_size: u64,
    /// Continues from previous / into next volume (true if a volume is missing).
    pub split_before: bool,
    pub split_after: bool,
    /// RAR: start of packed data. ZIP: local header offset. 7z: offset inside folder.
    pub(crate) data_offset: u64,
    /// RAR 5 encryption parameters.
    pub(crate) crypt: Option<Box<crypto::Params>>,
    /// RAR: packed data spans across volumes.
    pub(crate) parts: Vec<volume::Part>,
    /// ZIP specifics (flags, WinZip AES parameters).
    pub(crate) zip: Option<Box<zip::Extra>>,
    /// 7z folder index.
    pub(crate) folder: Option<u32>,
}

impl Entry {
    /// Whether the member has its own payload bytes to decode.
    pub fn has_data(&self) -> bool {
        !self.is_dir && !self.is_anti_item && self.redirect.is_none()
    }

    /// Start byte offset of this member's local header (ZIP single-file span reporting).
    pub fn header_offset(&self) -> u64 {
        self.data_offset
    }
}
