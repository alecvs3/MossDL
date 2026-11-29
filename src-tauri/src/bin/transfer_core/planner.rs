//! Range policy. This module takes measurements and constraints as values.
use std::cmp::Ordering;
use std::collections::BinaryHeap;

pub const MIB: u64 = 1024 * 1024;
pub const ALIGN: u64 = 64 * 1024;

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq, serde::Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Mode {
    #[default]
    Static,
    Shadow,
    Adaptive,
}

#[derive(Clone, Copy, Debug, serde::Deserialize, serde::Serialize)]
pub struct Demand {
    pub remaining: u64,
    pub priority: u8,
    pub ceiling: usize,
    pub flow_rate: f64,
    pub shared_rate: Option<f64>,
    pub scope: usize,
}

impl Demand {
    fn saving(self, width: usize) -> f64 {
        let rate = |n| (self.flow_rate * n as f64).min(self.shared_rate.unwrap_or(f64::INFINITY));
        (1.0 + self.priority as f64)
            * self.remaining as f64
            * (1.0 / rate(width) - 1.0 / rate(width + 1))
    }
}

#[derive(serde::Deserialize, serde::Serialize)]
pub struct Snapshot {
    pub version: u8,
    pub demands: Vec<Demand>,
    pub budget: usize,
    pub scope_caps: Vec<usize>,
}

impl Snapshot {
    pub fn replay(&self) -> Result<Vec<usize>, &'static str> {
        if self.version != 1
            || self.demands.len() > 256
            || self.scope_caps.len() > 256
            || self.budget > 256
            || self.scope_caps.iter().any(|cap| *cap == 0 || *cap > 256)
            || self.demands.iter().any(|d| {
                d.scope >= self.scope_caps.len()
                    || d.ceiling == 0
                    || d.ceiling > 256
                    || !valid_rate(d.flow_rate)
                    || d.shared_rate.is_some_and(|rate| !valid_rate(rate))
            })
        {
            return Err("invalid or unsupported planner snapshot");
        }
        Ok(allocate(&self.demands, self.budget, &self.scope_caps))
    }
}

fn valid_rate(rate: f64) -> bool {
    rate.is_finite() && rate > 0.0
}

struct Gain(f64, usize);

impl PartialEq for Gain {
    fn eq(&self, other: &Self) -> bool {
        self.cmp(other) == Ordering::Equal
    }
}
impl Eq for Gain {}
impl PartialOrd for Gain {
    fn partial_cmp(&self, other: &Self) -> Option<Ordering> {
        Some(self.cmp(other))
    }
}
impl Ord for Gain {
    fn cmp(&self, other: &Self) -> Ordering {
        self.0
            .total_cmp(&other.0)
            .then_with(|| other.1.cmp(&self.1))
    }
}

/// One permit per admitted job. Each additional permit goes to the greatest
/// positive marginal saving subject to the global and nested scope ceilings.
/// Overcommitted floors (e.g. a newly lowered cap) keep their base permit.
pub fn allocate(demands: &[Demand], budget: usize, scope_caps: &[usize]) -> Vec<usize> {
    let mut widths = vec![1; demands.len()];
    let mut usage = vec![0; scope_caps.len()];
    let mut gains = BinaryHeap::new();
    let offer = |heap: &mut BinaryHeap<Gain>, index: usize, width: usize| {
        let demand = demands[index];
        if width < demand.ceiling {
            let value = demand.saving(width);
            if value.is_finite() && value > 0.0 {
                heap.push(Gain(value, index));
            }
        }
    };
    for (index, demand) in demands.iter().enumerate() {
        usage[demand.scope] += 1;
        offer(&mut gains, index, 1);
    }
    let mut available = budget.saturating_sub(demands.len());
    while available > 0 {
        let Some(Gain(_, index)) = gains.pop() else {
            break;
        };
        let scope = demands[index].scope;
        if usage[scope] < scope_caps[scope] {
            widths[index] += 1;
            usage[scope] += 1;
            available -= 1;
            offer(&mut gains, index, widths[index]);
        }
    }
    widths
}

pub fn initial_ceiling(remaining: u64, setup_seconds: f64, limit: usize) -> usize {
    let cutoff = 128.0 * MIB as f64 * setup_seconds;
    let width = if remaining as f64 <= cutoff {
        2
    } else if remaining >= 128 * MIB {
        limit.min(8)
    } else {
        4
    };
    width.min(limit).max(1)
}

/// Exclusive split offset, with minimum payload on either side. A split is
/// legal only beyond the writer reservation frontier supplied by the caller.
pub fn split_at(
    start: u64,
    end: u64,
    minimum: u64,
    incumbent: f64,
    extra: f64,
    setup: f64,
) -> Option<(u64, f64)> {
    let remaining = end.checked_sub(start)? + 1;
    if remaining < minimum.saturating_mul(2)
        || !(incumbent.is_finite() && incumbent > 0.0 && extra.is_finite() && extra > 0.0)
    {
        return None;
    }
    let fraction = (remaining as f64 + extra * setup) * incumbent / (incumbent + extra);
    let offset = start.saturating_add(fraction as u64) / ALIGN * ALIGN;
    if offset < start.saturating_add(minimum) || offset > end - (minimum - 1) {
        return None;
    }
    let left = (offset - start) as f64 / incumbent;
    let right = setup + (end - offset + 1) as f64 / extra;
    let gain = remaining as f64 / incumbent - left.max(right);
    // Reserve a margin for quantization, discarded socket bytes and noise.
    (gain > setup.max(0.025)).then_some((offset, gain))
}

#[derive(Debug, Default)]
pub enum Challenge {
    #[default]
    Unused,
    Measuring {
        reference: f64,
    },
    Done,
}

impl Challenge {
    pub fn worth_trial(
        &self,
        remaining: u64,
        current_rate: f64,
        predicted_rate: f64,
        setup: f64,
    ) -> bool {
        if !matches!(self, Self::Unused)
            || current_rate <= 0.0
            || current_rate >= 0.8 * predicted_rate
        {
            return false;
        }
        let seconds = remaining as f64 / current_rate;
        seconds > 2.0 * (0.5 + setup) && remaining >= 8 * MIB
    }

    pub fn accepts(&self, candidate_rate: f64) -> bool {
        matches!(self, Self::Measuring { reference } if candidate_rate > 1.1 * reference)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn allocation_matches_enumeration_under_shared_scope_caps() {
        for seed in 1..=100_u64 {
            let demands: Vec<_> = (0..3)
                .map(|i| Demand {
                    remaining: (seed * (1 + i * i) % 41 + 1) * MIB,
                    priority: ((seed + i) % 3) as u8,
                    ceiling: 4,
                    flow_rate: (i + 1) as f64 * 2.0,
                    shared_rate: Some((seed % 11 + 2) as f64),
                    scope: usize::from(i == 2),
                })
                .collect();
            let budget = (seed % 8 + 3) as usize;
            let caps = [(seed % 7 + 2) as usize, 4];
            let saving = |widths: &[usize]| -> f64 {
                demands
                    .iter()
                    .zip(widths)
                    .map(|(d, &w)| (1..w).map(|k| d.saving(k)).sum::<f64>())
                    .sum()
            };
            let actual = allocate(&demands, budget, &caps);
            assert!(actual.iter().sum::<usize>() <= budget && actual[0] + actual[1] <= caps[0]);
            let mut best: f64 = 0.0;
            for a in 1..=4 {
                for b in 1..=4 {
                    for c in 1..=4 {
                        if a + b <= caps[0] && a + b + c <= budget {
                            best = best.max(saving(&[a, b, c]));
                        }
                    }
                }
            }
            assert!((saving(&actual) - best).abs() < 1e-6);
        }
    }

    #[test]
    fn split_prices_startup_and_avoids_an_unprofitable_tail() {
        let rate = MIB as f64;
        assert_eq!(
            split_at(0, 8 * MIB - 1, MIB, rate, rate, 2.0),
            Some((5 * MIB, 3.0))
        );
        assert_eq!(split_at(0, 2 * MIB - 1, MIB, rate, rate, 2.0), None);
    }
}
