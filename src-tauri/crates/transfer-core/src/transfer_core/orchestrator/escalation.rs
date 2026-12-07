//! Deterministic Failure Classification Lattice and Blast-Radius Discrimination.

use std::collections::{HashMap, VecDeque};

use serde::{Deserialize, Serialize};

use super::fsm::AttemptVector;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum FailureStage {
    Resolve,
    Data,
    Verify,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum BlastRadius {
    TaskLocal,
    HostRoute,
    LocalEnv,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum EscalationAction {
    RetrySameUrl,
    ReResolveUrl,
    ReSolveCaptcha,
    RotateRouteOrIp,
    CrossMirrorFailover,
    HostBackoff,
    GlobalOfflineWait,
    PauseForUser,
    PermanentFail,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct FailureSignal {
    pub stage: FailureStage,
    #[serde(default)]
    pub http_status: Option<u16>,
    #[serde(default)]
    pub body_sig: String,
    #[serde(default)]
    pub transport_err: String,
    #[serde(default)]
    pub retry_after_s: Option<f64>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct EscalationDecision {
    pub action: EscalationAction,
    pub blast_radius: BlastRadius,
    pub telemetry_code: String,
    pub invalidate_url_lease: bool,
    pub severe_host_pressure: bool,
    pub skipped_rungs: Vec<String>,
}

/// Sliding 10s window tracking distinct failing hosts to detect local offline / DNS failure.
#[derive(Debug, Default)]
pub struct BlastRadiusTracker {
    recent_transport_hosts: VecDeque<(u64, String)>,
    host_outcomes: HashMap<String, VecDeque<(u64, bool)>>,
}

impl BlastRadiusTracker {
    pub fn record_outcome(&mut self, host: &str, now_ms: u64, ok: bool, is_transport_dns: bool) {
        let cutoff_10s = now_ms.saturating_sub(10_000);
        while self
            .recent_transport_hosts
            .front()
            .is_some_and(|(ts, _)| *ts < cutoff_10s)
        {
            self.recent_transport_hosts.pop_front();
        }
        if !ok && is_transport_dns {
            self.recent_transport_hosts.push_back((now_ms, host.to_lowercase()));
        }
        let cutoff_30s = now_ms.saturating_sub(30_000);
        let q = self.host_outcomes.entry(host.to_lowercase()).or_default();
        while q.front().is_some_and(|(ts, _)| *ts < cutoff_30s) {
            q.pop_front();
        }
        q.push_back((now_ms, ok));
    }

    pub fn is_local_offline(&self, now_ms: u64) -> bool {
        let cutoff = now_ms.saturating_sub(10_000);
        let mut distinct = std::collections::HashSet::new();
        for (ts, h) in &self.recent_transport_hosts {
            if *ts >= cutoff {
                distinct.insert(h.as_str());
            }
        }
        distinct.len() >= 2
    }

    pub fn host_is_degraded(&self, host: &str, now_ms: u64) -> bool {
        let cutoff = now_ms.saturating_sub(30_000);
        let Some(q) = self.host_outcomes.get(&host.to_lowercase()) else {
            return false;
        };
        let (mut total, mut fails) = (0u32, 0u32);
        for (ts, ok) in q {
            if *ts >= cutoff {
                total += 1;
                if !ok {
                    fails += 1;
                }
            }
        }
        fails >= 3 || (total >= 4 && (fails as f64 / total as f64) > 0.50)
    }
}

/// Pure deterministic classifier mapping `(signal, attempts, capabilities)` to an explicit
/// rung in the escalation lattice — zero silent skips (`skipped_rungs` always recorded).
pub fn classify_and_escalate(
    signal: &FailureSignal,
    attempts: &mut AttemptVector,
    has_alternate_route: bool,
    has_alternate_mirror: bool,
    local_offline: bool,
) -> EscalationDecision {
    let body = signal.body_sig.to_lowercase();
    let err = signal.transport_err.to_lowercase();
    let status = signal.http_status;
    let mut skipped = Vec::new();

    // 1. Local disk / filesystem environment faults — never punish host or retry infinitely.
    if contains_any(&err, &["enospc", "no space left", "eacces", "permission denied", "read-only file system"]) {
        return EscalationDecision {
            action: EscalationAction::PauseForUser,
            blast_radius: BlastRadius::LocalEnv,
            telemetry_code: "local_disk_fault".into(),
            invalidate_url_lease: false,
            severe_host_pressure: false,
            skipped_rungs: skipped,
        };
    }

    // 2. Local DNS / offline multi-host failure — preserve task retry budgets.
    let is_dns_offline = contains_any(&err, &["nxdomain", "servfail", "enetunreach", "name resolution", "dns"]);
    if is_dns_offline && local_offline {
        return EscalationDecision {
            action: EscalationAction::GlobalOfflineWait,
            blast_radius: BlastRadius::LocalEnv,
            telemetry_code: "global_offline_wait".into(),
            invalidate_url_lease: false,
            severe_host_pressure: false,
            skipped_rungs: skipped,
        };
    }

    // 3. Explicit permanent file removal / DMCA / 404 on canonical resolve page.
    let is_dead_file = contains_any(&body, &["file removed", "dmca", "file was deleted", "no such file", "file not found"])
        || (signal.stage == FailureStage::Resolve && matches!(status, Some(404 | 410)));
    if is_dead_file {
        if has_alternate_mirror {
            return EscalationDecision {
                action: EscalationAction::CrossMirrorFailover,
                blast_radius: BlastRadius::TaskLocal,
                telemetry_code: "dead_file_mirror_failover".into(),
                invalidate_url_lease: true,
                severe_host_pressure: false,
                skipped_rungs: skipped,
            };
        }
        skipped.push("cross_mirror_failover:no_alternate_mirror".into());
        return EscalationDecision {
            action: EscalationAction::PermanentFail,
            blast_radius: BlastRadius::TaskLocal,
            telemetry_code: "permanent_file_removed".into(),
            invalidate_url_lease: true,
            severe_host_pressure: false,
            skipped_rungs: skipped,
        };
    }

    // 4. Premium / login required.
    if contains_any(&body, &["premium required", "login required", "account quota"]) {
        return EscalationDecision {
            action: EscalationAction::PauseForUser,
            blast_radius: BlastRadius::HostRoute,
            telemetry_code: "account_or_premium_required".into(),
            invalidate_url_lease: false,
            severe_host_pressure: false,
            skipped_rungs: skipped,
        };
    }

    // 5. Challenge / CAPTCHA rejection (including DataNodes 90-byte "robot check" JSON).
    let is_challenge = contains_any(
        &body,
        &["cf-turnstile", "turnstile", "robot check", "hcaptcha", "recaptcha", "verify you are human", "ddos-guard"],
    ) || contains_any(&err, &["cf-mitigated", "needs_user", "captcha"]);
    if is_challenge {
        if attempts.captcha < 3 {
            attempts.captcha += 1;
            return EscalationDecision {
                action: EscalationAction::ReSolveCaptcha,
                blast_radius: BlastRadius::HostRoute,
                telemetry_code: "challenge_resolve_captcha".into(),
                invalidate_url_lease: true,
                severe_host_pressure: false,
                skipped_rungs: skipped,
            };
        }
        if has_alternate_route && attempts.route < 2 {
            attempts.route += 1;
            return EscalationDecision {
                action: EscalationAction::RotateRouteOrIp,
                blast_radius: BlastRadius::HostRoute,
                telemetry_code: "challenge_rotate_route".into(),
                invalidate_url_lease: true,
                severe_host_pressure: false,
                skipped_rungs: skipped,
            };
        }
        skipped.push("rotate_route:unavailable_or_exhausted".into());
        return EscalationDecision {
            action: EscalationAction::PauseForUser,
            blast_radius: BlastRadius::HostRoute,
            telemetry_code: "challenge_needs_user".into(),
            invalidate_url_lease: true,
            severe_host_pressure: false,
            skipped_rungs: skipped,
        };
    }

    // 6. Rate limits & host pressure (429 / 503 / 509 / Retry-After).
    let is_rate_limit = matches!(status, Some(429 | 503 | 509))
        || signal.retry_after_s.is_some_and(|s| s > 0.0)
        || contains_any(&body, &["too many requests", "parallel download limit", "rate limit"])
        || contains_any(&err, &["too many requests", "rate_limited", "http 429", "http 503"]);
    if is_rate_limit {
        let ip_quota = contains_any(&body, &["free limit reached for your ip", "ip limit"]);
        if ip_quota && has_alternate_route && attempts.route < 2 {
            attempts.route += 1;
            return EscalationDecision {
                action: EscalationAction::RotateRouteOrIp,
                blast_radius: BlastRadius::HostRoute,
                telemetry_code: "ip_quota_rotate_route".into(),
                invalidate_url_lease: true,
                severe_host_pressure: true,
                skipped_rungs: skipped,
            };
        }
        return EscalationDecision {
            action: EscalationAction::HostBackoff,
            blast_radius: BlastRadius::HostRoute,
            telemetry_code: "host_rate_limit_backoff".into(),
            invalidate_url_lease: false,
            severe_host_pressure: true,
            skipped_rungs: skipped,
        };
    }

    // 7. Expired direct URL / HTML error page / 403/410 on CDN / verify mismatch -> ReResolveURL.
    let is_expired_or_html = matches!(status, Some(401 | 403 | 410))
        || (signal.stage == FailureStage::Data && status == Some(404))
        || signal.stage == FailureStage::Verify
        || contains_any(&body, &["<html", "<!doctype html", "expired"])
        || contains_any(&err, &["html error page", "size mismatch", "continuation is expired", "expired"]);
    if is_expired_or_html {
        if attempts.resolve < 3 {
            attempts.resolve += 1;
            return EscalationDecision {
                action: EscalationAction::ReResolveUrl,
                blast_radius: BlastRadius::TaskLocal,
                telemetry_code: "expired_or_invalid_re_resolve".into(),
                invalidate_url_lease: true,
                severe_host_pressure: false,
                skipped_rungs: skipped,
            };
        }
        if has_alternate_mirror {
            return EscalationDecision {
                action: EscalationAction::CrossMirrorFailover,
                blast_radius: BlastRadius::TaskLocal,
                telemetry_code: "resolve_exhausted_mirror_failover".into(),
                invalidate_url_lease: true,
                severe_host_pressure: false,
                skipped_rungs: skipped,
            };
        }
        skipped.push("cross_mirror_failover:no_alternate_mirror".into());
        return EscalationDecision {
            action: EscalationAction::HostBackoff,
            blast_radius: BlastRadius::TaskLocal,
            telemetry_code: "re_resolve_backoff".into(),
            invalidate_url_lease: true,
            severe_host_pressure: false,
            skipped_rungs: skipped,
        };
    }

    // 8. Transient transport / 5xx / EOF -> RetrySameURL -> escalate to ReResolveURL -> Route -> Backoff.
    if attempts.same < 3 {
        attempts.same += 1;
        return EscalationDecision {
            action: EscalationAction::RetrySameUrl,
            blast_radius: BlastRadius::TaskLocal,
            telemetry_code: "transient_retry_same_url".into(),
            invalidate_url_lease: false,
            severe_host_pressure: false,
            skipped_rungs: skipped,
        };
    }
    if attempts.resolve < 2 {
        attempts.resolve += 1;
        return EscalationDecision {
            action: EscalationAction::ReResolveUrl,
            blast_radius: BlastRadius::TaskLocal,
            telemetry_code: "transient_escalate_re_resolve".into(),
            invalidate_url_lease: true,
            severe_host_pressure: false,
            skipped_rungs: skipped,
        };
    }
    if has_alternate_route && attempts.route < 2 {
        attempts.route += 1;
        return EscalationDecision {
            action: EscalationAction::RotateRouteOrIp,
            blast_radius: BlastRadius::HostRoute,
            telemetry_code: "transient_escalate_rotate_route".into(),
            invalidate_url_lease: true,
            severe_host_pressure: false,
            skipped_rungs: skipped,
        };
    }
    skipped.push("rotate_route:unavailable_or_exhausted".into());
    EscalationDecision {
        action: EscalationAction::HostBackoff,
        blast_radius: BlastRadius::TaskLocal,
        telemetry_code: "transient_bounded_backoff".into(),
        invalidate_url_lease: true,
        severe_host_pressure: false,
        skipped_rungs: skipped,
    }
}

fn contains_any(haystack: &str, needles: &[&str]) -> bool {
    needles.iter().any(|n| haystack.contains(n))
}
