//! Dynamic range scheduling for one segmented transfer.
//!
//! Each worker owns a slot whose `end` a thief may shorten and whose `current`
//! the worker advances as bytes land. When a worker finishes early it steals the
//! back half of the largest live slot. When a worker gives up (the host refused
//! the extra connection: 429, 503 and the like), its slot is abandoned and the
//! next worker to finish adopts the whole unfinished range -- so a host that
//! allows fewer connections than requested slows the transfer down instead of
//! failing it.

use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::{Arc, Mutex};
use super::planner;

struct Slot {
    /// First byte this slot covers.
    start: u64,
    /// Last byte this slot covers; shortened by steals and adoption.
    end: Arc<AtomicU64>,
    /// Next byte the owning worker will write.
    current: Arc<AtomicU64>,
    /// Includes bytes still in the worker's batch. Claiming a chunk and
    /// shortening an extent serialize on this frontier.
    reserved: Arc<Mutex<u64>>,
    /// The owning worker stopped before reaching `end`.
    abandoned: AtomicBool,
    /// Its bytes now belong to another slot (adopted or absorbed). An explicit
    /// flag, since `end = current - 1` cannot say "empty" for a range starting at byte 0.
    closed: AtomicBool,
    /// Preempted by an adjacent open-ended probe stream before receiving any bytes.
    absorbed: Arc<AtomicBool>,
}

impl Slot {
    fn remaining(&self) -> u64 {
        if self.closed.load(Ordering::Acquire) {
            return 0;
        }
        let cur = self.current.load(Ordering::Acquire);
        let end = self.end.load(Ordering::Acquire);
        if end >= cur { end - cur + 1 } else { 0 }
    }
}

pub struct Trackers {
    pub index: usize,
    pub end: Arc<AtomicU64>,
    pub current: Arc<AtomicU64>,
    reserved: Arc<Mutex<u64>>,
    absorbed: Arc<AtomicBool>,
}

impl Trackers {
    pub fn is_absorbed(&self) -> bool {
        self.absorbed.load(Ordering::Acquire)
    }

    pub fn reserve(&self, offset: u64, len: u64) -> u64 {
        let mut reserved = self.reserved.lock().unwrap();
        if self.absorbed.load(Ordering::Acquire) {
            return 0;
        }
        let end = self.end.load(Ordering::Acquire);
        let allowed = if offset <= end { len.min(end - offset + 1) } else { 0 };
        *reserved = offset + allowed;
        allowed
    }
}

pub struct RangeScheduler {
    slots: Mutex<Vec<Arc<Slot>>>,
    min_steal_bytes: u64,
}

impl RangeScheduler {
    pub fn new(ranges: &[(u64, u64)], min_steal_bytes: u64) -> Self {
        let scheduler = Self { slots: Mutex::new(Vec::new()), min_steal_bytes };
        for &(start, end) in ranges {
            scheduler.add_slot(start, end);
        }
        scheduler
    }

    fn slots(&self) -> Vec<Arc<Slot>> {
        self.slots.lock().map(|slots| slots.clone()).unwrap_or_default()
    }

    /// Register a range (an initial segment or a stolen/adopted one) and hand
    /// back the shared trackers its worker must use.
    pub fn add_slot(&self, start: u64, end: u64) -> Trackers {
        let slot = Arc::new(Slot {
            start,
            end: Arc::new(AtomicU64::new(end)),
            current: Arc::new(AtomicU64::new(start)),
            reserved: Arc::new(Mutex::new(start)),
            abandoned: AtomicBool::new(false),
            closed: AtomicBool::new(false),
            absorbed: Arc::new(AtomicBool::new(false)),
        });
        let trackers = Trackers {
            index: 0,
            end: slot.end.clone(),
            current: slot.current.clone(),
            reserved: slot.reserved.clone(),
            absorbed: slot.absorbed.clone(),
        };
        let mut slots = self.slots.lock().expect("range scheduler lock");
        slots.push(slot);
        Trackers { index: slots.len() - 1, ..trackers }
    }

    /// Extend `index` across the immediately following slot if that slot has
    /// not yet reserved or written any bytes. Used by the open-ended probe
    /// stream to keep reading without paying another handshake.
    pub fn absorb_next(&self, index: usize) -> Option<(u64, u64)> {
        let slots = self.slots();
        let owner = slots.get(index)?;
        if owner.closed.load(Ordering::Acquire) || owner.abandoned.load(Ordering::Acquire) {
            return None;
        }
        let target_start = owner.end.load(Ordering::Acquire).checked_add(1)?;
        for (i, next) in slots.iter().enumerate() {
            if i == index
                || next.start != target_start
                || next.closed.load(Ordering::Acquire)
                || next.abandoned.load(Ordering::Acquire)
                || next.absorbed.load(Ordering::Acquire)
            {
                continue;
            }
            let reserved = next.reserved.lock().unwrap();
            if *reserved != next.start
                || next.current.load(Ordering::Acquire) != next.start
                || next.closed.load(Ordering::Acquire)
                || next.absorbed.load(Ordering::Acquire)
            {
                return None;
            }
            let next_end = next.end.load(Ordering::Acquire);
            if next_end < next.start {
                return None;
            }
            next.absorbed.store(true, Ordering::Release);
            next.closed.store(true, Ordering::Release);
            drop(reserved);
            owner.end.store(next_end, Ordering::Release);
            return Some((next.start, next_end));
        }
        None
    }

    pub fn finish(&self, index: usize) {
        if let Some(slot) = self.slots().get(index) {
            slot.closed.store(true, Ordering::Release);
        }
    }

    /// Bytes `index` still has to write.
    pub fn remaining(&self, index: usize) -> u64 {
        self.slots().get(index).map_or(0, |slot| slot.remaining())
    }

    /// The last byte of `index`, which an adopter inherits.
    pub fn end(&self, index: usize) -> Option<u64> {
        self.slots().get(index).map(|slot| slot.end.load(Ordering::Acquire))
    }

    /// The worker on `index` stopped for good; its unfinished bytes need a new owner.
    pub fn abandon(&self, index: usize) {
        if let Some(slot) = self.slots().get(index) {
            slot.abandoned.store(true, Ordering::Release);
        }
    }

    /// Take over the whole unfinished range of an abandoned slot, if any.
    pub fn adopt(&self) -> Option<(u64, u64)> {
        for slot in self.slots() {
            if !slot.abandoned.load(Ordering::Acquire) || slot.remaining() == 0 {
                continue;
            }
            // Winning this exchange makes us the only adopter of these bytes.
            if slot.abandoned.compare_exchange(true, false, Ordering::AcqRel, Ordering::Relaxed).is_ok() {
                slot.closed.store(true, Ordering::Release);
                let cur = slot.current.load(Ordering::Acquire);
                let end = slot.end.load(Ordering::Acquire);
                return Some((cur, end));
            }
        }
        None
    }

    /// Split the largest live range, pricing every worker at one flow rate.
    pub fn try_priced_split(&self, flow_rate: f64, extra_rate: f64, setup: f64) -> Option<(u64, u64, f64)> {
        let victim = self
            .slots()
            .into_iter()
            .filter(|slot| !slot.abandoned.load(Ordering::Acquire) && !slot.closed.load(Ordering::Acquire))
            .max_by_key(|slot| slot.remaining())?;
        let reserved = victim.reserved.lock().unwrap();
        let cur = (*reserved).max(victim.current.load(Ordering::Acquire));
        let end = victim.end.load(Ordering::Acquire);
        let (split, gain) = planner::split_at(cur, end, self.min_steal_bytes, flow_rate, extra_rate, setup)?;
        victim.end.store(split - 1, Ordering::Release);
        Some((split, end, gain))
    }

    /// Split the range that will finish last, priced at each worker's own rate.
    ///
    /// `rate_of` gives a slot's bytes per second, or `None` while unknown. The
    /// new worker is expected to run at `extra` after `setup` seconds.
    pub fn split_slowest(
        &self,
        rate_of: impl Fn(usize) -> Option<f64>,
        extra: f64,
        setup: f64,
    ) -> Option<(u64, u64, f64)> {
        let (victim, incumbent) = self
            .slots()
            .into_iter()
            .enumerate()
            .filter(|(_, slot)| !slot.abandoned.load(Ordering::Acquire) && !slot.closed.load(Ordering::Acquire))
            .filter(|(_, slot)| slot.remaining() >= 2 * self.min_steal_bytes)
            .filter_map(|(index, slot)| rate_of(index).map(|rate| (slot, rate)))
            .max_by(|(a, x), (b, y)| {
                (a.remaining() as f64 / x).total_cmp(&(b.remaining() as f64 / y))
            })?;
        let reserved = victim.reserved.lock().unwrap();
        let cur = (*reserved).max(victim.current.load(Ordering::Acquire));
        let end = victim.end.load(Ordering::Acquire);
        let (split, gain) = planner::split_at(cur, end, self.min_steal_bytes, incumbent, extra, setup)
            .or_else(|| self.split_near_start(cur, end, incumbent, extra, setup))?;
        victim.end.store(split - 1, Ordering::Release);
        Some((split, end, gain))
    }

    /// Leave a very slow worker only the minimum; the rest goes to a new one.
    fn split_near_start(&self, cur: u64, end: u64, incumbent: f64, extra: f64, setup: f64) -> Option<(u64, f64)> {
        let split = (cur + self.min_steal_bytes).div_ceil(planner::ALIGN) * planner::ALIGN;
        if split + self.min_steal_bytes > end + 1 {
            return None;
        }
        let kept = (split - cur) as f64 / incumbent;
        let given = setup + (end - split + 1) as f64 / extra;
        let gain = (end - cur + 1) as f64 / incumbent - kept.max(given);
        (gain > setup.max(0.025)).then_some((split, gain))
    }

    /// Bytes nobody is going to download: what abandoned slots still hold.
    pub fn orphaned_bytes(&self) -> u64 {
        self.slots()
            .iter()
            .filter(|slot| slot.abandoned.load(Ordering::Acquire))
            .map(|slot| slot.remaining())
            .sum()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const MB: u64 = 1024 * 1024;

    #[test]
    fn a_free_worker_takes_the_back_half_of_the_largest_equal_paced_range() {
        let scheduler = RangeScheduler::new(&[(0, 64 * MB - 1), (64 * MB, 80 * MB - 1)], MB);
        let pace = 8.0 * MB as f64;
        let (start, end, _) = scheduler.split_slowest(|_| Some(pace), pace, 0.0).expect("a split");
        assert_eq!((start, end), (32 * MB, 64 * MB - 1));
    }

    #[test]
    fn splitting_cannot_reassign_bytes_still_in_the_workers_batch() {
        let scheduler = RangeScheduler::new(&[], MB);
        let worker = scheduler.add_slot(0, 16 * MB - 1);
        assert_eq!(worker.reserve(0, 12 * MB), 12 * MB);
        assert_eq!(worker.current.load(Ordering::Acquire), 0);
        let (start, end, _) = scheduler.try_priced_split(MB as f64, MB as f64, 0.0).unwrap();
        assert_eq!((start, end), (14 * MB, 16 * MB - 1));
        assert_eq!(worker.reserve(12 * MB, 4 * MB), 2 * MB);
    }

    #[test]
    fn the_range_that_would_finish_last_is_split_not_the_biggest() {
        let scheduler = RangeScheduler::new(&[(0, 64 * MB - 1), (64 * MB, 96 * MB - 1)], MB);
        // 64 MB at 32 MB/s is 2 s of work; 32 MB at 1 MB/s is 32 s.
        let rate = |index| Some([32.0, 1.0][index] * MB as f64);
        let (start, end, gain) = scheduler.split_slowest(rate, 32.0 * MB as f64, 0.1).unwrap();
        assert_eq!(end, 96 * MB - 1);
        assert!(start <= 66 * MB, "the slow worker keeps about a second of work, not half: {start}");
        assert!(gain > 25.0);
    }

    #[test]
    fn a_split_that_cannot_pay_for_its_connection_is_refused() {
        let scheduler = RangeScheduler::new(&[(0, 8 * MB - 1)], MB);
        assert_eq!(scheduler.split_slowest(|_| Some(64.0 * MB as f64), 64.0 * MB as f64, 1.0), None);
        assert_eq!(scheduler.split_slowest(|_| None, MB as f64, 0.1), None, "an unknown rate is not split");
    }

    #[test]
    fn an_abandoned_range_is_adopted_whole_and_only_once() {
        let scheduler = RangeScheduler::new(&[(0, 99), (100, 199)], MB);
        scheduler.slots()[1].current.store(150, Ordering::Release); // it got halfway
        scheduler.abandon(1);
        assert_eq!(scheduler.orphaned_bytes(), 50);
        assert_eq!(scheduler.adopt(), Some((150, 199)));
        assert_eq!(scheduler.adopt(), None, "the same bytes must not be handed out twice");
        assert_eq!(scheduler.orphaned_bytes(), 0);
    }

    #[test]
    fn abandoned_ranges_are_not_split_by_thieves() {
        let scheduler = RangeScheduler::new(&[(0, 64 * MB - 1)], 8 * MB);
        scheduler.abandon(0);
        assert_eq!(scheduler.split_slowest(|_| Some(1.0), 1.0, 0.0), None);
        assert_eq!(scheduler.adopt(), Some((0, 64 * MB - 1)));
    }

    #[test]
    fn a_range_starting_at_byte_zero_is_adopted_only_once() {
        // Emptying by "end = current - 1" left byte 0 adoptable forever: a
        // strict host then saw 232,000 one-byte requests.
        let scheduler = RangeScheduler::new(&[(0, 99), (100, 199)], MB);
        scheduler.abandon(0);
        assert_eq!(scheduler.adopt(), Some((0, 99)));
        assert_eq!(scheduler.adopt(), None);
        assert_eq!(scheduler.orphaned_bytes(), 0);
    }

    #[test]
    fn stolen_ranges_get_their_own_slot() {
        let scheduler = RangeScheduler::new(&[(0, 99)], MB);
        let trackers = scheduler.add_slot(100, 199);
        assert_eq!(trackers.index, 1);
        trackers.current.store(120, Ordering::Release);
        scheduler.abandon(1);
        assert_eq!(scheduler.adopt(), Some((120, 199)));
    }

    #[test]
    fn probe_stream_absorbs_unstarted_adjacent_slot() {
        let scheduler = RangeScheduler::new(&[], MB);
        let first = scheduler.add_slot(0, MB - 1);
        let second = scheduler.add_slot(MB, 2 * MB - 1);
        assert_eq!(scheduler.absorb_next(first.index), Some((MB, 2 * MB - 1)));
        assert_eq!(first.end.load(Ordering::Acquire), 2 * MB - 1);
        assert!(second.is_absorbed());
        assert_eq!(second.reserve(MB, 1024), 0);
        assert_eq!(scheduler.remaining(second.index), 0);
    }

    #[test]
    fn probe_stream_does_not_absorb_started_adjacent_slot() {
        let scheduler = RangeScheduler::new(&[], MB);
        let first = scheduler.add_slot(0, MB - 1);
        let second = scheduler.add_slot(MB, 2 * MB - 1);
        assert_eq!(second.reserve(MB, 4096), 4096);
        assert_eq!(scheduler.absorb_next(first.index), None);
        assert_eq!(first.end.load(Ordering::Acquire), MB - 1);
        assert!(!second.is_absorbed());
    }
}
