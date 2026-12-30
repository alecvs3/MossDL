//! Numbers, sizes, times and dates in the language in use, as `src/lib/format.ts`.

use jiff::{tz::TimeZone, Timestamp, Zoned};
use mossdl_platform_shell::dates::{day_text, time_text, Moment};

use crate::activity_view::local_time;
use crate::i18n::current;

/// `decimals` digits after the point, or after the comma where the language writes one.
pub fn number(value: f64, decimals: usize) -> String {
    let text = format!("{value:.decimals$}");
    match current() {
        "es" | "de" | "fr" | "pt-BR" | "ru" | "it" | "pl" | "tr" | "nl" | "uk" | "vi" | "id" | "cs" | "sv" | "fi" | "el" => text.replace('.', ","),
        _ => text,
    }
}

/// Bytes, KB, MB, GB and "per second".
fn units() -> [&'static str; 5] {
    match current() {
        "fr" => ["o", "Ko", "Mo", "Go", "/s"],
        "ru" | "uk" => ["Б", "КБ", "МБ", "ГБ", "/с"],
        _ => ["B", "KB", "MB", "GB", "/s"],
    }
}

const KB: f64 = 1024.0;
const MB: f64 = KB * 1024.0;
const GB: f64 = MB * 1024.0;

pub fn format_bytes(bytes: u64) -> String {
    let [b, kb, mb, gb, _] = units();
    match bytes as f64 {
        size if size >= GB => format!("{} {gb}", number(size / GB, 2)),
        size if size >= MB => format!("{} {mb}", number(size / MB, 2)),
        size if size >= KB => format!("{} {kb}", number(size / KB, 0)),
        _ => format!("{bytes} {b}"),
    }
}

pub fn format_speed(bps: f64) -> String {
    if bps <= 1.0 {
        return "—".into();
    }
    let [b, kb, mb, _, per_second] = units();
    match bps {
        bps if bps >= MB => format!("{} {mb}{per_second}", number(bps / MB, 1)),
        bps if bps >= KB => format!("{} {kb}{per_second}", number(bps / KB, 0)),
        bps => format!("{} {b}{per_second}", number(bps, 0)),
    }
}

/// A round speed beside a chart: "30 MB/s", with a digit after the point only when there is one.
pub fn format_speed_tick(bps: f64) -> String {
    let [_, kb, mb, _, per_second] = units();
    let (value, unit) = if bps >= MB { (bps / MB, mb) } else { (bps / KB, kb) };
    format!("{} {unit}{per_second}", number(value, if value.fract() < 0.05 { 0 } else { 1 }))
}

pub fn format_eta(size: u64, completed: u64, bps: f64) -> String {
    if bps <= 1.0 || completed >= size {
        return "—".into();
    }
    format_seconds(((size - completed) as f64 / bps).round() as u64)
}

pub fn format_seconds(seconds: u64) -> String {
    let (h, m, s) = match current() {
        "ru" | "uk" => ("ч", "м", "с"),
        "ja" => ("時間", "分", "秒"),
        "zh-Hans" | "zh-Hant" => ("时", "分", "秒"),
        "ko" => ("시간", "분", "초"),
        _ => ("h", "m", "s"),
    };
    match seconds {
        left if left < 60 => format!("{left}{s}"),
        left if left < 3600 => format!("{}{m} {}{s}", left / 60, left % 60),
        left => format!("{}{h} {}{m}", left / 3600, (left % 3600) / 60),
    }
}

/// How Windows knows the language. Plain "ar" would count years after the Hijra.
fn windows_name() -> &'static str {
    match current() {
        "ar" => "ar-EG",
        "en" => "en-US",
        code => code,
    }
}

fn moment(at: f64) -> Option<Moment> {
    let at: Zoned = Timestamp::from_second(at as i64).ok()?.to_zoned(TimeZone::system());
    let small = |n: i8| u16::try_from(n).ok();
    Some(Moment { year: u16::try_from(at.year()).ok()?, month: small(at.month())?, day: small(at.day())?, hour: small(at.hour())?, minute: small(at.minute())? })
}

/// "09:50 PM" or "21:50".
pub fn time_of_day(at: f64) -> String {
    moment(at).and_then(|at| time_text(windows_name(), at)).unwrap_or_else(|| local_time(at, "%I:%M %p"))
}

/// "Dec 28" or "28. Dez.".
pub fn short_day(at: f64) -> String {
    moment(at).and_then(|at| day_text(windows_name(), at)).unwrap_or_else(|| local_time(at, "%b %-d"))
}

#[cfg(test)]
mod tests {
    use super::{format_bytes, format_eta, format_speed};
    use crate::i18n::use_language;

    #[test]
    fn numbers_and_units_follow_the_language() {
        let said = |language: &str| {
            use_language(language);
            [format_bytes(1_400_000), format_speed(2_600_000.0), format_eta(4_000_000, 0, 50_000.0)]
        };
        assert_eq!(said("en"), ["1.34 MB", "2.5 MB/s", "1m 20s"]);
        assert_eq!(said("de"), ["1,34 MB", "2,5 MB/s", "1m 20s"]);
        assert_eq!(said("fr")[0], "1,34 Mo");
        assert_eq!(said("ru"), ["1,34 МБ", "2,5 МБ/с", "1м 20с"]);
        assert_eq!(said("ja")[2], "1分 20秒");
        use_language("en");
    }
}
