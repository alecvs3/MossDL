//! When to ask again after a refused or dropped request.
use reqwest::header::{HeaderMap, RETRY_AFTER};
use std::time::{Duration, SystemTime, UNIX_EPOCH};

/// Longest wait a server can impose on one retry.
const MAX_WAIT: f64 = 120.0;
/// The first retry after a dropped connection: the host did not refuse us.
const FIRST_DROP_WAIT: f64 = 0.1;

/// Decorrelated backoff mirror of `reliability.decorrelated_jitter`.
#[derive(Default)]
pub struct Backoff {
    previous: f64,
}

impl Backoff {
    pub fn next(&mut self, base: f64, cap: f64) -> f64 {
        let upper = (self.previous * 3.0).clamp(base, cap);
        let delay = base + (upper - base) * pseudo_random_unit();
        self.previous = delay;
        delay
    }

    /// Nearly immediate once, then the usual backoff.
    fn after_drop(&mut self) -> f64 {
        if self.previous == 0.0 {
            self.previous = FIRST_DROP_WAIT;
            return FIRST_DROP_WAIT;
        }
        self.next(1.0, 60.0)
    }
}

pub async fn sleep_retry(response: Option<&reqwest::Response>, backoff: &mut Backoff) {
    let seconds = match response {
        Some(response) => parse_retry_after(response.headers()).unwrap_or_else(|| backoff.next(1.0, 60.0)),
        None => backoff.after_drop(),
    };
    tokio::time::sleep(Duration::from_secs_f64(seconds.min(MAX_WAIT))).await;
}

/// Seconds to wait, from either form of Retry-After (a delay or a date).
pub fn parse_retry_after(headers: &HeaderMap) -> Option<f64> {
    let value = headers.get(RETRY_AFTER)?.to_str().ok()?.trim();
    if let Ok(seconds) = value.parse::<f64>() {
        return (seconds.is_finite() && seconds >= 0.0).then_some(seconds);
    }
    let now = SystemTime::now().duration_since(UNIX_EPOCH).ok()?.as_secs_f64();
    Some((http_date(value)? as f64 - now).max(0.0))
}

/// Unix seconds of an IMF-fixdate such as `Sun, 06 Nov 1994 08:49:37 GMT`.
fn http_date(value: &str) -> Option<i64> {
    const MONTHS: [&str; 12] = [
        "Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec",
    ];
    let fields: Vec<&str> = value.split_whitespace().collect();
    let [_, day, month, year, time, "GMT"] = fields[..] else {
        return None;
    };
    let day: i64 = day.parse().ok().filter(|day| (1..=31).contains(day))?;
    let month = MONTHS.iter().position(|name| *name == month)? as i64 + 1;
    let year: i64 = year.parse().ok().filter(|year| (1970..=9999).contains(year))?;
    let clock: Vec<i64> = time.split(':').map(|part| part.parse().ok()).collect::<Option<_>>()?;
    let [hour @ 0..=23, minute @ 0..=59, second @ 0..=60] = clock[..] else {
        return None;
    };
    // Days since 1970-01-01, counting years from March so leap days come last.
    let shifted = if month <= 2 { year - 1 } else { year };
    let era = shifted / 400;
    let year_of_era = shifted - era * 400;
    let day_of_year = (153 * ((month + 9) % 12) + 2) / 5 + day - 1;
    let day_of_era = year_of_era * 365 + year_of_era / 4 - year_of_era / 100 + day_of_year;
    let days = era * 146_097 + day_of_era - 719_468;
    Some(days * 86_400 + hour * 3600 + minute * 60 + second)
}

fn pseudo_random_unit() -> f64 {
    let nanos = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|duration| duration.subsec_nanos())
        .unwrap_or(0);
    (nanos % 1_000_000) as f64 / 1_000_000.0
}

#[cfg(test)]
mod tests {
    use super::*;

    fn retry_after(value: &str) -> Option<f64> {
        let mut headers = HeaderMap::new();
        headers.insert(RETRY_AFTER, value.parse().unwrap());
        parse_retry_after(&headers)
    }

    #[test]
    fn http_dates_become_unix_seconds() {
        assert_eq!(http_date("Sun, 06 Nov 1994 08:49:37 GMT"), Some(784_111_777));
        assert_eq!(http_date("Thu, 01 Jan 1970 00:00:00 GMT"), Some(0));
        assert_eq!(http_date("Thu, 29 Feb 2024 12:00:00 GMT"), Some(1_709_208_000));
        for bad in ["", "soon", "Sun, 06 Nov 1994 08:49:37 PST", "Sun, 06 Foo 1994 08:49:37 GMT",
                    "Sun, 06 Nov 1994 25:49:37 GMT"] {
            assert_eq!(http_date(bad), None, "{bad}");
        }
    }

    #[test]
    fn both_forms_of_retry_after_are_honoured() {
        assert_eq!(retry_after("7"), Some(7.0));
        assert_eq!(retry_after("-1"), None);
        assert_eq!(retry_after("nan"), None);
        // A date already past means now, not never.
        assert_eq!(retry_after("Sun, 06 Nov 1994 08:49:37 GMT"), Some(0.0));
        assert!(retry_after("Fri, 31 Dec 9999 23:59:59 GMT").unwrap() > 1e9);
    }

    #[test]
    fn a_drop_retries_at_once_then_backs_off() {
        let mut backoff = Backoff::default();
        assert_eq!(backoff.after_drop(), FIRST_DROP_WAIT);
        assert!(backoff.after_drop() >= 1.0);
        // A refusal is never retried at once.
        assert!(Backoff::default().next(1.0, 60.0) >= 1.0);
    }
}
