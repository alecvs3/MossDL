//! Reading a host's refusals, and how far to back off because of them.
use super::ranges::DROPPED;
use std::time::{Duration, Instant};

/// Pause before asking a host that refused a connection for one more.
const COOLDOWN: Duration = Duration::from_secs(5);
const COOLDOWN_MAX: Duration = Duration::from_secs(60);

/// How many connections the default schedule may use right now. A refusal
/// drops it to what is working; it grows back by one per quiet cooldown, so one
/// transient error does not leave the rest of a file on a single connection.
pub struct Allowance {
    pub width: usize,
    limit: usize,
    next: Option<Instant>,
    cooldown: Duration,
    refused_at: Option<Instant>,
}

impl Allowance {
    pub fn new(limit: usize) -> Self {
        Self { width: limit, limit, next: None, cooldown: COOLDOWN, refused_at: None }
    }

    pub fn refused(&mut self, now: Instant, working: usize, retry_after: Option<Duration>) {
        self.width = self.width.min(working.max(1));
        // Connections refused together are one answer, not several.
        let burst = self.refused_at.is_some_and(|at| now.duration_since(at) < Duration::from_secs(1));
        if self.refused_at.is_some() && !burst {
            self.cooldown = (self.cooldown * 2).min(COOLDOWN_MAX);
        }
        self.refused_at = Some(now);
        self.next = Some(now + self.cooldown.max(retry_after.unwrap_or_default()));
    }

    pub fn grow(&mut self, now: Instant) -> bool {
        if self.width >= self.limit || self.next.is_none_or(|next| now < next) {
            return false;
        }
        self.width += 1;
        self.next = Some(now + self.cooldown);
        true
    }

    pub fn cooling(&self, now: Instant) -> bool {
        self.refused_at.is_some_and(|at| now.duration_since(at) < self.cooldown)
    }
}

/// The scope-wide cooldown the adaptive planner applies, for explicit limits.
pub fn retry_after_refusal(error: &str) -> Option<Duration> {
    let (_, detail) = error.split_once(':')?;
    let (status, seconds) = detail.split_once(':')?;
    if !matches!(status, "429" | "503" | "509") {
        return None;
    }
    let seconds = seconds.split_whitespace().next()?.parse::<f64>().ok()?;
    Some(Duration::from_secs_f64(seconds.clamp(2.0, 120.0)))
}

/// The status code of a structured refusal, if the error is one.
fn refusal_status(error: &str) -> Option<u16> {
    error.split(':').nth(1)?.parse().ok()
}

/// True for answers that mean "too many connections" rather than "not you".
pub fn host_limit_signal(error: &str) -> bool {
    !error.starts_with(DROPPED) && refusal_status(error).is_some_and(|status| status == 429 || status >= 500)
}

/// The wait the host asked for, whatever the status.
pub fn explicit_wait(error: &str) -> Option<Duration> {
    let seconds: f64 = error.split(':').nth(2)?.split_whitespace().next()?.parse().ok()?;
    (seconds > 0.0).then(|| Duration::from_secs_f64(seconds.min(120.0)))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_refusal_lowers_the_width_and_it_recovers_one_at_a_time() {
        let start = Instant::now();
        let mut allowance = Allowance::new(8);
        assert!(!allowance.grow(start), "nothing to recover");
        for working in [7, 6, 5] {
            allowance.refused(start, working, None); // one burst
        }
        assert_eq!((allowance.width, allowance.cooldown), (5, COOLDOWN));
        assert!(!allowance.grow(start + Duration::from_secs(4)));
        assert!(allowance.grow(start + COOLDOWN));
        assert_eq!(allowance.width, 6);
        assert!(!allowance.grow(start + COOLDOWN), "one per cooldown");
        allowance.refused(start + COOLDOWN * 2, 5, Some(Duration::from_secs(30)));
        assert_eq!((allowance.width, allowance.cooldown), (5, COOLDOWN * 2));
        assert!(!allowance.grow(start + COOLDOWN * 2 + Duration::from_secs(29)));
        assert!(allowance.grow(start + COOLDOWN * 2 + Duration::from_secs(30)));
    }

    #[test]
    fn only_limit_style_answers_teach_a_host_cap() {
        for error in ["THROTTLED:429:0.000", "RETRYABLE:500:0.000", "RETRYABLE:503:2.000 busy", "THROTTLED:509:0.000"] {
            assert!(host_limit_signal(error), "{error}");
        }
        for error in ["THROTTLED:403:0.000", "AUTH:401:0.000", "RETRYABLE:408:0.000", "RANGE_DROPPED reset: peer"] {
            assert!(!host_limit_signal(error), "{error}");
        }
        assert_eq!(explicit_wait("RETRYABLE:503:2.500 busy"), Some(Duration::from_millis(2500)));
        assert_eq!(explicit_wait("RETRYABLE:500:0.000"), None);
    }
}
