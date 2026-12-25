//! Files taken out of a downloaded archive stay marked as coming from the internet, so
//! Windows SmartScreen and macOS Gatekeeper still check them.

use super::sanitize::long_path;
use std::fs;
use std::io;
use std::path::{Path, PathBuf};

/// Copy the archive's mark to every staged file. Does nothing when the archive has none.
pub fn carry_over(archive: &Path, staging: &Path) -> Result<(), String> {
    let Some(mark) = read(archive) else { return Ok(()) };
    let mut pending: Vec<PathBuf> = vec![staging.to_path_buf()];
    while let Some(directory) = pending.pop() {
        for entry in fs::read_dir(long_path(&directory)).map_err(|e| e.to_string())? {
            let entry = entry.map_err(|e| e.to_string())?;
            let path = directory.join(entry.file_name());
            let kind = entry.file_type().map_err(|e| e.to_string())?;
            if kind.is_dir() {
                pending.push(path);
            } else if kind.is_file() {
                if let Err(error) = write(&path, &mark) {
                    // The same drive rejects the mark for every file (FAT, some network shares).
                    eprintln!("archive-worker: could not mark {} as downloaded: {error}", path.display());
                    return Ok(());
                }
            }
        }
    }
    Ok(())
}

#[cfg(windows)]
fn stream(path: &Path) -> std::ffi::OsString {
    let mut name = long_path(path).into_os_string();
    name.push(":Zone.Identifier");
    name
}

#[cfg(windows)]
fn read(path: &Path) -> Option<Vec<u8>> {
    fs::read(stream(path)).ok().filter(|mark| !mark.is_empty())
}

#[cfg(windows)]
fn write(path: &Path, mark: &[u8]) -> io::Result<()> {
    // Writing the stream would otherwise replace the date the archive gave the file.
    let modified = fs::metadata(long_path(path))?.modified()?;
    fs::write(stream(path), mark)?;
    fs::File::options().write(true).open(long_path(path))?.set_modified(modified)
}

#[cfg(target_os = "macos")]
mod quarantine {
    use std::ffi::{c_char, c_int, c_void, CStr, CString};
    use std::os::unix::ffi::OsStrExt;
    use std::path::Path;

    extern "C" {
        pub fn getxattr(path: *const c_char, name: *const c_char, value: *mut c_void, size: usize, position: u32, options: c_int) -> isize;
        pub fn setxattr(path: *const c_char, name: *const c_char, value: *const c_void, size: usize, position: u32, options: c_int) -> c_int;
    }
    pub const NAME: &CStr = c"com.apple.quarantine";
    pub fn c_path(path: &Path) -> std::io::Result<CString> {
        CString::new(path.as_os_str().as_bytes()).map_err(Into::into)
    }
}

#[cfg(target_os = "macos")]
fn read(path: &Path) -> Option<Vec<u8>> {
    let path = quarantine::c_path(path).ok()?;
    let mut value = vec![0u8; 1024];
    let size = unsafe {
        quarantine::getxattr(path.as_ptr(), quarantine::NAME.as_ptr(), value.as_mut_ptr().cast(), value.len(), 0, 0)
    };
    value.truncate(usize::try_from(size).ok()?);
    Some(value)
}

#[cfg(target_os = "macos")]
fn write(path: &Path, mark: &[u8]) -> io::Result<()> {
    let path = quarantine::c_path(path)?;
    let result = unsafe {
        quarantine::setxattr(path.as_ptr(), quarantine::NAME.as_ptr(), mark.as_ptr().cast(), mark.len(), 0, 0)
    };
    if result == 0 { Ok(()) } else { Err(io::Error::last_os_error()) }
}

#[cfg(not(any(windows, target_os = "macos")))]
fn read(_path: &Path) -> Option<Vec<u8>> {
    None
}

#[cfg(not(any(windows, target_os = "macos")))]
fn write(_path: &Path, _mark: &[u8]) -> io::Result<()> {
    Ok(())
}

#[cfg(all(test, windows))]
mod tests {
    use super::*;

    #[test]
    fn extracted_files_keep_the_mark_and_their_date() {
        let dir = std::env::temp_dir().join(format!("mossdl-mark-{}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(dir.join("staging/sub")).unwrap();
        let (archive, file) = (dir.join("a.zip"), dir.join("staging/sub/setup.exe"));
        fs::write(&archive, b"zip").unwrap();
        fs::write(&file, b"exe").unwrap();
        carry_over(&archive, &dir.join("staging")).unwrap();
        assert!(read(&file).is_none());
        let date = std::time::UNIX_EPOCH + std::time::Duration::from_secs(1_000_000_000);
        fs::File::options().write(true).open(&file).unwrap().set_modified(date).unwrap();
        write(&archive, b"[ZoneTransfer]\r\nZoneId=3\r\n").unwrap();
        carry_over(&archive, &dir.join("staging")).unwrap();
        assert_eq!(read(&file).unwrap(), b"[ZoneTransfer]\r\nZoneId=3\r\n");
        assert_eq!(fs::metadata(&file).unwrap().modified().unwrap(), date);
        let _ = fs::remove_dir_all(&dir);
    }
}
