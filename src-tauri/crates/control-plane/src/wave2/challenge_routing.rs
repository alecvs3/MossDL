//! Exact Rust port of `engine/challenge_routing.py` (contract-driven CAPTCHA solver routing).

use serde::{Deserialize, Serialize};
use serde_json::{Map, Value};
use std::collections::{BTreeMap, BTreeSet};

pub const ELIGIBLE: &str = "eligible";
pub const MANUAL: &str = "manual_fallback";
pub const SHADOW_ONLY: &str = "shadow_only";
pub const NO_DECLARATION: &str = "no_capability_declared";
pub const DISABLED: &str = "disabled";
pub const UNSUPPORTED_TYPE: &str = "unsupported_type";
pub const MISSING_INPUT: &str = "missing_input";
pub const UNHEALTHY: &str = "unhealthy";
pub const AUTOMATION_OFF: &str = "automation_off";
pub const TYPE_OFF: &str = "type_disabled_by_user";
pub const DECLINED: &str = "declined_by_solver";

pub const IMAGE_INPUTS: &[&str] = &[
    "image_data",
    "image_url",
    "image_base64",
    "image_path",
    "image_bytes",
    "text_prompt",
    "raw_text",
    "mock_solution",
];
pub const PAGE_INPUTS: &[&str] = &["page_url", "url"];
pub const SITEKEY_INPUTS: &[&str] = &["site_key", "sitekey"];

fn is_truthy(value: &Value) -> bool {
    match value {
        Value::Null => false,
        Value::Bool(b) => *b,
        Value::Number(n) => n.as_f64().is_some_and(|f| f != 0.0),
        Value::String(s) => !s.is_empty(),
        Value::Array(a) => !a.is_empty(),
        Value::Object(m) => !m.is_empty(),
    }
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct SolverCapability {
    pub challenge_types: BTreeSet<String>,
    pub output: String,
    pub artifact_scope: String,
    #[serde(default)]
    pub inputs: BTreeMap<String, Vec<BTreeSet<String>>>,
    #[serde(default)]
    pub identity_bound: bool,
    #[serde(default = "default_true")]
    pub production: bool,
    #[serde(default)]
    pub manual: bool,
}

fn default_true() -> bool {
    true
}

impl SolverCapability {
    pub fn missing_input(&self, challenge_type: &str, params: &Map<String, Value>) -> Option<String> {
        let groups = self
            .inputs
            .get(challenge_type)
            .or_else(|| self.inputs.get("*"))?;
        for group in groups {
            let satisfied = group
                .iter()
                .any(|name| params.get(name).is_some_and(is_truthy));
            if !satisfied {
                let names: Vec<&str> = group.iter().map(String::as_str).collect();
                return Some(names.join("/"));
            }
        }
        None
    }
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct Health {
    pub healthy: bool,
    #[serde(default)]
    pub reason: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct ChallengeInput {
    pub id: String,
    pub captcha_type: String,
    #[serde(default)]
    pub params: Map<String, Value>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct SolverCandidate {
    pub solver_id: String,
    pub enabled: bool,
    pub capability: Option<SolverCapability>,
    pub health: Health,
    #[serde(default = "default_true")]
    pub can_solve: bool,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct RouteDecision {
    pub solver_id: String,
    pub disposition: String,
    pub reason: String,
    pub detail: String,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct RoutePlan {
    pub challenge_id: String,
    pub automated: Vec<String>,
    pub shadow: Vec<String>,
    pub manual: Vec<String>,
    pub decisions: Vec<RouteDecision>,
}

impl RoutePlan {
    pub fn manual_required(&self) -> bool {
        self.automated.is_empty()
    }
}

/// Decide, for every candidate solver, whether it may try `challenge` and why.
pub fn route(
    challenge: &ChallengeInput,
    solvers: &[SolverCandidate],
    automation_enabled: bool,
    type_enabled: bool,
) -> RoutePlan {
    let mut plan = RoutePlan {
        challenge_id: challenge.id.clone(),
        automated: Vec::new(),
        shadow: Vec::new(),
        manual: Vec::new(),
        decisions: Vec::with_capacity(solvers.len()),
    };

    for solver in solvers {
        let mut detail = String::new();
        let reason = match &solver.capability {
            None => NO_DECLARATION,
            Some(_) if !solver.enabled => DISABLED,
            Some(cap) if !cap.challenge_types.contains(&challenge.captcha_type) => UNSUPPORTED_TYPE,
            Some(cap) => {
                if let Some(missing) = cap.missing_input(&challenge.captcha_type, &challenge.params) {
                    detail = missing;
                    MISSING_INPUT
                } else if !solver.health.healthy {
                    detail = solver.health.reason.clone();
                    UNHEALTHY
                } else if cap.manual {
                    MANUAL
                } else if !cap.production {
                    SHADOW_ONLY
                } else if !automation_enabled {
                    AUTOMATION_OFF
                } else if !type_enabled {
                    TYPE_OFF
                } else if !solver.can_solve {
                    DECLINED
                } else {
                    ELIGIBLE
                }
            }
        };

        let disposition = match reason {
            ELIGIBLE => {
                plan.automated.push(solver.solver_id.clone());
                "try"
            }
            SHADOW_ONLY => {
                plan.shadow.push(solver.solver_id.clone());
                "shadow"
            }
            MANUAL => {
                plan.manual.push(solver.solver_id.clone());
                "manual"
            }
            _ => "rejected",
        };

        plan.decisions.push(RouteDecision {
            solver_id: solver.solver_id.clone(),
            disposition: disposition.to_string(),
            reason: reason.to_string(),
            detail,
        });
    }

    plan
}
