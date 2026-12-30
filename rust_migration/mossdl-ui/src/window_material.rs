//! Mica or Acrylic behind the window, as chosen by the "acrylic" setting, in the light or dark of MossDL's theme.

use gpui_kit::*;
use mossdl_platform_shell::win_dwm::{set_system_backdrop, supports_win11_backdrop};
use mossdl_ui_model::settings::SettingsState;

#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Material {
    kind: &'static str,
    dark: bool,
}

pub fn wanted_material(settings: &SettingsState, dark: bool) -> Material {
    let kind = if !supports_win11_backdrop() {
        "none"
    } else if settings.get_bool("appearance", "acrylic") == Some(true) {
        "acrylic"
    } else {
        "mica"
    };
    Material { kind, dark }
}

/// Returns whether the page may be see-through now.
pub fn apply_material(material: Material, window: &mut Window) -> bool {
    let glass = material.kind != "none";
    // This makes GPUI draw see-through. Its own "Blurred" is the Windows 10 blur, so Acrylic is set below instead.
    window.set_background_appearance(if glass { WindowBackgroundAppearance::MicaBackdrop } else { WindowBackgroundAppearance::Opaque });
    // GPUI tints the material by the theme of Windows; this uses ours.
    if let Some(hwnd) = native_handle(window) {
        let applied = set_system_backdrop(hwnd, material.kind, material.dark);
        if applied != material.kind {
            eprintln!("[mossdl-ui] Windows refused the {} background and gave {applied}", material.kind);
            return false;
        }
    }
    glass
}

/// `None` where there is no Win32 window, as in tests and on other systems.
pub fn native_handle(window: &Window) -> Option<isize> {
    use raw_window_handle::{HasWindowHandle, RawWindowHandle};
    match HasWindowHandle::window_handle(window).ok()?.as_raw() {
        RawWindowHandle::Win32(handle) => Some(handle.hwnd.get()),
        _ => None,
    }
}

#[cfg(test)]
mod tests {
    use super::{supports_win11_backdrop, wanted_material, SettingsState};

    #[gpui_kit::test]
    fn nothing_solid_lies_between_the_page_and_the_material(cx: &mut gpui_kit::TestAppContext) {
        use gpui_kit::component::Theme;
        cx.update(|cx| {
            gpui_kit::init(cx);
            for theme in ["midnight", "daylight"] {
                crate::theme::sync_gpui_theme(theme, None, 100, None, cx);
                // The kit's Root paints this over the whole window.
                assert_eq!(Theme::global(cx).tokens.background, gpui_kit::transparent_black().into(), "{theme}");
                let glass = crate::theme::UiPalette::for_theme(theme).with_glass(true);
                assert!([glass.bg_base, glass.bg_titlebar, glass.bg_toolbar, glass.bg_sidebar].iter().all(|c| c.a < 0.8), "{theme}");
            }
        });
    }

    #[test]
    fn the_material_follows_the_setting_and_our_theme() {
        let mut settings = SettingsState::default();
        let mica = wanted_material(&settings, true);
        assert_ne!(mica, wanted_material(&settings, false), "a theme change must reach Windows");
        settings.set("appearance", "acrylic", true.into()).unwrap();
        assert_eq!(mica != wanted_material(&settings, true), supports_win11_backdrop());
    }
}
