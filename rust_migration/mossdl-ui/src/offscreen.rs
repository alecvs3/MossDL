//! Windows of the automated checks (`--offscreen`): they must never cover what the person in front is doing.

use gpui_kit::*;

use crate::window_material::native_handle;

/// On Windows such a window starts hidden, and [`place_out_of_sight`] shows it where no monitor is.
/// GPUI alone cannot: it moves a window that is on no monitor to the middle of the screen.
pub const fn starts_shown(offscreen: bool) -> bool {
    !(offscreen && cfg!(windows))
}

/// Call while the window is being built.
pub fn place_out_of_sight(wanted: Size<Pixels>, window: &Window, cx: &App) {
    let Some(hwnd) = native_handle(window) else { return };
    let scale = window.scale_factor();
    let inside = ((f32::from(wanted.width) * scale) as i32, (f32::from(wanted.height) * scale) as i32);
    // Later, because Windows calls back into the window while it is being shown.
    cx.spawn(async move |_| mossdl_platform_shell::win_offscreen::show_out_of_sight(hwnd, inside)).detach();
}
