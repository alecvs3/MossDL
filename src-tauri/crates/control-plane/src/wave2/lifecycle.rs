//! Exact Rust port of `engine/lifecycle.py` (deterministic per-task lifecycle stage machine).

pub const MAX_STAGE_HISTORY: usize = 50;

pub const STAGE_LABELS: &[(&str, &str)] = &[
    ("resolving_metadata", "Resolving metadata"),
    ("hoster_wait_timer", "Waiting timer"),
    ("captcha_challenge_detected", "CAPTCHA detected"),
    ("captcha_solving", "Solving CAPTCHA"),
    ("captcha_verifying", "Verifying CAPTCHA"),
    ("direct_link_acquired", "Direct link acquired"),
    ("downloading", "Downloading"),
    ("verifying_integrity", "Verifying integrity"),
    ("unraring_pending", "Waiting for archive parts"),
    ("unraring_extracting", "Extracting archive"),
    ("archive_cleanup", "Cleaning up archives"),
    ("archive_failed", "Extraction failed"),
    ("archive_needs_user", "Extraction needs input"),
    ("completed", "Completed"),
    ("failed", "Failed"),
];

pub const SOLVER_DETAIL_STEPS: &[&str] = &[
    "solver_queued",
    "browser_wait",
    "browser_start",
    "browser_reuse",
    "browser_fallback",
    "browser_context",
    "browser_check",
    "navigating",
    "step2_clicked",
    "step_advance",
    "turnstile_detected",
    "turnstile_solved",
];

fn allowed_targets(from_stage: &str) -> &'static [&'static str] {
    match from_stage {
        "resolving_metadata" => &[
            "hoster_wait_timer",
            "captcha_challenge_detected",
            "captcha_solving",
            "captcha_verifying",
            "direct_link_acquired",
            "downloading",
            "failed",
        ],
        "hoster_wait_timer" => &[
            "resolving_metadata",
            "captcha_challenge_detected",
            "captcha_solving",
            "captcha_verifying",
            "direct_link_acquired",
            "downloading",
            "failed",
        ],
        "captcha_challenge_detected" => &[
            "resolving_metadata",
            "captcha_solving",
            "captcha_verifying",
            "direct_link_acquired",
            "downloading",
            "failed",
        ],
        "captcha_solving" => &[
            "resolving_metadata",
            "hoster_wait_timer",
            "captcha_challenge_detected",
            "captcha_verifying",
            "direct_link_acquired",
            "downloading",
            "failed",
        ],
        "captcha_verifying" => &[
            "resolving_metadata",
            "hoster_wait_timer",
            "captcha_challenge_detected",
            "captcha_solving",
            "direct_link_acquired",
            "downloading",
            "failed",
        ],
        "direct_link_acquired" => &["downloading", "failed"],
        "downloading" => &[
            "verifying_integrity",
            "unraring_pending",
            "unraring_extracting",
            "archive_cleanup",
            "completed",
            "failed",
        ],
        "verifying_integrity" => &[
            "downloading",
            "unraring_pending",
            "unraring_extracting",
            "archive_cleanup",
            "archive_failed",
            "archive_needs_user",
            "completed",
            "failed",
        ],
        "unraring_pending" => &[
            "unraring_extracting",
            "archive_cleanup",
            "archive_failed",
            "archive_needs_user",
            "completed",
            "failed",
        ],
        "unraring_extracting" => &[
            "unraring_pending",
            "verifying_integrity",
            "archive_cleanup",
            "archive_failed",
            "archive_needs_user",
            "completed",
            "failed",
        ],
        "archive_cleanup" => &["archive_failed", "completed", "failed"],
        "completed" => &[
            "unraring_pending",
            "unraring_extracting",
            "verifying_integrity",
            "archive_cleanup",
            "archive_failed",
            "archive_needs_user",
            "failed",
        ],
        "archive_failed" => &[
            "unraring_pending",
            "unraring_extracting",
            "archive_needs_user",
            "completed",
            "resolving_metadata",
            "downloading",
            "failed",
        ],
        "archive_needs_user" => &[
            "unraring_pending",
            "unraring_extracting",
            "archive_failed",
            "completed",
            "resolving_metadata",
            "downloading",
            "failed",
        ],
        "failed" => &[
            "resolving_metadata",
            "hoster_wait_timer",
            "captcha_challenge_detected",
            "captcha_solving",
            "captcha_verifying",
            "direct_link_acquired",
            "downloading",
            "verifying_integrity",
        ],
        _ => &[],
    }
}

/// Whether transitioning from `from_stage` to `to_stage` is legal.
/// `None` or self-transitions are always legal.
pub fn is_legal_transition(from_stage: Option<&str>, to_stage: &str) -> bool {
    match from_stage {
        None => true,
        Some(from) if from == to_stage => true,
        Some(from) => allowed_targets(from).contains(&to_stage),
    }
}

/// Human-readable label for a lifecycle stage, matching Python's `STAGE_LABELS.get(stage or "", str(stage))`.
pub fn stage_label(stage: Option<&str>) -> String {
    match stage {
        None => "None".to_string(),
        Some(s) => STAGE_LABELS
            .iter()
            .find(|(k, _)| *k == s)
            .map(|(_, v)| (*v).to_string())
            .unwrap_or_else(|| s.to_string()),
    }
}

/// Scheduler state -> default lifecycle stage (`None` leaves the stage unchanged).
pub fn state_stage_sync(state: &str) -> Option<&'static str> {
    match state {
        "resolving" | "retrying" => Some("resolving_metadata"),
        "preflight" => Some("direct_link_acquired"),
        "downloading" => Some("downloading"),
        "verifying" => Some("verifying_integrity"),
        "completed" => Some("completed"),
        "failed" => Some("failed"),
        _ => None,
    }
}

/// Solver milestone string -> canonical lifecycle stage (`None` for micro-steps).
pub fn solver_stage_map(step: &str) -> Option<&'static str> {
    match step {
        "countdown" => Some("hoster_wait_timer"),
        "primed" => Some("direct_link_acquired"),
        _ => None,
    }
}

/// CAPTCHA coordinator state -> canonical lifecycle stage.
pub fn coordinator_stage_map(state: &str) -> Option<&'static str> {
    match state {
        "clearcote_pending" | "clearcote_active" => Some("captcha_solving"),
        "manual_required" => Some("captcha_challenge_detected"),
        _ => None,
    }
}

/// Archive job event -> canonical lifecycle stage (`None` refreshes detail only).
pub fn archive_event_stage_map(event_type: &str) -> Option<&'static str> {
    match event_type {
        "ArchiveQueued" => Some("unraring_pending"),
        "ArchiveStarted" => Some("unraring_extracting"),
        "ArchiveProgress" => None,
        "ArchiveVerifying" => Some("verifying_integrity"),
        "ArchiveCleanupPending" | "ArchiveCompleted" => Some("archive_cleanup"),
        "ArchiveFailed" => Some("archive_failed"),
        "ArchiveNeedsUser" => Some("archive_needs_user"),
        "ArchiveCanceled" => Some("completed"),
        _ => None,
    }
}
