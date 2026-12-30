//! Progress on the program's taskbar button.

#[derive(Clone, Copy, Debug, Default, PartialEq)]
pub enum TaskbarProgress {
    #[default]
    None,
    /// Something runs, but its size is not known.
    Busy,
    Percent(u8),
}

/// Call on the window's own thread. Says why when Windows refuses.
#[cfg(windows)]
pub fn set_taskbar_progress(hwnd: isize, progress: TaskbarProgress) -> Result<(), String> {
    use std::ffi::c_void;
    use windows_sys::core::{GUID, HRESULT};
    use windows_sys::Win32::System::Com::{CoCreateInstance, CLSCTX_INPROC_SERVER};
    use windows_sys::Win32::UI::Shell::{TaskbarList, TBPF_INDETERMINATE, TBPF_NOPROGRESS, TBPF_NORMAL};

    const ITASKBAR_LIST3: GUID = GUID::from_u128(0xea1afb91_9e28_4b86_90e9_9e9f8a5eefaf);

    /// The start of `ITaskbarList3`'s method table; `windows-sys` has none.
    #[repr(C)]
    struct Methods {
        query_interface: usize,
        add_ref: usize,
        release: unsafe extern "system" fn(*mut c_void) -> u32,
        hr_init: unsafe extern "system" fn(*mut c_void) -> HRESULT,
        tabs: [usize; 5],
        set_value: unsafe extern "system" fn(*mut c_void, isize, u64, u64) -> HRESULT,
        set_state: unsafe extern "system" fn(*mut c_void, isize, i32) -> HRESULT,
    }

    let ok = |what: &str, result: HRESULT| if result < 0 { Err(format!("{what}: {result:#x}")) } else { Ok(()) };
    let mut list: *mut c_void = std::ptr::null_mut();
    // SAFETY: a successful call gives an ITaskbarList3, whose memory starts with a pointer to its methods.
    // It is used on this thread only and released once at the end.
    unsafe {
        ok("taskbar", CoCreateInstance(&TaskbarList, std::ptr::null_mut(), CLSCTX_INPROC_SERVER, &ITASKBAR_LIST3, &mut list))?;
        let methods = &**list.cast::<*const Methods>();
        let done = ok("taskbar start", (methods.hr_init)(list)).and_then(|()| match progress {
            TaskbarProgress::None => ok("taskbar state", (methods.set_state)(list, hwnd, TBPF_NOPROGRESS)),
            TaskbarProgress::Busy => ok("taskbar state", (methods.set_state)(list, hwnd, TBPF_INDETERMINATE)),
            TaskbarProgress::Percent(percent) => ok("taskbar state", (methods.set_state)(list, hwnd, TBPF_NORMAL))
                .and_then(|()| ok("taskbar value", (methods.set_value)(list, hwnd, u64::from(percent.min(100)), 100))),
        });
        (methods.release)(list);
        done
    }
}

#[cfg(not(windows))]
pub fn set_taskbar_progress(_hwnd: isize, _progress: TaskbarProgress) -> Result<(), String> {
    Ok(())
}
