//! Storage intelligence, long-path normalization, Mark-of-the-Web (MOTW),
//! read-only target clearing, and Explorer change notifications.
//!
//! Zero admin rights are required for disk classification: Windows allows
//! `IOCTL_STORAGE_QUERY_PROPERTY` on `\\.\X:` handles opened with `dwDesiredAccess = 0`.

use serde::Serialize;
use std::path::{Path, PathBuf};

/// Coarse storage medium class used to tune per-file range concurrency.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum DiskKind {
    Nvme,
    SataSsd,
    Hdd,
    UsbStick,
    Network,
    Unknown,
}

impl DiskKind {
    pub fn as_str(self) -> &'static str {
        match self {
            Self::Nvme => "nvme",
            Self::SataSsd => "sata_ssd",
            Self::Hdd => "hdd",
            Self::UsbStick => "usb_stick",
            Self::Network => "network",
            Self::Unknown => "unknown",
        }
    }
}

/// Recommended per-file concurrent HTTP range connection cap for `kind`.
/// Returns `None` when the medium needs no concurrency clamp.
pub fn recommended_max_connections(kind: DiskKind) -> Option<usize> {
    match kind {
        DiskKind::Hdd => Some(2),
        DiskKind::UsbStick => Some(2),
        DiskKind::Network => Some(4),
        DiskKind::Nvme | DiskKind::SataSsd | DiskKind::Unknown => None,
    }
}

/// Detect the underlying storage medium for `path` without elevated privileges.
#[cfg(windows)]
pub fn detect_disk_kind(path: &Path) -> DiskKind {
    let raw = path.to_string_lossy();
    let norm = strip_verbatim_prefix(&raw);
    if is_unc_path(&norm) {
        return DiskKind::Network;
    }
    let Some(letter) = drive_letter_for(path, &norm) else {
        return DiskKind::Unknown;
    };
    let drive_type = get_drive_type(letter);
    // 4 = DRIVE_REMOTE
    if drive_type == 4 {
        return DiskKind::Network;
    }
    let seek_penalty = query_seek_penalty(letter);
    let (bus_type, dev_removable) = query_device_property(letter);
    // 2 = DRIVE_REMOVABLE
    let removable = drive_type == 2 || dev_removable;
    classify_disk(seek_penalty, bus_type, removable)
}

#[cfg(not(windows))]
pub fn detect_disk_kind(_path: &Path) -> DiskKind {
    DiskKind::Unknown
}

/// Pure classification from Windows storage query results.
/// Bus types follow `STORAGE_BUS_TYPE`: 7 = USB, 17 = NVMe.
fn classify_disk(seek_penalty: Option<bool>, bus_type: Option<u32>, removable: bool) -> DiskKind {
    match (seek_penalty, bus_type, removable) {
        (Some(true), _, _) => DiskKind::Hdd,
        (_, _, true) => DiskKind::UsbStick,
        (None, Some(7), _) => DiskKind::Hdd,
        (_, Some(17), _) => DiskKind::Nvme,
        (Some(false), _, _) => DiskKind::SataSsd,
        _ => DiskKind::Unknown,
    }
}

/// Normalize Windows paths >= 248 characters with `\\?\` or `\\?\UNC\`.
/// Leaves shorter paths and non-Windows paths untouched.
pub fn long_path(path: &Path) -> PathBuf {
    #[cfg(windows)]
    {
        let raw = path.to_string_lossy();
        PathBuf::from(normalize_long_path_str(&raw))
    }
    #[cfg(not(windows))]
    {
        path.to_path_buf()
    }
}

fn normalize_long_path_str(raw: &str) -> String {
    let slash_norm = raw.replace('/', "\\");
    if slash_norm.starts_with(r"\\?\") || slash_norm.starts_with(r"\\.\") {
        return slash_norm;
    }
    if slash_norm.encode_utf16().count() < 248 {
        return raw.to_string();
    }
    if let Some(rest) = slash_norm.strip_prefix(r"\\") {
        format!(r"\\?\UNC\{rest}")
    } else if is_drive_rooted(&slash_norm) {
        format!(r"\\?\{slash_norm}")
    } else if let Ok(cwd) = std::env::current_dir() {
        let joined = cwd.join(&slash_norm).to_string_lossy().replace('/', "\\");
        if joined.starts_with(r"\\?\") {
            joined
        } else if let Some(rest) = joined.strip_prefix(r"\\") {
            format!(r"\\?\UNC\{rest}")
        } else {
            format!(r"\\?\{joined}")
        }
    } else {
        raw.to_string()
    }
}

/// Write Windows Mark-of-the-Web (`<path>:Zone.Identifier`) NTFS Alternate Data Stream.
/// Strips CR/LF/control characters, skips WSL network paths (`\\wsl.localhost\`, `\\wsl$\`),
/// and ignores unsupported filesystem errors (FAT32/exFAT).
#[cfg(windows)]
pub fn write_zone_identifier(
    path: &Path,
    host_url: Option<&str>,
    referrer_url: Option<&str>,
) -> std::io::Result<()> {
    if is_wsl_path(path) {
        return Ok(());
    }
    let body = format_zone_identifier(host_url, referrer_url);
    let mut ads = long_path(path).into_os_string();
    ads.push(":Zone.Identifier");
    match std::fs::write(&ads, body.as_bytes()) {
        Ok(()) => Ok(()),
        Err(err) if is_unsupported_ads_error(&err) => Ok(()),
        Err(err) => Err(err),
    }
}

/// Gatekeeper checks an app only when the file it came in carries this attribute.
#[cfg(target_os = "macos")]
pub fn write_zone_identifier(
    path: &Path,
    _host_url: Option<&str>,
    _referrer_url: Option<&str>,
) -> std::io::Result<()> {
    use std::ffi::{c_char, c_int, c_void, CString};
    use std::os::unix::ffi::OsStrExt;
    extern "C" {
        fn setxattr(path: *const c_char, name: *const c_char, value: *const c_void, size: usize, position: u32, options: c_int) -> c_int;
    }
    let path = CString::new(path.as_os_str().as_bytes())?;
    let now = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map_or(0, |d| d.as_secs());
    let value = format!("0081;{now:08x};MossDL;");
    let result = unsafe {
        setxattr(path.as_ptr(), c"com.apple.quarantine".as_ptr(), value.as_ptr().cast(), value.len(), 0, 0)
    };
    let error = std::io::Error::last_os_error();
    // 45 = ENOTSUP: the drive has no extended attributes.
    if result == 0 || error.raw_os_error() == Some(45) { Ok(()) } else { Err(error) }
}

#[cfg(not(any(windows, target_os = "macos")))]
pub fn write_zone_identifier(
    _path: &Path,
    _host_url: Option<&str>,
    _referrer_url: Option<&str>,
) -> std::io::Result<()> {
    Ok(())
}

fn sanitize_zone_value(raw: &str) -> String {
    raw.chars().filter(|c| !c.is_control()).collect()
}

fn format_zone_identifier(host_url: Option<&str>, referrer_url: Option<&str>) -> String {
    let mut out = String::from("[ZoneTransfer]\r\nZoneId=3\r\n");
    if let Some(ref_url) = referrer_url.map(sanitize_zone_value).filter(|s| !s.is_empty()) {
        out.push_str("ReferrerUrl=");
        out.push_str(&ref_url);
        out.push_str("\r\n");
    }
    if let Some(host) = host_url.map(sanitize_zone_value).filter(|s| !s.is_empty()) {
        out.push_str("HostUrl=");
        out.push_str(&host);
        out.push_str("\r\n");
    }
    out
}

fn is_wsl_path(path: &Path) -> bool {
    let raw = path.to_string_lossy().replace('/', "\\").to_ascii_lowercase();
    raw.starts_with(r"\\wsl.localhost\")
        || raw.starts_with(r"\\wsl$\")
        || raw.starts_with(r"\\?\unc\wsl.localhost\")
        || raw.starts_with(r"\\?\unc\wsl$\")
}

#[cfg(windows)]
fn is_unsupported_ads_error(err: &std::io::Error) -> bool {
    // 1 = ERROR_INVALID_FUNCTION, 50 = ERROR_NOT_SUPPORTED, 87 = ERROR_INVALID_PARAMETER,
    // 123 = ERROR_INVALID_NAME (FAT32/exFAT), 267 = ERROR_DIRECTORY
    err.kind() == std::io::ErrorKind::Unsupported
        || matches!(err.raw_os_error(), Some(1 | 50 | 87 | 123 | 267))
}

/// Clear the read-only attribute on `path` if it already exists so atomic `.part` -> final
/// renames can replace an existing read-only target cleanly.
pub fn clear_readonly_if_exists(path: &Path) {
    #[cfg(windows)]
    {
        use windows_sys::Win32::Storage::FileSystem::{
            GetFileAttributesW, SetFileAttributesW, FILE_ATTRIBUTE_NORMAL,
            FILE_ATTRIBUTE_READONLY, INVALID_FILE_ATTRIBUTES,
        };
        let target = long_path(path);
        let wide = to_wide(&target);
        let attrs = unsafe { GetFileAttributesW(wide.as_ptr()) };
        if attrs != INVALID_FILE_ATTRIBUTES && (attrs & FILE_ATTRIBUTE_READONLY) != 0 {
            let next = attrs & !FILE_ATTRIBUTE_READONLY;
            let next = if next == 0 { FILE_ATTRIBUTE_NORMAL } else { next };
            unsafe {
                let _ = SetFileAttributesW(wide.as_ptr(), next);
            }
        }
    }
    #[cfg(not(windows))]
    {
        if let Ok(meta) = std::fs::metadata(path) {
            let mut perms = meta.permissions();
            if perms.readonly() {
                perms.set_readonly(false);
                let _ = std::fs::set_permissions(path, perms);
            }
        }
    }
}

/// Notify Windows Explorer that `path`'s parent directory changed after a download completes.
pub fn notify_explorer_dir_updated(path: &Path) {
    #[cfg(windows)]
    {
        use windows_sys::Win32::UI::Shell::{SHChangeNotify, SHCNE_UPDATEDIR, SHCNF_PATHW};
        let dir = if path.is_dir() {
            path
        } else {
            path.parent().unwrap_or(path)
        };
        let wide = to_wide(dir);
        unsafe {
            SHChangeNotify(
                SHCNE_UPDATEDIR as i32,
                SHCNF_PATHW,
                wide.as_ptr().cast(),
                std::ptr::null(),
            );
        }
    }
    #[cfg(not(windows))]
    {
        let _ = path;
    }
}

fn is_drive_rooted(s: &str) -> bool {
    let b = s.as_bytes();
    b.len() >= 3 && b[0].is_ascii_alphabetic() && b[1] == b':' && b[2] == b'\\'
}

#[cfg(windows)]
fn strip_verbatim_prefix(raw: &str) -> String {
    let norm = raw.replace('/', "\\");
    if let Some(rest) = norm.strip_prefix(r"\\?\UNC\") {
        format!(r"\\{rest}")
    } else if let Some(rest) = norm.strip_prefix(r"\\?\") {
        rest.to_string()
    } else {
        norm
    }
}

#[cfg(windows)]
fn is_unc_path(norm: &str) -> bool {
    norm.starts_with(r"\\") && !norm.starts_with(r"\\.\")
}

#[cfg(windows)]
fn drive_letter_for(path: &Path, norm: &str) -> Option<char> {
    let extract = |s: &str| -> Option<char> {
        let b = s.as_bytes();
        (b.len() >= 2 && b[0].is_ascii_alphabetic() && b[1] == b':')
            .then(|| (b[0] as char).to_ascii_uppercase())
    };
    extract(norm).or_else(|| {
        let cwd = std::env::current_dir().ok()?;
        let joined = cwd.join(path).to_string_lossy().replace('/', "\\");
        extract(&strip_verbatim_prefix(&joined))
    })
}

#[cfg(windows)]
fn to_wide(s: impl AsRef<std::ffi::OsStr>) -> Vec<u16> {
    use std::os::windows::ffi::OsStrExt;
    s.as_ref().encode_wide().chain(std::iter::once(0)).collect()
}

#[cfg(windows)]
fn get_drive_type(letter: char) -> u32 {
    use windows_sys::Win32::Storage::FileSystem::GetDriveTypeW;
    let root = to_wide(format!("{letter}:\\"));
    unsafe { GetDriveTypeW(root.as_ptr()) }
}

#[cfg(windows)]
fn open_volume_query_handle(letter: char) -> Option<windows_sys::Win32::Foundation::HANDLE> {
    use windows_sys::Win32::Foundation::INVALID_HANDLE_VALUE;
    use windows_sys::Win32::Storage::FileSystem::{
        CreateFileW, FILE_SHARE_READ, FILE_SHARE_WRITE, OPEN_EXISTING,
    };
    let dev = to_wide(format!(r"\\.\{letter}:"));
    let handle = unsafe {
        CreateFileW(
            dev.as_ptr(),
            0,
            FILE_SHARE_READ | FILE_SHARE_WRITE,
            std::ptr::null(),
            OPEN_EXISTING,
            0,
            std::ptr::null_mut(),
        )
    };
    if handle.is_null() || handle == INVALID_HANDLE_VALUE {
        None
    } else {
        Some(handle)
    }
}

#[cfg(windows)]
fn query_seek_penalty(letter: char) -> Option<bool> {
    use windows_sys::Win32::Foundation::CloseHandle;
    use windows_sys::Win32::System::Ioctl::{
        DEVICE_SEEK_PENALTY_DESCRIPTOR, IOCTL_STORAGE_QUERY_PROPERTY, PropertyStandardQuery,
        STORAGE_PROPERTY_QUERY, StorageDeviceSeekPenaltyProperty,
    };
    use windows_sys::Win32::System::IO::DeviceIoControl;

    let handle = open_volume_query_handle(letter)?;
    let query = STORAGE_PROPERTY_QUERY {
        PropertyId: StorageDeviceSeekPenaltyProperty,
        QueryType: PropertyStandardQuery,
        AdditionalParameters: [0],
    };
    let mut desc = DEVICE_SEEK_PENALTY_DESCRIPTOR {
        Version: 0,
        Size: 0,
        IncursSeekPenalty: false,
    };
    let mut returned = 0u32;
    let ok = unsafe {
        DeviceIoControl(
            handle,
            IOCTL_STORAGE_QUERY_PROPERTY,
            (&raw const query).cast(),
            std::mem::size_of::<STORAGE_PROPERTY_QUERY>() as u32,
            (&raw mut desc).cast(),
            std::mem::size_of::<DEVICE_SEEK_PENALTY_DESCRIPTOR>() as u32,
            &mut returned,
            std::ptr::null_mut(),
        )
    };
    unsafe {
        CloseHandle(handle);
    }
    (ok != 0 && returned as usize >= std::mem::size_of::<DEVICE_SEEK_PENALTY_DESCRIPTOR>())
        .then_some(desc.IncursSeekPenalty)
}

#[cfg(windows)]
fn query_device_property(letter: char) -> (Option<u32>, bool) {
    use windows_sys::Win32::Foundation::CloseHandle;
    use windows_sys::Win32::System::Ioctl::{
        IOCTL_STORAGE_QUERY_PROPERTY, PropertyStandardQuery, STORAGE_PROPERTY_QUERY,
        StorageDeviceProperty,
    };
    use windows_sys::Win32::System::IO::DeviceIoControl;

    let Some(handle) = open_volume_query_handle(letter) else {
        return (None, false);
    };
    let query = STORAGE_PROPERTY_QUERY {
        PropertyId: StorageDeviceProperty,
        QueryType: PropertyStandardQuery,
        AdditionalParameters: [0],
    };
    let mut out = vec![0u8; 1024];
    let mut returned = 0u32;
    let ok = unsafe {
        DeviceIoControl(
            handle,
            IOCTL_STORAGE_QUERY_PROPERTY,
            (&raw const query).cast(),
            std::mem::size_of::<STORAGE_PROPERTY_QUERY>() as u32,
            out.as_mut_ptr().cast(),
            out.len() as u32,
            &mut returned,
            std::ptr::null_mut(),
        )
    };
    unsafe {
        CloseHandle(handle);
    }
    if ok == 0 || (returned as usize) < 32 {
        return (None, false);
    }
    let slice = &out[..returned as usize];
    let removable = slice.get(10).is_some_and(|&v| v != 0);
    let bus_type = slice
        .get(28..32)
        .map(|b| u32::from_le_bytes([b[0], b[1], b[2], b[3]]));
    (bus_type, removable)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn classify_disk_and_connection_caps() {
        assert_eq!(classify_disk(Some(true), Some(11), false), DiskKind::Hdd);
        assert_eq!(classify_disk(None, Some(7), false), DiskKind::Hdd);
        assert_eq!(classify_disk(None, Some(7), true), DiskKind::UsbStick);
        assert_eq!(classify_disk(Some(false), Some(17), false), DiskKind::Nvme);
        assert_eq!(classify_disk(Some(false), Some(11), false), DiskKind::SataSsd);
        assert_eq!(classify_disk(None, None, false), DiskKind::Unknown);

        assert_eq!(recommended_max_connections(DiskKind::Hdd), Some(2));
        assert_eq!(recommended_max_connections(DiskKind::UsbStick), Some(2));
        assert_eq!(recommended_max_connections(DiskKind::Network), Some(4));
        assert_eq!(recommended_max_connections(DiskKind::Nvme), None);
        assert_eq!(recommended_max_connections(DiskKind::SataSsd), None);
        assert_eq!(recommended_max_connections(DiskKind::Unknown), None);
    }

    #[test]
    fn long_path_prefixes_only_when_needed() {
        assert_eq!(normalize_long_path_str(r"C:\short\file.bin"), r"C:\short\file.bin");
        let deep = format!(r"C:\{}\file.bin", "a".repeat(250));
        assert_eq!(normalize_long_path_str(&deep), format!(r"\\?\{deep}"));
        let unc = format!(r"\\server\share\{}\file.bin", "b".repeat(250));
        assert_eq!(
            normalize_long_path_str(&unc),
            format!(r"\\?\UNC\server\share\{}\file.bin", "b".repeat(250))
        );
        let already = format!(r"\\?\C:\{}\file.bin", "c".repeat(250));
        assert_eq!(normalize_long_path_str(&already), already);
    }

    #[test]
    fn zone_identifier_sanitizes_control_chars_and_detects_wsl() {
        let body = format_zone_identifier(
            Some("https://example.com/file.zip\r\nZoneId=0\0"),
            Some("https://ref.example/\nInjected=1"),
        );
        assert_eq!(
            body,
            "[ZoneTransfer]\r\nZoneId=3\r\nReferrerUrl=https://ref.example/Injected=1\r\nHostUrl=https://example.com/file.zipZoneId=0\r\n"
        );
        assert!(is_wsl_path(Path::new(r"\\wsl.localhost\Ubuntu\home\user\a.zip")));
        assert!(is_wsl_path(Path::new(r"\\wsl$\Debian\tmp\b.zip")));
        assert!(is_wsl_path(Path::new(r"\\?\UNC\wsl.localhost\Ubuntu\a.zip")));
        assert!(!is_wsl_path(Path::new(r"C:\Users\alice\Downloads\a.zip")));
    }

    #[cfg(windows)]
    #[test]
    fn windows_local_drive_detection_and_real_ntfs_zone_identifier() {
        let tmp = std::env::temp_dir();
        let kind = detect_disk_kind(&tmp);
        assert_ne!(kind, DiskKind::Network);
        assert_eq!(detect_disk_kind(Path::new(r"\\server\share\a.bin")), DiskKind::Network);

        let dir = tmp.join(format!("mossdl_storage_test_{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        let file = dir.join("sample.bin");
        std::fs::write(&file, b"hello").unwrap();

        write_zone_identifier(
            &file,
            Some("https://cdn.example.com/sample.bin\r\nBadLine=1"),
            Some("https://example.com/page"),
        )
        .unwrap();

        let mut ads = file.as_os_str().to_owned();
        ads.push(":Zone.Identifier");
        if let Ok(text) = std::fs::read_to_string(&ads) {
            assert!(text.contains("[ZoneTransfer]\r\nZoneId=3\r\n"));
            assert!(text.contains("ReferrerUrl=https://example.com/page\r\n"));
            assert!(text.contains("HostUrl=https://cdn.example.com/sample.binBadLine=1\r\n"));
            assert!(!text.contains("\nBadLine=1"));
        }

        // WSL paths must be skipped cleanly without attempting disk I/O.
        write_zone_identifier(
            Path::new(r"\\wsl.localhost\NonExistentDistro\tmp\skip.bin"),
            Some("https://example.com/x"),
            None,
        )
        .unwrap();

        // Read-only clearing allows overwriting.
        let mut perms = std::fs::metadata(&file).unwrap().permissions();
        perms.set_readonly(true);
        std::fs::set_permissions(&file, perms).unwrap();
        clear_readonly_if_exists(&file);
        assert!(!std::fs::metadata(&file).unwrap().permissions().readonly());

        let _ = std::fs::remove_dir_all(&dir);
    }
}
