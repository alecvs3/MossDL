//! Deterministic 3-tier media extraction router with mandatory fallback telemetry.

use super::tier1_fast::{classify_url, Tier1Candidate, Tier1Classification};
use super::tier2_cli::CliToolKind;
use super::{FallbackReason, MediaPlan, MediaTier};
use serde::{Deserialize, Serialize};
use serde_json::json;

/// Audit record for a single tier escalation hop (AGENTS.md #5).
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct TierTransition {
    pub from_tier: MediaTier,
    pub to_tier: MediaTier,
    pub reason: FallbackReason,
    pub reason_code: String,
    pub detail: String,
}

impl TierTransition {
    pub fn new(
        from_tier: MediaTier,
        to_tier: MediaTier,
        reason: FallbackReason,
        detail: impl Into<String>,
    ) -> Self {
        let reason_code = reason.code().to_string();
        Self {
            from_tier,
            to_tier,
            reason,
            reason_code,
            detail: detail.into(),
        }
    }
}

/// Routing outcome with full structured telemetry for any fallback.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct TierDecision {
    pub url: String,
    pub selected_tier: MediaTier,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub tier1_kind: Option<Tier1Candidate>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub tier2_tool: Option<CliToolKind>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub direct_plan: Option<MediaPlan>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub metadata_endpoint: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub fallback_reason: Option<FallbackReason>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub transitions: Vec<TierTransition>,
}

impl TierDecision {
    /// Emits a structured JSON telemetry payload for `dev_log` / diagnostics.
    pub fn telemetry_json(&self) -> serde_json::Value {
        json!({
            "event": "media_tier_decision",
            "url": self.url,
            "selected_tier": self.selected_tier,
            "tier1_kind": self.tier1_kind,
            "tier2_tool": self.tier2_tool,
            "fallback_reason": self.fallback_reason,
            "fallback_code": self.fallback_reason.as_ref().map(FallbackReason::code),
            "transitions": self.transitions,
        })
    }
}

/// Availability of Tier 2 binaries and Tier 3 Python worker on this host.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct RouterCapabilities {
    pub has_ytdlp: bool,
    pub has_gallery_dl: bool,
    pub allow_python_fallback: bool,
}

impl Default for RouterCapabilities {
    fn default() -> Self {
        Self {
            has_ytdlp: true,
            has_gallery_dl: true,
            allow_python_fallback: true,
        }
    }
}

/// Deterministic 3-tier media extraction router enforcing zero silent cascade bails.
#[derive(Debug, Clone, Default)]
pub struct MediaRouter {
    capabilities: RouterCapabilities,
}

impl MediaRouter {
    pub fn new(capabilities: RouterCapabilities) -> Self {
        Self { capabilities }
    }

    /// Classifies `raw_url` into Tier 1 fast-path, Tier 2 metadata CLI, or Tier 3 Python.
    pub fn route_url(&self, raw_url: &str, proxy_url: Option<&str>) -> TierDecision {
        match classify_url(raw_url, proxy_url) {
            Tier1Classification::DirectPlan { candidate, plan } => TierDecision {
                url: raw_url.to_string(),
                selected_tier: MediaTier::Tier1RustFast,
                tier1_kind: Some(candidate),
                tier2_tool: None,
                direct_plan: Some(plan),
                metadata_endpoint: None,
                fallback_reason: None,
                transitions: Vec::new(),
            },
            Tier1Classification::NeedsFetch {
                candidate,
                fetch_url,
            } => TierDecision {
                url: raw_url.to_string(),
                selected_tier: MediaTier::Tier1RustFast,
                tier1_kind: Some(candidate),
                tier2_tool: None,
                direct_plan: None,
                metadata_endpoint: Some(fetch_url),
                fallback_reason: None,
                transitions: Vec::new(),
            },
            Tier1Classification::Declined {
                reason,
                detail,
                prefer_gallery_dl,
            } => self.escalate_tier1_failure(raw_url, reason, detail, prefer_gallery_dl),
        }
    }

    /// Escalates a Tier 1 decline or runtime parse/fetch failure with explicit telemetry.
    pub fn escalate_tier1_failure(
        &self,
        raw_url: &str,
        reason: FallbackReason,
        detail: impl Into<String>,
        prefer_gallery_dl: bool,
    ) -> TierDecision {
        let detail = detail.into();
        if matches!(
            reason,
            FallbackReason::CaptchaOrAuthRequired | FallbackReason::RequiresInteractiveBrowser
        ) {
            return TierDecision {
                url: raw_url.to_string(),
                selected_tier: MediaTier::Tier3PythonWorker,
                tier1_kind: None,
                tier2_tool: None,
                direct_plan: None,
                metadata_endpoint: None,
                fallback_reason: Some(reason.clone()),
                transitions: vec![TierTransition::new(
                    MediaTier::Tier1RustFast,
                    MediaTier::Tier3PythonWorker,
                    reason,
                    detail,
                )],
            };
        }

        let tool = if prefer_gallery_dl {
            CliToolKind::GalleryDl
        } else {
            CliToolKind::YtDlp
        };
        let mut transitions = vec![TierTransition::new(
            MediaTier::Tier1RustFast,
            MediaTier::Tier2CliMetadata,
            reason.clone(),
            detail,
        )];
        let available = match tool {
            CliToolKind::YtDlp => self.capabilities.has_ytdlp,
            CliToolKind::GalleryDl => self.capabilities.has_gallery_dl,
        };
        if available {
            return TierDecision {
                url: raw_url.to_string(),
                selected_tier: MediaTier::Tier2CliMetadata,
                tier1_kind: None,
                tier2_tool: Some(tool),
                direct_plan: None,
                metadata_endpoint: None,
                fallback_reason: Some(reason),
                transitions,
            };
        }

        transitions.push(TierTransition::new(
            MediaTier::Tier2CliMetadata,
            MediaTier::Tier3PythonWorker,
            FallbackReason::BinaryUnavailable,
            format!("Tier 2 binary {:?} unavailable in media-tools", tool),
        ));
        TierDecision {
            url: raw_url.to_string(),
            selected_tier: MediaTier::Tier3PythonWorker,
            tier1_kind: None,
            tier2_tool: None,
            direct_plan: None,
            metadata_endpoint: None,
            fallback_reason: Some(FallbackReason::BinaryUnavailable),
            transitions,
        }
    }

    /// Escalates a failed Tier 2 CLI execution to Tier 3 while preserving prior transitions.
    pub fn escalate_tier2_failure(
        &self,
        prior: &TierDecision,
        reason: FallbackReason,
        detail: impl Into<String>,
    ) -> TierDecision {
        let mut transitions = prior.transitions.clone();
        transitions.push(TierTransition::new(
            MediaTier::Tier2CliMetadata,
            MediaTier::Tier3PythonWorker,
            reason.clone(),
            detail,
        ));
        TierDecision {
            url: prior.url.clone(),
            selected_tier: MediaTier::Tier3PythonWorker,
            tier1_kind: prior.tier1_kind,
            tier2_tool: None,
            direct_plan: None,
            metadata_endpoint: None,
            fallback_reason: Some(reason),
            transitions,
        }
    }
}
