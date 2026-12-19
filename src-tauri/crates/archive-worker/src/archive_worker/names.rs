//! Legacy non-UTF-8 ZIP filename decoding.
//!
//! ZIP entries without the UTF-8 flag store names in the creating OS's OEM code page.
//! Valid UTF-8 bytes are used directly; non-UTF-8 bytes fall back to the user locale's
//! legacy OEM code page (matching Windows Explorer) instead of garbling them as CP437.

use std::borrow::Cow;
use std::sync::OnceLock;

/// User locale's legacy OEM code page (e.g. 857 for tr-TR, 437 for en-US).
/// Deliberately queries `LOCALE_IDEFAULTCODEPAGE` rather than `GetOEMCP()`, because
/// Windows UTF-8 beta mode sets `GetOEMCP()` to 65001 while old ZIPs still use the legacy page.
#[cfg(windows)]
pub fn legacy_oem_codepage() -> u32 {
    use windows_sys::Win32::Globalization::{GetLocaleInfoEx, LOCALE_IDEFAULTCODEPAGE};

    static CP: OnceLock<u32> = OnceLock::new();
    *CP.get_or_init(|| {
        let mut buf = [0u16; 16];
        let n = unsafe {
            GetLocaleInfoEx(
                std::ptr::null(),
                LOCALE_IDEFAULTCODEPAGE,
                buf.as_mut_ptr(),
                buf.len() as i32,
            )
        };
        let cp = if n > 1 {
            String::from_utf16_lossy(&buf[..(n as usize - 1)])
                .trim()
                .parse()
                .unwrap_or(437)
        } else {
            437
        };
        if cp == 0 || cp == 65001 {
            437
        } else {
            cp
        }
    })
}

#[cfg(windows)]
pub fn decode_codepage(raw: &[u8], cp: u32) -> Option<String> {
    use windows_sys::Win32::Globalization::MultiByteToWideChar;

    if raw.is_empty() {
        return Some(String::new());
    }
    let len = i32::try_from(raw.len()).ok()?;
    let n = unsafe { MultiByteToWideChar(cp, 0, raw.as_ptr(), len, std::ptr::null_mut(), 0) };
    if n <= 0 {
        return None;
    }
    let mut out = vec![0u16; n as usize];
    let written = unsafe { MultiByteToWideChar(cp, 0, raw.as_ptr(), len, out.as_mut_ptr(), n) };
    (written > 0).then(|| String::from_utf16_lossy(&out[..written as usize]))
}

#[cfg(not(windows))]
pub fn legacy_oem_codepage() -> u32 {
    static CP: OnceLock<u32> = OnceLock::new();
    *CP.get_or_init(|| {
        let lang = ["LC_ALL", "LC_CTYPE", "LANG"]
            .iter()
            .filter_map(|v| std::env::var(v).ok())
            .find(|v| !v.is_empty() && v != "C" && v != "POSIX")
            .or_else(apple_language)
            .unwrap_or_default()
            .to_ascii_lowercase();
        oem_codepage_for_language(lang.get(..2).unwrap_or(""))
    })
}

#[cfg(not(windows))]
fn apple_language() -> Option<String> {
    let out = std::process::Command::new("/usr/bin/defaults")
        .args(["read", "-g", "AppleLanguages"])
        .output()
        .ok()?;
    let text = String::from_utf8(out.stdout).ok()?;
    text.split('"').nth(1).map(str::to_string)
}

#[cfg(not(windows))]
fn oem_codepage_for_language(lang: &str) -> u32 {
    match lang {
        "tr" => 857,
        "ru" | "uk" | "be" | "bg" | "sr" | "mk" | "kk" | "ky" | "tt" => 866,
        "el" => 737,
        "pl" | "cs" | "sk" | "hu" | "hr" | "sl" | "ro" | "bs" | "sq" => 852,
        "lt" | "lv" | "et" => 775,
        "he" => 862,
        "ar" | "fa" | "ur" => 720,
        "pt" | "de" | "fr" | "es" | "it" | "nl" | "da" | "nb" | "nn" | "no" | "sv" | "fi"
        | "is" | "ca" | "eu" | "gl" => 850,
        "th" => 874,
        "ja" => 932,
        "zh" => 936,
        "ko" => 949,
        "vi" => 1258,
        _ => 437,
    }
}

#[cfg(not(windows))]
pub fn decode_codepage(raw: &[u8], cp: u32) -> Option<String> {
    let table = oem_cp::code_table::DECODING_TABLE_CP_MAP.get(&(cp as u16))?;
    Some(table.decode_string_lossy(raw))
}

/// Decodes a ZIP entry name: ASCII uses `fallback`, valid UTF-8 is preserved as UTF-8,
/// and legacy non-UTF-8 bytes fall back to the locale's OEM code page.
pub fn entry_name<'a>(raw: &[u8], fallback: Cow<'a, str>) -> Cow<'a, str> {
    if raw.is_ascii() {
        return fallback;
    }
    if let Ok(s) = std::str::from_utf8(raw) {
        return Cow::Owned(s.to_string());
    }
    match decode_codepage(raw, legacy_oem_codepage()) {
        Some(s) => Cow::Owned(s),
        None => fallback,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn decodes_utf8_ascii_and_oem_codepages() {
        assert_eq!(entry_name(b"plain.txt", Cow::Borrowed("plain.txt")), "plain.txt");
        assert_eq!(entry_name("Şirket.txt".as_bytes(), Cow::Borrowed("?")), "Şirket.txt");

        // "Şirket ığüşöç" in CP857
        let raw_cp857 = [
            0x9E, b'i', b'r', b'k', b'e', b't', b' ', 0x8D, 0xA7, 0x81, 0x9F, 0x94, 0x87,
        ];
        assert_eq!(decode_codepage(&raw_cp857, 857).as_deref(), Some("Şirket ığüşöç"));

        // "Привет" in CP866
        let raw_cp866 = [0x8F, 0xE0, 0xA8, 0xA2, 0xA5, 0xE2];
        assert_eq!(decode_codepage(&raw_cp866, 866).as_deref(), Some("Привет"));
    }
}
