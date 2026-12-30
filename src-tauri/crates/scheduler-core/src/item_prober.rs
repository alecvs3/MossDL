//! Self-tuning A/B item-concurrency prober (per host/route).
//!
//! Compares steady-state aggregate goodput at width `w` vs `w + 1` only when
//! backlog is waiting, no streams are dead, and zero pressure/retries occurred.
//! Promotes `w + 1` only on >= 10% gain; reverts and backs off 10m -> 30m -> 60m
//! on flat throughput or pressure. Learned ceilings decay after 24h, and an
//! open/half-open circuit breaker always clamps width to 1.

use serde::{Deserialize, Serialize};

pub const MIN_SETTLE_MS: u64 = 10_000;
pub const MEASURE_WINDOW_MS: u64 = 20_000;
pub const GAIN_THRESHOLD: f64 = 0.10;
pub const CEILING_TTL_MS: u64 = 24 * 60 * 60 * 1_000;
pub const COOLDOWN_STEPS_MS: [u64; 3] = [10 * 60 * 1_000, 30 * 60 * 1_000, 60 * 60 * 1_000];

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(tag = "phase", rename_all = "snake_case")]
pub enum ItemProbeState {
    Idle,
    Baseline {
        width: usize,
        phase_started_ms: u64,
        samples: Vec<f64>,
    },
    Probing {
        base_width: usize,
        probe_width: usize,
        baseline_bps: f64,
        phase_started_ms: u64,
        samples: Vec<f64>,
    },
    Cooldown {
        until_ms: u64,
    },
}

impl Default for ItemProbeState {
    fn default() -> Self {
        Self::Idle
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ItemWidthProber {
    pub state: ItemProbeState,
    pub base_floor: usize,
    pub learned_ceiling: Option<usize>,
    pub learned_set_at_ms: u64,
    pub cooldown_step: u8,
    pub cooldown_until_ms: u64,
}

impl Default for ItemWidthProber {
    fn default() -> Self {
        Self {
            state: ItemProbeState::Idle,
            base_floor: 0,
            learned_ceiling: None,
            learned_set_at_ms: 0,
            cooldown_step: 0,
            cooldown_until_ms: 0,
        }
    }
}

#[derive(Debug, Clone, Copy)]
pub struct ItemProbeInput {
    pub base_floor: usize,
    pub global_cap: usize,
    pub active_items: usize,
    pub waiting_items: usize,
    pub aggregate_goodput_bps: f64,
    pub dead_streams: usize,
    pub pressure_delta: u32,
    pub retries_delta: u32,
    pub breaker_cap: Option<usize>,
    pub now_ms: u64,
}

#[derive(Debug, Clone, PartialEq)]
pub struct ItemProbeOutcome {
    pub width: usize,
    pub state_name: &'static str,
    pub event: Option<&'static str>,
    pub gain_ratio: Option<f64>,
    pub persist: bool,
    pub learned_ceiling: Option<usize>,
    pub learned_set_at_ms: u64,
    pub cooldown_until_ms: u64,
}

impl ItemWidthProber {
    pub fn state_name(&self) -> &'static str {
        match self.state {
            ItemProbeState::Idle => "idle",
            ItemProbeState::Baseline { .. } => "baseline",
            ItemProbeState::Probing { .. } => "probing",
            ItemProbeState::Cooldown { .. } => "cooldown",
        }
    }

    pub fn expire_ttl(&mut self, now_ms: u64) -> bool {
        if self.learned_ceiling.is_some()
            && now_ms >= self.learned_set_at_ms.saturating_add(CEILING_TTL_MS)
        {
            self.learned_ceiling = None;
            self.learned_set_at_ms = 0;
            return true;
        }
        false
    }

    pub fn effective_width(
        &mut self,
        base_floor: usize,
        global_cap: usize,
        breaker_cap: Option<usize>,
        now_ms: u64,
    ) -> usize {
        self.expire_ttl(now_ms);
        let cap = global_cap.max(1);
        let base = base_floor.max(1).min(cap);
        let candidate = match self.state {
            ItemProbeState::Probing { probe_width, .. } => probe_width.clamp(base, cap),
            _ => self.learned_ceiling.unwrap_or(base).max(base).min(cap),
        };
        match breaker_cap {
            Some(b) => candidate.min(b.max(1)),
            None => candidate,
        }
    }

    pub fn hydrate(
        &mut self,
        learned_ceiling: Option<usize>,
        set_at_ms: u64,
        cooldown_until_ms: u64,
        now_ms: u64,
    ) {
        if let Some(c) = learned_ceiling.filter(|&v| v >= 1) {
            if now_ms < set_at_ms.saturating_add(CEILING_TTL_MS) {
                self.learned_ceiling = Some(c);
                self.learned_set_at_ms = set_at_ms;
            }
        }
        if cooldown_until_ms > now_ms {
            self.cooldown_until_ms = cooldown_until_ms;
            self.state = ItemProbeState::Cooldown {
                until_ms: cooldown_until_ms,
            };
        }
    }

    fn enter_cooldown(&mut self, now_ms: u64) -> u64 {
        let idx = (self.cooldown_step as usize).min(COOLDOWN_STEPS_MS.len() - 1);
        let duration = COOLDOWN_STEPS_MS[idx];
        self.cooldown_step = self.cooldown_step.saturating_add(1).min(2);
        let until = now_ms.saturating_add(duration);
        self.cooldown_until_ms = until;
        self.state = ItemProbeState::Cooldown { until_ms: until };
        until
    }

    fn finish(
        &mut self,
        base: usize,
        cap: usize,
        breaker_cap: Option<usize>,
        now_ms: u64,
        event: Option<&'static str>,
        gain_ratio: Option<f64>,
        persist: bool,
    ) -> ItemProbeOutcome {
        let width = self.effective_width(base, cap, breaker_cap, now_ms);
        ItemProbeOutcome {
            width,
            state_name: self.state_name(),
            event,
            gain_ratio,
            persist,
            learned_ceiling: self.learned_ceiling,
            learned_set_at_ms: self.learned_set_at_ms,
            cooldown_until_ms: self.cooldown_until_ms,
        }
    }

    pub fn tick(&mut self, input: ItemProbeInput) -> ItemProbeOutcome {
        let cap = input.global_cap.max(1);
        let base = input.base_floor.max(1).min(cap);
        if input.base_floor > 0 {
            self.base_floor = base;
        }
        let mut persist = self.expire_ttl(input.now_ms);
        let mut event: Option<&'static str> = None;
        let mut gain_ratio: Option<f64> = None;

        // Circuit breaker supremacy: always clamp to 1 and abort active trials.
        if input.breaker_cap.is_some_and(|c| c <= 1) {
            if matches!(
                self.state,
                ItemProbeState::Baseline { .. } | ItemProbeState::Probing { .. }
            ) {
                self.state = ItemProbeState::Idle;
                event = Some("breaker_active");
            }
            return self.finish(base, cap, input.breaker_cap, input.now_ms, event, None, persist);
        }

        // Any pressure, retry, or dead stream aborts an active trial immediately.
        let distressed =
            input.pressure_delta > 0 || input.retries_delta > 0 || input.dead_streams > 0;
        if distressed {
            if input.pressure_delta > 0 {
                if let Some(c) = self.learned_ceiling {
                    if c > base {
                        let next = c - 1;
                        self.learned_ceiling = if next > base { Some(next) } else { None };
                        self.learned_set_at_ms = if self.learned_ceiling.is_some() {
                            input.now_ms
                        } else {
                            0
                        };
                        persist = true;
                    }
                }
            }
            match self.state {
                ItemProbeState::Probing { .. } => {
                    self.enter_cooldown(input.now_ms);
                    return self.finish(
                        base,
                        cap,
                        input.breaker_cap,
                        input.now_ms,
                        Some("probe_abort_pressure"),
                        None,
                        true,
                    );
                }
                ItemProbeState::Baseline { .. } => {
                    self.state = ItemProbeState::Idle;
                    return self.finish(
                        base,
                        cap,
                        input.breaker_cap,
                        input.now_ms,
                        Some("baseline_abort_pressure"),
                        None,
                        persist,
                    );
                }
                _ => {
                    return self.finish(
                        base,
                        cap,
                        input.breaker_cap,
                        input.now_ms,
                        if persist { Some("ceiling_demoted_pressure") } else { None },
                        None,
                        persist,
                    );
                }
            }
        }

        if let ItemProbeState::Cooldown { until_ms } = self.state {
            if input.now_ms < until_ms {
                return self.finish(base, cap, input.breaker_cap, input.now_ms, None, None, persist);
            }
            self.cooldown_until_ms = 0;
            self.state = ItemProbeState::Idle;
        }

        let current_width = self.learned_ceiling.unwrap_or(base).max(base).min(cap);
        match self.state.clone() {
            ItemProbeState::Idle => {
                if input.waiting_items > 0
                    && input.active_items >= current_width
                    && current_width < cap
                    && input.aggregate_goodput_bps > 0.0
                {
                    self.state = ItemProbeState::Baseline {
                        width: current_width,
                        phase_started_ms: input.now_ms,
                        samples: Vec::new(),
                    };
                    event = Some("baseline_started");
                }
            }
            ItemProbeState::Baseline {
                width,
                phase_started_ms,
                mut samples,
            } => {
                if input.waiting_items == 0 || input.active_items < width || width >= cap {
                    self.state = ItemProbeState::Idle;
                    event = Some("inconclusive_backlog_drained");
                } else {
                    let elapsed = input.now_ms.saturating_sub(phase_started_ms);
                    if elapsed >= MIN_SETTLE_MS && input.aggregate_goodput_bps > 0.0 {
                        samples.push(input.aggregate_goodput_bps);
                    }
                    if elapsed >= MIN_SETTLE_MS + MEASURE_WINDOW_MS {
                        if samples.is_empty() {
                            self.state = ItemProbeState::Idle;
                            event = Some("inconclusive_no_samples");
                        } else {
                            let baseline_bps = samples.iter().sum::<f64>() / samples.len() as f64;
                            let probe_width = (width + 1).min(cap);
                            self.state = ItemProbeState::Probing {
                                base_width: width,
                                probe_width,
                                baseline_bps,
                                phase_started_ms: input.now_ms,
                                samples: Vec::new(),
                            };
                            event = Some("probe_started");
                        }
                    } else {
                        self.state = ItemProbeState::Baseline {
                            width,
                            phase_started_ms,
                            samples,
                        };
                    }
                }
            }
            ItemProbeState::Probing {
                base_width,
                probe_width,
                baseline_bps,
                phase_started_ms,
                mut samples,
            } => {
                let elapsed = input.now_ms.saturating_sub(phase_started_ms);
                let drained = (elapsed < MIN_SETTLE_MS
                    && (input.active_items < base_width
                        || (input.active_items < probe_width && input.waiting_items == 0)))
                    || (elapsed >= MIN_SETTLE_MS && input.active_items < probe_width);
                if drained {
                    self.state = ItemProbeState::Idle;
                    event = Some("inconclusive_backlog_drained");
                } else {
                    if elapsed >= MIN_SETTLE_MS
                        && input.aggregate_goodput_bps > 0.0
                        && input.active_items >= probe_width
                    {
                        samples.push(input.aggregate_goodput_bps);
                    }
                    if elapsed >= MIN_SETTLE_MS + MEASURE_WINDOW_MS {
                        if samples.is_empty() || baseline_bps <= 0.0 {
                            self.state = ItemProbeState::Idle;
                            event = Some("inconclusive_no_samples");
                        } else {
                            let probe_bps = samples.iter().sum::<f64>() / samples.len() as f64;
                            let gain = (probe_bps - baseline_bps) / baseline_bps;
                            gain_ratio = Some(gain);
                            if gain >= GAIN_THRESHOLD {
                                self.learned_ceiling = Some(probe_width);
                                self.learned_set_at_ms = input.now_ms;
                                self.cooldown_step = 0;
                                self.cooldown_until_ms = 0;
                                self.state = ItemProbeState::Idle;
                                event = Some("probe_promoted");
                            } else {
                                self.enter_cooldown(input.now_ms);
                                event = Some("probe_reverted_flat");
                            }
                            persist = true;
                        }
                    } else {
                        self.state = ItemProbeState::Probing {
                            base_width,
                            probe_width,
                            baseline_bps,
                            phase_started_ms,
                            samples,
                        };
                    }
                }
            }
            ItemProbeState::Cooldown { .. } => {}
        }

        self.finish(base, cap, input.breaker_cap, input.now_ms, event, gain_ratio, persist)
    }
}
