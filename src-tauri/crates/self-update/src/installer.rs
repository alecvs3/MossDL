//! Starts the installer the way the Tauri shell does. The caller closes MossDL.

use std::path::Path;

/// The installer shows only its progress, replaces MossDL and starts it again.
#[cfg(windows)]
pub fn start_installer(file: &Path) -> Result<(), String> {
    use std::os::windows::ffi::OsStrExt as _;
    use windows_sys::Win32::UI::Shell::ShellExecuteW;
    use windows_sys::Win32::UI::WindowsAndMessaging::SW_SHOW;

    let wide = |text: &std::ffi::OsStr| text.encode_wide().chain([0]).collect::<Vec<u16>>();
    let (verb, file, options) = (wide("open".as_ref()), wide(file.as_os_str()), wide("/P /UPDATE /R".as_ref()));
    // SAFETY: the three texts end in 0 and outlive the call; the other pointers may be null.
    let result = unsafe { ShellExecuteW(std::ptr::null_mut(), verb.as_ptr(), file.as_ptr(), options.as_ptr(), std::ptr::null(), SW_SHOW) };
    // By its documentation, values above 32 mean success.
    if result as isize > 32 { Ok(()) } else { Err(format!("Windows could not start the installer (code {})", result as isize)) }
}

#[cfg(not(windows))]
pub fn start_installer(_file: &Path) -> Result<(), String> {
    Err("this system's MossDL is updated from the download page".into())
}
