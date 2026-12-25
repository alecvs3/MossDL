//! Decoupled Control-Plane GCRA pacer, Data-Plane Gradient2 + Marginal-Goodput AIMD,
//! 3-state Single-Canary Circuit Breaker, and Jacobson/Karels JIT CONWIP estimator.

use serde::{Deserialize, Serialize};

use super::item_prober::ItemWidthProber;

const MIN_BACKOFF_MS: u64 = 2_000;
const MAX_BACKOFF_MS: u64 = 90_000;
/// A wait the host asked for is honoured well past our own guesses.
const MAX_RETRY_AFTER_MS: u64 = 60 * 60 * 1_000;
/// Clean transfer time after a cooldown before a running stream reopens the host.
const MIN_PROGRESS_PROOF_MS: u64 = 10_000;
const MARGINAL_GAIN_THRESHOLD: f64 = 0.06;
const GRADIENT_HEALTHY_FLOOR: f64 = 0.88;
const GRADIENT_TRIM_FLOOR: f64 = 0.85;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum CircuitState {
    Closed,
    Open,
    HalfOpen,
}

/// 3-state circuit breaker with strict single-canary probe in HalfOpen.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct CircuitBreaker {
    pub state: CircuitState,
    pub consecutive_failures: u32,
    pub trip_threshold: u32,
    pub open_until_ms: u64,
    pub prev_backoff_ms: u64,
    pub canary_in_flight: bool,
}

impl Default for CircuitBreaker {
    fn default() -> Self {
        Self {
            state: CircuitState::Closed,
            consecutive_failures: 0,
            trip_threshold: 3,
            open_until_ms: 0,
            prev_backoff_ms: MIN_BACKOFF_MS,
            canary_in_flight: false,
        }
    }
}

impl CircuitBreaker {
    /// Deterministic decorrelated jitter bounded to [2s, 90s]; an explicit Retry-After is
    /// honoured up to an hour.
    pub fn next_backoff_ms(&mut self, retry_after_s: Option<f64>, jitter_unit: f64) -> u64 {
        let j = jitter_unit.clamp(0.0, 1.0);
        if let Some(ra) = retry_after_s {
            if ra > 0.0 {
                let ra_ms = (ra * 1000.0) as u64;
                let jitter_ms = (j * 1_500.0) as u64;
                let delay = ra_ms.saturating_add(jitter_ms).clamp(1_000, MAX_RETRY_AFTER_MS);
                self.prev_backoff_ms = delay.min(MAX_BACKOFF_MS);
                return delay;
            }
        }
        let upper = self.prev_backoff_ms.saturating_mul(3).clamp(MIN_BACKOFF_MS, MAX_BACKOFF_MS);
        let span = upper.saturating_sub(MIN_BACKOFF_MS);
        let delay = MIN_BACKOFF_MS.saturating_add((span as f64 * j) as u64);
        self.prev_backoff_ms = delay.clamp(MIN_BACKOFF_MS, MAX_BACKOFF_MS);
        self.prev_backoff_ms
    }

    /// Check whether a request can be admitted now. Returns `(allowed, wait_ms, is_canary)`.
    pub fn try_admit(&mut self, now_ms: u64) -> (bool, u64, bool) {
        match self.state {
            CircuitState::Closed => (true, 0, false),
            CircuitState::Open => {
                if now_ms < self.open_until_ms {
                    (false, self.open_until_ms - now_ms, false)
                } else {
                    self.state = CircuitState::HalfOpen;
                    self.canary_in_flight = true;
                    (true, 0, true)
                }
            }
            CircuitState::HalfOpen => {
                if self.canary_in_flight {
                    (false, 500, false)
                } else {
                    self.canary_in_flight = true;
                    (true, 0, true)
                }
            }
        }
    }

    pub fn record_success(&mut self) -> bool {
        let recovered = self.state != CircuitState::Closed;
        self.state = CircuitState::Closed;
        self.consecutive_failures = 0;
        self.open_until_ms = 0;
        self.prev_backoff_ms = MIN_BACKOFF_MS;
        self.canary_in_flight = false;
        recovered
    }

    /// Streams kept moving after the cooldown. Files can be hours long, so waiting
    /// for one to finish would hold the host at a single stream. The backoff is
    /// kept, so a host that refuses again waits longer each time.
    pub fn record_progress(&mut self, now_ms: u64) -> bool {
        let proof_ms = self.prev_backoff_ms.max(MIN_PROGRESS_PROOF_MS);
        if self.state == CircuitState::Closed || now_ms < self.open_until_ms.saturating_add(proof_ms) {
            return false;
        }
        let backoff = self.prev_backoff_ms;
        self.record_success();
        self.prev_backoff_ms = backoff;
        true
    }

    pub fn record_failure(
        &mut self,
        now_ms: u64,
        retry_after_s: Option<f64>,
        force_trip: bool,
        jitter_unit: f64,
    ) -> u64 {
        self.consecutive_failures = self.consecutive_failures.saturating_add(1);
        self.canary_in_flight = false;
        let delay_ms = self.next_backoff_ms(retry_after_s, jitter_unit);
        if force_trip
            || self.state == CircuitState::HalfOpen
            || self.consecutive_failures >= self.trip_threshold
        {
            self.state = CircuitState::Open;
            self.open_until_ms = now_ms.saturating_add(delay_ms);
        }
        delay_ms
    }

    pub fn reset(&mut self) {
        *self = Self {
            trip_threshold: self.trip_threshold,
            ..Self::default()
        };
    }
}

/// Control-plane Generic Cell Rate Algorithm (GCRA) pacer.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct GcraPacer {
    pub tat_ms: u64,
    pub base_emission_ms: u64,
    pub emission_ms: u64,
    pub max_emission_ms: u64,
    pub burst_capacity: u32,
    pub clean_streak: u32,
}

impl Default for GcraPacer {
    fn default() -> Self {
        Self {
            tat_ms: 0,
            base_emission_ms: 1_200,
            emission_ms: 1_200,
            max_emission_ms: 15_000,
            burst_capacity: 2,
            clean_streak: 0,
        }
    }
}

impl GcraPacer {
    pub fn check_wait_ms(&self, now_ms: u64) -> u64 {
        let tau = (self.burst_capacity.saturating_sub(1) as u64).saturating_mul(self.emission_ms);
        let tat_eff = self.tat_ms.max(now_ms);
        let allow_at = tat_eff.saturating_sub(tau);
        allow_at.saturating_sub(now_ms)
    }

    pub fn try_admit(&mut self, now_ms: u64) -> Result<(), u64> {
        let wait = self.check_wait_ms(now_ms);
        if wait > 0 {
            return Err(wait);
        }
        self.tat_ms = self.tat_ms.max(now_ms).saturating_add(self.emission_ms);
        Ok(())
    }

    pub fn observe_success(&mut self) {
        self.clean_streak = self.clean_streak.saturating_add(1);
        if self.clean_streak >= 5 {
            self.clean_streak = 0;
            let decayed = ((self.emission_ms as f64) * 0.85) as u64;
            self.emission_ms = decayed.max(self.base_emission_ms);
        }
    }

    pub fn observe_rate_limit(&mut self, now_ms: u64, retry_after_s: Option<f64>) {
        self.clean_streak = 0;
        let scaled = ((self.emission_ms as f64) * 1.75) as u64;
        let ra_ms = retry_after_s.map(|s| (s.max(0.0) * 1000.0) as u64).unwrap_or(0);
        self.emission_ms = scaled.max(ra_ms).clamp(self.base_emission_ms, self.max_emission_ms);
        // `check_wait_ms` lets a burst through `tau` early, so the floor must sit
        // `tau` past the wait; otherwise the burst allowance cancels Retry-After.
        let tau = (self.burst_capacity.saturating_sub(1) as u64).saturating_mul(self.emission_ms);
        let floor_tat = now_ms.saturating_add(ra_ms.max(self.emission_ms)).saturating_add(tau);
        self.tat_ms = self.tat_ms.max(floor_tat);
    }
}

/// Data-plane Hybrid Gradient2 + Marginal-Goodput AIMD concurrency controller.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct DataPlaneController {
    pub limit: f64,
    pub max_limit: f64,
    pub min_ttfb_ms: f64,
    pub ewma_ttfb_ms: f64,
    pub prev_goodput_bps: f64,
    pub prev_width: usize,
    pub clean_completions: u32,
    /// Finished transfers seen. Until there is one, `limit` is only a default.
    #[serde(default)]
    pub samples: u32,
}

impl Default for DataPlaneController {
    fn default() -> Self {
        Self {
            limit: 4.0,
            max_limit: 8.0,
            min_ttfb_ms: 0.0,
            ewma_ttfb_ms: 0.0,
            prev_goodput_bps: 0.0,
            prev_width: 0,
            clean_completions: 0,
            samples: 0,
        }
    }
}

impl DataPlaneController {
    /// Start from the width the engine was already using, not the default.
    pub fn begin_sample(&mut self, seed_width: Option<usize>) {
        if self.samples == 0 {
            if let Some(seed) = seed_width {
                self.limit = (seed as f64).clamp(1.0, self.max_limit);
            }
        }
        self.samples = self.samples.saturating_add(1);
    }

    pub fn effective_width(&self) -> usize {
        (self.limit.floor() as usize).max(1)
    }

    pub fn gradient(&self) -> f64 {
        if self.min_ttfb_ms <= 0.0 || self.ewma_ttfb_ms <= 0.0 {
            return 1.0;
        }
        (self.min_ttfb_ms / self.ewma_ttfb_ms).clamp(0.5, 1.0)
    }

    pub fn observe_window(&mut self, ttfb_ms: Option<f64>, aggregate_goodput_bps: f64, active_width: usize) {
        if let Some(ttfb) = ttfb_ms {
            if ttfb > 0.0 {
                if self.min_ttfb_ms <= 0.0 || ttfb < self.min_ttfb_ms {
                    self.min_ttfb_ms = ttfb;
                }
                self.ewma_ttfb_ms = if self.ewma_ttfb_ms <= 0.0 {
                    ttfb
                } else {
                    0.25 * ttfb + 0.75 * self.ewma_ttfb_ms
                };
            }
        }
        let g = self.gradient();
        let current_width = self.effective_width();
        if g < GRADIENT_TRIM_FLOOR {
            self.limit = (self.limit * g + self.limit.sqrt() * 0.25).clamp(1.0, self.max_limit);
            self.clean_completions = 0;
            self.prev_goodput_bps = aggregate_goodput_bps;
            self.prev_width = active_width;
        } else if g >= GRADIENT_HEALTHY_FLOOR {
            if active_width >= current_width {
                self.clean_completions = self.clean_completions.saturating_add(1);
                if self.clean_completions >= 2 {
                    let marginal_ok = active_width < 2
                        || self.prev_goodput_bps <= 0.0
                        || active_width <= self.prev_width
                        || ((aggregate_goodput_bps - self.prev_goodput_bps) / self.prev_goodput_bps)
                            > MARGINAL_GAIN_THRESHOLD;
                    if marginal_ok {
                        self.prev_goodput_bps = aggregate_goodput_bps;
                        self.prev_width = active_width;
                        self.limit = (self.limit + 1.0).min(self.max_limit);
                        self.clean_completions = 0;
                    }
                }
            } else if aggregate_goodput_bps > 0.0
                && (self.prev_goodput_bps <= 0.0
                    || (active_width >= self.prev_width && aggregate_goodput_bps > self.prev_goodput_bps))
            {
                self.prev_goodput_bps = aggregate_goodput_bps;
                self.prev_width = active_width;
            }
        } else if self.prev_goodput_bps <= 0.0 && aggregate_goodput_bps > 0.0 {
            self.prev_goodput_bps = aggregate_goodput_bps;
            self.prev_width = active_width;
        }
    }

    pub fn observe_congestion(&mut self, severe: bool) {
        self.clean_completions = 0;
        let factor = if severe { 0.5 } else { 0.75 };
        self.limit = (self.limit * factor).floor().max(1.0);
    }
}

/// Jacobson/Karels EWMA resolve-time estimator & TTL-safe CONWIP pull controller.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct JitPipelineEstimator {
    pub res_mu_ms: f64,
    pub res_sigma_ms: f64,
    pub learned_url_ttl_ms: u64,
    pub avg_file_transfer_ms: f64,
    pub single_use_short_ttl: bool,
}

impl Default for JitPipelineEstimator {
    fn default() -> Self {
        Self {
            res_mu_ms: 6_000.0,
            res_sigma_ms: 2_000.0,
            learned_url_ttl_ms: 180_000,
            avg_file_transfer_ms: 30_000.0,
            single_use_short_ttl: false,
        }
    }
}

impl JitPipelineEstimator {
    pub fn observe_resolve_ms(&mut self, observed_ms: f64) {
        if observed_ms <= 0.0 {
            return;
        }
        let err = (observed_ms - self.res_mu_ms).abs();
        self.res_mu_ms = 0.75 * self.res_mu_ms + 0.25 * observed_ms;
        self.res_sigma_ms = 0.75 * self.res_sigma_ms + 0.25 * err;
    }

    pub fn observe_url_expired(&mut self, lease_age_ms: u64) {
        if lease_age_ms >= 10_000 {
            let tighter = ((lease_age_ms as f64) * 0.8) as u64;
            self.learned_url_ttl_ms = self.learned_url_ttl_ms.min(tighter).max(15_000);
            if self.learned_url_ttl_ms < 45_000 {
                self.single_use_short_ttl = true;
            }
        }
    }

    pub fn lead_time_ms(&self) -> f64 {
        (self.res_mu_ms + 2.0 * self.res_sigma_ms + 1_500.0).clamp(2_000.0, 45_000.0)
    }

    pub fn max_ready_buffer(&self, data_width: usize) -> usize {
        if self.single_use_short_ttl || self.learned_url_ttl_ms < 45_000 {
            return 1;
        }
        let slot_turnover_ms = (self.avg_file_transfer_ms / (data_width.max(1) as f64)).max(1_000.0);
        let safe = ((0.5 * self.learned_url_ttl_ms as f64) / slot_turnover_ms).floor() as usize;
        safe.clamp(1, 2)
    }

    /// Exact CONWIP pull rule: start resolving next task iff a data slot is open
    /// OR an active stream will finish within `T_lead` and ready buffer < `B_max`.
    pub fn should_pull_resolve(
        &self,
        active_downloads: usize,
        in_pipeline: usize,
        data_width: usize,
        min_remaining_ms: Option<f64>,
    ) -> bool {
        if active_downloads + in_pipeline < data_width {
            return true;
        }
        if in_pipeline < self.max_ready_buffer(data_width) {
            if let Some(rem) = min_remaining_ms {
                return rem <= self.lead_time_ms();
            }
        }
        false
    }
}

/// Complete decoupled per-(host, route) controller.
#[derive(Debug, Clone, Default, Serialize, Deserialize)]
pub struct HostController {
    pub host: String,
    pub route_id: String,
    pub ctrl_gcra: GcraPacer,
    pub ctrl_cb: CircuitBreaker,
    pub data_ctrl: DataPlaneController,
    pub data_cb: CircuitBreaker,
    pub jit: JitPipelineEstimator,
    #[serde(default)]
    pub item_prober: ItemWidthProber,
}

impl HostController {
    pub fn new(host: &str, route_id: &str) -> Self {
        Self {
            host: host.to_lowercase(),
            route_id: route_id.to_string(),
            ..Self::default()
        }
    }
}
