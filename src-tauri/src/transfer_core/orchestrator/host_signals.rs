//! Host-level breaker signals and status, independent of task records.
//!
//! First step of moving scheduling decisions from the Python engine to Rust:
//! the engine reports per-host pressure and successes here and asks which hosts
//! are cooling down, without having to sync its tasks into the orchestrator.

use serde_json::{json, Value};

use super::host_control::{CircuitBreaker, CircuitState};
use super::Inner;

fn breaker<'a>(inner: &'a mut Inner, host: &str, route_id: &str, stage: &str) -> Result<&'a mut CircuitBreaker, String> {
    let ctrl = inner.host_ctrl(host, route_id);
    match stage {
        "resolve" => Ok(&mut ctrl.ctrl_cb),
        "data" => Ok(&mut ctrl.data_cb),
        other => Err(format!("unknown host signal stage: {other}")),
    }
}

/// `orchestrator_host_signal`: record one success or pressure failure for a host.
pub(super) fn host_signal(inner: &mut Inner, params: &Value, now_ms: u64) -> Result<Value, String> {
    let host = params.get("host").and_then(Value::as_str).unwrap_or_default().trim().to_lowercase();
    if host.is_empty() {
        return Err("host signal needs a host".into());
    }
    let route_id = params.get("route_id").and_then(Value::as_str).unwrap_or("direct").to_string();
    let stage = params.get("stage").and_then(Value::as_str).unwrap_or("data").to_string();
    let ok = params.get("ok").and_then(Value::as_bool).unwrap_or(false);
    let pressure = params.get("pressure").and_then(Value::as_bool).unwrap_or(false);
    let retry_after_s = params.get("retry_after_s").and_then(Value::as_f64).filter(|s| *s > 0.0);
    let jitter = inner.next_jitter_unit();

    let (outcome, delay_ms) = if ok {
        let cb = breaker(inner, &host, &route_id, &stage)?;
        // Work started before the trip can still finish while the breaker is open;
        // that proves nothing about the host now, so it does not close the breaker.
        if cb.state == CircuitState::Open && now_ms < cb.open_until_ms {
            ("ignored_while_open", 0)
        } else {
            let recovered = cb.record_success();
            if stage == "resolve" {
                inner.host_ctrl(&host, &route_id).ctrl_gcra.observe_success();
            }
            (if recovered { "recovered" } else { "success" }, 0)
        }
    } else {
        let cb = breaker(inner, &host, &route_id, &stage)?;
        let delay = cb.record_failure(now_ms, retry_after_s, pressure, jitter);
        if pressure && stage == "resolve" {
            inner.host_ctrl(&host, &route_id).ctrl_gcra.observe_rate_limit(now_ms, retry_after_s);
        }
        ("failure", delay)
    };
    let cb = breaker(inner, &host, &route_id, &stage)?;
    Ok(json!({
        "host": host,
        "route_id": route_id,
        "stage": stage,
        "outcome": outcome,
        "state": cb.state,
        "open_until_ms": cb.open_until_ms,
        "delay_ms": delay_ms,
    }))
}

/// `orchestrator_host_width_sample`: one finished transfer slot on a host, for the
/// data-plane width controller (Gradient2 on time-to-first-byte plus a
/// marginal-goodput check before each +1).
pub(super) fn host_width_sample(inner: &mut Inner, params: &Value) -> Result<Value, String> {
    let host = params.get("host").and_then(Value::as_str).unwrap_or_default().trim().to_lowercase();
    if host.is_empty() {
        return Err("width sample needs a host".into());
    }
    let route_id = params.get("route_id").and_then(Value::as_str).unwrap_or("direct").to_string();
    let ok = params.get("ok").and_then(Value::as_bool).unwrap_or(false);
    let severe = params.get("severe").and_then(Value::as_bool).unwrap_or(false);
    let ttfb_ms = params.get("ttfb_ms").and_then(Value::as_f64).filter(|v| *v > 0.0);
    let goodput_bps = params.get("goodput_bps").and_then(Value::as_f64).unwrap_or(0.0).max(0.0);
    let active_width = params.get("active_width").and_then(Value::as_u64).unwrap_or(1).max(1) as usize;
    let ceiling = params.get("ceiling").and_then(Value::as_u64).filter(|c| *c > 0);

    let ctrl = &mut inner.host_ctrl(&host, &route_id).data_ctrl;
    if let Some(ceiling) = ceiling {
        // The engine's per-host ceiling bounds Rust the same way it bounds Python.
        ctrl.max_limit = ceiling as f64;
        ctrl.limit = ctrl.limit.min(ctrl.max_limit);
    }
    if ok {
        ctrl.observe_window(ttfb_ms, goodput_bps, active_width);
    } else {
        ctrl.observe_congestion(severe);
    }
    Ok(json!({
        "host": host,
        "route_id": route_id,
        "width": ctrl.effective_width(),
        "limit": ctrl.limit,
        "gradient": ctrl.gradient(),
    }))
}

/// `orchestrator_host_pace`: control-plane (link-grab) pacing for a host via its GCRA pacer.
///
/// * `peek`      - how long a link-grab would have to wait now; changes nothing.
/// * `reserve`   - admit now if allowed (returns 0), else return the wait.
/// * `record`    - a link-grab happened now regardless (keeps Rust's clock in step
///   while another pacer decides); returns the wait Rust would have required.
/// * `rejection` - the site rate-limited (`kind: "rate"`, honours `retry_after_s`) or
///   rejected a CAPTCHA answer (`kind: "challenge"`): widen the spacing.
pub(super) fn host_pace(inner: &mut Inner, params: &Value, now_ms: u64) -> Result<Value, String> {
    let host = params.get("host").and_then(Value::as_str).unwrap_or_default().trim().to_lowercase();
    if host.is_empty() {
        return Err("pacing needs a host".into());
    }
    let route_id = params.get("route_id").and_then(Value::as_str).unwrap_or("direct").to_string();
    let action = params.get("action").and_then(Value::as_str).unwrap_or("peek").to_string();
    let gcra = &mut inner.host_ctrl(&host, &route_id).ctrl_gcra;
    let wait_ms = match action.as_str() {
        "peek" => gcra.check_wait_ms(now_ms),
        "reserve" => match gcra.try_admit(now_ms) {
            Ok(()) => 0,
            Err(wait) => wait,
        },
        "record" => {
            let wait = gcra.check_wait_ms(now_ms);
            gcra.tat_ms = gcra.tat_ms.max(now_ms).saturating_add(gcra.emission_ms);
            wait
        }
        "rejection" => {
            match params.get("kind").and_then(Value::as_str).unwrap_or("rate") {
                "rate" => {
                    let retry_after_s = params.get("retry_after_s").and_then(Value::as_f64).filter(|s| *s > 0.0);
                    gcra.observe_rate_limit(now_ms, retry_after_s);
                }
                "challenge" => {
                    // A rejected CAPTCHA answer is a softer signal than a rate limit.
                    gcra.clean_streak = 0;
                    let widened = ((gcra.emission_ms as f64) * 1.35) as u64;
                    gcra.emission_ms = widened.clamp(gcra.base_emission_ms, gcra.max_emission_ms);
                }
                other => return Err(format!("unknown pacing rejection kind: {other}")),
            }
            gcra.check_wait_ms(now_ms)
        }
        other => return Err(format!("unknown pacing action: {other}")),
    };
    Ok(json!({
        "host": host,
        "action": action,
        "wait_ms": wait_ms,
        "emission_ms": gcra.emission_ms,
    }))
}

/// `orchestrator_host_status`: which hosts are cooling down right now, and for how long.
pub(super) fn host_status(inner: &Inner, now_ms: u64) -> Value {
    let hosts: Vec<Value> = inner
        .hosts
        .values()
        .map(|ctrl| {
            let open_until = [&ctrl.ctrl_cb, &ctrl.data_cb]
                .iter()
                .filter(|cb| cb.state == CircuitState::Open && now_ms < cb.open_until_ms)
                .map(|cb| cb.open_until_ms)
                .max()
                .unwrap_or(0);
            json!({
                "host": ctrl.host,
                "route_id": ctrl.route_id,
                "ctrl_state": ctrl.ctrl_cb.state,
                "data_state": ctrl.data_cb.state,
                "cooling_down": open_until > 0,
                "data_width": ctrl.data_ctrl.effective_width(),
                "remaining_ms": open_until.saturating_sub(now_ms),
            })
        })
        .collect();
    json!({ "now_ms": now_ms, "hosts": hosts })
}
