//! Exact Rust port of `engine/file_sniff.py::suffix_from_head` using the
//! canonical `mossdl-file-types` table.

use mossdl_file_types::extension_for_mime;

const SIGNATURES: &[(usize, &[u8], &str)] = &[
    (0, b"Rar!\x1a\x07", "rar"),
    (0, b"7z\xbc\xaf\x27\x1c", "7z"),
    (0, b"MSCF\x00\x00\x00\x00", "cab"),
    (0, b"\x28\xb5\x2f\xfd", "zst"),
    (0, b"\x04\x22\x4d\x18", "lz4"),
    (0, b"LZIP\x01", "lz"),
    (257, b"ustar", "tar"),
    (0, b"!<arch>\ndebian", "deb"),
    (0, b"\xed\xab\xee\xdb", "rpm"),
    (0, b"%PDF-", "pdf"),
    (0, b"%!PS-Adobe", "ps"),
    (0, b"{\\rtf", "rtf"),
    (0, b"ITSF\x03", "chm"),
    (60, b"BOOKMOBI", "mobi"),
    (0, b"AT&TFORM", "djvu"),
    (0, b"\x89PNG\r\n\x1a\n", "png"),
    (0, b"\xff\xd8\xff", "jpg"),
    (0, b"GIF87a", "gif"),
    (0, b"GIF89a", "gif"),
    (0, b"8BPS\x00", "psd"),
    (0, b"\x00\x00\x00\x0cJXL \r\n\x87\n", "jxl"),
    (0, b"\x00\x00\x00\x0cjP  \r\n\x87\n", "jp2"),
    (0, b"fLaC", "flac"),
    (0, b"ID3", "mp3"),
    (0, b"MThd\x00\x00\x00\x06", "mid"),
    (0, b"FLV\x01", "flv"),
    (0, b".RMF\x00", "rm"),
    (0, b"\x00\x00\x01\xba", "mpg"),
    (0, b"#EXTM3U", "m3u8"),
    (0, b"wOFF", "woff"),
    (0, b"wOF2", "woff2"),
    (0, b"OTTO\x00", "otf"),
    (0, b"ttcf\x00", "ttc"),
    (0, b"glTF", "glb"),
    (0, b"SQLite format 3\x00", "sqlite"),
    (0, b"\x89HDF\r\n\x1a\n", "h5"),
    (0, b"GGUF", "gguf"),
    (0, b"WEBVTT", "vtt"),
    (0, b"PAR2\x00PKT", "par2"),
    (0, b"d8:announce", "torrent"),
    (32769, b"CD001", "iso"),
];

fn contains_bytes(haystack: &[u8], needle: &[u8]) -> bool {
    !needle.is_empty() && haystack.windows(needle.len()).any(|w| w == needle)
}

/// Sniff canonical file suffix (without leading dot) from the opening bytes.
pub fn suffix_from_head(head: &[u8]) -> String {
    for &(offset, sig, suffix) in SIGNATURES {
        if head.len() >= offset + sig.len() && &head[offset..offset + sig.len()] == sig {
            return suffix.to_string();
        }
    }
    if head.len() >= 12 && &head[4..8] == b"ftyp" {
        let brand = &head[8..12];
        let matched = match brand {
            b"avif" | b"avis" => Some("avif"),
            b"heic" | b"heix" | b"hevc" => Some("heic"),
            b"mif1" => Some("heif"),
            b"qt  " => Some("mov"),
            b"M4A " => Some("m4a"),
            b"M4B " => Some("m4b"),
            b"M4V " => Some("m4v"),
            b"crx " => Some("cr3"),
            _ => None,
        };
        if let Some(ext) = matched {
            return ext.to_string();
        }
        return if brand.starts_with(b"3g") { "3gp" } else { "mp4" }.to_string();
    }
    if head.len() >= 12 && &head[..4] == b"RIFF" {
        return match &head[8..12] {
            b"WAVE" => "wav",
            b"AVI " => "avi",
            b"WEBP" => "webp",
            _ => "",
        }
        .to_string();
    }
    if head.len() >= 12 && &head[..4] == b"FORM" && matches!(&head[8..12], b"AIFF" | b"AIFC") {
        return "aiff".to_string();
    }
    if head.starts_with(b"OggS") {
        let slice = &head[..head.len().min(64)];
        if contains_bytes(slice, b"OpusHead") {
            return "opus".to_string();
        }
        if contains_bytes(slice, b"theora") {
            return "ogv".to_string();
        }
        return "ogg".to_string();
    }
    if head.starts_with(b"\x1aE\xdf\xa3") {
        let slice = &head[..head.len().min(64)];
        if contains_bytes(slice, b"webm") {
            return "webm".to_string();
        }
        if contains_bytes(slice, b"matroska") {
            return "mkv".to_string();
        }
        return String::new();
    }
    if head.len() > 2 && head[0] == 0xff && head[1] == 0xfb && !matches!(head[2] >> 4, 0 | 15) {
        return "mp3".to_string();
    }
    if head.len() > 376 && head[0] == 0x47 && head[188] == 0x47 && head[376] == 0x47 {
        return "ts".to_string();
    }
    if head.starts_with(b"PK\x03\x04") {
        // Uncompressed `mimetype` first entry (EPUB/ODT/etc.)
        if head.len() > 38 && &head[30..38] == b"mimetype" {
            let rest = &head[38..];
            if rest.starts_with(b"application/") {
                if let Some(pk_pos) = rest.windows(2).position(|w| w == b"PK") {
                    if let Ok(mime) = std::str::from_utf8(&rest[..pk_pos]) {
                        return extension_for_mime(mime).trim_start_matches('.').to_string();
                    }
                }
            }
        }
        return "zip".to_string();
    }
    if head.starts_with(b"\x1f\x8b\x08") {
        return "gz".to_string();
    }
    if head.starts_with(b"\xfd7zXZ\x00") {
        return "xz".to_string();
    }
    if head.starts_with(b"BZh") {
        return "bz2".to_string();
    }
    String::new()
}
