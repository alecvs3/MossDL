//! Focus-aware Quiet Mode detection (defers unsolicited popups while gaming or presenting).
//!
//! Uses Windows `SHQueryUserNotificationState` (`QUNS_BUSY`, `QUNS_RUNNING_D3D_FULL_SCREEN`,
//! `QUNS_PRESENTATION_MODE`, `QUNS_NOT_PRESENT`). Non-Windows platforms return `false`
//! cleanly until a desktop-portal check is added.

/// Returns `true` when the user is in fullscreen D3D, presentation mode, busy,
/// or away/locked so unsolicited popups (completion, update, archive prompts)
/// should queue until return.
#[allow(dead_code)]
pub fn is_quiet_mode_active() -> bool {
    #[cfg(windows)]
    {
        use windows_sys::Win32::UI::Shell::{
            SHQueryUserNotificationState, QUNS_BUSY, QUNS_NOT_PRESENT, QUNS_PRESENTATION_MODE,
            QUNS_RUNNING_D3D_FULL_SCREEN,
        };
        let mut state = 0i32;
        let hr = unsafe { SHQueryUserNotificationState(&mut state) };
        if hr != 0 {
            return false;
        }
        matches!(
            state,
            QUNS_NOT_PRESENT | QUNS_BUSY | QUNS_RUNNING_D3D_FULL_SCREEN | QUNS_PRESENTATION_MODE
        )
    }
    #[cfg(not(windows))]
    {
        false
    }
}
