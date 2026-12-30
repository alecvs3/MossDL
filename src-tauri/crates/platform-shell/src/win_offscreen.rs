//! Windows for automated checks: drawn as usual, but never seen, focused or listed in the taskbar.

/// Shows a window that was opened hidden, far left of every monitor and below all others, with `inside` pixels to draw on.
///
/// It must be opened hidden: `SetWindowPlacement` moves a window that is on no monitor back onto one,
/// `SetWindowPos` does not. Call it outside of any window update, because Windows calls back into the window.
#[cfg(windows)]
pub fn show_out_of_sight(hwnd: isize, inside: (i32, i32)) {
    use windows_sys::Win32::Foundation::{HWND, RECT};
    use windows_sys::Win32::UI::WindowsAndMessaging::{
        GetClientRect, GetWindowLongPtrW, GetWindowRect, SetWindowLongPtrW, SetWindowPos, GWL_EXSTYLE, HWND_BOTTOM, SWP_FRAMECHANGED,
        SWP_NOACTIVATE, SWP_SHOWWINDOW, WS_EX_APPWINDOW, WS_EX_NOACTIVATE, WS_EX_TOOLWINDOW,
    };
    /// Windows keeps minimised windows at -32000; this stays clear of that and of any monitor.
    const FAR_LEFT: i32 = -20_000;
    if hwnd == 0 {
        return;
    }
    let window = hwnd as HWND;
    unsafe {
        let style = GetWindowLongPtrW(window, GWL_EXSTYLE);
        let quiet = (style & !(WS_EX_APPWINDOW as isize)) | (WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE) as isize;
        SetWindowLongPtrW(window, GWL_EXSTYLE, quiet);
        let (mut outer, mut inner): (RECT, RECT) = (std::mem::zeroed(), std::mem::zeroed());
        GetWindowRect(window, &mut outer);
        GetClientRect(window, &mut inner);
        let width = inside.0 + (outer.right - outer.left) - inner.right;
        let height = inside.1 + (outer.bottom - outer.top) - inner.bottom;
        let flags = SWP_NOACTIVATE | SWP_FRAMECHANGED | SWP_SHOWWINDOW;
        if SetWindowPos(window, HWND_BOTTOM, FAR_LEFT, 0, width, height, flags) == 0 {
            eprintln!("[platform-shell] [OFFSCREEN] the window could not be placed out of sight");
        }
    }
}

#[cfg(not(windows))]
pub fn show_out_of_sight(_hwnd: isize, _inside: (i32, i32)) {}
