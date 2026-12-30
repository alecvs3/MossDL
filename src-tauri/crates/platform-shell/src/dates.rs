//! Times and dates as Windows writes them in a language, such as "21:50" and "28. Dez.".

/// A moment in local time.
#[derive(Clone, Copy, Debug)]
pub struct Moment {
    pub year: u16,
    pub month: u16,
    pub day: u16,
    pub hour: u16,
    pub minute: u16,
}

/// Hours and minutes, both with two digits. `None` where Windows does not know the language.
#[cfg(windows)]
pub fn time_text(language: &str, at: Moment) -> Option<String> {
    use windows_sys::Win32::Globalization::{GetTimeFormatEx, LOCALE_SSHORTTIME};
    let name = wide(language);
    let pattern = pattern(&name, LOCALE_SSHORTTIME)?;
    let pattern = match pattern.find(['h', 'H']) {
        Some(at) if !pattern[at + 1..].starts_with(['h', 'H']) => format!("{}{}", &pattern[..=at], &pattern[at..]),
        _ => pattern,
    };
    let (time, pattern) = (system_time(at), wide(&pattern));
    // SAFETY: both strings end with a zero and the buffer's length is given.
    text(|to, size| unsafe { GetTimeFormatEx(name.as_ptr(), 0, &time, pattern.as_ptr(), to, size) })
}

/// The day and the short name of the month.
#[cfg(windows)]
pub fn day_text(language: &str, at: Moment) -> Option<String> {
    use windows_sys::Win32::Globalization::{GetDateFormatEx, LOCALE_SMONTHDAY};
    let name = wide(language);
    let pattern = wide(&pattern(&name, LOCALE_SMONTHDAY)?.replace("MMMM", "MMM"));
    let date = system_time(at);
    // SAFETY: as above; the calendar argument must be null.
    text(|to, size| unsafe { GetDateFormatEx(name.as_ptr(), 0, &date, pattern.as_ptr(), to, size, std::ptr::null()) })
}

#[cfg(not(windows))]
pub fn time_text(_: &str, _: Moment) -> Option<String> {
    None
}

#[cfg(not(windows))]
pub fn day_text(_: &str, _: Moment) -> Option<String> {
    None
}

#[cfg(windows)]
fn wide(text: &str) -> Vec<u16> {
    text.encode_utf16().chain([0]).collect()
}

#[cfg(windows)]
fn text(call: impl FnOnce(*mut u16, i32) -> i32) -> Option<String> {
    let mut to = [0u16; 128];
    let written = usize::try_from(call(to.as_mut_ptr(), to.len() as i32)).ok()?;
    (written > 1).then(|| String::from_utf16_lossy(&to[..written - 1]))
}

/// The language's own pattern, without what this user changed for the language of Windows.
#[cfg(windows)]
fn pattern(name: &[u16], what: u32) -> Option<String> {
    use windows_sys::Win32::Globalization::{GetLocaleInfoEx, LOCALE_NOUSEROVERRIDE};
    // SAFETY: the name ends with a zero and the buffer's length is given.
    text(|to, size| unsafe { GetLocaleInfoEx(name.as_ptr(), what | LOCALE_NOUSEROVERRIDE, to, size) })
}

#[cfg(windows)]
fn system_time(at: Moment) -> windows_sys::Win32::Foundation::SYSTEMTIME {
    windows_sys::Win32::Foundation::SYSTEMTIME {
        wYear: at.year,
        wMonth: at.month,
        wDayOfWeek: 0,
        wDay: at.day,
        wHour: at.hour,
        wMinute: at.minute,
        wSecond: 0,
        wMilliseconds: 0,
    }
}

#[cfg(all(test, windows))]
mod tests {
    use super::{day_text, time_text, Moment};

    #[test]
    fn every_language_writes_it_its_own_way() {
        let at = Moment { year: 2026, month: 12, day: 28, hour: 9, minute: 5 };
        let said = |language: &str| (time_text(language, at).unwrap(), day_text(language, at).unwrap());
        for language in ["en-US", "de", "fr", "ja", "ar-EG", "fa", "he", "zh-Hant", "pt-BR", "th", "hi", "ko"] {
            println!("{language}: {:?}", said(language));
        }
        assert_eq!(said("en-US"), ("09:05 AM".into(), "Dec 28".into()));
        assert_eq!(said("de").0, "09:05");
        assert!(said("de").1.starts_with("28. Dez"), "{:?}", said("de"));
        assert!(said("ar-EG").1.contains("28"), "the Gregorian calendar: {:?}", said("ar-EG"));
    }
}
