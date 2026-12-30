//! Which language the window speaks, and finding one in the list. Same rules as `src/i18n/languages.ts`.

use std::sync::OnceLock;

use crate::settings_catalog::LANGUAGES;

/// Words that find a language besides its own name: its English name and what people type instead.
const FOUND_BY: &[(&str, &str)] = &[
    ("en", "english (us) us american default"),
    ("zh-Hans", "chinese (simplified) chinese mandarin zh-cn zhongwen 中文"),
    ("zh-Hant", "chinese (traditional) chinese taiwan hong kong zh-tw 中文"),
    ("es", "spanish espanol castellano"),
    ("de", "german sprache deutschland"),
    ("fr", "french francais langue"),
    ("pt-BR", "portuguese (brazil) portugues brazil brasil"),
    ("ru", "russian russkiy язык"),
    ("ja", "japanese nihongo 言語 japan"),
    ("ko", "korean hangugeo 언어 korea"),
    ("it", "italian lingua"),
    ("pl", "polish jezyk"),
    ("tr", "turkish turkce dil"),
    ("nl", "dutch taal"),
    ("uk", "ukrainian ukrainska мова"),
    ("vi", "vietnamese tieng viet vietnam"),
    ("id", "indonesian bahasa"),
    ("th", "thai ภาษาไทย"),
    ("cs", "czech cestina jazyk"),
    ("sv", "swedish sprak"),
    ("fi", "finnish kieli"),
    ("el", "greek ellinika γλώσσα"),
    ("ar", "arabic arabic اللغة"),
    ("he", "hebrew hebrew ivrit"),
    ("fa", "persian farsi persian"),
    ("hi", "hindi hindi भाषा"),
];

/// The supported code for a language tag (`de-AT`, `zh_TW`) or a name an older build saved.
pub fn supported(raw: &str) -> Option<&'static str> {
    let raw = raw.trim().to_lowercase().replace('_', "-");
    let known = |wanted: &str| LANGUAGES.iter().map(|(code, _)| *code).find(|code| *code != "auto" && code.eq_ignore_ascii_case(wanted));
    if let Some((code, _)) = LANGUAGES.iter().find(|(code, name)| *code != "auto" && name.to_lowercase() == raw) {
        return Some(code);
    }
    match raw.as_str() {
        "español" | "espanol" => return Some("es"),
        "francais" => return Some("fr"),
        // A name the first builds saved with a typing mistake.
        "日本詞" => return Some("ja"),
        _ => {}
    }
    let mut parts = raw.split([' ', '-']);
    match parts.next()? {
        "zh" => Some(if parts.any(|part| ["hant", "tw", "hk", "mo"].contains(&part)) { "zh-Hant" } else { "zh-Hans" }),
        "pt" => Some("pt-BR"),
        "english" => Some("en"),
        primary => known(&raw).or_else(|| known(primary)),
    }
}

/// The language of the system, or English where MossDL does not speak it.
pub fn system() -> &'static str {
    static SYSTEM: OnceLock<&'static str> = OnceLock::new();
    SYSTEM.get_or_init(|| tag().as_deref().and_then(supported).unwrap_or("en"))
}

#[cfg(not(any(test, feature = "driver")))]
fn tag() -> Option<String> {
    sys_locale::get_locale()
}

/// Tests read English texts on every computer, unless one asks for another language.
#[cfg(any(test, feature = "driver"))]
fn tag() -> Option<String> {
    std::env::var("MOSSDL_DRIVER_LANGUAGE").ok()
}

/// The language's own name.
pub fn native_name(code: &str) -> &'static str {
    LANGUAGES.iter().find(|(c, _)| *c == code).map_or("English", |(_, name)| name)
}

/// Whether what is typed in the list's search box finds this language. `shown` is its line in the list.
pub fn matches(code: &str, shown: &str, typed: &str) -> bool {
    let typed = typed.trim().to_lowercase();
    let words = FOUND_BY.iter().find(|(c, _)| *c == code).map_or("", |(_, words)| words);
    typed.is_empty() || code.to_lowercase().starts_with(&typed) || shown.to_lowercase().contains(&typed) || words.contains(&typed)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn system_tags_find_a_language() {
        for (tag, code) in [
            ("de-AT", Some("de")), ("es_MX", Some("es")), ("pt-PT", Some("pt-BR")), ("zh-TW", Some("zh-Hant")), ("zh-Hant-HK", Some("zh-Hant")),
            ("zh-CN", Some("zh-Hans")), ("zh", Some("zh-Hans")), ("en-GB", Some("en")), ("English (US)", Some("en")), ("日本詞", Some("ja")),
            ("auto", None), ("", None), ("tlh", None),
        ] {
            assert_eq!(supported(tag), code, "{tag}");
        }
    }

    #[test]
    fn languages_are_found_by_every_name() {
        for (code, name) in LANGUAGES.iter().filter(|(code, _)| *code != "auto") {
            assert!(FOUND_BY.iter().any(|(c, _)| c == code), "{name}");
        }
        assert!(matches("de", "Deutsch", "german") && matches("de", "Deutsch", "deu") && matches("ja", "日本語", "ja"));
        assert!(!matches("de", "Deutsch", "french"));
    }
}
