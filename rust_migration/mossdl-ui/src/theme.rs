//! MossDL Visual Design System tokens (`DESIGN_SYSTEM_SPEC.md` + `design_tokens.json`).
//!
//! Implements all 5 named themes (`midnight`, `evergreen`, `graphite`, `indigo`, `daylight`)
//! using exact CSS custom-property colors, monotonic surface/border alpha ladders,
//! compact Windows 11 typography, and shared formatting helpers.

use std::sync::OnceLock;

pub use crate::local_format::{format_bytes, format_eta, format_speed};
use gpui_kit::component::theme::{Theme, ThemeMode};
use gpui_kit::*;

/// Numbers that change while you watch (speeds, sizes, times) keep their width in this font.
pub const MONO_FONT: MonoFont = MonoFont;

/// `--font-mono` of the current app: the first of [`MONO_FONTS`] that is installed.
#[derive(Clone, Copy)]
pub struct MonoFont;

const MONO_FONTS: &[&str] = if cfg!(windows) {
    &["Cascadia Mono", "Consolas"]
} else if cfg!(target_os = "macos") {
    &["Menlo"]
} else {
    &["monospace"]
};

static MONO_FOUND: OnceLock<&str> = OnceLock::new();

impl From<MonoFont> for SharedString {
    fn from(_: MonoFont) -> Self {
        SharedString::new_static(MONO_FOUND.get().copied().unwrap_or(MONO_FONTS[0]))
    }
}

/// Windows 10 has no Cascadia Mono. Asked once, because listing the fonts is slow.
fn find_mono_font(cx: &App) {
    MONO_FOUND.get_or_init(|| {
        let installed = cx.text_system().all_font_names();
        let found = MONO_FONTS.iter().find(|font| installed.iter().any(|name| name == *font));
        found.or(MONO_FONTS.last()).copied().unwrap_or_default()
    });
}

#[derive(Clone, Copy)]
pub struct UiPalette {
    pub is_dark: bool,
    pub theme_id: &'static str,
    // Core backgrounds
    pub bg_base: Rgba,
    pub bg_deep: Rgba,
    pub bg_titlebar: Rgba,
    pub bg_toolbar: Rgba,
    pub bg_sidebar: Rgba,
    pub bg_menu: Rgba,
    pub bg_menu_hover: Rgba,
    pub bg_surface: Rgba,
    pub bg_surface_2: Rgba,
    pub bg_surface_3: Rgba,
    pub bg_elevated: Rgba,
    pub bg_card: Rgba,
    pub bg_card_hover: Rgba,
    pub bg_modal: Rgba,
    pub bg_tour: Rgba,
    pub bg_backdrop: Rgba,
    // Selection / focus / active rail
    pub bg_row_focused: Rgba,
    pub bg_row_selected: Rgba,
    pub bg_row_hover: Rgba,
    pub bg_nav_active: Rgba,
    pub bg_nav_amber: Rgba,
    // Text ink ladder
    pub fg_primary: Rgba,
    pub fg_strong: Rgba,
    pub fg_secondary: Rgba,
    pub fg_muted: Rgba,
    pub fg_subtle: Rgba,
    pub fg_faint: Rgba,
    pub fg_disabled: Rgba,
    // Accents
    pub accent: Rgba,
    pub accent_hover: Rgba,
    /// Text and icons on a filled accent, `--on-accent`.
    pub on_accent: Rgba,
    pub fg_accent: Rgba,
    pub accent_soft: Rgba,
    pub accent_line: Rgba,
    pub archive_accent: Rgba,
    // Borders
    pub border_subtle: Rgba,
    pub border: Rgba,
    pub border_strong: Rgba,
    pub border_accent: Rgba,
    // Semantic status colors
    pub success: Rgba,
    pub warning: Rgba,
    pub danger: Rgba,
    pub status_downloading_bg: Rgba,
    pub status_downloading_fg: Rgba,
    pub status_paused_bg: Rgba,
    pub status_paused_fg: Rgba,
    pub status_failed_bg: Rgba,
    pub status_failed_fg: Rgba,
    pub status_completed_bg: Rgba,
    pub status_completed_fg: Rgba,
    pub status_muted_bg: Rgba,
    pub status_muted_fg: Rgba,
}

/// What a dark theme sets in `src/figma/index.css`; `soft` and `line` are the alphas of its accent.
struct Dark {
    id: &'static str,
    base: u32,
    deep: u32,
    titlebar: u32,
    strong: u32,
    menu: u32,
    ink: u32,
    accent: u32,
    light: u32,
    on_accent: u32,
    soft: u32,
    line: u32,
    archive: u32,
    success: u32,
    warning: u32,
    danger: u32,
}

impl UiPalette {
    /// The theme with another accent. Its text form is moved away from the background, so it stays readable.
    pub fn with_accent(self, accent: Option<u32>) -> Self {
        let Some(hex) = accent else { return self };
        let text = if self.is_dark { shade(hex, 0.22) } else { shade(hex, -0.2) };
        let tint = |alpha: u32| rgba((hex << 8) | alpha);
        Self {
            accent: rgb(hex),
            on_accent: rgb(0xffffff),
            accent_hover: if self.is_dark { lighten(hex) } else { shade(hex, -0.12) },
            fg_accent: text,
            accent_soft: tint(0x29),
            accent_line: Rgba { a: 0.27, ..text },
            border_accent: rgb(hex),
            bg_menu_hover: tint(if self.is_dark { 0x42 } else { 0x26 }),
            bg_row_focused: tint(if self.is_dark { 0x24 } else { 0x18 }),
            bg_row_selected: tint(if self.is_dark { 0x36 } else { 0x2a }),
            bg_nav_active: tint(0x29),
            status_downloading_bg: tint(0x2e),
            status_downloading_fg: text,
            ..self
        }
    }

    pub fn for_theme(theme: &str) -> Self {
        match theme {
            "daylight" => Self {
                is_dark: false,
                theme_id: "daylight",
                bg_base: rgb(0xf4f7fb),
                bg_deep: rgb(0xe9eef5),
                bg_titlebar: rgb(0xe7edf5),
                bg_toolbar: rgb(0xf8fafd),
                bg_sidebar: rgb(0xedf2f8),
                bg_menu: rgb(0xf8fafd),
                bg_menu_hover: rgba(0x0078d426),
                bg_surface: rgb(0xf8fafd),
                bg_surface_2: rgba(0x1423370f),
                bg_surface_3: rgba(0x1423371a),
                bg_elevated: rgb(0xeef3f9),
                bg_card: rgb(0xffffff),
                bg_card_hover: rgb(0xf6f9fd),
                bg_modal: rgb(0xffffff),
                bg_tour: rgb(0xffffff),
                bg_backdrop: rgba(0x0f172a70),
                bg_row_focused: rgb(0xe8f2fc),
                bg_row_selected: rgb(0xdbeafe),
                bg_row_hover: rgb(0xf1f5fa),
                bg_nav_active: rgba(0x0078d420),
                bg_nav_amber: rgba(0x9a67001f),
                fg_primary: rgba(0x141f2eeb),
                fg_strong: rgba(0x141f2ee0),
                fg_secondary: rgba(0x101824b8),
                fg_muted: rgba(0x101824a8),
                fg_subtle: rgba(0x10182494),
                fg_faint: rgba(0x1018248a),
                fg_disabled: rgba(0x1018246b),
                accent: rgb(0x0078d4),
                accent_hover: rgb(0x106ebe),
                on_accent: rgb(0xffffff),
                fg_accent: rgb(0x0b68b5),
                accent_soft: rgba(0x0078d41f),
                accent_line: rgba(0x0064be40),
                archive_accent: rgb(0x7c3aed),
                border_subtle: rgba(0x14233717),
                border: rgba(0x14233721),
                border_strong: rgba(0x14233733),
                border_accent: rgb(0x0078d4),
                success: rgb(0x0f7a55),
                warning: rgb(0x9a6700),
                danger: rgb(0xc42b1c),
                status_downloading_bg: rgba(0x0078d422),
                status_downloading_fg: rgb(0x0b68b5),
                status_paused_bg: rgba(0x9a670022),
                status_paused_fg: rgb(0x9a6700),
                status_failed_bg: rgba(0xc42b1c20),
                status_failed_fg: rgb(0xc42b1c),
                status_completed_bg: rgba(0x0f7a5520),
                status_completed_fg: rgb(0x0f7a55),
                status_muted_bg: rgba(0x14233714),
                status_muted_fg: rgba(0x101824a8),
            },
            "evergreen" => Self::dark(&Dark {
                id: "evergreen", base: 0x101613, deep: 0x0b100e, titlebar: 0x0d1310, strong: 0x141e19, menu: 0x18241e, ink: 0xe8f3ec,
                accent: 0x2f9e68, light: 0x5ecb92, on_accent: 0xffffff, soft: 0x2e, line: 0x4d, archive: 0xc084fc,
                success: 0x5ecb92, warning: 0xe2b53f, danger: 0xe8736d,
            }),
            "graphite" => Self::dark(&Dark {
                id: "graphite", base: 0x1b1b1f, deep: 0x141417, titlebar: 0x141417, strong: 0x202024, menu: 0x26262a, ink: 0xffffff,
                accent: 0x4cc2ff, light: 0x76d0ff, on_accent: 0x0b1219, soft: 0x29, line: 0x47, archive: 0xc084fc,
                success: 0x6ccb5f, warning: 0xfce100, danger: 0xff99a4,
            }),
            "indigo" => Self::dark(&Dark {
                id: "indigo", base: 0x12121f, deep: 0x0c0c16, titlebar: 0x0f0f1a, strong: 0x18182a, menu: 0x1c1c30, ink: 0xe9e9ff,
                accent: 0x7c6cff, light: 0xa79bff, on_accent: 0xffffff, soft: 0x2e, line: 0x4d, archive: 0xe879f9,
                success: 0x5ee0b0, warning: 0xffc95c, danger: 0xff8096,
            }),
            _ => Self::dark(&Dark {
                id: "midnight", base: 0x0d0d14, deep: 0x0a0a12, titlebar: 0x0a0a0e, strong: 0x101018, menu: 0x141620, ink: 0xffffff,
                accent: 0x0078d4, light: 0x4da6f5, on_accent: 0xffffff, soft: 0x29, line: 0x40, archive: 0xc084fc,
                success: 0x34d399, warning: 0xf59e0b, danger: 0xf87171,
            }),
        }
    }

    fn dark(theme: &Dark) -> Self {
        let tint = |alpha: u32| rgba((theme.accent << 8) | alpha);
        let ink = |alpha: f32| Rgba { a: alpha, ..rgb(theme.ink) };
        let status = |hex: u32, alpha: u32| rgba((hex << 8) | alpha);
        Self {
            is_dark: true,
            theme_id: theme.id,
            bg_base: rgb(theme.base),
            bg_deep: rgb(theme.deep),
            bg_titlebar: rgb(theme.titlebar),
            bg_toolbar: ink(0.018),
            bg_sidebar: ink(0.02),
            bg_menu: rgb(theme.menu),
            bg_menu_hover: tint(0x42),
            bg_surface: ink(0.028),
            bg_surface_2: ink(0.045),
            bg_surface_3: ink(0.07),
            bg_elevated: rgb(theme.menu),
            bg_card: ink(0.028),
            bg_card_hover: ink(0.048),
            bg_modal: rgb(theme.strong),
            bg_tour: rgb(theme.menu),
            bg_backdrop: rgba(0x04050ab8),
            bg_row_focused: tint(0x24),
            bg_row_selected: tint(0x36),
            bg_row_hover: ink(0.048),
            bg_nav_active: tint(theme.soft),
            bg_nav_amber: status(theme.warning, 0x29),
            fg_primary: ink(0.90),
            fg_strong: ink(0.85),
            fg_secondary: ink(0.60),
            fg_muted: ink(0.52),
            fg_subtle: ink(0.44),
            fg_faint: ink(0.36),
            fg_disabled: ink(0.28),
            accent: rgb(theme.accent),
            accent_hover: lighten(theme.accent),
            on_accent: rgb(theme.on_accent),
            fg_accent: rgb(theme.light),
            accent_soft: tint(theme.soft),
            accent_line: status(theme.light, theme.line),
            archive_accent: rgb(theme.archive),
            border_subtle: ink(0.05),
            border: ink(0.07),
            border_strong: ink(0.10),
            border_accent: rgb(theme.accent),
            success: rgb(theme.success),
            warning: rgb(theme.warning),
            danger: rgb(theme.danger),
            status_downloading_bg: tint(0x2e),
            status_downloading_fg: rgb(theme.light),
            status_paused_bg: status(theme.warning, 0x26),
            status_paused_fg: rgb(theme.warning),
            status_failed_bg: status(theme.danger, 0x24),
            status_failed_fg: rgb(theme.danger),
            status_completed_bg: status(theme.success, 0x24),
            status_completed_fg: rgb(theme.success),
            status_muted_bg: ink(0.07),
            status_muted_fg: ink(0.52),
        }
    }

    /// `--ink-90` to `--ink-20` of the current app, for texts between the named steps.
    pub fn ink(&self, step: u8) -> Rgba {
        let (dark, light) = match step {
            90.. => (0.90, 0.92),
            85.. => (0.85, 0.88),
            80.. => (0.80, 0.84),
            70.. => (0.70, 0.78),
            60.. => (0.60, 0.72),
            50.. => (0.52, 0.66),
            45.. => (0.48, 0.62),
            40.. => (0.44, 0.58),
            35.. => (0.40, 0.54),
            30.. => (0.36, 0.50),
            25.. => (0.32, 0.46),
            _ => (0.28, 0.42),
        };
        Rgba { a: if self.is_dark { dark } else { light }, ..self.fg_primary }
    }

    /// `--surface-02` to `--surface-20`: a fill or line of so many percent.
    pub fn surface(&self, percent: f32) -> Rgba {
        let base = if self.is_dark { self.fg_primary } else { rgb(0x142337) };
        Rgba { a: percent / 100.0 * if self.is_dark { 1.0 } else { 1.2 }, ..base }
    }

    /// See-through backgrounds for when the system draws a material behind the window.
    /// The window itself then paints nothing: each part lays its own tint on the material, never two on
    /// top of each other. The frame shows more of it than the page, where the text is.
    pub fn with_glass(mut self, glass: bool) -> Self {
        if glass {
            let base = self.bg_base;
            let frame = Rgba { a: if self.is_dark { 0.38 } else { 0.45 }, ..base };
            self.bg_base.a = if self.is_dark { 0.66 } else { 0.72 };
            self.bg_titlebar.a = if self.is_dark { 0.30 } else { 0.45 };
            self.bg_toolbar = frame;
            self.bg_sidebar = frame;
        }
        self
    }

    pub fn status_colors(&self, status: &str) -> (Rgba, Rgba, &'static str) {
        match status {
            "downloading" | "resolving" | "preflight" | "verifying" | "postprocessing" => (
                self.status_downloading_bg,
                self.status_downloading_fg,
                "Downloading",
            ),
            "paused" | "queued" | "retrying" | "pending_probe" => {
                (self.status_paused_bg, self.status_paused_fg, "Paused")
            }
            "failed" | "error" => (self.status_failed_bg, self.status_failed_fg, "Failed"),
            "completed" => (
                self.status_completed_bg,
                self.status_completed_fg,
                "Completed",
            ),
            "canceled" | "cancelled" => (self.status_muted_bg, self.status_muted_fg, "Stopped"),
            _ => (self.status_muted_bg, self.status_muted_fg, "Queued"),
        }
    }

    pub fn status_bar_color(&self, status: &str) -> Rgba {
        match status {
            "downloading" | "resolving" | "preflight" | "verifying" | "postprocessing" => self.accent,
            "paused" | "queued" | "retrying" | "pending_probe" => self.warning,
            "failed" | "error" => self.danger,
            "completed" => self.success,
            _ => self.fg_subtle,
        }
    }
}

/// The accent a person chose. The own accent of any theme counts as none: the current app saves it with the theme.
pub fn chosen_accent(setting: &str) -> Option<u32> {
    let hex = setting.strip_prefix('#').filter(|hex| hex.len() == 6)?;
    let hex = u32::from_str_radix(hex, 16).ok()?;
    (!NAMED_THEMES.iter().any(|(_, _, own)| *own == hex)).then_some(hex)
}

/// `share` of the way to white, or to black when negative.
fn shade(hex: u32, share: f32) -> Rgba {
    let c = rgb(hex);
    let to = if share < 0.0 { 0.0 } else { 1.0 };
    let mix = |v: f32| v + (to - v) * share.abs();
    Rgba { r: mix(c.r), g: mix(c.g), b: mix(c.b), a: 1.0 }
}

/// One step brighter, for hovering a solid button on a dark theme.
fn lighten(hex: u32) -> Rgba {
    shade(hex, 0.12)
}

/// A length from the current app's style sheets, which it draws at 117.5% in a 1280 wide window.
pub fn css(pixels: f32) -> Rems {
    rems(pixels * 1.175 / 16.0)
}

/// (id, background, accent). The names are `themes.<id>` in the language files.
pub const NAMED_THEMES: &[(&str, u32, u32)] = &[
    ("midnight", 0x0d0d14, 0x0078d4),
    ("evergreen", 0x101613, 0x2f9e68),
    ("graphite", 0x1b1b1f, 0x4cc2ff),
    ("indigo", 0x12121f, 0x7c6cff),
    ("daylight", 0xf4f7fb, 0x0078d4),
    ("system", 0x0d0d14, 0x0078d4),
];

/// Apply zoom scale to both GPUI `Window::rem_size` and `gpui-component`'s `Theme.font_size`
/// (which `Root::render` copies into `window.set_rem_size(...)` on every frame).
pub fn sync_gpui_zoom(zoom_percent: i32, window: Option<&mut Window>, cx: &mut App) {
    let scale = (zoom_percent as f32) / 100.0;
    let base_px = px(16.0 * scale);
    let mono_px = px(12.5 * scale);
    {
        let theme = Theme::global_mut(cx);
        theme.font_size = base_px;
        theme.mono_font_size = mono_px;
    }
    if let Some(win) = window {
        win.set_rem_size(base_px);
        win.refresh();
    }
}

/// Synchronize `gpui-component` theme mode, MossDL accent tokens, zoom font size
/// & native Win32 dark menus.
pub fn sync_gpui_theme(theme: &str, accent: Option<u32>, zoom_percent: i32, window: Option<&mut Window>, cx: &mut App) {
    let pal = UiPalette::for_theme(theme).with_accent(accent);
    mossdl_platform_shell::win_dwm::apply_dark_menu_theme(pal.is_dark);
    let mode = if pal.is_dark {
        ThemeMode::Dark
    } else {
        ThemeMode::Light
    };
    let mut win_opt = window;
    Theme::change(mode, win_opt.as_deref_mut(), cx);
    {
        let t = Theme::global_mut(cx);
        let primary: Hsla = pal.accent.into();
        let primary_hover: Hsla = pal.fg_accent.into();
        let primary_fg: Hsla = pal.on_accent.into();

        t.colors.primary = primary;
        t.colors.primary_hover = primary_hover;
        t.colors.primary_active = primary;
        t.colors.primary_foreground = primary_fg;
        t.colors.button_primary = primary;
        t.colors.button_primary_hover = primary_hover;
        t.colors.button_primary_active = primary;
        t.colors.button_primary_foreground = primary_fg;
        let switch_off: Hsla = if pal.is_dark {
            rgba(0xffffff28).into()
        } else {
            rgba(0x14233733).into()
        };
        t.colors.progress_bar = primary;
        t.colors.switch = switch_off;
        t.colors.switch_thumb = rgb(0xffffff).into();

        t.tokens.primary = primary.into();
        t.tokens.primary_hover = primary_hover.into();
        t.tokens.primary_active = primary.into();
        t.tokens.button_primary = primary.into();
        t.tokens.button_primary_hover = primary_hover.into();
        t.tokens.button_primary_active = primary.into();
        t.tokens.progress_bar = primary.into();
        t.tokens.switch = switch_off.into();
        // The kit lays this under the whole window, which would hide Mica and Acrylic. Our windows paint their own.
        t.tokens.background = gpui_kit::transparent_black().into();
    }
    Theme::sync_base(cx);
    sync_gpui_zoom(zoom_percent, win_opt, cx);
}

/// `None` is the font of the system.
pub fn sync_gpui_font(font: Option<&'static str>, cx: &mut App) {
    find_mono_font(cx);
    Theme::global_mut(cx).font_family = font.unwrap_or(".SystemUIFont").into();
    Theme::sync_base(cx);
}

pub fn host_from_url(url: &str) -> String {
    let without_scheme = url
        .split("://")
        .nth(1)
        .unwrap_or(url);
    without_scheme
        .split('/')
        .next()
        .unwrap_or("direct")
        .to_string()
}

pub fn humanize_key(key: &str) -> String {
    let mut out = String::with_capacity(key.len() + 8);
    for (idx, ch) in key.chars().enumerate() {
        if idx == 0 {
            out.push(ch.to_ascii_uppercase());
        } else if ch.is_ascii_uppercase() {
            out.push(' ');
            out.push(ch);
        } else {
            out.push(ch);
        }
    }
    out
}
