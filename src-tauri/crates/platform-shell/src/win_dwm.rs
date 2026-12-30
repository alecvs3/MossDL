//! Windows DWM backdrop capability gating, immersive dark mode sync,
//! Win11 corner restoration after Acrylic, and dark Win32 tray/context menus.

use std::sync::OnceLock;

/// Windows 10 1903 — first build where `uxtheme.dll` ordinal 135 is `SetPreferredAppMode`.
pub const UXTHEME_DARK_MENU_BUILD: u32 = 18362;

/// Windows 11 22H2 — first build with native `DWMWA_SYSTEMBACKDROP_TYPE` (Mica/Acrylic).
pub const WIN11_BACKDROP_BUILD: u32 = 22621;

/// Read the OS build number once from `HKLM\SOFTWARE\Microsoft\Windows NT\CurrentVersion\CurrentBuild`.
/// Returns `0` on non-Windows or if the registry value cannot be read.
pub fn windows_build_number() -> u32 {
    static BUILD: OnceLock<u32> = OnceLock::new();
    *BUILD.get_or_init(read_windows_build_number)
}

/// Whether this OS supports Windows 11 22H2+ native system backdrops (Mica/Acrylic).
/// Windows 10 stays cleanly opaque instead of falling back to legacy `WindowEffect::Blur`.
pub fn supports_win11_backdrop() -> bool {
    build_supports_win11_backdrop(windows_build_number())
}

pub(crate) fn build_supports_win11_backdrop(build: u32) -> bool {
    build >= WIN11_BACKDROP_BUILD
}

#[cfg(windows)]
fn read_windows_build_number() -> u32 {
    use windows_sys::Win32::System::Registry::{
        RegGetValueW, HKEY_LOCAL_MACHINE, RRF_RT_REG_SZ,
    };
    let subkey: Vec<u16> = "SOFTWARE\\Microsoft\\Windows NT\\CurrentVersion\0"
        .encode_utf16()
        .collect();
    let value: Vec<u16> = "CurrentBuild\0".encode_utf16().collect();
    let mut buf = [0u16; 32];
    let mut bytes_len = (buf.len() * std::mem::size_of::<u16>()) as u32;
    let status = unsafe {
        RegGetValueW(
            HKEY_LOCAL_MACHINE,
            subkey.as_ptr(),
            value.as_ptr(),
            RRF_RT_REG_SZ,
            std::ptr::null_mut(),
            buf.as_mut_ptr().cast(),
            &mut bytes_len,
        )
    };
    if status != 0 {
        return 0;
    }
    let end = buf.iter().position(|&c| c == 0).unwrap_or(buf.len());
    String::from_utf16_lossy(&buf[..end])
        .trim()
        .parse::<u32>()
        .unwrap_or(0)
}

#[cfg(not(windows))]
fn read_windows_build_number() -> u32 {
    0
}

/// Sync DWM immersive dark mode (`DWMWA_USE_IMMERSIVE_DARK_MODE = 20`) on `hwnd`
/// so Mica/Acrylic backdrop tinting follows MossDL's in-app theme toggle.
#[cfg(windows)]
pub fn set_immersive_dark_mode(hwnd: isize, dark: bool) {
    use windows_sys::Win32::Foundation::HWND;
    use windows_sys::Win32::Graphics::Dwm::{DwmSetWindowAttribute, DWMWA_USE_IMMERSIVE_DARK_MODE};
    if hwnd == 0 {
        return;
    }
    let enabled: i32 = i32::from(dark);
    unsafe {
        let _ = DwmSetWindowAttribute(
            hwnd as HWND,
            DWMWA_USE_IMMERSIVE_DARK_MODE as u32,
            (&raw const enabled).cast(),
            std::mem::size_of::<i32>() as u32,
        );
    }
}

#[cfg(not(windows))]
pub fn set_immersive_dark_mode(_hwnd: isize, _dark: bool) {}

/// Whether the window is minimised, so nobody can see what it draws.
#[cfg(windows)]
pub fn is_minimized(hwnd: isize) -> bool {
    use windows_sys::Win32::{Foundation::HWND, UI::WindowsAndMessaging::IsIconic};
    hwnd != 0 && unsafe { IsIconic(hwnd as HWND) != 0 }
}

#[cfg(not(windows))]
pub fn is_minimized(_hwnd: isize) -> bool {
    false
}

/// Reliably restore and surface `hwnd` using `ShowWindow`, `SetForegroundWindow`,
/// `AttachThreadInput`, and a topmost toggle fallback.
pub fn bring_to_front(hwnd: isize) {
    #[cfg(windows)]
    {
        use windows_sys::Win32::Foundation::HWND;
        use windows_sys::Win32::System::Threading::{AttachThreadInput, GetCurrentThreadId};
        use windows_sys::Win32::UI::WindowsAndMessaging::{
            BringWindowToTop, GetForegroundWindow, GetWindowLongPtrW, GetWindowThreadProcessId,
            IsIconic, SetForegroundWindow, SetWindowPos, ShowWindow, GWL_EXSTYLE, HWND_NOTOPMOST,
            HWND_TOPMOST, SWP_NOMOVE, SWP_NOSIZE, SWP_SHOWWINDOW, SW_RESTORE, SW_SHOW,
            WS_EX_TOPMOST,
        };
        if hwnd == 0 {
            return;
        }
        let h = hwnd as HWND;
        unsafe {
            if IsIconic(h) != 0 {
                ShowWindow(h, SW_RESTORE);
            } else {
                ShowWindow(h, SW_SHOW);
            }
            if SetForegroundWindow(h) != 0 && GetForegroundWindow() == h {
                return;
            }
            let front = GetForegroundWindow();
            let theirs = GetWindowThreadProcessId(front, std::ptr::null_mut());
            let mine = GetCurrentThreadId();
            let attached = theirs != 0 && theirs != mine && AttachThreadInput(mine, theirs, 1) != 0;
            BringWindowToTop(h);
            SetForegroundWindow(h);
            if attached {
                AttachThreadInput(mine, theirs, 0);
            }
            if GetForegroundWindow() != h {
                let flags = SWP_NOMOVE | SWP_NOSIZE | SWP_SHOWWINDOW;
                let was_topmost = (GetWindowLongPtrW(h, GWL_EXSTYLE) as u32 & WS_EX_TOPMOST) != 0;
                SetWindowPos(h, HWND_TOPMOST, 0, 0, 0, 0, flags);
                if !was_topmost {
                    SetWindowPos(h, HWND_NOTOPMOST, 0, 0, 0, 0, flags);
                }
            }
        }
    }
    #[cfg(not(windows))]
    {
        let _ = hwnd;
    }
}

/// Hides the window, for example while the app stays in the tray.
#[cfg(windows)]
pub fn hide_window(hwnd: isize) {
    use windows_sys::Win32::{Foundation::HWND, UI::WindowsAndMessaging::{ShowWindow, SW_HIDE}};
    if hwnd != 0 {
        unsafe { ShowWindow(hwnd as HWND, SW_HIDE) };
    }
}

#[cfg(not(windows))]
pub fn hide_window(_hwnd: isize) {}

/// Shows a hidden window without taking the keyboard from another program.
#[cfg(windows)]
pub fn show_quietly(hwnd: isize) {
    use windows_sys::Win32::{Foundation::HWND, UI::WindowsAndMessaging::{ShowWindow, SW_SHOWNOACTIVATE}};
    if hwnd != 0 {
        unsafe { ShowWindow(hwnd as HWND, SW_SHOWNOACTIVATE) };
    }
}

#[cfg(not(windows))]
pub fn show_quietly(_hwnd: isize) {}

/// Whether nobody can see the window: minimised, or hidden in the tray.
#[cfg(windows)]
pub fn is_out_of_sight(hwnd: isize) -> bool {
    use windows_sys::Win32::{Foundation::HWND, UI::WindowsAndMessaging::IsWindowVisible};
    hwnd != 0 && (is_minimized(hwnd) || unsafe { IsWindowVisible(hwnd as HWND) == 0 })
}

#[cfg(not(windows))]
pub fn is_out_of_sight(_hwnd: isize) -> bool {
    false
}

/// Restore Windows 11's default 8px rounded corners (`DWMWCP_DEFAULT = 0`) after
/// enabling Acrylic, preventing Windows from shrinking window corners to 4px.
#[cfg(windows)]
pub fn restore_system_corners(hwnd: isize) {
    use windows_sys::Win32::Foundation::HWND;
    use windows_sys::Win32::Graphics::Dwm::{
        DwmSetWindowAttribute, DWMWCP_DEFAULT, DWMWA_WINDOW_CORNER_PREFERENCE,
    };
    if hwnd == 0 {
        return;
    }
    let pref = DWMWCP_DEFAULT;
    unsafe {
        let _ = DwmSetWindowAttribute(
            hwnd as HWND,
            DWMWA_WINDOW_CORNER_PREFERENCE as u32,
            (&raw const pref).cast(),
            std::mem::size_of_val(&pref) as u32,
        );
    }
}

#[cfg(not(windows))]
pub fn restore_system_corners(_hwnd: isize) {}

/// Apply dark or light theming to native Win32 menus (such as the system tray
/// context menu) via `uxtheme.dll` ordinals 135 (`SetPreferredAppMode`) and
/// 136 (`FlushMenuThemes`), gated on Windows 10 1903+ (build 18362+).
#[cfg(windows)]
pub fn apply_dark_menu_theme(dark: bool) {
    use std::sync::atomic::{AtomicU8, Ordering};
    use windows_sys::Win32::System::LibraryLoader::{GetProcAddress, LoadLibraryW};

    const FORCE_DARK: u8 = 2;
    const FORCE_LIGHT: u8 = 3;
    static LAST_MODE: AtomicU8 = AtomicU8::new(u8::MAX);

    if windows_build_number() < UXTHEME_DARK_MENU_BUILD {
        return;
    }
    let mode = if dark { FORCE_DARK } else { FORCE_LIGHT };
    if LAST_MODE.swap(mode, Ordering::AcqRel) == mode {
        return;
    }
    let dll: Vec<u16> = "uxtheme.dll\0".encode_utf16().collect();
    unsafe {
        let hmod = LoadLibraryW(dll.as_ptr());
        if hmod.is_null() {
            return;
        }
        let set_proc = GetProcAddress(hmod, 135usize as *const u8);
        let flush_proc = GetProcAddress(hmod, 136usize as *const u8);
        if let (Some(set_fn), Some(flush_fn)) = (set_proc, flush_proc) {
            let set_preferred: unsafe extern "system" fn(i32) -> i32 = std::mem::transmute(set_fn);
            let flush_themes: unsafe extern "system" fn() = std::mem::transmute(flush_fn);
            set_preferred(i32::from(mode));
            flush_themes();
        }
    }
}

#[cfg(not(windows))]
pub fn apply_dark_menu_theme(_dark: bool) {}

/// Apply Windows 11 22H2+ native Mica or Acrylic system backdrop directly on any raw `HWND`
/// (works for Tauri, GPUI, egui/winit, or Blitz windows without needing `window-vibrancy`).
/// Returns the material actually applied (`"mica"`, `"acrylic"`, or `"none"`).
#[cfg(windows)]
pub fn set_system_backdrop(hwnd: isize, material: &str, dark: bool) -> &'static str {
    use windows_sys::Win32::Foundation::HWND;
    use windows_sys::Win32::Graphics::Dwm::{
        DwmSetWindowAttribute, DWMSBT_MAINWINDOW, DWMSBT_NONE, DWMSBT_TRANSIENTWINDOW,
        DWMWA_SYSTEMBACKDROP_TYPE,
    };
    if hwnd == 0 {
        return "none";
    }
    set_immersive_dark_mode(hwnd, dark);
    if material == "none" || !supports_win11_backdrop() {
        let none_val = DWMSBT_NONE;
        unsafe {
            let _ = DwmSetWindowAttribute(
                hwnd as HWND,
                DWMWA_SYSTEMBACKDROP_TYPE as u32,
                (&raw const none_val).cast(),
                std::mem::size_of_val(&none_val) as u32,
            );
        }
        return "none";
    }
    let (backdrop, label) = match material {
        "mica" => (DWMSBT_MAINWINDOW, "mica"),
        "acrylic" => (DWMSBT_TRANSIENTWINDOW, "acrylic"),
        _ => (DWMSBT_NONE, "none"),
    };
    let hr = unsafe {
        DwmSetWindowAttribute(
            hwnd as HWND,
            DWMWA_SYSTEMBACKDROP_TYPE as u32,
            (&raw const backdrop).cast(),
            std::mem::size_of_val(&backdrop) as u32,
        )
    };
    if hr != 0 {
        return "none";
    }
    if label == "acrylic" {
        restore_system_corners(hwnd);
    }
    label
}

#[cfg(not(windows))]
pub fn set_system_backdrop(_hwnd: isize, _material: &str, _dark: bool) -> &'static str {
    "none"
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn backdrop_support_gates_at_win11_22h2() {
        for legacy in [0, 17763, 18362, 19044, 19045, 22000] {
            assert!(!build_supports_win11_backdrop(legacy), "build {legacy} should stay opaque");
        }
        for modern in [22621, 22631, 26100, 26200] {
            assert!(build_supports_win11_backdrop(modern), "build {modern} supports backdrop");
        }
    }

    #[cfg(windows)]
    #[test]
    fn windows_build_number_is_detected() {
        let build = windows_build_number();
        assert!(build > 0, "expected positive Windows build number, got {build}");
        assert!(build >= 10240, "expected Windows 10/11 build number, got {build}");
    }
}
