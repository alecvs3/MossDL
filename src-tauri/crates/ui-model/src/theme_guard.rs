//! Compile-time / unit-tested WCAG 2.1 contrast guardrail for MossDL themes.
//!
//! Prevents regressions like the v0.4.0 Daylight Tour white-on-white card by
//! asserting every foreground/background surface pair achieves >= 4.5:1 AA.

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Rgb(pub u8, pub u8, pub u8);

#[derive(Debug, Clone, Copy)]
pub struct ThemePalette {
    pub name: &'static str,
    pub bg_base: Rgb,
    pub bg_surface: Rgb,
    pub bg_modal: Rgb,
    pub bg_tour_card: Rgb,
    pub fg_primary: Rgb,
    pub fg_secondary: Rgb,
    pub fg_accent_on_surface: Rgb,
}

pub const MIDNIGHT_DARK: ThemePalette = ThemePalette {
    name: "midnight",
    bg_base: Rgb(13, 17, 23),
    bg_surface: Rgb(22, 27, 34),
    bg_modal: Rgb(24, 30, 39),
    bg_tour_card: Rgb(24, 30, 39),
    fg_primary: Rgb(238, 242, 248),
    fg_secondary: Rgb(168, 179, 195),
    fg_accent_on_surface: Rgb(125, 184, 255),
};

pub const DAYLIGHT_LIGHT: ThemePalette = ThemePalette {
    name: "daylight",
    bg_base: Rgb(246, 248, 251),
    bg_surface: Rgb(255, 255, 255),
    bg_modal: Rgb(255, 255, 255),
    bg_tour_card: Rgb(255, 255, 255),
    fg_primary: Rgb(17, 24, 39),
    fg_secondary: Rgb(71, 85, 105),
    fg_accent_on_surface: Rgb(29, 78, 216),
};

pub const ALL_THEMES: &[ThemePalette] = &[MIDNIGHT_DARK, DAYLIGHT_LIGHT];

pub fn relative_luminance(c: Rgb) -> f64 {
    fn channel(v: u8) -> f64 {
        let s = f64::from(v) / 255.0;
        if s <= 0.03928 {
            s / 12.92
        } else {
            ((s + 0.055) / 1.055).powf(2.4)
        }
    }
    0.2126 * channel(c.0) + 0.7152 * channel(c.1) + 0.0722 * channel(c.2)
}

pub fn contrast_ratio(fg: Rgb, bg: Rgb) -> f64 {
    let l1 = relative_luminance(fg);
    let l2 = relative_luminance(bg);
    let (hi, lo) = if l1 >= l2 { (l1, l2) } else { (l2, l1) };
    (hi + 0.05) / (lo + 0.05)
}

/// Audit every critical foreground/background pair in `palette` against WCAG AA (4.5:1).
pub fn audit_theme_wcag_aa(palette: &ThemePalette) -> Vec<String> {
    let pairs = [
        ("primary on base", palette.fg_primary, palette.bg_base),
        ("primary on surface", palette.fg_primary, palette.bg_surface),
        ("primary on modal", palette.fg_primary, palette.bg_modal),
        ("primary on tour_card", palette.fg_primary, palette.bg_tour_card),
        ("secondary on surface", palette.fg_secondary, palette.bg_surface),
        ("accent on surface", palette.fg_accent_on_surface, palette.bg_surface),
    ];
    let mut failures = Vec::new();
    for (label, fg, bg) in pairs {
        let ratio = contrast_ratio(fg, bg);
        if ratio < 4.5 {
            failures.push(format!(
                "Theme '{}' failed WCAG AA ({label}): ratio={ratio:.2} < 4.5",
                palette.name
            ));
        }
    }
    failures
}
