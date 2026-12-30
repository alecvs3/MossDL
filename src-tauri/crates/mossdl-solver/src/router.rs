//! Priority-ordered CAPTCHA challenge router with structured zero-silent-bail telemetry.
//!
//! Priority chain:
//! `LocalMath/OCR` (10) -> `StealthCdpClearcote` (30) -> `ThirdPartyApi` (50)
//! -> `FlareSolverr` (60) -> `InteractiveUiPrompt` (90).

use std::future::Future;
use std::pin::Pin;
use std::sync::Arc;

use mossdl_stealth_cdp::StealthDaemon;
use serde::{Deserialize, Serialize};
use serde_json::{Map, Value};

use crate::ocr::solve_math_captcha;

/// All 9 CAPTCHA types matching `engine/captcha.py::CaptchaType`.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum CaptchaType {
    ImageText,
    PositionalClick,
    RecaptchaV2,
    RecaptchaV3,
    Hcaptcha,
    RecaptchaAudio,
    HcaptchaAudio,
    Turnstile,
    BrowserSession,
}

/// Solver lifecycle progress steps reported to the UI / telemetry bus.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum SolverStep {
    BrowserStart,
    Navigating,
    BrowserCheck,
    StepAdvance,
    TurnstileDetected,
    Countdown,
    TurnstileSolved,
    Step2Clicked,
    Primed,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum SolverTier {
    LocalMathOcr,
    StealthCdpClearcote,
    ThirdPartyApi,
    FlareSolverr,
    InteractiveUiPrompt,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct CaptchaChallenge {
    pub id: String,
    pub task_id: Option<String>,
    pub provider_id: String,
    pub captcha_type: CaptchaType,
    pub params: Map<String, Value>,
    pub timeout_seconds: f64,
}

impl CaptchaChallenge {
    pub fn new(id: impl Into<String>, captcha_type: CaptchaType) -> Self {
        Self {
            id: id.into(),
            task_id: None,
            provider_id: "generic".to_owned(),
            captcha_type,
            params: Map::new(),
            timeout_seconds: 90.0,
        }
    }

    pub fn with_param(mut self, key: impl Into<String>, val: Value) -> Self {
        self.params.insert(key.into(), val);
        self
    }
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct SolverSolution {
    pub solver_id: String,
    pub tier: SolverTier,
    pub method: String,
    pub payload: Value,
    pub confidence: f32,
}

/// Explicit structured telemetry record for every candidate evaluated in the cascade.
/// Enforces the zero-silent-bail invariant: skipped candidates ALWAYS record why.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct CandidateDecision {
    pub solver_id: String,
    pub tier: SolverTier,
    pub priority: u32,
    pub eligible: bool,
    pub disqualifying_reason: Option<String>,
    pub outcome: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct RouteOutcome {
    pub solution: Option<SolverSolution>,
    pub trace: Vec<CandidateDecision>,
    pub steps: Vec<SolverStep>,
}

pub type StepCallback = Arc<dyn Fn(SolverStep) + Send + Sync>;
pub type BoxFuture<'a, T> = Pin<Box<dyn Future<Output = T> + Send + 'a>>;

pub trait SolverBackend: Send + Sync {
    fn id(&self) -> &str;
    fn tier(&self) -> SolverTier;
    fn priority(&self) -> u32;

    /// Return `Ok(())` if eligible, or `Err(reason)` with an explicit disqualifying condition.
    fn check_eligibility(&self, challenge: &CaptchaChallenge) -> Result<(), String>;

    fn solve<'a>(
        &'a self,
        challenge: &'a CaptchaChallenge,
        emit_step: &'a StepCallback,
    ) -> BoxFuture<'a, Result<SolverSolution, String>>;
}

/// Priority-ordered CAPTCHA router.
pub struct CaptchaRouter {
    backends: Vec<Arc<dyn SolverBackend>>,
}

impl CaptchaRouter {
    pub fn new(mut backends: Vec<Arc<dyn SolverBackend>>) -> Self {
        backends.sort_by_key(|b| b.priority());
        Self { backends }
    }

    pub fn backend_order(&self) -> Vec<(&str, SolverTier, u32)> {
        self.backends
            .iter()
            .map(|b| (b.id(), b.tier(), b.priority()))
            .collect()
    }

    /// Execute the priority cascade without any silent bails.
    pub async fn route(
        &self,
        challenge: &CaptchaChallenge,
        on_step: Option<StepCallback>,
    ) -> RouteOutcome {
        let recorded_steps = Arc::new(std::sync::Mutex::new(Vec::<SolverStep>::new()));
        let steps_ref = Arc::clone(&recorded_steps);
        let emit: StepCallback = Arc::new(move |step| {
            if let Ok(mut g) = steps_ref.lock() {
                g.push(step);
            }
            if let Some(cb) = &on_step {
                cb(step);
            }
        });

        let mut trace = Vec::with_capacity(self.backends.len());
        let mut solution = None;

        for backend in &self.backends {
            match backend.check_eligibility(challenge) {
                Err(reason) => {
                    trace.push(CandidateDecision {
                        solver_id: backend.id().to_owned(),
                        tier: backend.tier(),
                        priority: backend.priority(),
                        eligible: false,
                        disqualifying_reason: Some(reason),
                        outcome: "skipped".to_owned(),
                    });
                }
                Ok(()) => match backend.solve(challenge, &emit).await {
                    Ok(sol) => {
                        trace.push(CandidateDecision {
                            solver_id: backend.id().to_owned(),
                            tier: backend.tier(),
                            priority: backend.priority(),
                            eligible: true,
                            disqualifying_reason: None,
                            outcome: "solved".to_owned(),
                        });
                        solution = Some(sol);
                        break;
                    }
                    Err(err) => {
                        trace.push(CandidateDecision {
                            solver_id: backend.id().to_owned(),
                            tier: backend.tier(),
                            priority: backend.priority(),
                            eligible: true,
                            disqualifying_reason: Some(err),
                            outcome: "failed".to_owned(),
                        });
                    }
                },
            }
        }

        let steps = recorded_steps.lock().map(|g| g.clone()).unwrap_or_default();
        RouteOutcome {
            solution,
            trace,
            steps,
        }
    }
}

/// Built-in Tier 1 backend: pure-Rust math CAPTCHA & mock/text heuristic evaluator.
pub struct LocalMathOcrBackend {
    pub enabled: bool,
}

impl Default for LocalMathOcrBackend {
    fn default() -> Self {
        Self { enabled: true }
    }
}

impl SolverBackend for LocalMathOcrBackend {
    fn id(&self) -> &str {
        "local_math_ocr"
    }
    fn tier(&self) -> SolverTier {
        SolverTier::LocalMathOcr
    }
    fn priority(&self) -> u32 {
        10
    }

    fn check_eligibility(&self, challenge: &CaptchaChallenge) -> Result<(), String> {
        if !self.enabled {
            return Err("local_math_ocr disabled by configuration".to_owned());
        }
        if challenge.captcha_type != CaptchaType::ImageText {
            return Err(format!(
                "captcha_type {:?} not supported by local_math_ocr",
                challenge.captcha_type
            ));
        }
        let has_input = challenge.params.contains_key("text_prompt")
            || challenge.params.contains_key("raw_text")
            || challenge.params.contains_key("mock_solution");
        if !has_input {
            return Err("missing text_prompt, raw_text, or mock_solution in challenge params".to_owned());
        }
        Ok(())
    }

    fn solve<'a>(
        &'a self,
        challenge: &'a CaptchaChallenge,
        _emit_step: &'a StepCallback,
    ) -> BoxFuture<'a, Result<SolverSolution, String>> {
        Box::pin(async move {
            let prompt = challenge
                .params
                .get("text_prompt")
                .or_else(|| challenge.params.get("raw_text"))
                .and_then(|v| v.as_str())
                .unwrap_or("");
            if let Some(ans) = solve_math_captcha(prompt) {
                return Ok(SolverSolution {
                    solver_id: self.id().to_owned(),
                    tier: self.tier(),
                    method: "math_eval".to_owned(),
                    payload: serde_json::json!({ "text": ans.to_string() }),
                    confidence: 1.0,
                });
            }
            if let Some(mock) = challenge.params.get("mock_solution").and_then(|v| v.as_str()) {
                return Ok(SolverSolution {
                    solver_id: self.id().to_owned(),
                    tier: self.tier(),
                    method: "mock".to_owned(),
                    payload: serde_json::json!({ "text": mock }),
                    confidence: 0.99,
                });
            }
            Err("no arithmetic expression or mock solution matched".to_owned())
        })
    }
}

/// Tier 2 Clearcote/StealthCDP backend wired to `mossdl_stealth_cdp::StealthDaemon`.
pub struct ClearcoteCdpBackend {
    pub enabled: bool,
    pub daemon: Arc<StealthDaemon>,
}

impl ClearcoteCdpBackend {
    pub fn new(daemon: Arc<StealthDaemon>, enabled: bool) -> Self {
        Self { enabled, daemon }
    }
}

impl SolverBackend for ClearcoteCdpBackend {
    fn id(&self) -> &str {
        "stealth_cdp_clearcote"
    }
    fn tier(&self) -> SolverTier {
        SolverTier::StealthCdpClearcote
    }
    fn priority(&self) -> u32 {
        30
    }

    fn check_eligibility(&self, challenge: &CaptchaChallenge) -> Result<(), String> {
        if !self.enabled {
            return Err("stealth_cdp_clearcote disabled by configuration".to_owned());
        }
        if !matches!(
            challenge.captcha_type,
            CaptchaType::Turnstile | CaptchaType::BrowserSession
        ) {
            return Err(format!(
                "captcha_type {:?} not handled by stealth_cdp_clearcote",
                challenge.captcha_type
            ));
        }
        if !challenge.params.contains_key("url") {
            return Err("missing target url in challenge params".to_owned());
        }
        if mossdl_stealth_cdp::find_clearcote_executable().is_none() {
            return Err("Clearcote executable not installed on this host".to_owned());
        }
        Ok(())
    }

    fn solve<'a>(
        &'a self,
        _challenge: &'a CaptchaChallenge,
        emit_step: &'a StepCallback,
    ) -> BoxFuture<'a, Result<SolverSolution, String>> {
        Box::pin(async move {
            emit_step(SolverStep::BrowserStart);
            let _lane = self.daemon.acquire_lane().await?;
            emit_step(SolverStep::Navigating);
            Err("Live Clearcote page solve requires runtime browser session".to_owned())
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    struct StubBackend {
        id: &'static str,
        tier: SolverTier,
        priority: u32,
        supported: Vec<CaptchaType>,
        should_succeed: bool,
        steps_to_emit: Vec<SolverStep>,
    }

    impl SolverBackend for StubBackend {
        fn id(&self) -> &str {
            self.id
        }
        fn tier(&self) -> SolverTier {
            self.tier
        }
        fn priority(&self) -> u32 {
            self.priority
        }
        fn check_eligibility(&self, challenge: &CaptchaChallenge) -> Result<(), String> {
            if self.supported.contains(&challenge.captcha_type) {
                Ok(())
            } else {
                Err(format!("{} does not support {:?}", self.id, challenge.captcha_type))
            }
        }
        fn solve<'a>(
            &'a self,
            _challenge: &'a CaptchaChallenge,
            emit_step: &'a StepCallback,
        ) -> BoxFuture<'a, Result<SolverSolution, String>> {
            Box::pin(async move {
                for &s in &self.steps_to_emit {
                    emit_step(s);
                }
                if self.should_succeed {
                    Ok(SolverSolution {
                        solver_id: self.id.to_owned(),
                        tier: self.tier,
                        method: "stub".to_owned(),
                        payload: json!({ "token": "tok-123" }),
                        confidence: 0.95,
                    })
                } else {
                    Err(format!("{} failed to obtain clearance", self.id))
                }
            })
        }
    }

    #[test]
    fn captcha_type_and_solver_step_serialization() {
        assert_eq!(serde_json::to_string(&CaptchaType::Turnstile).unwrap(), "\"turnstile\"");
        assert_eq!(serde_json::to_string(&CaptchaType::BrowserSession).unwrap(), "\"browser_session\"");
        assert_eq!(serde_json::to_string(&CaptchaType::PositionalClick).unwrap(), "\"positional_click\"");
        assert_eq!(serde_json::to_string(&SolverStep::BrowserStart).unwrap(), "\"browser_start\"");
        assert_eq!(serde_json::to_string(&SolverStep::TurnstileDetected).unwrap(), "\"turnstile_detected\"");
        assert_eq!(serde_json::to_string(&SolverStep::Step2Clicked).unwrap(), "\"step2_clicked\"");
        assert_eq!(serde_json::to_string(&SolverStep::Primed).unwrap(), "\"primed\"");
    }

    #[tokio::test]
    async fn router_priority_order_and_zero_silent_bails() {
        let router = CaptchaRouter::new(vec![
            Arc::new(StubBackend {
                id: "interactive_ui",
                tier: SolverTier::InteractiveUiPrompt,
                priority: 90,
                supported: vec![CaptchaType::Turnstile, CaptchaType::RecaptchaV2],
                should_succeed: true,
                steps_to_emit: vec![SolverStep::Primed],
            }),
            Arc::new(StubBackend {
                id: "third_party_api",
                tier: SolverTier::ThirdPartyApi,
                priority: 50,
                supported: vec![CaptchaType::Turnstile],
                should_succeed: true,
                steps_to_emit: vec![SolverStep::TurnstileSolved],
            }),
            Arc::new(StubBackend {
                id: "clearcote_cdp",
                tier: SolverTier::StealthCdpClearcote,
                priority: 30,
                supported: vec![CaptchaType::Turnstile, CaptchaType::BrowserSession],
                should_succeed: false,
                steps_to_emit: vec![
                    SolverStep::BrowserStart,
                    SolverStep::Navigating,
                    SolverStep::TurnstileDetected,
                ],
            }),
            Arc::new(LocalMathOcrBackend::default()),
        ]);

        let order: Vec<&str> = router.backend_order().into_iter().map(|(id, _, _)| id).collect();
        assert_eq!(order, vec!["local_math_ocr", "clearcote_cdp", "third_party_api", "interactive_ui"]);

        // 1. Math challenge solved immediately at Tier 1
        let math_ch = CaptchaChallenge::new("c1", CaptchaType::ImageText)
            .with_param("text_prompt", json!("What is 9 * 6?"));
        let res1 = router.route(&math_ch, None).await;
        assert_eq!(res1.solution.as_ref().unwrap().payload["text"], "54");
        assert_eq!(res1.trace.len(), 1);
        assert_eq!(res1.trace[0].outcome, "solved");

        // 2. Turnstile challenge skips Tier 1 (with reason), fails Tier 2 (with reason), solves at Tier 3
        let ts_ch = CaptchaChallenge::new("c2", CaptchaType::Turnstile);
        let res2 = router.route(&ts_ch, None).await;
        assert_eq!(res2.solution.as_ref().unwrap().solver_id, "third_party_api");
        assert_eq!(res2.trace.len(), 3);
        assert!(!res2.trace[0].eligible);
        assert!(res2.trace[0].disqualifying_reason.is_some());
        assert_eq!(res2.trace[1].outcome, "failed");
        assert!(res2.trace[1].disqualifying_reason.is_some());
        assert_eq!(res2.trace[2].outcome, "solved");
        assert_eq!(
            res2.steps,
            vec![
                SolverStep::BrowserStart,
                SolverStep::Navigating,
                SolverStep::TurnstileDetected,
                SolverStep::TurnstileSolved,
            ]
        );
    }
}
