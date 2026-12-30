//! The colours are those of the current app: read from its style sheet, theme by theme.

use gpui_kit::{rgb, Rgba};
use mossdl_ui::theme::UiPalette;

const STYLES: &str = include_str!("../../../../src/figma/index.css");

/// The first value of `name` after `from`, as red, green, blue (0 to 255) and alpha.
fn value(from: &str, name: &str) -> [f32; 4] {
    let start = from.find(&format!("{name}:")).unwrap_or_else(|| panic!("{name} is not in the style sheet"));
    let text = from[start + name.len() + 1..].split(';').next().unwrap().trim();
    if let Some(hex) = text.strip_prefix('#') {
        let c = rgb(u32::from_str_radix(hex, 16).unwrap());
        return [c.r * 255.0, c.g * 255.0, c.b * 255.0, 1.0];
    }
    let inside = text.split_once('(').and_then(|(_, rest)| rest.split_once(')')).unwrap_or_else(|| panic!("{name}: {text}")).0;
    let numbers: Vec<f32> = inside.split(',').map(|n| n.trim().parse().unwrap()).collect();
    [numbers[0], numbers[1], numbers[2], numbers.get(3).copied().unwrap_or(1.0)]
}

fn theme(id: &str) -> &'static str {
    let start = if id == "midnight" { STYLES.find(":root") } else { STYLES.find(&format!("[data-theme=\"{id}\"] {{")) };
    let block = &STYLES[start.unwrap_or_else(|| panic!("no theme {id}"))..];
    &block[..block.find("\n}").unwrap()]
}

#[test]
fn every_dark_theme_has_the_colours_of_the_current_app() {
    for id in ["midnight", "graphite", "indigo", "evergreen"] {
        let (css, p) = (theme(id), UiPalette::for_theme(id));
        let same = |name: &str, ours: Rgba, with_alpha: bool| {
            let wanted = value(css, name);
            let has = [ours.r * 255.0, ours.g * 255.0, ours.b * 255.0];
            let near = has.iter().zip(wanted).all(|(a, b)| (a - b).abs() < 0.6) && (!with_alpha || (ours.a - wanted[3]).abs() < 0.006);
            assert!(near, "{id} {name}: {has:?} {} but the current app has {wanted:?}", ours.a);
        };
        for (name, ours) in [
            ("--app-bg", p.bg_base),
            ("--app-bg-deep", p.bg_deep),
            // Solid here: 0.98 lets nothing through that could be seen.
            ("--titlebar-bg", p.bg_titlebar),
            ("--surface-strong", p.bg_modal),
            ("--surface-menu", p.bg_menu),
            ("--accent", p.accent),
            ("--accent-light", p.fg_accent),
            ("--success", p.success),
            ("--warning", p.warning),
            ("--danger", p.danger),
        ] {
            same(name, ours, false);
        }
        same("--accent-soft", p.accent_soft, true);
        same("--accent-line", p.accent_line, true);
    }
}
