//! Observe-and-log-only ranking invariant diagnostics.
//!
//! Per the audited Wave 7 plan: during parity, this module NEVER mutates scores or
//! `is_best` (preserving 100% exact parity with Python). It records structured
//! warnings for telemetry and future isolated `ranking_gate`-proved improvements.

use serde::Serialize;

use crate::dom_tools::MatrixElementDto;

#[derive(Debug, Clone, Serialize)]
pub struct InvariantObservation {
    pub code: &'static str,
    pub elem_id: String,
    pub detail: String,
}

pub fn observe_invariants(items: &[MatrixElementDto]) -> Vec<InvariantObservation> {
    let mut out = Vec::new();
    let max_non_chrome = items
        .iter()
        .filter(|i| !i.is_chrome)
        .map(|i| i.score)
        .max()
        .unwrap_or(0);
    let has_real_download = items.iter().any(|i| {
        !i.is_chrome
            && i.score >= 70
            && matches!(i.file_kind.as_str(), "archives" | "applications" | "disk_images")
    });

    for item in items {
        if item.is_chrome && (item.is_best || item.score >= 70) {
            out.push(InvariantObservation {
                code: "chrome_promoted",
                elem_id: item.id.clone(),
                detail: format!("chrome item score={} is_best={}", item.score, item.is_best),
            });
        }
        if item.is_best && item.score < max_non_chrome {
            out.push(InvariantObservation {
                code: "star_below_top_score",
                elem_id: item.id.clone(),
                detail: format!("is_best score={} < max_non_chrome={}", item.score, max_non_chrome),
            });
        }
        if has_real_download && item.file_kind == "pictures" && (item.score > 35 || item.is_best) {
            out.push(InvariantObservation {
                code: "picture_above_cap_with_download",
                elem_id: item.id.clone(),
                detail: format!("picture score={} is_best={}", item.score, item.is_best),
            });
        }
    }
    out
}
