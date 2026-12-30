//! Giving memory back to the system.

/// Moves pages this program does not use out of memory. They come back by themselves when needed.
#[cfg(windows)]
pub fn trim_working_set() -> Result<(), String> {
    use windows_sys::Win32::System::Memory::SetProcessWorkingSetSizeEx;
    use windows_sys::Win32::System::Threading::GetCurrentProcess;
    match unsafe { SetProcessWorkingSetSizeEx(GetCurrentProcess(), usize::MAX, usize::MAX, 0) } {
        0 => Err(std::io::Error::last_os_error().to_string()),
        _ => Ok(()),
    }
}

/// Other systems do this themselves.
#[cfg(not(windows))]
pub fn trim_working_set() -> Result<(), String> {
    Ok(())
}
