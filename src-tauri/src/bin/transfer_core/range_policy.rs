//! Measurement windows for the range planner. The range driver owns all I/O.
use super::planner::{self, Challenge, MIB};
use serde_json::{json, Value};
use std::time::Duration;

pub const TICK: Duration = Duration::from_millis(250);
const WINDOW: Duration = Duration::from_millis(500);

pub fn decision(transfer: Option<&str>, event: &str, details: Value) {
    eprintln!(
        "{}",
        json!({
            "event": event, "transfer_id": transfer, "details": details
        })
    );
}

pub struct Policy {
    setup: f64,
    limit: usize,
    pub ceiling: usize,
    pub flow_rate: f64,
    pub shared_rate: Option<f64>,
    reference: Option<(usize, f64)>,
    challenge: Challenge,
    last: (Duration, u64, usize),
}

impl Policy {
    pub fn new(remaining: u64, setup: Duration, max_width: usize, limited: bool) -> Self {
        let setup = setup.as_secs_f64().clamp(0.020, 2.0);
        let limit = if limited {
            1
        } else {
            planner::initial_ceiling(remaining, setup, max_width)
        };
        Self {
            setup,
            limit,
            ceiling: limit.min(2),
            flow_rate: 8.0 * MIB as f64,
            shared_rate: None,
            reference: None,
            challenge: Challenge::Unused,
            last: (Duration::ZERO, 0, 0),
        }
    }

    pub fn setup(&self) -> f64 {
        self.setup
    }

    pub fn reset_window(&mut self) {
        self.last.2 = 0;
    }

    /// Drop windows that mix topologies or cannot isolate useful network rate.
    pub fn sample(
        &mut self,
        time: Duration,
        bytes: u64,
        width: usize,
        comparable: bool,
        explore: bool,
        remaining: u64,
    ) -> Option<(&'static str, f64)> {
        let (since, before, previous_width) = self.last;
        if !comparable || previous_width != width || width == 0 {
            self.last = (time, bytes, width);
            return None;
        }
        let elapsed = time.saturating_sub(since);
        if elapsed < WINDOW {
            return None;
        }
        self.last = (time, bytes, width);
        let rate = bytes.saturating_sub(before) as f64 / elapsed.as_secs_f64();
        if rate <= 0.0 {
            return None;
        }
        self.flow_rate = 0.5 * (rate / width as f64 + self.flow_rate);
        if !explore {
            return None;
        }
        if matches!(self.challenge, Challenge::Measuring { .. }) && width <= self.ceiling {
            let faster = self.challenge.accepts(rate);
            let equivalent = matches!(self.challenge, Challenge::Measuring { reference }
                if rate >= 0.97 * reference);
            let accepted = faster || equivalent;
            if accepted {
                self.shared_rate = Some(rate);
            } else {
                self.ceiling = self.limit;
            }
            self.challenge = Challenge::Done;
            let reason = if faster {
                "downshift_improved_goodput"
            } else if equivalent {
                "downshift_preserved_goodput"
            } else {
                "downshift_did_not_improve_goodput"
            };
            return Some((reason, rate));
        }
        if width == self.ceiling && width < self.limit && self.reference.is_none() {
            let savings = remaining as f64 / rate * (1.0 - width as f64 / self.limit as f64);
            if savings > WINDOW.as_secs_f64() + self.setup && remaining >= 8 * MIB {
                self.reference = Some((width, rate));
                self.ceiling = self.limit;
                return Some(("upshift_trial", rate));
            }
        } else if let Some((preferred, baseline)) = self.reference {
            if width > preferred && matches!(self.challenge, Challenge::Unused) {
                // The measured smaller width provides a stronger reference than
                // the assumption that every connection will deliver its own rate.
                if rate <= 1.08 * baseline
                    && self
                        .challenge
                        .worth_trial(remaining, rate, 1.4 * baseline, self.setup)
                {
                    self.ceiling = preferred;
                    self.challenge = Challenge::Measuring { reference: rate };
                    return Some(("downshift_trial", rate));
                }
            }
        }
        None
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_measured_overload_can_trigger_one_downshift() {
        let mut policy = Policy::new(64 * MIB, Duration::from_millis(40), 4, false);
        let mut sample = |t, transferred, width| {
            policy
                .sample(
                    Duration::from_millis(t),
                    transferred * MIB,
                    width,
                    true,
                    true,
                    32 * MIB,
                )
                .map(|(why, _)| why)
        };
        assert_eq!(sample(250, 0, 2), None);
        assert_eq!(sample(750, 8, 2), Some("upshift_trial"));
        assert_eq!(sample(1000, 9, 4), None);
        assert_eq!(sample(1500, 12, 4), Some("downshift_trial"));
        assert_eq!(sample(1750, 13, 2), None);
        assert_eq!(sample(2250, 21, 2), Some("downshift_improved_goodput"));
        assert_eq!(sample(2750, 29, 2), None);
    }
}
