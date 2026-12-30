//! Re-exports framework-agnostic DWM helpers from `mossdl-platform-shell`,
//! plus the Tauri-specific `window_hwnd` extractor.

pub use mossdl_platform_shell::win_dwm::*;

/// Extract a raw `HWND` as `isize` from a Tauri `WebviewWindow` on Windows.
#[cfg(windows)]
pub fn window_hwnd(window: &tauri::WebviewWindow) -> Option<isize> {
    window.hwnd().ok().map(|h| h.0 as isize).filter(|&v| v != 0)
}

#[cfg(not(windows))]
pub fn window_hwnd(_window: &tauri::WebviewWindow) -> Option<isize> {
    None
}
