//! Pure-Rust dual-order live sorting engine.
//! Computes both the canonical live order and a stabilized display order
//! (preventing row-jumping under the cursor when sorting by live speed/progress).

use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::cmp::Ordering;
use std::collections::HashSet;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum SortKey {
    Name,
    Size,
    Speed,
    Progress,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum SortDir {
    Asc,
    Desc,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct DualOrderPlan {
    /// Canonical live-sorted task IDs.
    pub live_order: Vec<String>,
    /// Stabilized display order (matches `live_order` unless `pinned_order` is provided).
    pub display_order: Vec<String>,
    /// True when the canonical live order has drifted from `display_order`.
    pub drifted: bool,
}

fn task_id(v: &Value) -> &str {
    v.get("id").and_then(Value::as_str).unwrap_or("")
}

fn task_name(v: &Value) -> String {
    v.get("display_name")
        .or_else(|| v.get("name"))
        .and_then(Value::as_str)
        .unwrap_or("")
        .to_ascii_lowercase()
}

fn task_size(v: &Value) -> u64 {
    v.get("size").and_then(Value::as_u64).unwrap_or(0)
}

fn task_speed(v: &Value) -> f64 {
    let state = v.get("state").and_then(Value::as_str).unwrap_or("");
    if state != "downloading" {
        return 0.0;
    }
    v.get("speed_bytes_per_second")
        .and_then(Value::as_f64)
        .filter(|x| x.is_finite() && *x > 0.0)
        .unwrap_or(0.0)
}

fn task_progress(v: &Value) -> f64 {
    let size = task_size(v);
    let done = v.get("completed_bytes").and_then(Value::as_u64).unwrap_or(0);
    if size > 0 {
        (done.min(size) as f64) / (size as f64)
    } else if v.get("state").and_then(Value::as_str) == Some("completed") {
        1.0
    } else {
        0.0
    }
}

fn compare_tasks(a: &Value, b: &Value, key: SortKey, dir: SortDir) -> Ordering {
    let primary = match key {
        SortKey::Name => task_name(a).cmp(&task_name(b)),
        SortKey::Size => task_size(a).cmp(&task_size(b)),
        SortKey::Speed => task_speed(a).total_cmp(&task_speed(b)),
        SortKey::Progress => task_progress(a).total_cmp(&task_progress(b)),
    };
    let oriented = match dir {
        SortDir::Asc => primary,
        SortDir::Desc => primary.reverse(),
    };
    // Deterministic secondary tie-breaker so equal rows (e.g. 0 B/s) never jitter.
    oriented
        .then_with(|| task_name(a).cmp(&task_name(b)))
        .then_with(|| task_id(a).cmp(task_id(b)))
}

/// Compute dual-order live sorting plan.
/// When `pinned_order` is `Some`, keeps existing items in their pinned display slots
/// and appends newly arrived items in live order, reporting whether order drifted.
pub fn compute_dual_order(
    tasks: &[Value],
    key: SortKey,
    dir: SortDir,
    pinned_order: Option<&[String]>,
) -> DualOrderPlan {
    let mut refs: Vec<&Value> = tasks.iter().collect();
    refs.sort_by(|a, b| compare_tasks(a, b, key, dir));
    let live_order: Vec<String> = refs.into_iter().map(|t| task_id(t).to_string()).collect();

    let Some(pinned) = pinned_order else {
        return DualOrderPlan {
            display_order: live_order.clone(),
            live_order,
            drifted: false,
        };
    };

    let present: HashSet<&str> = live_order.iter().map(String::as_str).collect();
    let mut display_order = Vec::with_capacity(live_order.len());
    let mut seen = HashSet::with_capacity(live_order.len());

    for id in pinned {
        if present.contains(id.as_str()) && seen.insert(id.as_str()) {
            display_order.push(id.clone());
        }
    }
    for id in &live_order {
        if seen.insert(id.as_str()) {
            display_order.push(id.clone());
        }
    }

    let drifted = display_order != live_order;
    DualOrderPlan { live_order, display_order, drifted }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn pins_display_order_while_reporting_live_drift() {
        let tasks = vec![
            json!({ "id": "a", "display_name": "Alpha.bin", "state": "downloading", "speed_bytes_per_second": 5.0 }),
            json!({ "id": "b", "display_name": "Beta.bin", "state": "downloading", "speed_bytes_per_second": 20.0 }),
            json!({ "id": "c", "display_name": "Gamma.bin", "state": "downloading", "speed_bytes_per_second": 10.0 }),
        ];
        let pinned = vec!["a".to_string(), "b".to_string()];
        let plan = compute_dual_order(&tasks, SortKey::Speed, SortDir::Desc, Some(&pinned));
        assert_eq!(plan.live_order, vec!["b", "c", "a"]);
        assert_eq!(plan.display_order, vec!["a", "b", "c"]);
        assert!(plan.drifted);
    }

    #[test]
    fn tie_breaks_deterministically_on_zero_speed() {
        let tasks = vec![
            json!({ "id": "2", "display_name": "zeta.rar", "state": "paused", "speed_bytes_per_second": 0.0 }),
            json!({ "id": "1", "display_name": "alpha.rar", "state": "paused", "speed_bytes_per_second": 0.0 }),
        ];
        let plan = compute_dual_order(&tasks, SortKey::Speed, SortDir::Desc, None);
        assert_eq!(plan.live_order, vec!["1", "2"]);
        assert!(!plan.drifted);
    }
}
