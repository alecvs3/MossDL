//! Two-Level Weighted Deficit Round-Robin (WDRR) + Anti-Starvation Penalty Box.
//!
//! Pure and deterministic (`ORCH-G3`): identical inputs and tie-breakers always
//! yield byte-identical group rotation and task ordering.

use serde::{Deserialize, Serialize};
use std::collections::{BTreeMap, HashMap, VecDeque};

pub const PENALTY_STREAK_CAP: u32 = 8;
pub const PENALTY_STEP: i32 = 10;

/// Composite fairness group key `(queue_id, host)`.
#[derive(Debug, Clone, PartialEq, Eq, PartialOrd, Ord, Hash, Serialize, Deserialize)]
pub struct FairnessGroup {
    pub queue_id: String,
    pub host: String,
}

impl FairnessGroup {
    pub fn new(queue_id: impl Into<String>, host: impl Into<String>) -> Self {
        Self {
            queue_id: queue_id.into(),
            host: host.into(),
        }
    }
}

/// Candidate item ranked inside a fairness group.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct FairnessCandidate {
    pub task_id: String,
    pub group: FairnessGroup,
    /// Lower numeric value = higher urgency (matches Python's `-priority`).
    pub base_priority: i32,
    pub queue_order: i64,
    pub insertion_seq: u64,
    /// Consecutive failures / retries used for anti-starvation demotion.
    pub failure_streak: u32,
}

impl FairnessCandidate {
    /// Anti-starvation penalty box: chronically flapping tasks are demoted by
    /// `min(streak, 8) * 10` so healthy siblings in the same group run first.
    pub fn effective_priority(&self) -> i32 {
        let penalty = (self.failure_streak.min(PENALTY_STREAK_CAP) as i32)
            .saturating_mul(PENALTY_STEP);
        self.base_priority.saturating_add(penalty)
    }

    pub fn sort_key(&self) -> (i32, i64, u64, &str) {
        (
            self.effective_priority(),
            self.queue_order,
            self.insertion_seq,
            self.task_id.as_str(),
        )
    }
}

/// Stateful Two-Level WDRR scheduler across `(queue_id, host)` groups.
#[derive(Debug, Clone, Default, Serialize, Deserialize)]
pub struct WdrrFairness {
    rotation: VecDeque<FairnessGroup>,
    deficits: HashMap<FairnessGroup, i64>,
    quantum: i64,
}

impl WdrrFairness {
    pub fn new(quantum: i64) -> Self {
        Self {
            rotation: VecDeque::new(),
            deficits: HashMap::new(),
            quantum: quantum.max(1),
        }
    }

    /// Produce a deterministic interleaved candidate order across all non-empty
    /// `(queue_id, host)` groups using WDRR with inner `(effective_priority, queue_order, seq)` ordering.
    pub fn order_candidates(&mut self, candidates: &[FairnessCandidate]) -> Vec<String> {
        if candidates.is_empty() {
            return Vec::new();
        }
        let quantum = self.quantum.max(1);
        let mut by_group: BTreeMap<FairnessGroup, Vec<&FairnessCandidate>> = BTreeMap::new();
        for c in candidates {
            by_group.entry(c.group.clone()).or_default().push(c);
        }
        for list in by_group.values_mut() {
            list.sort_by(|a, b| a.sort_key().cmp(&b.sort_key()));
        }

        // Remove idle groups and append newly active groups in deterministic BTreeMap order.
        self.rotation.retain(|g| by_group.contains_key(g));
        self.deficits.retain(|g, _| by_group.contains_key(g));
        for group in by_group.keys() {
            if !self.rotation.contains(group) {
                self.rotation.push_back(group.clone());
            }
            self.deficits.entry(group.clone()).or_insert(0);
        }

        // Work on a local active-group queue so exhausted groups are never dropped from `self.rotation`.
        let mut active_groups: VecDeque<FairnessGroup> = self.rotation.clone();
        let mut cursors: HashMap<FairnessGroup, usize> = HashMap::new();
        let mut remaining = candidates.len();
        let mut ordered = Vec::with_capacity(remaining);

        while remaining > 0 {
            let Some(group) = active_groups.pop_front() else {
                break;
            };
            let Some(list) = by_group.get(&group) else {
                continue;
            };
            let idx = *cursors.get(&group).unwrap_or(&0);
            if idx >= list.len() {
                continue;
            }
            let deficit = self.deficits.entry(group.clone()).or_insert(0);
            *deficit += quantum;
            let mut next_idx = idx;
            while *deficit >= 1 && next_idx < list.len() {
                ordered.push(list[next_idx].task_id.clone());
                *deficit -= 1;
                next_idx += 1;
                remaining -= 1;
                if next_idx - idx >= quantum as usize {
                    break;
                }
            }
            cursors.insert(group.clone(), next_idx);
            if next_idx < list.len() {
                active_groups.push_back(group);
            } else {
                *deficit = 0;
            }
        }

        // Advance persistent rotation by 1 so the starting group rotates fairly across ticks.
        if let Some(first) = self.rotation.pop_front() {
            self.rotation.push_back(first);
        }
        ordered
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn cand(id: &str, host: &str, prio: i32, seq: u64, streak: u32) -> FairnessCandidate {
        FairnessCandidate {
            task_id: id.into(),
            group: FairnessGroup::new("default", host),
            base_priority: prio,
            queue_order: seq as i64,
            insertion_seq: seq,
            failure_streak: streak,
        }
    }

    #[test]
    fn wdrr_interleaves_hosts_and_demotes_flapping_tasks() {
        let mut wdrr = WdrrFairness::new(1);
        let input = vec![
            cand("a1", "host-a", 0, 1, 5), // penalized: 0 + 50 = 50
            cand("a2", "host-a", 0, 2, 0), // healthy: 0
            cand("b1", "host-b", 0, 3, 0),
            cand("b2", "host-b", 0, 4, 0),
        ];
        let order = wdrr.order_candidates(&input);
        assert_eq!(order, vec!["a2", "b1", "a1", "b2"]);
    }
}
