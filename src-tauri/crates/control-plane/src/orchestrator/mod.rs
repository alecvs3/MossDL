//! Rust-native download orchestrator runtime (Steps 2 & 4 of `rust_scheduler_orchestrator_plan.md`).
//!
//! Enforces strict coexistence with the lazy Python engine via `OrchestratorMode`,
//! fenced `rust:*` task leases, shared `host_concurrency_profiles` SQLite persistence,
//! OS Job Object containment, serialized SQLite writer actor, and event-driven Tokio pump.

#![deny(clippy::await_holding_lock)]

pub mod db_actor;
pub mod engine_runs;
mod found_link;
mod host_feedback;
pub mod host_profiles;
pub mod job_object;
pub mod link_cache;
mod lookup;
mod moving;
pub mod pump;
mod route_gate;
pub mod runner;
mod redact;
pub mod speed_limits;
pub mod unpack;

#[cfg(test)]
pub(crate) mod torture_tests;
#[cfg(test)]
mod moving_tests;

/// Rollout / ownership mode controlled by `general.orchestratorMode`.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub enum OrchestratorMode {
    /// Legacy coexistence: Python owns scheduling; Rust only handles explicit direct/plugin tasks when Python sleeps.
    Legacy,
    /// Shadow diagnostics: Rust orchestrator computes dry-run plans/metrics while Python schedules.
    Shadow,
    /// Hybrid native scheduling: Rust orchestrator runs queued/scheduled/retried direct & native-plugin downloads.
    #[default]
    RustDirect,
    /// Full Rust scheduling authority: Python start paths and pump are gated off via `MOSSDL_SCHEDULER_OWNER=rust`.
    RustAuthoritative,
}

impl OrchestratorMode {
    pub fn from_setting(raw: Option<&str>) -> Self {
        match raw.unwrap_or_default().trim().to_ascii_lowercase().as_str() {
            "legacy" => Self::Legacy,
            "shadow" => Self::Shadow,
            "rust_authoritative" => Self::RustAuthoritative,
            _ => Self::default(),
        }
    }

    pub const fn as_str(self) -> &'static str {
        match self {
            Self::Legacy => "legacy",
            Self::Shadow => "shadow",
            Self::RustDirect => "rust_direct",
            Self::RustAuthoritative => "rust_authoritative",
        }
    }

    /// Value passed to lazy Python via `MOSSDL_SCHEDULER_OWNER`.
    pub const fn scheduler_owner_env(self) -> &'static str {
        match self {
            Self::RustAuthoritative => "rust",
            Self::RustDirect => "hybrid",
            Self::Legacy | Self::Shadow => "python",
        }
    }

    pub const fn rust_pump_enabled(self) -> bool {
        matches!(self, Self::RustDirect | Self::RustAuthoritative)
    }
}

/// Prefix used for all task and transfer leases owned by the Rust orchestrator.
pub const RUST_LEASE_PREFIX: &str = "rust:";

/// Format a fenced monotonic Rust lease identifier (`rust:<epoch>:<attempt>`).
pub fn rust_lease_id(epoch: u64, attempt: i64) -> String {
    format!("{RUST_LEASE_PREFIX}{epoch}:{attempt}")
}

/// True when `lease_id` belongs to the Rust control plane / orchestrator.
pub fn is_rust_lease(lease_id: Option<&str>) -> bool {
    lease_id.is_some_and(|s| s.starts_with(RUST_LEASE_PREFIX))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn mode_round_trips_and_maps_scheduler_owner_env() {
        assert_eq!(OrchestratorMode::from_setting(None), OrchestratorMode::RustDirect);
        assert_eq!(OrchestratorMode::from_setting(Some("unknown")), OrchestratorMode::RustDirect);
        assert_eq!(OrchestratorMode::from_setting(Some("legacy")), OrchestratorMode::Legacy);
        assert_eq!(OrchestratorMode::from_setting(Some("shadow")), OrchestratorMode::Shadow);
        assert_eq!(OrchestratorMode::from_setting(Some("rust_direct")), OrchestratorMode::RustDirect);
        assert_eq!(
            OrchestratorMode::from_setting(Some("rust_authoritative")),
            OrchestratorMode::RustAuthoritative
        );
        assert_eq!(OrchestratorMode::Legacy.scheduler_owner_env(), "python");
        assert_eq!(OrchestratorMode::RustDirect.scheduler_owner_env(), "hybrid");
        assert_eq!(OrchestratorMode::RustAuthoritative.scheduler_owner_env(), "rust");
        assert!(!OrchestratorMode::Legacy.rust_pump_enabled());
        assert!(!OrchestratorMode::Shadow.rust_pump_enabled());
        assert!(OrchestratorMode::RustDirect.rust_pump_enabled());
        assert!(OrchestratorMode::RustAuthoritative.rust_pump_enabled());
    }

    #[test]
    fn rust_lease_id_format_and_detection() {
        let lease = rust_lease_id(7, 3);
        assert_eq!(lease, "rust:7:3");
        assert!(is_rust_lease(Some(&lease)));
        assert!(!is_rust_lease(Some("uuid-python-lease")));
        assert!(!is_rust_lease(None));
    }
}

#[cfg(test)]
mod route_tests;

#[cfg(test)]
mod clock_tests;

#[cfg(test)]
mod handover_tests;
#[cfg(test)]
mod found_link_tests;
#[cfg(test)]
mod core_fault_tests;
#[cfg(test)]
mod host_recovery_tests;
#[cfg(test)]
mod unpack_tests;
