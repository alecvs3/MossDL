//! Texts in the user's language, from the translations of the current app (`src/i18n/locales`).
//!
//! `tr("nav.downloads")` gives the text; a text missing in a language falls back to English.
//! New texts go into `en.json` first, so `scripts/i18n_verify.py` watches over both apps.

use std::cell::Cell;
use std::collections::HashMap;
use std::sync::{Mutex, OnceLock};

use flate2::read::DeflateDecoder;
use gpui_kit::SharedString;
use serde_json::Value;

include!(concat!(env!("OUT_DIR"), "/locales.rs"));

type Texts = HashMap<String, SharedString>;

thread_local! {
    /// Only the window's thread draws text, so the language in use belongs to that thread.
    static CURRENT: Cell<&'static str> = const { Cell::new("en") };
}

/// The language code for a saved `appearance.language`; anything unknown follows the system.
pub fn language_code(setting: &str) -> &'static str {
    crate::languages::supported(setting).unwrap_or_else(crate::languages::system)
}

/// Called before each drawing, so a changed setting shows at once.
pub fn use_language(setting: &str) {
    CURRENT.set(language_code(setting));
}

/// The code of the language in use.
pub fn current() -> &'static str {
    CURRENT.get()
}

/// The text for `key` in the language in use.
pub fn tr(key: &str) -> SharedString {
    find(key).cloned().unwrap_or_else(|| {
        debug_assert!(false, "no English text for {key}");
        key.to_string().into()
    })
}

/// [`tr`] as a plain string, for places that take `&str`. The texts live as long as the program.
pub fn t(key: &'static str) -> &'static str {
    find(key).map_or_else(
        || {
            debug_assert!(false, "no English text for {key}");
            key
        },
        |text| &**text,
    )
}

pub(crate) fn find(key: &str) -> Option<&'static SharedString> {
    texts(CURRENT.get()).get(key).or_else(|| texts("en").get(key))
}

/// The text for `key` with each `{{name}}` replaced.
pub fn fill(key: &'static str, values: &[(&str, &str)]) -> String {
    values.iter().fold(t(key).to_string(), |text, (name, value)| text.replace(&format!("{{{{{name}}}}}"), value))
}

/// The text for a count: `key_one`, `key_few` and so on, as the language asks. Fills `{{count}}`.
pub fn tn(key: &'static str, count: usize) -> String {
    let code = CURRENT.get();
    let form = plural_form(code, count);
    let own = texts(code);
    let found = own.get(&format!("{key}_{form}")).or_else(|| own.get(&format!("{key}_other")));
    let english = || texts("en").get(&format!("{key}_{}", plural_form("en", count)));
    let text = found.or_else(english).map_or(key, |text| &**text);
    text.replace("{{count}}", &count.to_string())
}

/// The CLDR plural category of a whole number.
fn plural_form(code: &str, n: usize) -> &'static str {
    let (tens, hundreds) = (n % 10, n % 100);
    match code {
        "ja" | "ko" | "zh-Hans" | "zh-Hant" | "th" | "vi" | "id" => "other",
        "ar" => match (n, hundreds) {
            (0, _) => "zero",
            (1, _) => "one",
            (2, _) => "two",
            (_, 3..=10) => "few",
            (_, 11..=99) => "many",
            _ => "other",
        },
        "ru" | "uk" | "pl" => {
            let one = if code == "pl" { n == 1 } else { tens == 1 && hundreds != 11 };
            match () {
                _ if one => "one",
                _ if (2..=4).contains(&tens) && !(12..=14).contains(&hundreds) => "few",
                _ => "many",
            }
        }
        "cs" => match n {
            1 => "one",
            2..=4 => "few",
            _ => "other",
        },
        "he" => match n {
            1 => "one",
            2 => "two",
            _ => "other",
        },
        "fr" | "pt-BR" | "hi" | "fa" if n <= 1 => "one",
        _ if n == 1 => "one",
        _ => "other",
    }
}

/// Lower case in English, where a status stands inside a sentence. Other languages keep their own.
pub fn in_sentence(text: &str) -> String {
    if CURRENT.get() == "en" {
        text.to_lowercase()
    } else {
        text.to_string()
    }
}

/// Each language is read once, when it is first used.
fn texts(code: &'static str) -> &'static Texts {
    static LOADED: OnceLock<Mutex<HashMap<&'static str, &'static Texts>>> = OnceLock::new();
    let mut loaded = LOADED.get_or_init(Default::default).lock().unwrap_or_else(|broken| broken.into_inner());
    loaded.entry(code).or_insert_with(|| Box::leak(Box::new(read(code))))
}

fn read(code: &str) -> Texts {
    let mut texts = Texts::new();
    let parsed = LOCALES
        .iter()
        .find(|(c, _)| *c == code)
        .map(|(_, bytes)| serde_json::from_reader::<_, Value>(DeflateDecoder::new(*bytes)));
    match parsed {
        Some(Ok(value)) => flatten(&value, String::new(), &mut texts),
        Some(Err(error)) => eprintln!("[i18n] {code}.json cannot be read: {error}"),
        None => eprintln!("[i18n] no texts for {code}"),
    }
    texts
}

fn flatten(value: &Value, path: String, texts: &mut Texts) {
    match value {
        Value::Object(children) => {
            for (key, child) in children {
                let path = if path.is_empty() { key.clone() } else { format!("{path}.{key}") };
                flatten(child, path, texts);
            }
        }
        // An empty text counts as missing, as in the current app.
        Value::String(text) if !text.is_empty() => {
            texts.insert(path, text.clone().into());
        }
        _ => {}
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::settings_catalog::LANGUAGES;

    #[test]
    fn saved_languages_find_their_code() {
        for (saved, code) in
            [("de", "de"), ("Deutsch", "de"), ("ZH-hans", "zh-Hans"), ("English (US)", "en"), ("auto", "en"), ("", "en"), ("tlh", "en")]
        {
            assert_eq!(language_code(saved), code, "{saved}");
        }
    }

    #[test]
    fn every_language_on_offer_has_texts() {
        for (code, name) in LANGUAGES.iter().filter(|(code, _)| *code != "auto") {
            assert!(texts(code).contains_key("nav.downloads"), "{name}");
        }
    }

    #[test]
    fn texts_follow_the_language() {
        use_language("de");
        assert_eq!(tr("common.cancel"), "Abbrechen");
        use_language("en");
        assert_eq!(tr("common.cancel"), "Cancel");
    }

    #[test]
    fn counts_take_the_form_the_language_asks_for() {
        use_language("ru");
        for (count, ends) in [(1, "элемент"), (3, "элемента"), (11, "элементов"), (21, "элемент")] {
            assert!(tn("common.itemCount", count).ends_with(ends), "{count}");
        }
        use_language("en");
        assert_eq!((tn("common.itemCount", 1), tn("common.itemCount", 2)), ("1 item".into(), "2 items".into()));
        assert_eq!(fill("shellExt.capturedFromHost", &[("host", "a.test")]), "from a.test");
    }

    /// Finds a mistyped key without opening the page it is on.
    #[test]
    fn every_key_in_the_code_has_an_english_text() {
        let key = regex::Regex::new(r#"\b(?:tr|t|tn|fill)\(\s*"([a-zA-Z]+\.[^"{}]+)"|"((?:nav|shellExt|native)\.[A-Za-z_.]+)""#).unwrap();
        let mut seen = 0;
        for file in std::fs::read_dir(concat!(env!("CARGO_MANIFEST_DIR"), "/src")).unwrap() {
            let path = file.unwrap().path();
            let Ok(code) = std::fs::read_to_string(&path) else { continue };
            for found in key.captures_iter(&code) {
                let key = found.get(1).or(found.get(2)).unwrap().as_str();
                let english = texts("en");
                assert!(english.contains_key(key) || english.contains_key(&format!("{key}_other")), "{key} in {}", path.display());
                seen += 1;
            }
        }
        assert!(seen > 20, "only {seen} keys found");
    }
}
