//! Native Windows shell integration, Restart Manager lock diagnostics,
//! system keep-awake holder, working-set trimming, sound aliases, and taskbar progress.

use serde::Serialize;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc::{self, Sender};
use std::sync::Mutex;

/// Process holding an open handle on a queried path (reported by Restart Manager).
#[derive(Debug, Clone, Serialize, PartialEq, Eq)]
pub struct LockHolder {
    pub pid: u32,
    pub app_name: String,
    pub service_name: String,
}

/// Prevent Windows from displaying blocking system error boxes (e.g. empty card reader).
pub fn suppress_critical_error_dialogs() {
    #[cfg(windows)]
    {
        use windows_sys::Win32::System::Diagnostics::Debug::{
            SetErrorMode, SEM_FAILCRITICALERRORS, SEM_NOOPENFILEERRORBOX,
        };
        unsafe {
            SetErrorMode(SEM_FAILCRITICALERRORS | SEM_NOOPENFILEERRORBOX);
        }
    }
}

/// If the current working directory sits inside the executable's install directory,
/// move it to the user's home or temp directory so child processes never lock the
/// install folder during in-place updates.
pub fn leave_install_dir() {
    let Ok(exe) = std::env::current_exe() else { return };
    let Some(exe_dir) = exe.parent() else { return };
    let Ok(cwd) = std::env::current_dir() else { return };
    let exe_norm = exe_dir.canonicalize().unwrap_or_else(|_| exe_dir.to_path_buf());
    let cwd_norm = cwd.canonicalize().unwrap_or(cwd);
    if cwd_norm.starts_with(&exe_norm) {
        let target = std::env::var_os("USERPROFILE")
            .or_else(|| std::env::var_os("HOME"))
            .map(PathBuf::from)
            .filter(|p| p.is_dir())
            .unwrap_or_else(std::env::temp_dir);
        let _ = std::env::set_current_dir(target);
    }
}

/// Group `paths` by parent directory and reveal/select them in Explorer via
/// `SHOpenFolderAndSelectItems` on an STA thread (reusing open Explorer windows
/// and multi-selecting items in the same folder). Falls back to `explorer.exe /select,`.
pub fn reveal_files_in_explorer(paths: &[PathBuf]) -> Result<(), String> {
    let existing: Vec<PathBuf> = paths.iter().filter(|p| p.exists()).cloned().collect();
    if existing.is_empty() {
        return Err("path does not exist".into());
    }
    #[cfg(windows)]
    {
        let res = std::thread::Builder::new()
            .name("mossdl-win-reveal".into())
            .spawn(move || reveal_files_sta(&existing))
            .map_err(|e| format!("failed to spawn reveal worker: {e}"))?
            .join()
            .map_err(|_| "reveal worker panicked".to_string())?;
        res
    }
    #[cfg(not(windows))]
    {
        for p in existing {
            crate::shell_open::reveal_in_folder_blocking(p.to_string_lossy().into_owned())?;
        }
        Ok(())
    }
}

#[cfg(windows)]
fn reveal_files_sta(paths: &[PathBuf]) -> Result<(), String> {
    use std::collections::BTreeMap;
    use windows_sys::Win32::System::Com::{
        CoInitializeEx, CoTaskMemFree, CoUninitialize, COINIT_APARTMENTTHREADED,
        COINIT_DISABLE_OLE1DDE,
    };
    use windows_sys::Win32::UI::Shell::Common::ITEMIDLIST;
    use windows_sys::Win32::UI::Shell::{
        ILFindLastID, SHOpenFolderAndSelectItems, SHParseDisplayName,
    };

    let com_hr = unsafe {
        CoInitializeEx(
            std::ptr::null(),
            (COINIT_APARTMENTTHREADED | COINIT_DISABLE_OLE1DDE) as u32,
        )
    };
    struct ComGuard(bool);
    impl Drop for ComGuard {
        fn drop(&mut self) {
            if self.0 {
                unsafe { CoUninitialize() };
            }
        }
    }
    let _com = ComGuard(com_hr >= 0);

    let mut groups: BTreeMap<PathBuf, Vec<PathBuf>> = BTreeMap::new();
    for p in paths {
        let abs = std::fs::canonicalize(p).unwrap_or_else(|_| p.clone());
        let clean = PathBuf::from(crate::shell_open::normalize_windows_path(&abs));
        if clean.is_dir() && paths.len() == 1 {
            return crate::shell_open::open_path_blocking(clean.to_string_lossy().into_owned());
        }
        if let Some(parent) = clean.parent().filter(|par| !par.as_os_str().is_empty()) {
            groups.entry(parent.to_path_buf()).or_default().push(clean);
        } else {
            let _ = crate::shell_open::open_path_blocking(clean.to_string_lossy().into_owned());
        }
    }

    for (folder, items) in groups {
        let folder_w = to_wide(&folder);
        let mut folder_pidl: *mut ITEMIDLIST = std::ptr::null_mut();
        let hr = unsafe {
            SHParseDisplayName(
                folder_w.as_ptr(),
                std::ptr::null_mut(),
                &mut folder_pidl,
                0,
                std::ptr::null_mut(),
            )
        };
        if hr < 0 || folder_pidl.is_null() {
            fallback_explorer_select(&items[0])?;
            continue;
        }
        let mut owned_pidls: Vec<*mut ITEMIDLIST> = Vec::with_capacity(items.len());
        let mut child_pidls: Vec<*const ITEMIDLIST> = Vec::with_capacity(items.len());
        for item in &items {
            let item_w = to_wide(item);
            let mut pidl: *mut ITEMIDLIST = std::ptr::null_mut();
            let ihr = unsafe {
                SHParseDisplayName(
                    item_w.as_ptr(),
                    std::ptr::null_mut(),
                    &mut pidl,
                    0,
                    std::ptr::null_mut(),
                )
            };
            if ihr >= 0 && !pidl.is_null() {
                owned_pidls.push(pidl);
                let last = unsafe { ILFindLastID(pidl) };
                if !last.is_null() {
                    child_pidls.push(last as *const ITEMIDLIST);
                }
            }
        }
        let open_hr = if child_pidls.is_empty() {
            -1
        } else {
            unsafe {
                SHOpenFolderAndSelectItems(
                    folder_pidl,
                    child_pidls.len() as u32,
                    child_pidls.as_ptr(),
                    0,
                )
            }
        };
        for p in owned_pidls {
            unsafe { CoTaskMemFree(p.cast()) };
        }
        unsafe { CoTaskMemFree(folder_pidl.cast()) };
        if open_hr < 0 {
            fallback_explorer_select(&items[0])?;
        }
    }
    Ok(())
}

#[cfg(windows)]
fn fallback_explorer_select(path: &Path) -> Result<(), String> {
    crate::shell_open::reveal_in_folder_blocking(path.to_string_lossy().into_owned())
}

/// Show Windows' native "Open with..." dialog via `SHOpenWithDialog` on an STA thread.
pub fn open_with_dialog(path: &Path) -> Result<(), String> {
    if !path.exists() {
        return Err("file does not exist on disk".into());
    }
    if !path.is_file() {
        return Err("path is not a file".into());
    }
    #[cfg(windows)]
    {
        let owned = PathBuf::from(crate::shell_open::normalize_windows_path(path));
        std::thread::Builder::new()
            .name("mossdl-open-with".into())
            .spawn(move || open_with_sta(&owned))
            .map_err(|e| format!("failed to spawn open_with worker: {e}"))?
            .join()
            .map_err(|_| "open_with worker panicked".to_string())?
    }
    #[cfg(not(windows))]
    {
        crate::shell_open::open_with_blocking(path.to_string_lossy().into_owned())
    }
}

#[cfg(windows)]
fn open_with_sta(path: &Path) -> Result<(), String> {
    use windows_sys::Win32::System::Com::{
        CoInitializeEx, CoUninitialize, COINIT_APARTMENTTHREADED, COINIT_DISABLE_OLE1DDE,
    };
    use windows_sys::Win32::UI::Shell::{
        SHOpenWithDialog, OAIF_ALLOW_REGISTRATION, OAIF_EXEC, OAIF_REGISTER_EXT, OPENASINFO,
    };
    const HRESULT_CANCELLED: i32 = 0x8007_04C7u32 as i32;

    let com_hr = unsafe {
        CoInitializeEx(
            std::ptr::null(),
            (COINIT_APARTMENTTHREADED | COINIT_DISABLE_OLE1DDE) as u32,
        )
    };
    let file_w = to_wide(path);
    let info = OPENASINFO {
        pcszFile: file_w.as_ptr(),
        pcszClass: std::ptr::null(),
        oaifInFlags: OAIF_ALLOW_REGISTRATION | OAIF_REGISTER_EXT | OAIF_EXEC,
    };
    let hr = unsafe { SHOpenWithDialog(std::ptr::null_mut(), &info) };
    if com_hr >= 0 {
        unsafe { CoUninitialize() };
    }
    if hr >= 0 || hr == HRESULT_CANCELLED {
        Ok(())
    } else {
        Err(format!("SHOpenWithDialog failed (0x{:08x})", hr as u32))
    }
}

/// Place `paths` onto the Windows clipboard as `CF_HDROP` + `Preferred DropEffect` (copy).
pub fn copy_files_to_clipboard(paths: &[PathBuf]) -> Result<(), String> {
    if paths.is_empty() {
        return Err("no paths provided".into());
    }
    #[cfg(windows)]
    {
        use windows_sys::Win32::Foundation::{GlobalFree, POINT};
        use windows_sys::Win32::System::DataExchange::{
            CloseClipboard, EmptyClipboard, OpenClipboard, RegisterClipboardFormatW,
            SetClipboardData,
        };
        use windows_sys::Win32::System::Memory::{
            GlobalAlloc, GlobalLock, GlobalUnlock, GMEM_MOVEABLE,
        };
        use windows_sys::Win32::System::Ole::CF_HDROP;
        use windows_sys::Win32::UI::Shell::DROPFILES;

        const DROPEFFECT_COPY: u32 = 1;
        let header = DROPFILES {
            pFiles: std::mem::size_of::<DROPFILES>() as u32,
            pt: POINT { x: 0, y: 0 },
            fNC: 0,
            fWide: 1,
        };
        let mut bytes: Vec<u8> = Vec::new();
        bytes.extend_from_slice(unsafe {
            std::slice::from_raw_parts(
                (&raw const header).cast::<u8>(),
                std::mem::size_of::<DROPFILES>(),
            )
        });
        for p in paths {
            let norm = crate::shell_open::normalize_windows_path(p);
            for unit in norm.encode_utf16().chain(std::iter::once(0u16)) {
                bytes.extend_from_slice(&unit.to_le_bytes());
            }
        }
        bytes.extend_from_slice(&[0u8, 0u8]);

        let mut opened = false;
        for _ in 0..10 {
            if unsafe { OpenClipboard(std::ptr::null_mut()) } != 0 {
                opened = true;
                break;
            }
            std::thread::sleep(std::time::Duration::from_millis(15));
        }
        if !opened {
            return Err("could not open Windows clipboard (locked by another app)".into());
        }
        struct ClipGuard;
        impl Drop for ClipGuard {
            fn drop(&mut self) {
                unsafe { CloseClipboard() };
            }
        }
        let _guard = ClipGuard;

        unsafe {
            if EmptyClipboard() == 0 {
                return Err("EmptyClipboard failed".into());
            }
            let alloc_copy = |data: &[u8]| -> Result<*mut core::ffi::c_void, String> {
                let h = GlobalAlloc(GMEM_MOVEABLE, data.len());
                if h.is_null() {
                    return Err("GlobalAlloc failed".into());
                }
                let ptr = GlobalLock(h);
                if ptr.is_null() {
                    GlobalFree(h);
                    return Err("GlobalLock failed".into());
                }
                std::ptr::copy_nonoverlapping(data.as_ptr(), ptr.cast::<u8>(), data.len());
                GlobalUnlock(h);
                Ok(h)
            };
            let h_drop = alloc_copy(&bytes)?;
            if SetClipboardData(CF_HDROP as u32, h_drop).is_null() {
                GlobalFree(h_drop);
                return Err("SetClipboardData(CF_HDROP) failed".into());
            }
            let fmt_name = to_wide("Preferred DropEffect");
            let fmt = RegisterClipboardFormatW(fmt_name.as_ptr());
            if fmt != 0 {
                if let Ok(h_eff) = alloc_copy(&DROPEFFECT_COPY.to_le_bytes()) {
                    if SetClipboardData(fmt, h_eff).is_null() {
                        GlobalFree(h_eff);
                    }
                }
            }
        }
        Ok(())
    }
    #[cfg(not(windows))]
    {
        let _ = paths;
        Err("copy_files_to_clipboard is only supported on Windows".into())
    }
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

/// Release unused process pages back to Windows' standby list (ideal when hiding to tray).
pub fn trim_working_set() {
    #[cfg(windows)]
    {
        use windows_sys::Win32::System::Memory::SetProcessWorkingSetSizeEx;
        use windows_sys::Win32::System::Threading::GetCurrentProcess;
        unsafe {
            let _ = SetProcessWorkingSetSizeEx(GetCurrentProcess(), usize::MAX, usize::MAX, 0);
        }
    }
}

/// Tracks whether the main WebView2 is currently hidden to the system tray and
/// eligible for (or already in) `ICoreWebView2_3::TrySuspend` hibernation.
static WEBVIEW_HIDDEN_FOR_TRAY: AtomicBool = AtomicBool::new(false);
static WEBVIEW_SUSPENDED: AtomicBool = AtomicBool::new(false);

/// Returns `true` if the main WebView2 is currently suspended or pending tray hibernation.
pub fn is_webview_suspended() -> bool {
    WEBVIEW_SUSPENDED.load(Ordering::Acquire) || WEBVIEW_HIDDEN_FOR_TRAY.load(Ordering::Acquire)
}

#[cfg(windows)]
mod webview2_hibernate {
    use super::{WEBVIEW_HIDDEN_FOR_TRAY, WEBVIEW_SUSPENDED};
    use core::ffi::c_void;
    use std::sync::atomic::Ordering;
    use windows_sys::core::GUID;

    const S_OK: i32 = 0;
    const E_NOINTERFACE: i32 = 0x8000_4002u32 as i32;
    const E_POINTER: i32 = 0x8000_4003u32 as i32;

    // IUnknown: {00000000-0000-0000-C000-000000000046}
    const IID_IUNKNOWN: GUID = GUID {
        data1: 0x0000_0000,
        data2: 0x0000,
        data3: 0x0000,
        data4: [0xc0, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x46],
    };

    // ICoreWebView2_3: {A0D6DF20-3B92-416D-AA0C-437A9C727857}
    const IID_ICOREWEBVIEW2_3: GUID = GUID {
        data1: 0xa0d6_df20,
        data2: 0x3b92,
        data3: 0x416d,
        data4: [0xaa, 0x0c, 0x43, 0x7a, 0x9c, 0x72, 0x78, 0x57],
    };

    // ICoreWebView2TrySuspendCompletedHandler: {00F206A7-9D17-4605-91F6-4E8E4DE192E3}
    const IID_TRY_SUSPEND_HANDLER: GUID = GUID {
        data1: 0x00f2_06a7,
        data2: 0x9d17,
        data3: 0x4605,
        data4: [0x91, 0xf6, 0x4e, 0x8e, 0x4d, 0xe1, 0x92, 0xe3],
    };

    // Binary-stable COM vtable indices for ICoreWebView2_3:
    //   IUnknown (3) + ICoreWebView2 (58) + ICoreWebView2_2 (7) = 68.
    const VTBL_QUERY_INTERFACE: usize = 0;
    const VTBL_RELEASE: usize = 2;
    const VTBL_TRY_SUSPEND: usize = 68;
    const VTBL_RESUME: usize = 69;

    type QueryInterfaceFn =
        unsafe extern "system" fn(*mut c_void, *const GUID, *mut *mut c_void) -> i32;
    type AddRefFn = unsafe extern "system" fn(*mut c_void) -> u32;
    type ReleaseFn = unsafe extern "system" fn(*mut c_void) -> u32;
    type TrySuspendFn = unsafe extern "system" fn(*mut c_void, *mut c_void) -> i32;
    type ResumeFn = unsafe extern "system" fn(*mut c_void) -> i32;
    type TrySuspendInvokeFn = unsafe extern "system" fn(*mut c_void, i32, i32) -> i32;

    #[repr(C)]
    struct TrySuspendHandlerVtbl {
        query_interface: QueryInterfaceFn,
        add_ref: AddRefFn,
        release: ReleaseFn,
        invoke: TrySuspendInvokeFn,
    }

    #[repr(C)]
    struct StaticTrySuspendHandler {
        vtbl: *const TrySuspendHandlerVtbl,
    }

    unsafe impl Sync for StaticTrySuspendHandler {}

    #[inline]
    fn guid_eq(a: &GUID, b: &GUID) -> bool {
        a.data1 == b.data1 && a.data2 == b.data2 && a.data3 == b.data3 && a.data4 == b.data4
    }

    unsafe extern "system" fn handler_qi(
        this: *mut c_void,
        riid: *const GUID,
        ppv: *mut *mut c_void,
    ) -> i32 {
        if ppv.is_null() {
            return E_POINTER;
        }
        if !riid.is_null() && (guid_eq(&*riid, &IID_IUNKNOWN) || guid_eq(&*riid, &IID_TRY_SUSPEND_HANDLER)) {
            *ppv = this;
            return S_OK;
        }
        *ppv = core::ptr::null_mut();
        E_NOINTERFACE
    }

    unsafe extern "system" fn handler_add_ref(_this: *mut c_void) -> u32 {
        1
    }

    unsafe extern "system" fn handler_release(_this: *mut c_void) -> u32 {
        1
    }

    unsafe extern "system" fn handler_invoke(
        _this: *mut c_void,
        error_code: i32,
        is_successful: i32,
    ) -> i32 {
        if error_code >= 0 && is_successful != 0 {
            if WEBVIEW_HIDDEN_FOR_TRAY.load(Ordering::Acquire) {
                WEBVIEW_SUSPENDED.store(true, Ordering::Release);
            }
        } else if error_code < 0 {
            eprintln!(
                "[WebView2] TrySuspend failed (hr=0x{:08x}, ok={})",
                error_code as u32, is_successful
            );
        }
        S_OK
    }

    static HANDLER_VTBL: TrySuspendHandlerVtbl = TrySuspendHandlerVtbl {
        query_interface: handler_qi,
        add_ref: handler_add_ref,
        release: handler_release,
        invoke: handler_invoke,
    };

    static STATIC_HANDLER: StaticTrySuspendHandler = StaticTrySuspendHandler {
        vtbl: &HANDLER_VTBL,
    };

    struct ComReleaseGuard(*mut c_void);

    impl Drop for ComReleaseGuard {
        fn drop(&mut self) {
            if !self.0.is_null() {
                unsafe {
                    let vtbl = *(self.0 as *const *const *const c_void);
                    if !vtbl.is_null() {
                        let release: ReleaseFn = core::mem::transmute(*vtbl.add(VTBL_RELEASE));
                        release(self.0);
                    }
                }
            }
        }
    }

    /// Query `ICoreWebView2_3` from a raw `ICoreWebView2` COM interface pointer.
    unsafe fn query_webview2_3(core_ptr: *mut c_void) -> Result<ComReleaseGuard, i32> {
        if core_ptr.is_null() {
            return Err(E_POINTER);
        }
        let vtbl = *(core_ptr as *const *const *const c_void);
        if vtbl.is_null() {
            return Err(E_POINTER);
        }
        let qi: QueryInterfaceFn = core::mem::transmute(*vtbl.add(VTBL_QUERY_INTERFACE));
        let mut out: *mut c_void = core::ptr::null_mut();
        let hr = qi(core_ptr, &IID_ICOREWEBVIEW2_3, &mut out);
        if hr < 0 || out.is_null() {
            Err(hr)
        } else {
            Ok(ComReleaseGuard(out))
        }
    }

    /// Invoke `ICoreWebView2_3::TrySuspend` on a `PlatformWebview` after marking
    /// the controller invisible. Safe no-op if the window was shown in the meantime.
    pub fn suspend(wv: tauri::webview::PlatformWebview) {
        if !WEBVIEW_HIDDEN_FOR_TRAY.load(Ordering::Acquire) {
            return;
        }
        let controller = wv.controller();
        if let Err(err) = unsafe { controller.SetIsVisible(false) } {
            eprintln!("[WebView2] SetIsVisible(false) failed before TrySuspend: {err}");
            return;
        }
        let core = match unsafe { controller.CoreWebView2() } {
            Ok(c) => c,
            Err(err) => {
                eprintln!("[WebView2] CoreWebView2() unavailable for TrySuspend: {err}");
                let _ = unsafe { controller.SetIsVisible(true) };
                return;
            }
        };
        if core::mem::size_of_val(&core) != core::mem::size_of::<*mut c_void>() {
            let _ = unsafe { controller.SetIsVisible(true) };
            return;
        }
        let core_ptr = unsafe { core::ptr::read((&raw const core).cast::<*mut c_void>()) };
        let wv3 = match unsafe { query_webview2_3(core_ptr) } {
            Ok(guard) => guard,
            Err(hr) => {
                eprintln!("[WebView2] ICoreWebView2_3 unavailable (hr=0x{:08x})", hr as u32);
                let _ = unsafe { controller.SetIsVisible(true) };
                return;
            }
        };
        let hr = unsafe {
            let vtbl = *(wv3.0 as *const *const *const c_void);
            let try_suspend: TrySuspendFn = core::mem::transmute(*vtbl.add(VTBL_TRY_SUSPEND));
            let handler_ptr = (&raw const STATIC_HANDLER) as *mut c_void;
            try_suspend(wv3.0, handler_ptr)
        };
        if hr < 0 {
            eprintln!("[WebView2] ICoreWebView2_3::TrySuspend call failed (hr=0x{:08x})", hr as u32);
            let _ = unsafe { controller.SetIsVisible(true) };
        }
    }

    /// Mark the WebView2 controller visible again and invoke `ICoreWebView2_3::Resume()`.
    pub fn resume(wv: tauri::webview::PlatformWebview) {
        let controller = wv.controller();
        if let Err(err) = unsafe { controller.SetIsVisible(true) } {
            eprintln!("[WebView2] SetIsVisible(true) failed during Resume: {err}");
        }
        let core = match unsafe { controller.CoreWebView2() } {
            Ok(c) => c,
            Err(err) => {
                eprintln!("[WebView2] CoreWebView2() unavailable for Resume: {err}");
                return;
            }
        };
        if core::mem::size_of_val(&core) != core::mem::size_of::<*mut c_void>() {
            return;
        }
        let core_ptr = unsafe { core::ptr::read((&raw const core).cast::<*mut c_void>()) };
        let Ok(wv3) = (unsafe { query_webview2_3(core_ptr) }) else {
            return;
        };
        let hr = unsafe {
            let vtbl = *(wv3.0 as *const *const *const c_void);
            let resume_fn: ResumeFn = core::mem::transmute(*vtbl.add(VTBL_RESUME));
            resume_fn(wv3.0)
        };
        if hr < 0 {
            eprintln!("[WebView2] ICoreWebView2_3::Resume failed (hr=0x{:08x})", hr as u32);
        }
    }
}

/// Hibernate the WebView2 renderer (`ICoreWebView2_3::TrySuspend`) when the main
/// window is hidden to the system tray. Never suspends a visible window.
pub fn suspend_webview_for_tray(window: &tauri::WebviewWindow) {
    #[cfg(windows)]
    {
        if window.is_visible().unwrap_or(true) {
            return;
        }
        if WEBVIEW_SUSPENDED.load(Ordering::Acquire) {
            return;
        }
        WEBVIEW_HIDDEN_FOR_TRAY.store(true, Ordering::Release);
        if let Err(err) = window.with_webview(webview2_hibernate::suspend) {
            WEBVIEW_HIDDEN_FOR_TRAY.store(false, Ordering::Release);
            eprintln!("[WebView2] Failed to schedule TrySuspend: {err}");
        }
    }
    #[cfg(not(windows))]
    {
        let _ = window;
    }
}

/// Immediately wake a tray-hibernated WebView2 (`SetIsVisible(true)` + `ICoreWebView2_3::Resume`)
/// before or as the main window is restored.
pub fn resume_webview_if_suspended(window: &tauri::WebviewWindow) {
    #[cfg(windows)]
    {
        let was_hibernated = WEBVIEW_HIDDEN_FOR_TRAY.swap(false, Ordering::AcqRel)
            | WEBVIEW_SUSPENDED.swap(false, Ordering::AcqRel);
        if !was_hibernated {
            return;
        }
        if let Err(err) = window.with_webview(webview2_hibernate::resume) {
            eprintln!("[WebView2] Failed to schedule Resume: {err}");
        }
    }
    #[cfg(not(windows))]
    {
        let _ = window;
    }
}

/// Keeps the system awake (allowing display dimming) while downloads are active
/// using a dedicated holder thread that owns `SetThreadExecutionState`.
#[derive(Default)]
pub struct KeepAwakeController {
    holder: Mutex<Option<Sender<()>>>,
}

impl KeepAwakeController {
    pub fn set_active(&self, active: bool) -> bool {
        let Ok(mut guard) = self.holder.lock() else {
            return false;
        };
        match (active, guard.is_some()) {
            (true, false) => {
                let (tx, rx) = mpsc::channel::<()>();
                let spawned = std::thread::Builder::new()
                    .name("mossdl-keep-awake".into())
                    .spawn(move || {
                        #[cfg(windows)]
                        {
                            use windows_sys::Win32::System::Power::{
                                SetThreadExecutionState, ES_CONTINUOUS, ES_SYSTEM_REQUIRED,
                            };
                            unsafe {
                                SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED);
                            }
                            let _ = rx.recv();
                            unsafe {
                                SetThreadExecutionState(ES_CONTINUOUS);
                            }
                        }
                        #[cfg(not(windows))]
                        {
                            let _ = rx.recv();
                        }
                    });
                if spawned.is_ok() {
                    *guard = Some(tx);
                }
            }
            (false, true) => {
                *guard = None;
            }
            _ => {}
        }
        guard.is_some()
    }

    #[cfg(test)]
    pub fn is_active(&self) -> bool {
        self.holder.lock().map(|g| g.is_some()).unwrap_or(false)
    }
}

/// Query Windows Restart Manager (in a bounded-timeout thread with per-resource fallback)
/// for processes holding `path` open.
pub fn who_locks_path(path: &Path, timeout_ms: u64) -> Vec<LockHolder> {
    #[cfg(windows)]
    {
        let owned = path.to_path_buf();
        let limit = std::time::Duration::from_millis(timeout_ms.clamp(100, 15_000));
        let (tx, rx) = mpsc::channel();
        if std::thread::Builder::new()
            .name("mossdl-rm-lockers".into())
            .spawn(move || {
                let _ = tx.send(query_restart_manager(&owned, limit));
            })
            .is_err()
        {
            return Vec::new();
        }
        rx.recv_timeout(limit).unwrap_or_default()
    }
    #[cfg(not(windows))]
    {
        let _ = (path, timeout_ms);
        Vec::new()
    }
}

#[cfg(windows)]
fn query_restart_manager(path: &Path, limit: std::time::Duration) -> Vec<LockHolder> {
    let files = collect_rm_files(path, 256);
    if files.is_empty() {
        return Vec::new();
    }
    if let Ok(found) = rm_session_query(&files) {
        return found;
    }
    if files.len() <= 1 {
        return Vec::new();
    }
    let deadline = std::time::Instant::now() + limit;
    let mut merged: Vec<LockHolder> = Vec::new();
    for file in files.iter().take(32) {
        if std::time::Instant::now() >= deadline {
            break;
        }
        if let Ok(found) = rm_session_query(std::slice::from_ref(file)) {
            for h in found {
                if !merged.iter().any(|m| m.pid == h.pid) {
                    merged.push(h);
                }
            }
        }
    }
    merged
}

#[cfg(windows)]
fn collect_rm_files(path: &Path, max_files: usize) -> Vec<PathBuf> {
    if !path.is_dir() {
        return vec![path.to_path_buf()];
    }
    let mut out = Vec::new();
    let mut stack = vec![(path.to_path_buf(), 0usize)];
    while let Some((dir, depth)) = stack.pop() {
        let Ok(entries) = std::fs::read_dir(dir) else { continue };
        for entry in entries.flatten() {
            if out.len() >= max_files {
                return out;
            }
            let Ok(ft) = entry.file_type() else { continue };
            if ft.is_symlink() {
                continue;
            }
            if ft.is_dir() {
                if depth < 3 {
                    stack.push((entry.path(), depth + 1));
                }
            } else {
                out.push(entry.path());
            }
        }
    }
    out
}

#[cfg(windows)]
fn rm_session_query(files: &[PathBuf]) -> Result<Vec<LockHolder>, u32> {
    use windows_sys::Win32::Foundation::{ERROR_MORE_DATA, ERROR_SUCCESS};
    use windows_sys::Win32::System::RestartManager::{
        RmEndSession, RmGetList, RmRegisterResources, RmStartSession, CCH_RM_SESSION_KEY,
        RM_PROCESS_INFO,
    };
    let mut session = 0u32;
    let mut key = [0u16; CCH_RM_SESSION_KEY as usize + 1];
    let rc = unsafe { RmStartSession(&mut session, 0, key.as_mut_ptr()) };
    if rc != ERROR_SUCCESS {
        return Err(rc);
    }
    struct RmGuard(u32);
    impl Drop for RmGuard {
        fn drop(&mut self) {
            unsafe { RmEndSession(self.0) };
        }
    }
    let _guard = RmGuard(session);

    let wides: Vec<Vec<u16>> = files.iter().map(to_wide).collect();
    let ptrs: Vec<*const u16> = wides.iter().map(|w| w.as_ptr()).collect();
    for chunk in ptrs.chunks(128) {
        let rc = unsafe {
            RmRegisterResources(
                session,
                chunk.len() as u32,
                chunk.as_ptr(),
                0,
                std::ptr::null(),
                0,
                std::ptr::null(),
            )
        };
        if rc != ERROR_SUCCESS {
            return Err(rc);
        }
    }

    let mut buf: Vec<RM_PROCESS_INFO> = Vec::new();
    for _ in 0..4 {
        let mut needed = 0u32;
        let mut count = buf.len() as u32;
        let mut reasons = 0u32;
        let ptr = if buf.is_empty() {
            std::ptr::null_mut()
        } else {
            buf.as_mut_ptr()
        };
        let rc = unsafe { RmGetList(session, &mut needed, &mut count, ptr, &mut reasons) };
        if rc == ERROR_SUCCESS {
            buf.truncate(count as usize);
            let mut holders: Vec<LockHolder> = Vec::new();
            for info in &buf {
                let pid = info.Process.dwProcessId;
                if !holders.iter().any(|h| h.pid == pid) {
                    holders.push(LockHolder {
                        pid,
                        app_name: from_wide(&info.strAppName),
                        service_name: from_wide(&info.strServiceShortName),
                    });
                }
            }
            return Ok(holders);
        }
        if rc != ERROR_MORE_DATA {
            return Err(rc);
        }
        buf = vec![unsafe { std::mem::zeroed() }; needed as usize + 4];
    }
    Err(ERROR_MORE_DATA)
}

/// Play a Windows system sound alias asynchronously without blocking the UI.
pub fn play_notification_sound(kind: &str) {
    #[cfg(windows)]
    {
        use windows_sys::Win32::Media::Audio::{
            PlaySoundW, SND_ALIAS, SND_ASYNC, SND_NODEFAULT,
        };
        let alias = match kind.trim().to_ascii_lowercase().as_str() {
            "error" | "failed" | "critical" => "SystemHand",
            _ => "Notification.Default",
        };
        let w = to_wide(alias);
        unsafe {
            let _ = PlaySoundW(
                w.as_ptr(),
                std::ptr::null_mut(),
                SND_ALIAS | SND_ASYNC | SND_NODEFAULT,
            );
        }
    }
    #[cfg(not(windows))]
    {
        let _ = kind;
    }
}

/// Update the native OS taskbar progress bar on `window`.
pub fn set_taskbar_progress(
    window: &tauri::WebviewWindow,
    state: &str,
    completed: u64,
    total: u64,
) -> Result<(), String> {
    use tauri::window::{ProgressBarState, ProgressBarStatus};
    let pct = if total > 0 {
        Some(((completed.min(total) * 100) / total).min(100))
    } else {
        Some(0)
    };
    let pb = match state.trim().to_ascii_lowercase().as_str() {
        "none" | "clear" | "" => ProgressBarState {
            status: Some(ProgressBarStatus::None),
            progress: None,
        },
        "indeterminate" => ProgressBarState {
            status: Some(ProgressBarStatus::Indeterminate),
            progress: None,
        },
        "paused" => ProgressBarState {
            status: Some(ProgressBarStatus::Paused),
            progress: pct,
        },
        "error" => ProgressBarState {
            status: Some(ProgressBarStatus::Error),
            progress: pct,
        },
        _ => ProgressBarState {
            status: Some(ProgressBarStatus::Normal),
            progress: pct,
        },
    };
    window.set_progress_bar(pb).map_err(|e| e.to_string())
}

#[cfg(windows)]
fn to_wide(s: impl AsRef<std::ffi::OsStr>) -> Vec<u16> {
    use std::os::windows::ffi::OsStrExt;
    s.as_ref().encode_wide().chain(std::iter::once(0)).collect()
}

#[cfg(windows)]
fn from_wide(buf: &[u16]) -> String {
    let len = buf.iter().position(|&c| c == 0).unwrap_or(buf.len());
    String::from_utf16_lossy(&buf[..len])
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn keep_awake_controller_toggles_cleanly() {
        let ctrl = KeepAwakeController::default();
        assert!(!ctrl.is_active());
        assert!(ctrl.set_active(true));
        assert!(ctrl.is_active());
        assert!(!ctrl.set_active(false));
        assert!(!ctrl.is_active());
    }

    #[cfg(windows)]
    #[test]
    fn who_locks_path_identifies_current_process() {
        use std::io::Write;
        let dir = std::env::temp_dir().join(format!("mossdl_rm_test_{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        let file_path = dir.join("locked.bin");
        let mut file = std::fs::File::create(&file_path).unwrap();
        file.write_all(b"lock-probe").unwrap();

        let holders = who_locks_path(&file_path, 5000);
        assert!(
            holders.iter().any(|h| h.pid == std::process::id()),
            "expected current pid {} in Restart Manager holders, got {holders:?}",
            std::process::id()
        );

        drop(file);
        let after = who_locks_path(&file_path, 5000);
        assert!(
            !after.iter().any(|h| h.pid == std::process::id()),
            "expected lock released after drop, got {after:?}"
        );
        let _ = std::fs::remove_dir_all(&dir);
    }
}
