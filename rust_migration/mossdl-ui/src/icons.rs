//! The app's line icons, drawn from the same paths as `src/figma/icons.tsx`, plus the logo and
//! provider pictures. `ic::PAUSE` names an icon, so a misspelt one does not compile.

use std::borrow::Cow;

use gpui_kit::*;

#[derive(rust_embed::RustEmbed)]
#[folder = "../../src/figma/assets"]
#[include = "providers/*.png"]
#[include = "vpn/*.png"]
struct Pictures;

const LOGO: &[u8] = include_bytes!("../../../src-tauri/icons/64x64.png");

macro_rules! icons {
    ($($name:ident = $path:literal;)*) => {
        /// Asset paths, for `icon()` and for components that take a path.
        pub mod ic {
            $(pub const $name: &str = concat!("moss/", stringify!($name), ".svg");)*
        }
        const PATHS: &[(&str, &str)] = &[$((ic::$name, $path)),*];
    };
}

icons! {
    DOWNLOAD = "M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4M7 10l5 5 5-5M12 15V3";
    HISTORY = "M3 12a9 9 0 1 0 9-9 9.75 9.75 0 0 0-6.74 2.74L3 8M3 3v5h5M12 7v5l4 2";
    SETTINGS = "M12 15a3 3 0 1 0 0-6 3 3 0 0 0 0 6zM19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 0 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 0 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 0 1-2.83-2.83l.06-.06A1.65 1.65 0 0 0 4.68 15a1.65 1.65 0 0 0-1.51-1H3a2 2 0 0 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 0 1 2.83-2.83l.06.06A1.65 1.65 0 0 0 9 4.68a1.65 1.65 0 0 0 1-1.51V3a2 2 0 0 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 0 1 2.83 2.83l-.06.06A1.65 1.65 0 0 0 19.4 9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 0 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z";
    PLUS = "M12 5v14M5 12h14";
    PAUSE = "M10 4H6v16h4V4zM18 4h-4v16h4V4z";
    PLAY = "M5 3l14 9-14 9V3z";
    TRASH = "M3 6h18M19 6l-1 14H6L5 6M10 6V4h4v2";
    FOLDER = "M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z";
    COPY = "M8 4v12a2 2 0 0 0 2 2h8a2 2 0 0 0 2-2V7.242a2 2 0 0 0-.602-1.43L16.083 2.57A2 2 0 0 0 14.685 2H10a2 2 0 0 0-2 2z M16 18v2a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V9a2 2 0 0 1 2-2h2";
    LINK = "M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71";
    SEARCH = "M21 21l-4.35-4.35M17 11A6 6 0 1 1 5 11a6 6 0 0 1 12 0z";
    MINIMIZE = "M5 12h14";
    MAXIMIZE = "M5 5h14v14H5z";
    RESTORE = "M4 8h12v12H4zM8 8V4h12v12h-4";
    CLOSE = "M18 6L6 18M6 6l12 12";
    NETWORK = "M6 9l6-6 6 6M6 15l6 6 6-6";
    BELL = "M18 8A6 6 0 0 0 6 8c0 7-3 9-3 9h18s-3-2-3-9M13.73 21a2 2 0 0 1-3.46 0";
    EYE = "M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8zM12 9a3 3 0 1 0 0 6 3 3 0 0 0 0-6z";
    GLOBE = "M12 2a10 10 0 1 0 0 20A10 10 0 0 0 12 2zM2 12h20M12 2a15.3 15.3 0 0 1 4 10 15.3 15.3 0 0 1-4 10 15.3 15.3 0 0 1-4-10A15.3 15.3 0 0 1 12 2z";
    CHECK = "M20 6L9 17l-5-5";
    CHEVRON_DOWN = "M6 9l6 6 6-6";
    CHEVRON_RIGHT = "M9 18l6-6-6-6";
    SHIELD = "M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z";
    ALERT_TRIANGLE = "M10.29 3.86L1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0zM12 9v4M12 17h.01";
    WIFI = "M5 12.55a11 11 0 0 1 14.08 0M1.42 9a16 16 0 0 1 21.16 0M8.53 16.11a6 6 0 0 1 6.95 0M12 20h.01";
    WIFI_OFF = "M1 1l22 22M16.72 11.06A10.94 10.94 0 0 1 19 12.55M5 12.55a10.94 10.94 0 0 1 5.17-2.39M10.71 5.05A16 16 0 0 1 22.56 9M1.42 9a15.91 15.91 0 0 1 4.7-2.88M8.53 16.11a6 6 0 0 1 6.95 0M12 20h.01";
    MAP_PIN = "M21 10c0 7-9 13-9 13s-9-6-9-13a9 9 0 0 1 18 0zM12 7a3 3 0 1 0 0 6 3 3 0 0 0 0-6z";
    ZAP = "M13 2L3 14h9l-1 8 10-12h-9l1-8z";
    REFRESH_CW = "M23 4v6h-6M1 20v-6h6M3.51 9a9 9 0 0 1 14.85-3.36L23 10M1 14l4.64 4.36A9 9 0 0 0 20.49 15";
    TERMINAL = "M4 17l6-6-6-6M12 19h8";
    CLIPBOARD_LIST = "M16 4h2a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2h2M9 12h6M9 16h6M9 8h6M13 2H11a1 1 0 0 0-1 1v2a1 1 0 0 0 1 1h2a1 1 0 0 0 1-1V3a1 1 0 0 0-1-1z";
    FILE_DOWN = "M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8zM14 2v6h6M12 18v-6M9 15l3 3 3-3";
    LAYERS = "M12 2L2 7l10 5 10-5-10-5zM2 17l10 5 10-5M2 12l10 5 10-5";
    KEY = "M21 2l-2 2m-7.61 7.61a5.5 5.5 0 1 1-7.778 7.778 5.5 5.5 0 0 1 7.777-7.777zm0 0L15.5 7.5m0 0l3 3L22 7l-3-3m-3.5 3.5L19 4";
    CHECK_SQUARE = "M9 11l3 3L22 4M21 12v7a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11";
    EXTERNAL_LINK = "M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6M15 3h6v6M10 14L21 3";
    INFO = "M12 22a10 10 0 1 0 0-20 10 10 0 0 0 0 20zM12 8h.01M11 12h1v4h1";
    CPU = "M18 4H6a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V6a2 2 0 0 0-2-2zM9 9h6v6H9zM9 1v3M15 1v3M9 20v3M15 20v3M20 9h3M20 14h3M1 9h3M1 14h3";
    USER_CHECK = "M16 21v-2a4 4 0 0 0-4-4H5a4 4 0 0 0-4 4v2M8.5 11a4 4 0 1 0 0-8 4 4 0 0 0 0 8zM17 11l2 2 4-4";
    GRABBER = "M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71";
    PLAY_ALL = "M5 3l14 9-14 9V3z";
    PAUSE_ALL = "M10 4H6v16h4V4zM18 4h-4v16h4V4z";
    STOP_ALL = "M7 3h10l4 4v10l-4 4H7l-4-4V7l4-4zM9 9l6 6M15 9l-6 6";
    CLEAR_DONE = "M3.5 7h11M3.5 12h7.5M3.5 17h5M14.5 16l2.5 2.5 5-5.5";
    CAPTCHAS = "M9 11.5l3 3L21.5 5M20 12.5V18a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2h9.5";
    ROUTES = "M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10zM12 8a2 2 0 1 0 0 4 2 2 0 0 0 0-4zM9 16a3 3 0 0 1 6 0";
    PENCIL = "M11 4H4a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-7M18.5 2.5a2.121 2.121 0 0 1 3 3L12 15l-4 1 1-4 9.5-9.5z";
    DEDUPE = "M8 3H5a2 2 0 0 0-2 2v3M21 8V5a2 2 0 0 0-2-2h-3M3 16v3a2 2 0 0 0 2 2h3M16 21h3a2 2 0 0 0 2-2v-3M9 12h6M12 9v6";
    SPARKLES = "M12 3l1.912 5.885L20 10.8l-5.088 3.915L16.824 21 12 17.185 7.176 21l1.912-6.285L4 10.8l6.088-1.915L12 3z";
    PALETTE = "M12 2C6.49 2 2 6.49 2 12a9.98 9.98 0 0 0 10 10c1.38 0 2.5-1.12 2.5-2.5 0-.61-.23-1.21-.64-1.67-.4-.45-.66-1.02-.66-1.63 0-1.38 1.12-2.5 2.5-2.5H17c2.76 0 5-2.24 5-5 0-4.97-4.48-9-10-9zM6.5 11.5a1.5 1.5 0 1 1 0-3 1.5 1.5 0 0 1 0 3zm3-4a1.5 1.5 0 1 1 0-3 1.5 1.5 0 0 1 0 3zm5 0a1.5 1.5 0 1 1 0-3 1.5 1.5 0 0 1 0 3zm3 4a1.5 1.5 0 1 1 0-3 1.5 1.5 0 0 1 0 3z";
    CURSOR = "M4 4l7 17 2.5-7.5L21 11z";
    STEP = "M5 12h14M13 6l6 6-6 6";
    STAR = "M12 2l3.09 6.26L22 9.27l-5 4.87 1.18 6.88L12 17.77l-6.18 3.25L7 14.14 2 9.27l6.91-1.01z";
    SWAP = "M16 3l4 4-4 4M20 7H4M8 21l-4-4 4-4M4 17h16";
    POWER = "M18.36 6.64a9 9 0 1 1-12.73 0M12 2v10";
    GAUGE = "M12 14l4-4M3.34 19a10 10 0 1 1 17.32 0";
    UPLOAD = "M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4M17 8l-5-5-5 5M12 3v12";
    BAN = "M12 22a10 10 0 1 0 0-20 10 10 0 0 0 0 20zM4.93 4.93l14.14 14.14";
    EYE_OFF = "M17.94 17.94A10.07 10.07 0 0 1 12 20c-7 0-11-8-11-8a18.45 18.45 0 0 1 5.06-5.94M9.9 4.24A9.12 9.12 0 0 1 12 4c7 0 11 8 11 8a18.5 18.5 0 0 1-2.16 3.19M1 1l22 22";
    EXPAND = "M15 3h6v6M9 21H3v-6M21 3l-7 7M3 21l7-7";
    COLLAPSE = "M4 14h6v6M20 10h-6V4M14 10l7-7M3 21l7-7";
    SLIDERS = "M4 21v-7M4 10V3M12 21v-9M12 8V3M20 21v-5M20 12V3M1 14h6M9 8h6M17 16h6";
    DOTS = "M12 13a1 1 0 1 0 0-2 1 1 0 0 0 0 2zM19 13a1 1 0 1 0 0-2 1 1 0 0 0 0 2zM5 13a1 1 0 1 0 0-2 1 1 0 0 0 0 2z";
    BOOK = "M2 3h6a4 4 0 0 1 4 4v14a3 3 0 0 0-3-3H2zM22 3h-6a4 4 0 0 0-4 4v14a3 3 0 0 1 3-3h7z";
    KIND_VIDEO = "M23 7l-7 5 7 5V7zM1 5h15v14H1z";
    KIND_AUDIO = "M9 18V5l12-2v13M9 18a3 3 0 1 1-6 0 3 3 0 0 1 6 0zM21 16a3 3 0 1 1-6 0 3 3 0 0 1 6 0z";
    KIND_IMAGE = "M3 3h18v18H3zM8.5 10a1.5 1.5 0 1 0 0-3 1.5 1.5 0 0 0 0 3zM21 15l-5-5L5 21";
    KIND_ARCHIVE = "M21 8v13H3V8M1 3h22v5H1zM10 12h4";
    KIND_DOCUMENT = "M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8zM14 2v6h6M16 13H8M16 17H8";
    KIND_BOOK = "M4 19.5A2.5 2.5 0 0 1 6.5 17H20V2H6.5A2.5 2.5 0 0 0 4 4.5v15zM4 19.5A2.5 2.5 0 0 0 6.5 22H20v-5";
    KIND_DISC = "M12 22a10 10 0 1 0 0-20 10 10 0 0 0 0 20zM12 15a3 3 0 1 0 0-6 3 3 0 0 0 0 6z";
    KIND_PROGRAM = "M4 17l6-6-6-6M12 19h8";
    KIND_CODE = "M16 18l6-6-6-6M8 6l-6 6 6 6";
    KIND_SUBTITLE = "M3 5h18v14H3zM7 15h4M13 15h4M7 11h10";
    KIND_FONT = "M4 7V4h16v3M9 20h6M12 4v16";
    KIND_CUBE = "M21 16V8l-9-5-9 5v8l9 5 9-5zM3.3 7L12 12l8.7-5M12 22V12";
    KIND_MAGNET = "M6 15a6 6 0 0 0 12 0V3h-4v12a2 2 0 0 1-4 0V3H6zM6 7h4M14 7h4";
    KIND_HASH = "M4 9h16M4 15h16M10 3L8 21M16 3l-2 18";
    KIND_FILE = "M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8zM14 2v6h6";
}

/// Icons that `gpui-component` controls (like `Input::cleanable`) ask for by path.
const COMPONENT_ICONS: &[(&str, &str)] = &[
    ("icons/close.svg", ic::CLOSE),
    ("icons/eye.svg", ic::EYE),
    ("icons/eye-off.svg", ic::EYE_OFF),
    ("icons/chevron-down.svg", ic::CHEVRON_DOWN),
    ("icons/chevron-right.svg", ic::CHEVRON_RIGHT),
    ("icons/plus.svg", ic::PLUS),
    ("icons/minus.svg", ic::MINIMIZE),
    ("icons/search.svg", ic::SEARCH),
    ("icons/check.svg", ic::CHECK),
    ("icons/copy.svg", ic::COPY),
    ("icons/file.svg", ic::KIND_FILE),
];

/// MossDL's icons and provider pictures (no 1,839-icon `gpui-kit-assets` bundle).
pub struct Assets;

impl Assets {
    fn svg_for(path: &str) -> Option<Cow<'static, [u8]>> {
        let mapped = COMPONENT_ICONS.iter().find(|(k, _)| *k == path).map_or(path, |(_, v)| *v);
        let d = if mapped == "icons/chevron-left.svg" {
            "M15 18l-6-6 6-6"
        } else {
            PATHS.iter().find(|(name, _)| *name == mapped)?.1
        };
        let svg = format!(
            r#"<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="black" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="{d}"/></svg>"#
        );
        Some(Cow::Owned(svg.into_bytes()))
    }
}

impl AssetSource for Assets {
    fn load(&self, path: &str) -> Result<Option<Cow<'static, [u8]>>> {
        if let Some(svg) = Self::svg_for(path) {
            return Ok(Some(svg));
        }
        if path == "moss/logo.png" {
            return Ok(Some(Cow::Borrowed(LOGO)));
        }
        if let Some(name) = path.strip_prefix("moss/") {
            return Ok(Pictures::get(name).map(|file| file.data));
        }
        Ok(None)
    }

    fn list(&self, path: &str) -> Result<Vec<SharedString>> {
        let mut out: Vec<SharedString> = PATHS
            .iter()
            .map(|(p, _)| *p)
            .chain(COMPONENT_ICONS.iter().map(|(p, _)| *p))
            .filter(|p| p.starts_with(path))
            .map(SharedString::from)
            .collect();
        for file in Pictures::iter() {
            let full = format!("moss/{file}");
            if full.starts_with(path) {
                out.push(full.into());
            }
        }
        Ok(out)
    }
}

/// A line icon. `size` is in CSS pixels at 100% zoom, as in the design files.
pub fn icon(path: &'static str, size: f32, color: impl Into<Hsla>) -> Svg {
    svg().path(path).size(rems(size / 16.0)).flex_none().text_color(color)
}

pub fn logo(size: f32) -> Img {
    img("moss/logo.png").size(rems(size / 16.0)).flex_none()
}

/// The picture shipped for a download site or VPN, if there is one.
pub fn picture(folder: &str, id: &str) -> Option<Img> {
    let name = format!("{folder}/{}.png", id.trim().to_lowercase());
    Pictures::get(&name)?;
    Some(img(SharedString::from(format!("moss/{name}"))).flex_none())
}

#[cfg(test)]
mod tests {
    use super::{picture, Assets, PATHS};
    use gpui_kit::AssetSource as _;

    #[test]
    fn every_icon_and_picture_loads() {
        for (path, _) in PATHS {
            assert!(Assets.load(path).unwrap().is_some(), "{path}");
        }
        assert!(Assets.load("moss/logo.png").unwrap().is_some());
        for name in [
            gpui_kit::component::IconName::Close,
            gpui_kit::component::IconName::Eye,
            gpui_kit::component::IconName::EyeOff,
            gpui_kit::component::IconName::ChevronDown,
            gpui_kit::component::IconName::ChevronRight,
        ] {
            let path = gpui_kit::component::IconNamed::path(name);
            assert!(Assets.load(path.as_ref()).unwrap().is_some(), "{path}");
        }
        assert!(picture("vpn", "mullvad").is_some());
        assert!(picture("vpn", "no-such-provider").is_none());
    }
}
