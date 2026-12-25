//! Dynamic range scheduling for one segmented transfer.
//!
//! Each worker owns a slot whose `end` a thief may shorten and whose `current`
//! the worker advances as bytes land. When a worker finishes early it steals the
//! back half of the largest live slot (or pulls a decaying factoring chunk from
//! the back of the forward probe stream in bi-directional factoring mode). When
//! a worker gives up (the host refused the extra connection: 429, 503 and the
//! like), its slot is abandoned and the next worker to finish adopts the whole
//! unfinished range -- so a host that allows fewer connections than requested
//! slows the transfer down instead of failing it.

use super::planner;
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::{Arc, RwLock};

/// Bit 63 marks a slot absorbed by an adjacent open-ended probe stream.
const ABSORBED_BIT: u64 = 1u64 << 63;
/// Bit 62 is a brief coordination bit held only during boundary updates
/// (`split`, `pull_back_chunk`, `extend_slot_to`), never during normal chunk
/// reservations.
const LOCK_BIT: u64 = 1u64 << 62;
/// Bits 48..62 carry a 14-bit epoch incremented on every boundary update so
/// lock-free `reserve()` CAS loops are completely immune to ABA.
const EPOCH_SHIFT: u32 = 48;
const EPOCH_MASK: u64 = 0x3FFF << EPOCH_SHIFT;
/// Bits 0..48 store the reserved byte offset (supports files up to 256 TiB).
const OFFSET_MASK: u64 = (1u64 << EPOCH_SHIFT) - 1;
/// Page alignment for `pull_back_chunk` boundaries (`FILE_FLAG_NO_BUFFERING`).
const PAGE_ALIGN: u64 = 4096;

#[inline]
fn decode_offset(raw: u64) -> u64 {
    raw & OFFSET_MASK
}

#[inline]
fn bump_epoch(raw: u64) -> u64 {
    let epoch = ((raw & EPOCH_MASK) >> EPOCH_SHIFT).wrapping_add(1) & 0x3FFF;
    (raw & !(EPOCH_MASK | LOCK_BIT)) | (epoch << EPOCH_SHIFT)
}

struct ReservedGuard<'a> {
    atom: &'a AtomicU64,
    locked_raw: u64,
}

impl<'a> ReservedGuard<'a> {
    fn lock(atom: &'a AtomicU64) -> Self {
        loop {
            let raw = atom.load(Ordering::Acquire);
            if (raw & LOCK_BIT) != 0 {
                std::hint::spin_loop();
                continue;
            }
            let locked = raw | LOCK_BIT;
            if atom
                .compare_exchange_weak(raw, locked, Ordering::AcqRel, Ordering::Acquire)
                .is_ok()
            {
                return Self {
                    atom,
                    locked_raw: locked,
                };
            }
        }
    }

    #[inline]
    fn offset(&self) -> u64 {
        decode_offset(self.locked_raw)
    }

    #[inline]
    fn is_absorbed(&self) -> bool {
        (self.locked_raw & ABSORBED_BIT) != 0
    }
}

impl Drop for ReservedGuard<'_> {
    fn drop(&mut self) {
        let next = bump_epoch(self.locked_raw);
        self.atom.store(next, Ordering::Release);
    }
}

struct Slot {
    /// First byte this slot covers.
    start: u64,
    /// Last byte this slot covers; shortened by steals, factoring pulls, and adoption.
    end: Arc<AtomicU64>,
    /// Next byte the owning worker will write.
    current: Arc<AtomicU64>,
    /// Packed `(ABSORBED_BIT | LOCK_BIT | EPOCH | reserved_offset)` frontier.
    /// Claiming a chunk is lock-free; shortening/extending an extent serializes
    /// briefly via `LOCK_BIT` + `EPOCH` with zero ABA.
    reserved: Arc<AtomicU64>,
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
    reserved: Arc<AtomicU64>,
    absorbed: Arc<AtomicBool>,
}

impl Trackers {
    pub fn is_absorbed(&self) -> bool {
        self.absorbed.load(Ordering::Acquire)
    }

    /// Lock-free reservation of up to `len` bytes starting at `offset`,
    /// bounded atomically against concurrent boundary updates (`end`).
    pub fn reserve(&self, offset: u64, len: u64) -> u64 {
        loop {
            let raw = self.reserved.load(Ordering::Acquire);
            if (raw & ABSORBED_BIT) != 0 || self.absorbed.load(Ordering::Acquire) {
                return 0;
            }
            if (raw & LOCK_BIT) != 0 {
                std::hint::spin_loop();
                continue;
            }
            let end = self.end.load(Ordering::Acquire);
            let allowed = if offset <= end { len.min(end - offset + 1) } else { 0 };
            let next_offset = (offset + allowed) & OFFSET_MASK;
            let next = (raw & EPOCH_MASK) | next_offset;
            if self
                .reserved
                .compare_exchange_weak(raw, next, Ordering::AcqRel, Ordering::Acquire)
                .is_ok()
            {
                return allowed;
            }
        }
    }
}

pub struct RangeScheduler {
    slots: RwLock<Vec<Arc<Slot>>>,
    min_steal_bytes: u64,
}

impl RangeScheduler {
    pub fn new(ranges: &[(u64, u64)], min_steal_bytes: u64) -> Self {
        let scheduler = Self {
            slots: RwLock::new(Vec::new()),
            min_steal_bytes,
        };
        for &(start, end) in ranges {
            scheduler.add_slot(start, end);
        }
        scheduler
    }

    /// Register a range (an initial segment or a stolen/adopted one) and hand
    /// back the shared trackers its worker must use.
    pub fn add_slot(&self, start: u64, end: u64) -> Trackers {
        let slot = Arc::new(Slot {
            start,
            end: Arc::new(AtomicU64::new(end)),
            current: Arc::new(AtomicU64::new(start)),
            reserved: Arc::new(AtomicU64::new(start & OFFSET_MASK)),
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
        let mut slots = self.slots.write().expect("range scheduler lock");
        slots.push(slot);
        Trackers { index: slots.len() - 1, ..trackers }
    }

    /// Extend `index` across the immediately following slot if that slot has
    /// not yet reserved or written any bytes. Used by the open-ended probe
    /// stream to keep reading without paying another handshake.
    pub fn absorb_next(&self, index: usize) -> Option<(u64, u64)> {
        let slots = self.slots.read().ok()?;
        let owner = slots.get(index)?;
        if owner.closed.load(Ordering::Acquire) || owner.abandoned.load(Ordering::Acquire) {
            return None;
        }
        // Hold the owner's boundary: a thief shortening it now would hand out
        // bytes this extension takes back.
        let _owner_guard = ReservedGuard::lock(&owner.reserved);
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
            let guard = ReservedGuard::lock(&next.reserved);
            if guard.is_absorbed()
                || guard.offset() != next.start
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
            // Mark ABSORBED_BIT permanently before releasing LOCK_BIT.
            let absorbed_raw = bump_epoch(guard.locked_raw | ABSORBED_BIT);
            next.reserved.store(absorbed_raw, Ordering::Release);
            std::mem::forget(guard);
            owner.end.store(next_end, Ordering::Release);
            return Some((next.start, next_end));
        }
        None
    }

    /// Pull a self-terminating factoring chunk from the back of the forward
    /// slot `forward_index`, tightening its `end` atomically to `chunk_start - 1`.
    ///
    /// Chunk start is aligned to 4 KiB (`PAGE_ALIGN`) for zero-copy
    /// `FILE_FLAG_NO_BUFFERING` writes, and always leaves at least `min_chunk`
    /// bytes ahead of the forward worker's reservation frontier.
    pub fn pull_back_chunk(
        &self,
        forward_index: usize,
        chunk_size: u64,
        min_chunk: u64,
    ) -> Option<(u64, u64)> {
        let slots = self.slots.read().ok()?;
        let forward = slots.get(forward_index)?;
        if forward.closed.load(Ordering::Acquire) || forward.abandoned.load(Ordering::Acquire) {
            return None;
        }
        let _guard = ReservedGuard::lock(&forward.reserved);
        if forward.closed.load(Ordering::Acquire) || forward.abandoned.load(Ordering::Acquire) {
            return None;
        }
        let cur = _guard.offset().max(forward.current.load(Ordering::Acquire));
        let end = forward.end.load(Ordering::Acquire);
        if end < cur {
            return None;
        }
        let rem = end - cur + 1;
        let min_chunk = min_chunk.max(PAGE_ALIGN);
        if rem < min_chunk.saturating_mul(2) {
            return None;
        }
        let take = chunk_size.clamp(min_chunk, rem - min_chunk);
        let raw_start = (end + 1).saturating_sub(take);
        // Prefer rounding up to a 4 KiB page boundary so the chunk stays <= `take`,
        // falling back to rounding down if rounding up leaves less than `min_chunk`.
        let up = raw_start.div_ceil(PAGE_ALIGN) * PAGE_ALIGN;
        let down = (raw_start / PAGE_ALIGN) * PAGE_ALIGN;
        let chunk_start = if up >= cur + min_chunk && up <= end && end - up + 1 >= min_chunk {
            up
        } else if down >= cur + min_chunk && down <= end && end - down + 1 >= min_chunk {
            down
        } else {
            return None;
        };
        forward.end.store(chunk_start - 1, Ordering::Release);
        Some((chunk_start, end))
    }

    /// Extend a still-active slot's `end` upward (used for zero-restart
    /// `UNEXPECTED_200` takeover when Worker 0 is already streaming from byte 0).
    pub fn extend_slot_to(&self, index: usize, new_end: u64) -> bool {
        let Ok(slots) = self.slots.read() else {
            return false;
        };
        let Some(slot) = slots.get(index) else {
            return false;
        };
        let _guard = ReservedGuard::lock(&slot.reserved);
        if slot.closed.load(Ordering::Acquire) || slot.abandoned.load(Ordering::Acquire) {
            return false;
        }
        if new_end > slot.end.load(Ordering::Acquire) {
            slot.end.store(new_end, Ordering::Release);
        }
        true
    }

    /// Current `(current_offset, end_offset)` of `index` if still active.
    pub fn slot_bounds(&self, index: usize) -> Option<(u64, u64)> {
        let slots = self.slots.read().ok()?;
        let slot = slots.get(index)?;
        if slot.closed.load(Ordering::Acquire) || slot.abandoned.load(Ordering::Acquire) {
            return None;
        }
        let cur = slot.current.load(Ordering::Acquire);
        let end = slot.end.load(Ordering::Acquire);
        (end >= cur).then_some((cur, end))
    }

    pub fn finish(&self, index: usize) {
        if let Ok(slots) = self.slots.read() {
            if let Some(slot) = slots.get(index) {
                slot.closed.store(true, Ordering::Release);
            }
        }
    }

    /// Bytes `index` still has to write.
    pub fn remaining(&self, index: usize) -> u64 {
        self.slots
            .read()
            .ok()
            .and_then(|slots| slots.get(index).map(|slot| slot.remaining()))
            .unwrap_or(0)
    }

    /// The last byte of `index`, which an adopter inherits.
    pub fn end(&self, index: usize) -> Option<u64> {
        self.slots
            .read()
            .ok()
            .and_then(|slots| slots.get(index).map(|slot| slot.end.load(Ordering::Acquire)))
    }

    /// The worker on `index` stopped for good; its unfinished bytes need a new owner.
    pub fn abandon(&self, index: usize) {
        if let Ok(slots) = self.slots.read() {
            if let Some(slot) = slots.get(index) {
                slot.abandoned.store(true, Ordering::Release);
            }
        }
    }

    /// Take over the whole unfinished range of an abandoned slot, if any.
    pub fn adopt(&self) -> Option<(u64, u64)> {
        let slots = self.slots.read().ok()?;
        for slot in slots.iter() {
            if !slot.abandoned.load(Ordering::Acquire) || slot.remaining() == 0 {
                continue;
            }
            // No split may see this slot between "not abandoned" and "closed".
            let _guard = ReservedGuard::lock(&slot.reserved);
            // Winning this exchange makes us the only adopter of these bytes.
            if slot
                .abandoned
                .compare_exchange(true, false, Ordering::AcqRel, Ordering::Relaxed)
                .is_ok()
            {
                slot.closed.store(true, Ordering::Release);
                let cur = slot.current.load(Ordering::Acquire);
                let end = slot.end.load(Ordering::Acquire);
                return Some((cur, end));
            }
        }
        None
    }

    /// Split the largest live range, pricing every worker at one flow rate.
    pub fn try_priced_split(
        &self,
        flow_rate: f64,
        extra_rate: f64,
        setup: f64,
    ) -> Option<(u64, u64, f64)> {
        let victim = {
            let slots = self.slots.read().ok()?;
            slots
                .iter()
                .filter(|slot| {
                    !slot.abandoned.load(Ordering::Acquire) && !slot.closed.load(Ordering::Acquire)
                })
                .max_by_key(|slot| slot.remaining())
                .cloned()?
        };
        let guard = ReservedGuard::lock(&victim.reserved);
        if victim.closed.load(Ordering::Acquire) || victim.abandoned.load(Ordering::Acquire) {
            return None;
        }
        let cur = guard.offset().max(victim.current.load(Ordering::Acquire));
        let end = victim.end.load(Ordering::Acquire);
        let (split, gain) =
            planner::split_at(cur, end, self.min_steal_bytes, flow_rate, extra_rate, setup)?;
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
        let (victim, incumbent) = {
            let slots = self.slots.read().ok()?;
            slots
                .iter()
                .enumerate()
                .filter(|(_, slot)| {
                    !slot.abandoned.load(Ordering::Acquire) && !slot.closed.load(Ordering::Acquire)
                })
                .filter(|(_, slot)| slot.remaining() >= 2 * self.min_steal_bytes)
                .filter_map(|(index, slot)| rate_of(index).map(|rate| (slot.clone(), rate)))
                .max_by(|(a, x), (b, y)| {
                    (a.remaining() as f64 / x).total_cmp(&(b.remaining() as f64 / y))
                })?
        };
        let guard = ReservedGuard::lock(&victim.reserved);
        if victim.closed.load(Ordering::Acquire) || victim.abandoned.load(Ordering::Acquire) {
            return None;
        }
        let cur = guard.offset().max(victim.current.load(Ordering::Acquire));
        let end = victim.end.load(Ordering::Acquire);
        let (split, gain) =
            planner::split_at(cur, end, self.min_steal_bytes, incumbent, extra, setup)
                .or_else(|| self.split_near_start(cur, end, incumbent, extra, setup))?;
        victim.end.store(split - 1, Ordering::Release);
        Some((split, end, gain))
    }

    /// Leave a very slow worker only the minimum; the rest goes to a new one.
    fn split_near_start(
        &self,
        cur: u64,
        end: u64,
        incumbent: f64,
        extra: f64,
        setup: f64,
    ) -> Option<(u64, f64)> {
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
        self.slots
            .read()
            .ok()
            .map(|slots| {
                slots
                    .iter()
                    .filter(|slot| slot.abandoned.load(Ordering::Acquire))
                    .map(|slot| slot.remaining())
                    .sum()
            })
            .unwrap_or(0)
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
        scheduler.slots.read().unwrap()[1].current.store(150, Ordering::Release); // it got halfway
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
    fn absorbing_and_splitting_never_give_the_same_bytes_to_two_workers() {
        for _ in 0..3_000 {
            let scheduler = Arc::new(RangeScheduler::new(&[], MB));
            let owner = scheduler.add_slot(0, 16 * MB - 1);
            scheduler.add_slot(16 * MB, 20 * MB - 1);
            let start = Arc::new(std::sync::Barrier::new(2));
            let thief = std::thread::spawn({
                let (scheduler, start) = (scheduler.clone(), start.clone());
                move || {
                    start.wait();
                    scheduler.try_priced_split(MB as f64, MB as f64, 0.0)
                }
            });
            start.wait();
            scheduler.absorb_next(owner.index);
            if let Some((stolen, _, _)) = thief.join().unwrap() {
                assert!(owner.end.load(Ordering::Acquire) < stolen, "the owner still covers stolen bytes");
            }
        }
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

    #[test]
    fn bidirectional_pull_back_chunk_partitions_without_overlap() {
        let scheduler = RangeScheduler::new(&[], MB);
        let forward = scheduler.add_slot(0, 64 * MB - 1);
        assert_eq!(forward.reserve(0, 8 * MB), 8 * MB);
        let c1 = scheduler.pull_back_chunk(forward.index, 16 * MB, 2 * MB).unwrap();
        assert_eq!(c1, (48 * MB, 64 * MB - 1));
        assert_eq!(forward.end.load(Ordering::Acquire), 48 * MB - 1);
        let c2 = scheduler.pull_back_chunk(forward.index, 16 * MB, 2 * MB).unwrap();
        assert_eq!(c2, (32 * MB, 48 * MB - 1));
        assert_eq!(forward.end.load(Ordering::Acquire), 32 * MB - 1);
        assert_eq!(c1.0 % PAGE_ALIGN, 0);
        assert_eq!(c2.0 % PAGE_ALIGN, 0);
        // Extending slot 0 back to full size works when still active.
        assert!(scheduler.extend_slot_to(forward.index, 64 * MB - 1));
        assert_eq!(forward.end.load(Ordering::Acquire), 64 * MB - 1);
    }

    #[test]
    fn lock_free_reserve_and_pull_back_never_overlap_under_contention() {
        let total = 32 * MB;
        let scheduler = Arc::new(RangeScheduler::new(&[], 256 * 1024));
        let forward = scheduler.add_slot(0, total - 1);
        let sched_pull = scheduler.clone();
        let puller = std::thread::spawn(move || {
            let mut pulled = Vec::new();
            while let Some(range) = sched_pull.pull_back_chunk(0, 512 * 1024, 256 * 1024) {
                pulled.push(range);
                std::thread::yield_now();
            }
            pulled
        });
        let mut off = 0u64;
        loop {
            let n = forward.reserve(off, 4096);
            if n == 0 {
                break;
            }
            off += n;
            forward.current.store(off, Ordering::Release);
        }
        let mut all = puller.join().unwrap();
        all.push((0, off - 1));
        all.sort_by_key(|r| r.0);
        let mut cursor = 0u64;
        for (a, b) in all {
            assert_eq!(a, cursor, "gap or overlap at {cursor}");
            cursor = b + 1;
        }
        assert_eq!(cursor, total);
    }
}
