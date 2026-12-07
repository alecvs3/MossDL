//! How fast each connection is going, and which ones are worth replacing.
//!
//! A connection far below its fair share of what the link has shown is closed
//! and its range reopened on a fresh one. The comparison is with a share of the
//! link rather than with the best connection alone: eight connections on a
//! saturated link are all "slow" next to one that had it to itself. Nothing is
//! judged while the disk, a speed cap or a refusing host explains the pace.
use std::collections::VecDeque;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::Arc;
use std::time::{Duration, Instant};

/// A connection is only judged on this much continuous receiving.
pub const GRACE: Duration = Duration::from_secs(2);
/// Shed below this fraction of a fair share (1 / 3.0 = 33%).
const RATIO: f64 = 3.0;
/// Not worth reconnecting for less work than this.
const WORTH: f64 = 2.0;
/// Shortest window a rate is taken over.
const WINDOW: Duration = Duration::from_millis(500);
/// Aggregate throughput is compared over windows of this length.
const LINK_WINDOW: Duration = Duration::from_secs(1);
/// Replacements allowed per range and per transfer.
pub const PER_RANGE: u8 = 3;
pub const PER_TRANSFER: u32 = 16;
/// Replacements no faster than what they replaced before giving up on it.
const FUTILE: u32 = 2;

/// Bytes one worker has received, counted as they arrive.
#[derive(Default)]
pub struct Pace(AtomicU64);

impl Pace {
    pub fn add(&self, bytes: u64) {
        self.0.fetch_add(bytes, Ordering::Relaxed);
    }
}

/// The driver's recent samples of one worker.
pub struct Track {
    pub pace: Arc<Pace>,
    samples: VecDeque<(Instant, u64)>,
    last_sample: Option<(Instant, u64)>,
    ewma_rate: Option<f64>,
    started: Instant,
    /// The rate of the connection this one replaced.
    pub replaces: Option<f64>,
    /// How often this range's connection has been replaced already.
    pub sheds: u8,
}

impl Track {
    pub fn new(now: Instant) -> Self {
        Self {
            pace: Arc::default(),
            samples: VecDeque::new(),
            last_sample: None,
            ewma_rate: None,
            started: now,
            replaces: None,
            sheds: 0,
        }
    }

    /// Samples start at the first byte, so waiting for a reply is not slowness.
    pub fn sample(&mut self, now: Instant) {
        let bytes = self.pace.0.load(Ordering::Relaxed);
        if bytes == 0 {
            return;
        }
        if let Some((prev_t, prev_b)) = self.last_sample {
            let dt = now.duration_since(prev_t).as_secs_f64();
            if dt >= 0.01 {
                let inst = bytes.saturating_sub(prev_b) as f64 / dt;
                // Adaptive EWMA with tau = 250 ms reacts quickly to stalls/drops.
                let alpha = 1.0 - (-dt / 0.25).exp();
                self.ewma_rate = Some(match self.ewma_rate {
                    Some(prev) => alpha * inst + (1.0 - alpha) * prev,
                    None => inst,
                });
            }
        }
        self.last_sample = Some((now, bytes));
        self.samples.push_back((now, bytes));
        while self.samples.len() > 2 && now.duration_since(self.samples[1].0) >= GRACE {
            self.samples.pop_front();
        }
    }

    fn span(&self) -> Duration {
        match (self.samples.front(), self.samples.back()) {
            (Some(first), Some(last)) => last.0.duration_since(first.0),
            _ => Duration::ZERO,
        }
    }

    /// Bytes per second over the recent window, once there is one.
    pub fn rate(&self) -> Option<f64> {
        let span = self.span();
        if span < WINDOW {
            return None;
        }
        Some((self.samples.back()?.1 - self.samples.front()?.1) as f64 / span.as_secs_f64())
    }

    /// Fast exponentially-weighted rate (tau = 250 ms) for responsive scheduling.
    pub fn fast_rate(&self) -> Option<f64> {
        self.ewma_rate.filter(|r| r.is_finite() && *r > 0.0).or_else(|| self.rate())
    }

    /// The rate to plan with: a worker that has long had no byte is stuck, not
    /// unknown, so its range can be given to someone else.
    pub fn planning_rate(&self, now: Instant, setup: f64, typical: f64) -> Option<f64> {
        if let Some(rate) = self.rate() {
            return Some(rate.max(1.0));
        }
        let waited = now.duration_since(self.started).as_secs_f64();
        (self.samples.is_empty() && waited > (2.0 * setup).max(1.0)).then_some((typical / 16.0).max(1.0))
    }

    fn settled(&self) -> bool {
        self.span() >= GRACE
    }
}

/// The middle of the measured rates: what a new connection can be expected to do.
pub fn typical(rates: impl Iterator<Item = f64>) -> Option<f64> {
    let mut rates: Vec<f64> = rates.filter(|rate| *rate > 0.0).collect();
    rates.sort_by(f64::total_cmp);
    rates.get(rates.len() / 2).copied()
}

/// What the link has shown it can do, and whether replacing helps on it.
pub struct Meter {
    best_one: f64,
    best_link: f64,
    window: (Instant, u64),
    disk_held: Option<Instant>,
    pub sheds: u32,
    futile: u32,
}

impl Meter {
    pub fn new(now: Instant) -> Self {
        Self { best_one: 0.0, best_link: 0.0, window: (now, 0), disk_held: None, sheds: 0, futile: 0 }
    }

    /// The disk made a connection wait: no pace around now means anything.
    pub fn held(&mut self, now: Instant) {
        self.disk_held = Some(now);
    }

    fn disk_explains(&self, now: Instant) -> bool {
        self.disk_held.is_some_and(|at| now.duration_since(at) < GRACE)
    }

    /// Take in a tick's totals. `received` is the transfer's running byte count.
    pub fn observe<'a>(&mut self, now: Instant, received: u64, tracks: impl Iterator<Item = &'a mut Track>) {
        let held = self.disk_explains(now);
        for track in tracks {
            let Some(rate) = track.rate() else { continue };
            if !held {
                self.best_one = self.best_one.max(rate);
            }
            if track.settled() {
                if let Some(old) = track.replaces.take() {
                    if rate < old * 1.5 {
                        self.futile += 1;
                    }
                }
            }
        }
        let span = now.duration_since(self.window.0);
        if span >= LINK_WINDOW {
            if !held {
                let rate = received.saturating_sub(self.window.1) as f64 / span.as_secs_f64();
                self.best_link = self.best_link.max(rate);
            }
            self.window = (now, received);
        }
    }

    /// Why no connection should be replaced right now, if so.
    pub fn withheld(&self, now: Instant) -> Option<&'static str> {
        if self.disk_explains(now) {
            Some("disk_held")
        } else if self.futile >= FUTILE {
            Some("replacements_no_faster")
        } else if self.sheds >= PER_TRANSFER {
            Some("shed_limit")
        } else {
            None
        }
    }

    pub fn too_slow(&self, track: &Track, left: u64, receiving: usize) -> Option<f64> {
        let rate = track.rate()?;
        let bar = fair_share(self.best_one, self.best_link, receiving);
        let slow = track.settled()
            && track.sheds < PER_RANGE
            && rate * RATIO < bar
            && left as f64 > rate * WORTH;
        slow.then_some(rate)
    }

    /// Endgame tail hedge: when a straggler holds an unsplittable tail
    /// (`< 16 MiB`) and its ETA exceeds both `1.2 s` and `2.2x` the expected
    /// peer finish time `setup + left / best_one`, race it on a fresh socket.
    pub fn tail_hedge(&self, track: &Track, left: u64, setup: f64) -> Option<f64> {
        const TAIL_MAX_BYTES: u64 = 16 * 1024 * 1024;
        const TAIL_MIN_ETA_S: f64 = 1.2;
        const TAIL_RATIO: f64 = 2.2;
        if left == 0 || left >= TAIL_MAX_BYTES || self.best_one <= 0.0 || track.sheds >= PER_RANGE {
            return None;
        }
        let rate = track.rate()?;
        if rate <= 0.0 {
            return None;
        }
        let incumbent_eta = left as f64 / rate;
        let peer_eta = setup.max(0.02) + left as f64 / self.best_one;
        (incumbent_eta > TAIL_MIN_ETA_S && incumbent_eta > TAIL_RATIO * peer_eta).then_some(rate)
    }
}

/// One connection's share of the best the link has done, never more than the
/// best any single connection has done.
fn fair_share(one: f64, link: f64, receiving: usize) -> f64 {
    one.min(link.max(one) / receiving.max(1) as f64)
}

#[cfg(test)]
mod tests {
    use super::*;

    const MIB: u64 = 1024 * 1024;

    /// A worker sampled every 250 ms for `seconds` at `rate` bytes per second.
    fn track(start: Instant, seconds: f64, rate: f64) -> Track {
        let mut track = Track::new(start);
        for tick in 0..=(seconds * 4.0) as u32 {
            let target = (rate * f64::from(tick) / 4.0) as u64 + 1;
            track.pace.0.store(target, Ordering::Relaxed);
            track.sample(start + Duration::from_millis(250) * tick);
        }
        track
    }

    fn meter(start: Instant, fast: f64, link: f64) -> Meter {
        Meter { best_one: fast, best_link: link, ..Meter::new(start) }
    }

    #[test]
    fn a_connection_far_below_its_share_is_slow() {
        let start = Instant::now();
        let meter = meter(start, 8e6, 32e6);
        assert!(meter.too_slow(&track(start, 3.0, 1e6), 64 * MIB, 4).is_some());
        assert!(meter.too_slow(&track(start, 3.0, 3e6), 64 * MIB, 4).is_none(), "above a quarter share");
        assert!(meter.too_slow(&track(start, 1.0, 1e6), 64 * MIB, 4).is_none(), "still within the grace");
        assert!(meter.too_slow(&track(start, 3.0, 1e6), MIB, 4).is_none(), "nearly done");
        let mut replaced = track(start, 3.0, 1e6);
        replaced.sheds = PER_RANGE;
        assert!(meter.too_slow(&replaced, 64 * MIB, 4).is_none(), "replaced often enough");
    }

    #[test]
    fn a_full_link_shared_evenly_sheds_nobody() {
        let start = Instant::now();
        // One connection once had the whole 16 MB/s link to itself.
        let meter = meter(start, 16e6, 16e6);
        assert!(meter.too_slow(&track(start, 3.0, 2e6), 64 * MIB, 8).is_none());
    }

    #[test]
    fn a_worker_that_never_got_a_byte_is_planned_around_but_not_shed() {
        let start = Instant::now();
        let mut silent = Track::new(start);
        let later = start + Duration::from_secs(3);
        silent.sample(later);
        assert_eq!(silent.rate(), None);
        assert_eq!(silent.planning_rate(start, 0.1, 16e6), None);
        assert_eq!(silent.planning_rate(later, 0.1, 16e6), Some(1e6));
        assert!(meter(start, 8e6, 32e6).too_slow(&silent, 64 * MIB, 4).is_none());
    }

    #[test]
    fn disk_waits_and_useless_replacements_stop_the_shedding() {
        let start = Instant::now();
        let mut meter = meter(start, 8e6, 32e6);
        assert_eq!(meter.withheld(start), None);
        meter.held(start);
        assert_eq!(meter.withheld(start + Duration::from_secs(1)), Some("disk_held"));
        let later = start + Duration::from_secs(3);
        assert_eq!(meter.withheld(later), None);
        for _ in 0..FUTILE {
            let mut again = track(start, 3.0, 1e6);
            again.replaces = Some(1e6);
            meter.observe(later, 0, std::iter::once(&mut again));
        }
        assert_eq!(meter.withheld(later), Some("replacements_no_faster"));
    }

    #[test]
    fn typical_is_the_middle_rate() {
        assert_eq!(typical([1.0, 9.0, 3.0].into_iter()), Some(3.0));
        assert_eq!(typical(std::iter::empty()), None);
    }

    #[test]
    fn endgame_tail_hedge_catches_straggler_in_wan_blind_spot() {
        let start = Instant::now();
        let meter = meter(start, 16.0 * MIB as f64, 48.0 * MIB as f64);
        let crawling = track(start, 1.0, 100.0 * 1024.0); // 100 KiB/s -> 15 s ETA on 1.5 MiB
        assert!(meter.tail_hedge(&crawling, 1536 * 1024, 0.05).is_some());
        // WAN blind spot: 8 MiB left at 2 MiB/s (4.0 s ETA) vs 0.4 s setup + 0.5 s = 0.9 s peer.
        let wan_straggler = track(start, 1.0, 2.0 * MIB as f64);
        assert!(meter.tail_hedge(&wan_straggler, 8 * MIB, 0.4).is_some());
        let healthy = track(start, 1.0, 4.0 * MIB as f64); // 0.375 s ETA -> leave alone
        assert!(meter.tail_hedge(&healthy, 1536 * 1024, 0.05).is_none());
        // Ranges >= 16 MiB are handled by normal split/shed, not endgame tail hedge.
        assert!(meter.tail_hedge(&crawling, 16 * MIB, 0.05).is_none());
    }
}
