//! Dynamic live connection-count controller for active transfers.
//!
//! When the user lowers connection count mid-download, the highest-numbered
//! workers are marked to exit cleanly after flushing received bytes (worker `0`
//! always remains alive). Raising the count allocates the lowest free worker
//! IDs so UI connection tables keep stable slots.

use std::collections::BTreeSet;

#[derive(Debug, Clone)]
pub struct ConnectionTarget {
    desired: usize,
    active: BTreeSet<usize>,
    cap: usize,
}

impl ConnectionTarget {
    pub fn new(initial: usize, cap: usize) -> Self {
        let cap = cap.max(1);
        let desired = initial.clamp(1, cap);
        let active: BTreeSet<usize> = (0..desired).collect();
        Self { desired, active, cap }
    }

    pub fn desired(&self) -> usize {
        self.desired
    }

    pub fn set_desired(&mut self, next: usize) {
        self.desired = next.clamp(1, self.cap);
    }

    /// Returns `true` when worker `id` should retire cleanly after flushing its buffer.
    pub fn should_retire(&self, id: usize) -> bool {
        if id == 0 || self.active.len() <= self.desired {
            return false;
        }
        // Only retire from the top down so lower worker IDs stay pinned.
        self.active.iter().next_back() == Some(&id)
    }

    /// Mark worker `id` as exited (worker `0` is never removed).
    pub fn mark_exited(&mut self, id: usize) {
        if id != 0 {
            self.active.remove(&id);
        }
    }

    /// Allocate the lowest free worker IDs needed to reach `desired`.
    pub fn next_to_spawn(&mut self) -> Vec<usize> {
        let mut spawned = Vec::new();
        let mut candidate = 0usize;
        while self.active.len() < self.desired {
            while self.active.contains(&candidate) {
                candidate += 1;
            }
            self.active.insert(candidate);
            spawned.push(candidate);
            candidate += 1;
        }
        spawned
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn shrinks_top_down_keeps_worker_zero_and_reuses_lowest_ids() {
        let mut t = ConnectionTarget::new(4, 8);
        t.set_desired(2);
        assert!(!t.should_retire(0));
        assert!(!t.should_retire(2));
        assert!(t.should_retire(3));
        t.mark_exited(3);
        assert!(t.should_retire(2));
        t.mark_exited(2);
        assert!(!t.should_retire(1));

        // Never retires worker 0 even when desired == 1.
        t.set_desired(0);
        assert_eq!(t.desired(), 1);
        assert!(t.should_retire(1));
        t.mark_exited(1);
        assert!(!t.should_retire(0));

        // Growing back reuses lowest free slots (1, 2, 3).
        t.set_desired(4);
        assert_eq!(t.next_to_spawn(), vec![1, 2, 3]);
    }
}
