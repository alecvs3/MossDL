//! Pure Bandwidth Policy & Weighted Max-Min Fair-Share Allocator.
//!
//! - Step 4 uses `effective_global_limit_bps` for the single global rate limit
//!   (combining `settings.network.speedLimit` + active time-windowed `bandwidth_profiles`).
//! - Step 6C activates `allocate_per_task_limits` for full multi-scope hierarchical
//!   allocation (`task > queue > provider > account > global > unlimited`).

use serde::{Deserialize, Serialize};
use std::collections::HashMap;

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct BandwidthProfileRule {
    pub id: String,
    pub scope: String, // "global" | "queue" | "provider" | "account" | "task"
    pub target_id: Option<String>,
    pub limit_bps: u64,
    pub enabled: bool,
    pub start_hour: Option<u8>,
    pub end_hour: Option<u8>,
}

/// True when `local_hour` (0..=23) falls inside `[start_hour, end_hour)` with
/// overnight wrap support (e.g. `22..6` covers 22, 23, 0, 1, 2, 3, 4, 5).
pub fn hour_in_window(local_hour: u8, start_hour: Option<u8>, end_hour: Option<u8>) -> bool {
    let (Some(start), Some(end)) = (start_hour, end_hour) else {
        return true;
    };
    let h = local_hour % 24;
    let s = start % 24;
    let e = end % 24;
    if s == e {
        return true;
    }
    if s < e {
        h >= s && h < e
    } else {
        h >= s || h < e
    }
}

/// Compute the active global speed limit in bytes/sec (`None` = unlimited).
/// Takes the tightest positive limit between `settings_global_bps` and any
/// enabled global `bandwidth_profiles` active at `local_hour`.
pub fn effective_global_limit_bps(
    settings_speed_limit_enabled: bool,
    settings_speed_limit_val_mb_s: f64,
    profiles: &[BandwidthProfileRule],
    local_hour: u8,
) -> Option<u64> {
    let mut cap: Option<u64> = if settings_speed_limit_enabled && settings_speed_limit_val_mb_s > 0.0
    {
        Some((settings_speed_limit_val_mb_s * 1024.0 * 1024.0).round() as u64)
    } else {
        None
    };

    for p in profiles {
        if !p.enabled || p.limit_bps == 0 {
            continue;
        }
        if p.scope.eq_ignore_ascii_case("global")
            && hour_in_window(local_hour, p.start_hour, p.end_hour)
        {
            cap = Some(match cap {
                Some(cur) => cur.min(p.limit_bps),
                None => p.limit_bps,
            });
        }
    }
    cap
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ActiveTransferBandwidthInput {
    pub task_id: String,
    pub queue_id: String,
    pub provider: String,
    pub account_ref: Option<String>,
    /// Weight >= 1 derived from task priority.
    pub weight: u32,
}

/// Multi-scope weighted max-min fair-share allocator (`task > queue > provider > account > global`).
/// Ready for Step 6C hierarchical per-transfer limits inside `transfer-core`.
pub fn allocate_per_task_limits(
    global_cap_bps: Option<u64>,
    profiles: &[BandwidthProfileRule],
    active: &[ActiveTransferBandwidthInput],
    local_hour: u8,
) -> HashMap<String, Option<u64>> {
    let mut out: HashMap<String, Option<u64>> = HashMap::new();
    if active.is_empty() {
        return out;
    }

    // 1. Resolve individual scope caps for each task (`task > queue > provider > account`).
    let mut individual_cap: HashMap<String, Option<u64>> = HashMap::new();
    for t in active {
        let mut cap: Option<u64> = None;
        for scope in ["task", "queue", "provider", "account"] {
            let target = match scope {
                "task" => Some(t.task_id.as_str()),
                "queue" => Some(t.queue_id.as_str()),
                "provider" => Some(t.provider.as_str()),
                "account" => t.account_ref.as_deref(),
                _ => None,
            };
            let Some(target_id) = target else { continue };
            for p in profiles {
                if !p.enabled || p.limit_bps == 0 {
                    continue;
                }
                if p.scope.eq_ignore_ascii_case(scope)
                    && p.target_id.as_deref() == Some(target_id)
                    && hour_in_window(local_hour, p.start_hour, p.end_hour)
                {
                    cap = Some(match cap {
                        Some(cur) => cur.min(p.limit_bps),
                        None => p.limit_bps,
                    });
                }
            }
            if cap.is_some() {
                break;
            }
        }
        individual_cap.insert(t.task_id.clone(), cap);
    }

    let Some(total_budget) = global_cap_bps else {
        return individual_cap;
    };

    // 2. Water-filling weighted max-min fair-share under `total_budget`.
    let mut remaining_budget = total_budget;
    let mut unresolved: Vec<&ActiveTransferBandwidthInput> = active.iter().collect();

    while !unresolved.is_empty() {
        let total_weight: u64 = unresolved.iter().map(|t| u64::from(t.weight.max(1))).sum();
        if total_weight == 0 {
            break;
        }
        let mut locked_any = false;
        let mut still_open = Vec::with_capacity(unresolved.len());

        for t in &unresolved {
            let share = remaining_budget
                .saturating_mul(u64::from(t.weight.max(1)))
                / total_weight;
            if let Some(cap) = individual_cap.get(&t.task_id).copied().flatten() {
                if cap <= share {
                    out.insert(t.task_id.clone(), Some(cap));
                    remaining_budget = remaining_budget.saturating_sub(cap);
                    locked_any = true;
                    continue;
                }
            }
            still_open.push(*t);
        }

        if !locked_any {
            let open_weight: u64 = still_open.iter().map(|t| u64::from(t.weight.max(1))).sum();
            let mut allocated = 0u64;
            for (idx, t) in still_open.iter().enumerate() {
                let share = if idx + 1 == still_open.len() {
                    remaining_budget.saturating_sub(allocated)
                } else {
                    remaining_budget
                        .saturating_mul(u64::from(t.weight.max(1)))
                        / open_weight.max(1)
                };
                allocated = allocated.saturating_add(share);
                out.insert(t.task_id.clone(), Some(share.max(1)));
            }
            break;
        }
        unresolved = still_open;
    }

    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn overnight_window_and_global_profile_precedence() {
        assert!(hour_in_window(23, Some(22), Some(6)));
        assert!(hour_in_window(2, Some(22), Some(6)));
        assert!(!hour_in_window(12, Some(22), Some(6)));

        let profiles = vec![BandwidthProfileRule {
            id: "night".into(),
            scope: "global".into(),
            target_id: None,
            limit_bps: 2 * 1024 * 1024,
            enabled: true,
            start_hour: Some(22),
            end_hour: Some(6),
        }];
        assert_eq!(
            effective_global_limit_bps(true, 10.0, &profiles, 23),
            Some(2 * 1024 * 1024)
        );
        assert_eq!(
            effective_global_limit_bps(true, 10.0, &profiles, 12),
            Some(10 * 1024 * 1024)
        );
        assert_eq!(effective_global_limit_bps(false, 10.0, &profiles, 12), None);
    }

    #[test]
    fn weighted_max_min_fair_share_conserves_budget() {
        let profiles = vec![BandwidthProfileRule {
            id: "t1-cap".into(),
            scope: "task".into(),
            target_id: Some("t1".into()),
            limit_bps: 1_000,
            enabled: true,
            start_hour: None,
            end_hour: None,
        }];
        let active = vec![
            ActiveTransferBandwidthInput {
                task_id: "t1".into(),
                queue_id: "default".into(),
                provider: "generic".into(),
                account_ref: None,
                weight: 1,
            },
            ActiveTransferBandwidthInput {
                task_id: "t2".into(),
                queue_id: "default".into(),
                provider: "generic".into(),
                account_ref: None,
                weight: 1,
            },
            ActiveTransferBandwidthInput {
                task_id: "t3".into(),
                queue_id: "default".into(),
                provider: "generic".into(),
                account_ref: None,
                weight: 2,
            },
        ];
        // Budget 10_000: t1 capped at 1_000; remaining 9_000 split 1:2 -> t2=3_000, t3=6_000.
        let alloc = allocate_per_task_limits(Some(10_000), &profiles, &active, 12);
        assert_eq!(alloc["t1"], Some(1_000));
        assert_eq!(alloc["t2"], Some(3_000));
        assert_eq!(alloc["t3"], Some(6_000));
    }
}
