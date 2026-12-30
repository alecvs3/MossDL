//! How a host's width and breaker follow its downloads.
//!
//! The same rules as `transfer-core`'s `orchestrator_host_signal` and `orchestrator_host_width_sample`,
//! which `engine/host_control.py` asks: the breaker alone holds a host back, and the throughput
//! controller widens it again.

use crate::host_control::{CircuitState, HostController};
use crate::SchedulerEngine;

impl SchedulerEngine {
    fn host(&mut self, host: &str, route_id: &str) -> &mut HostController {
        self.hosts.entry((host.to_ascii_lowercase(), route_id.to_string())).or_default()
    }

    /// A download finished. `goodput_bps` is the host's total speed and `active_width` its parallel
    /// downloads, this one included. True when that ended a wait.
    pub fn record_host_success(&mut self, host: &str, route_id: &str, now_ms: u64, goodput_bps: f64, active_width: usize) -> bool {
        let ctrl = self.host(host, route_id);
        ctrl.data_ctrl.begin_sample(None);
        ctrl.data_ctrl.observe_window(None, goodput_bps, active_width);
        // It began before the refusal, so it says nothing about the host now.
        if ctrl.data_cb.state == CircuitState::Open && now_ms < ctrl.data_cb.open_until_ms {
            return false;
        }
        ctrl.data_cb.record_success()
    }

    /// A download failed for a reason that is not host pressure: a little narrower, but no wait.
    pub fn record_transfer_failure(&mut self, host: &str, route_id: &str) {
        let ctrl = self.host(host, route_id);
        ctrl.data_ctrl.begin_sample(None);
        ctrl.data_ctrl.observe_congestion(false);
    }

    /// Bytes are arriving: reopens a host after its wait without needing a whole file. True when it did.
    pub fn record_host_progress(&mut self, host: &str, route_id: &str, now_ms: u64) -> bool {
        self.host(host, route_id).data_cb.record_progress(now_ms)
    }

    /// The test download of a host ended, whatever the outcome; without a verdict the next one may try.
    pub fn release_canary(&mut self, host: &str, route_id: &str) {
        let breaker = &mut self.host(host, route_id).data_cb;
        if breaker.state == CircuitState::HalfOpen {
            breaker.canary_in_flight = false;
        }
    }
}
