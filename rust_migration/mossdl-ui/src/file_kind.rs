//! How each file category looks. The shared table in `engine/file_types.json` decides the category;
//! labels and colours match `src/lib/fileKinds.ts`.

use gpui_kit::{rgb, Rgba};

use crate::i18n::t;
use crate::icons::ic;

#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Kind {
    /// The category id, for filters. "music" and "audio" are both "audio".
    pub id: &'static str,
    /// The text key of its name; see [`Kind::name`].
    pub label: &'static str,
    pub color: u32,
    pub icon: &'static str,
}

impl Kind {
    pub fn name(&self) -> &'static str {
        t(self.label)
    }

    pub fn tint(&self) -> Rgba {
        rgb(self.color)
    }
}

pub const KINDS: &[Kind] = &[
    kind("video", "settingsExt.pluginCatVideo", 0x60a5fa, ic::KIND_VIDEO),
    kind("audio", "settingsExt.pluginCatAudio", 0x34d399, ic::KIND_AUDIO),
    kind("pictures", "native.kindPictures", 0xfbbf24, ic::KIND_IMAGE),
    kind("documents", "native.kindDocuments", 0xf87171, ic::KIND_DOCUMENT),
    kind("ebooks", "native.kindEbooks", 0xfca5a5, ic::KIND_BOOK),
    kind("archives", "native.kindArchives", 0xfb923c, ic::KIND_ARCHIVE),
    kind("disk_images", "native.kindDiskImages", 0xfdba74, ic::KIND_DISC),
    kind("applications", "native.kindApplications", 0xf472b6, ic::KIND_PROGRAM),
    kind("code_data", "native.kindCodeData", 0x94a3b8, ic::KIND_CODE),
    kind("subtitles", "settingsExt.mediaSubtitles", 0xa78bfa, ic::KIND_SUBTITLE),
    kind("fonts", "native.kindFonts", 0xc4b5fd, ic::KIND_FONT),
    kind("models_3d", "native.kindModels", 0x5eead4, ic::KIND_CUBE),
    kind("torrents", "native.kindTorrents", 0x86efac, ic::KIND_MAGNET),
    kind("checksums", "native.kindChecksums", 0xa3a3a3, ic::KIND_HASH),
    kind("other", "native.kindOther", 0xa3a3a3, ic::KIND_FILE),
];

const fn kind(id: &'static str, label: &'static str, color: u32, icon: &'static str) -> Kind {
    Kind { id, label, color, icon }
}

/// The look of an engine category.
pub fn kind_named(category: &str) -> Kind {
    let id = if category == "music" { "audio" } else { category };
    *KINDS.iter().find(|kind| kind.id == id).unwrap_or(&KINDS[KINDS.len() - 1])
}

pub fn kind_of(name: &str, mime: Option<&str>) -> Kind {
    kind_named(mossdl_file_types::classify(mime, Some(name), None, false))
}

#[cfg(test)]
mod tests {
    use super::{kind_named, kind_of};

    #[test]
    fn names_get_their_kind() {
        for (name, id) in [("a.iso", "disk_images"), ("b.part1.rar", "archives"), ("c.flac", "audio"), ("d", "other")] {
            assert_eq!(kind_of(name, None).id, id, "{name}");
        }
        assert_eq!(kind_named("not a category").id, "other");
    }
}
