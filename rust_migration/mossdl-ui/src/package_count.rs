//! "12 Tracks" beside the name of a package: what its files are, and how many are selected.

use gpui_kit::*;
use serde_json::Value;

use crate::i18n::fill;
use crate::theme::{css, UiPalette, MONO_FONT};

#[derive(Clone, Copy, Debug, PartialEq)]
enum Files {
    Tracks,
    Episodes,
    Items,
    Parts,
}

/// The engine says it with the download; the package key says it for older ones.
fn files_of<'a>(key: &str, tasks: impl Iterator<Item = &'a Value> + Clone) -> Files {
    let said = |field: &str| tasks.clone().find_map(|task| task["browser_context"][field].as_str().filter(|text| !text.is_empty()));
    let key = key.trim().to_lowercase();
    let body = key.strip_prefix("collection:");
    if body.is_none() && said("package_kind") != Some("collection") {
        return Files::Parts;
    }
    let by_key = match body {
        Some(body) if body.contains("::") => "album",
        Some(body) => body.split(':').next().unwrap_or_default(),
        None => "",
    };
    match said("collection_subtype").unwrap_or(by_key) {
        "album" => Files::Tracks,
        "series" => Files::Episodes,
        _ => Files::Items,
    }
}

#[derive(Clone)]
pub struct PackageCount {
    pub label: String,
    count: usize,
    selected: usize,
}

impl PackageCount {
    pub fn new<'a>(key: &str, tasks: impl Iterator<Item = &'a Value> + Clone, count: usize, selected: usize) -> Self {
        let text = match files_of(key, tasks) {
            Files::Tracks => "shellExt.tracksCountBadge",
            Files::Episodes => "shellExt.episodesCountBadge",
            Files::Items => "shellExt.itemsCountBadge",
            Files::Parts => "shellExt.partsCountBadge",
        };
        Self { label: fill(text, &[("count", &count.to_string())]), count, selected }
    }

    pub fn render(&self, p: UiPalette) -> Div {
        let small = || div().flex_none().text_size(css(9.5)).font_family(MONO_FONT).whitespace_nowrap();
        let badge = small()
            .px(css(5.0))
            .py(px(1.0))
            .rounded(px(3.0))
            .bg(Rgba { a: 0.15, ..p.fg_accent })
            .font_weight(FontWeight::BOLD)
            .text_color(p.fg_accent)
            .child(self.label.clone());
        let chosen = (self.selected > 0).then(|| small().text_color(p.fg_subtle).child(format!("({}/{})", self.selected, self.count)));
        div().flex_none().flex().flex_row().items_center().gap(css(6.0)).child(badge).children(chosen)
    }
}

#[cfg(test)]
mod tests {
    use super::{files_of, Files};
    use serde_json::json;

    #[test]
    fn the_engine_or_the_key_says_what_the_files_are() {
        let plain = [json!({}), json!({ "browser_context": {} })];
        let of = |key: &str| files_of(key, plain.iter());
        assert_eq!(of("host.test:film"), Files::Parts);
        assert_eq!(of("collection:album:1a2b3c4d:best-of"), Files::Tracks);
        assert_eq!(of("collection:Band::Album"), Files::Tracks);
        assert_eq!(of("Collection:series:1a2b3c4d:show"), Files::Episodes);
        assert_eq!(of("collection:my-folder"), Files::Items);
        let said = [json!({ "browser_context": { "package_kind": "collection", "collection_subtype": "series" } })];
        assert_eq!(files_of("anything", said.iter()), Files::Episodes);
    }
}
