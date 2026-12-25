//! Archive format detection, decompressed stream creation, and metadata listing.

use flate2::read::MultiGzDecoder;
use sevenz_rust2::{Archive as SevenZArchive, EncoderMethod, Error as SevenZError, Password};
use std::io::{BufReader, Read};
use std::path::Path;
use tar::Archive as TarArchive;
use zip::ZipArchive;

use super::names;
use super::rar_external;
use super::rarchive_backend;
use super::sanitize::is_sevenz_reparse_point;
use super::staging::{
    space_root, validate_entries, ArchiveEntrySummary, ArchiveParams, ArchiveSummary,
    PASSWORD_REQUIRED, WRONG_PASSWORD,
};
use super::volume::{is_first_part, open_source, source_len, split_number};

const STREAM_BUF: usize = 256 * 1024;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ArchiveFormat {
    Zip,
    SevenZ,
    Rar,
    Tar,
    TarGz,
    TarXz,
    TarBz2,
    TarZst,
    Gzip,
    Xz,
    Bz2,
    Zst,
}

impl ArchiveFormat {
    pub fn as_str(self) -> &'static str {
        match self {
            Self::Zip => "zip",
            Self::SevenZ => "7z",
            Self::Rar => "rar",
            Self::Tar => "tar",
            Self::TarGz => "tar.gz",
            Self::TarXz => "tar.xz",
            Self::TarBz2 => "tar.bz2",
            Self::TarZst => "tar.zst",
            Self::Gzip => "gzip",
            Self::Xz => "xz",
            Self::Bz2 => "bz2",
            Self::Zst => "zst",
        }
    }

    pub fn is_tar(self) -> bool {
        matches!(
            self,
            Self::Tar | Self::TarGz | Self::TarXz | Self::TarBz2 | Self::TarZst
        )
    }

    pub fn is_single_compressed(self) -> bool {
        matches!(self, Self::Gzip | Self::Xz | Self::Bz2 | Self::Zst)
    }
}

/// Filename with any `.001` split volume suffix removed, lowercased.
fn logical_name_lower(path: &Path) -> String {
    let name = path
        .file_name()
        .and_then(|v| v.to_str())
        .unwrap_or_default();
    let base = if is_first_part(path) {
        split_number(name).map_or(name, |(b, _)| b)
    } else {
        name
    };
    base.to_ascii_lowercase()
}

fn is_tar_stem(lower: &str, exts: &[&str]) -> bool {
    for ext in exts {
        if lower.ends_with(ext) {
            return true;
        }
    }
    false
}

/// Detects the archive format from magic bytes and filename (including `.001` split sets).
pub fn format_for(path: &Path) -> Result<ArchiveFormat, String> {
    let mut header = [0u8; 16];
    let mut file = std::fs::File::open(path).map_err(|e| e.to_string())?;
    let count = file.read(&mut header).map_err(|e| e.to_string())?;
    let lower = logical_name_lower(path);

    if count >= 7 && &header[..7] == b"Rar!\x1A\x07\x00" {
        return Ok(ArchiveFormat::Rar);
    }
    if count >= 8 && &header[..8] == b"Rar!\x1A\x07\x01\x00" {
        return Ok(ArchiveFormat::Rar);
    }
    if count >= 6 && &header[..6] == b"7z\xBC\xAF'\x1C" {
        return Ok(ArchiveFormat::SevenZ);
    }
    if count >= 2 && &header[..2] == b"PK" {
        return Ok(ArchiveFormat::Zip);
    }
    if count >= 2 && header[..2] == [0x1f, 0x8b] {
        if is_tar_stem(&lower, &[".tar.gz", ".tgz"]) {
            return Ok(ArchiveFormat::TarGz);
        }
        return Ok(ArchiveFormat::Gzip);
    }
    if count >= 6 && header[..6] == [0xfd, 0x37, 0x7a, 0x58, 0x5a, 0x00] {
        if is_tar_stem(&lower, &[".tar.xz", ".txz"]) {
            return Ok(ArchiveFormat::TarXz);
        }
        return Ok(ArchiveFormat::Xz);
    }
    if count >= 3 && &header[..3] == b"BZh" {
        if is_tar_stem(&lower, &[".tar.bz2", ".tbz2", ".tbz"]) {
            return Ok(ArchiveFormat::TarBz2);
        }
        return Ok(ArchiveFormat::Bz2);
    }
    if count >= 4 && header[..4] == [0x28, 0xb5, 0x2f, 0xfd] {
        if is_tar_stem(&lower, &[".tar.zst", ".tzst"]) {
            return Ok(ArchiveFormat::TarZst);
        }
        return Ok(ArchiveFormat::Zst);
    }

    // Extension fallback (e.g. plain .tar, corrupt .rar that should surface 7-Zip error)
    if lower.ends_with(".tar.gz") || lower.ends_with(".tgz") {
        return Ok(ArchiveFormat::TarGz);
    }
    if lower.ends_with(".tar.xz") || lower.ends_with(".txz") {
        return Ok(ArchiveFormat::TarXz);
    }
    if lower.ends_with(".tar.bz2") || lower.ends_with(".tbz2") || lower.ends_with(".tbz") {
        return Ok(ArchiveFormat::TarBz2);
    }
    if lower.ends_with(".tar.zst") || lower.ends_with(".tzst") {
        return Ok(ArchiveFormat::TarZst);
    }
    if lower.ends_with(".tar") {
        return Ok(ArchiveFormat::Tar);
    }
    if lower.ends_with(".gz") {
        return Ok(ArchiveFormat::Gzip);
    }
    if lower.ends_with(".xz") {
        return Ok(ArchiveFormat::Xz);
    }
    if lower.ends_with(".bz2") {
        return Ok(ArchiveFormat::Bz2);
    }
    if lower.ends_with(".zst") {
        return Ok(ArchiveFormat::Zst);
    }
    if lower.ends_with(".rar") {
        return Ok(ArchiveFormat::Rar);
    }
    if let Some((_, ext)) = lower.rsplit_once('.') {
        if ext.starts_with('r') && ext.len() >= 3 && ext[1..].chars().all(|c| c.is_ascii_digit()) {
            return Ok(ArchiveFormat::Rar);
        }
        if ext.starts_with('z') && ext.len() >= 3 && ext[1..].chars().all(|c| c.is_ascii_digit()) {
            return Ok(ArchiveFormat::Zip);
        }
    }
    Err("unsupported archive format".into())
}

/// Opens a streaming decompressed reader (transparently spanning `.001` split sets).
pub fn open_stream(format: ArchiveFormat, path: &Path) -> Result<Box<dyn Read>, String> {
    let src = open_source(path).map_err(|e| format!("open archive: {e}"))?;
    let raw = BufReader::with_capacity(STREAM_BUF, src);
    match format {
        ArchiveFormat::Tar => Ok(Box::new(raw)),
        ArchiveFormat::TarGz | ArchiveFormat::Gzip => {
            Ok(Box::new(BufReader::with_capacity(STREAM_BUF, MultiGzDecoder::new(raw))))
        }
        ArchiveFormat::TarXz | ArchiveFormat::Xz => Ok(Box::new(BufReader::with_capacity(
            STREAM_BUF,
            lzma_rust2::XzReader::new(raw, true),
        ))),
        ArchiveFormat::TarBz2 | ArchiveFormat::Bz2 => Ok(Box::new(BufReader::with_capacity(
            STREAM_BUF,
            bzip2::read::MultiBzDecoder::new(raw),
        ))),
        ArchiveFormat::TarZst | ArchiveFormat::Zst => {
            let dec = zstd::Decoder::with_buffer(raw).map_err(|e| format!("init zstd decoder: {e}"))?;
            Ok(Box::new(BufReader::with_capacity(STREAM_BUF, dec)))
        }
        _ => Err("not a streaming archive format".into()),
    }
}

pub fn single_output_name(path: &Path, format: ArchiveFormat) -> String {
    let raw_name = path
        .file_name()
        .and_then(|v| v.to_str())
        .unwrap_or("archive");
    let without_vol = if is_first_part(path) {
        split_number(raw_name).map_or(raw_name, |(b, _)| b)
    } else {
        raw_name
    };
    let suffix = match format {
        ArchiveFormat::Gzip => ".gz",
        ArchiveFormat::Xz => ".xz",
        ArchiveFormat::Bz2 => ".bz2",
        ArchiveFormat::Zst => ".zst",
        _ => "",
    };
    if !suffix.is_empty() && without_vol.len() > suffix.len() {
        let lower = without_vol.to_ascii_lowercase();
        if lower.ends_with(suffix) {
            return without_vol[..without_vol.len() - suffix.len()].to_string();
        }
    }
    without_vol.to_string()
}

pub fn sz_password(password: Option<&str>) -> Password {
    match password.filter(|p| !p.is_empty()) {
        Some(pw) => Password::new(pw),
        None => Password::empty(),
    }
}

pub fn sz_is_encrypted(archive: &SevenZArchive) -> bool {
    archive.blocks.iter().any(|b| {
        b.coders
            .iter()
            .any(|c| c.encoder_method_id() == EncoderMethod::ID_AES256_SHA256)
    })
}

pub fn map_7z_error(err: SevenZError, password: Option<&str>) -> String {
    let has_pw = password.is_some_and(|p| !p.is_empty());
    match err {
        SevenZError::PasswordRequired => PASSWORD_REQUIRED.into(),
        SevenZError::MaybeBadPassword(_) => {
            if has_pw {
                WRONG_PASSWORD.into()
            } else {
                PASSWORD_REQUIRED.into()
            }
        }
        SevenZError::NextHeaderCrcMismatch | SevenZError::ChecksumVerificationFailed if has_pw => {
            WRONG_PASSWORD.into()
        }
        other => other.to_string(),
    }
}

pub fn decode_zip_name<R: Read>(file: &zip::read::ZipFile<'_, R>) -> Result<String, String> {
    let fallback = file.name().map_err(|e| e.to_string())?;
    Ok(names::entry_name(file.name_raw(), fallback).into_owned())
}

pub fn zip_entries(path: &Path, password: Option<&str>) -> Result<Vec<ArchiveEntrySummary>, String> {
    if let Some(archive) = rarchive_backend::open_rarchive(path, password)? {
        return rarchive_backend::list_entries(&archive, ArchiveFormat::Zip);
    }
    let src = open_source(path).map_err(|e| e.to_string())?;
    let mut archive = ZipArchive::new(BufReader::new(src)).map_err(|e| e.to_string())?;
    let mut entries = Vec::with_capacity(archive.len());
    for index in 0..archive.len() {
        let file = archive.by_index_raw(index).map_err(|e| e.to_string())?;
        let name = decode_zip_name(&file)?;
        let mode = file.unix_mode().unwrap_or(0);
        if file.is_symlink() || mode & 0o170000 == 0o120000 {
            return Err(format!("symlink archive entry rejected: {name}"));
        }
        entries.push(ArchiveEntrySummary {
            path: name,
            directory: file.is_dir(),
            size: file.size(),
            compressed_size: file.compressed_size(),
            encrypted: file.encrypted(),
        });
    }
    Ok(entries)
}

pub fn sevenz_entries(
    path: &Path,
    password: Option<&str>,
) -> Result<Vec<ArchiveEntrySummary>, String> {
    if let Some(archive) = rarchive_backend::open_rarchive(path, password)? {
        return rarchive_backend::list_entries(&archive, ArchiveFormat::SevenZ);
    }
    let mut src = BufReader::new(open_source(path).map_err(|e| e.to_string())?);
    let archive = SevenZArchive::read(&mut src, &sz_password(password))
        .map_err(|e| map_7z_error(e, password))?;
    let encrypted = sz_is_encrypted(&archive);
    let mut entries = Vec::with_capacity(archive.files.len());
    for entry in &archive.files {
        if entry.is_anti_item {
            continue;
        }
        if is_sevenz_reparse_point(entry) {
            return Err(format!("symlink archive entry rejected: {}", entry.name));
        }
        entries.push(ArchiveEntrySummary {
            path: entry.name.clone(),
            directory: entry.is_directory,
            size: if entry.is_directory { 0 } else { entry.size },
            compressed_size: entry.compressed_size,
            encrypted: encrypted && !entry.is_directory,
        });
    }
    Ok(entries)
}

pub fn rar_entries(
    path: &Path,
    password: Option<&str>,
    no_external: bool,
) -> Result<Vec<ArchiveEntrySummary>, String> {
    if let Some(archive) = rarchive_backend::open_rarchive(path, password)? {
        return rarchive_backend::list_entries(&archive, ArchiveFormat::Rar);
    }
    if no_external {
        return Err("external fallback disabled for password probe".into());
    }
    let raw = rar_external::list(path, password)?;
    let files: std::collections::HashSet<String> =
        raw.iter().filter(|entry| !entry.directory).map(|entry| entry.path.clone()).collect();
    let mut entries = Vec::with_capacity(raw.len());
    for entry in raw {
        // A second name for another file of this archive is safe; any other link is not.
        let outside = entry.hard_link.as_ref().is_some_and(|target| !files.contains(target));
        if entry.is_link || outside {
            return Err(format!("symlink archive entry rejected: {}", entry.path));
        }
        entries.push(ArchiveEntrySummary {
            path: entry.path,
            directory: entry.directory,
            size: entry.size,
            compressed_size: entry.compressed_size,
            encrypted: entry.encrypted,
        });
    }
    Ok(entries)
}

pub fn tar_entries(path: &Path, format: ArchiveFormat) -> Result<Vec<ArchiveEntrySummary>, String> {
    let reader = open_stream(format, path)?;
    let mut archive = TarArchive::new(reader);
    let mut entries = Vec::new();
    for item in archive.entries().map_err(|e| e.to_string())? {
        let entry = item.map_err(|e| e.to_string())?;
        let kind = entry.header().entry_type();
        if kind.is_symlink() || kind.is_hard_link() || (!kind.is_file() && !kind.is_dir()) {
            return Err(format!("unsafe TAR entry rejected: {:?}", kind));
        }
        let path_str = entry
            .path()
            .map_err(|e| e.to_string())?
            .to_string_lossy()
            .to_string();
        if kind.is_dir() && matches!(path_str.trim_matches(['/', '\\']), "" | ".") {
            continue;
        }
        entries.push(ArchiveEntrySummary {
            path: path_str,
            directory: kind.is_dir(),
            size: entry.size(),
            compressed_size: entry.size(),
            encrypted: false,
        });
    }
    Ok(entries)
}

pub fn single_compressed_entries(path: &Path, format: ArchiveFormat) -> Vec<ArchiveEntrySummary> {
    vec![ArchiveEntrySummary {
        path: single_output_name(path, format),
        directory: false,
        size: 0,
        compressed_size: source_len(path).unwrap_or(0),
        encrypted: false,
    }]
}

pub fn list_entries_for_format(
    params: &ArchiveParams,
    format: ArchiveFormat,
) -> Result<ArchiveSummary, String> {
    let path = Path::new(&params.path);
    let pw = params.resolved_password();
    let entries = match format {
        ArchiveFormat::Rar => rar_entries(path, pw, params.no_external)?,
        ArchiveFormat::Zip => zip_entries(path, pw)?,
        ArchiveFormat::SevenZ => sevenz_entries(path, pw)?,
        f if f.is_tar() => tar_entries(path, f)?,
        f if f.is_single_compressed() => single_compressed_entries(path, f),
        _ => return Err("unsupported archive format".into()),
    };
    let expanded = validate_entries(&entries, &params.policy, &space_root(params, path))?;
    Ok(ArchiveSummary {
        format: format.as_str().into(),
        encrypted: entries.iter().any(|entry| entry.encrypted),
        entries,
        expanded_bytes: expanded,
    })
}

pub fn list_entries(params: &ArchiveParams) -> Result<ArchiveSummary, String> {
    let path = Path::new(&params.path);
    if !path.is_file() {
        return Err("archive path is not a regular file".into());
    }
    let format = format_for(path)?;
    list_entries_for_format(params, format)
}
