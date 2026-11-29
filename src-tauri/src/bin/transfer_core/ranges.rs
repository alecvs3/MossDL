//! Executes range decisions against current transfer and session constraints.
use super::{
    download_range, hosts, is_retryable_transport_error,
    pace::{self, Meter, Track},
    planner::{self, Mode},
    range_budget,
    range_policy::{decision, Policy, TICK},
    refusals::{explicit_wait, host_limit_signal, retry_after_refusal, Allowance},
    scheduler::RangeScheduler,
    session::TransferControl,
    writer, DownloadParams,
};
use reqwest::{Client, Response};
use serde_json::json;
use std::collections::{BTreeMap, VecDeque};
use std::sync::atomic::{AtomicU64, AtomicUsize, Ordering};
use std::sync::Arc;
use std::time::Instant;
use tokio::task::JoinSet;

pub const RETIRED: &str = "range permit retired";
/// Prefix of a transport failure on one connection whose siblings are still
/// receiving: its bytes go to them rather than failing the file.
pub const DROPPED: &str = "RANGE_DROPPED ";

/// Range requests one transfer may make in total.
const MAX_SEGMENTS: usize = 512;
/// Times an orphaned range is retried once no connection is left to adopt it.
const LONELY_RETRIES: u8 = 1;

#[derive(Default)]
pub struct Metrics {
    pub streaming: Arc<AtomicUsize>,
    pub received: AtomicU64,
    pub discarded: AtomicU64,
}

pub struct Run<'a> {
    pub client: &'a Client,
    pub params: &'a DownloadParams,
    pub pending: Vec<(u64, u64)>,
    pub validator: Option<String>,
    pub initial: Option<Response>,
    pub sink: writer::Sink,
    pub hold: &'a writer::Hold,
    pub admission: Option<&'a range_budget::Admission>,
    pub policy: Policy,
    pub static_width: usize,
    pub link: hosts::Link,
    /// The connection the probe's response arrived on.
    pub opened: hosts::Connection,
}

pub struct Outcome {
    pub segments: usize,
    pub fallback: bool,
    pub error: Option<String>,
}

struct Worker {
    retire: Arc<TransferControl>,
    extra: bool,
    track: Track,
    /// Retired for being slow, not because its permit was withdrawn.
    shed: Option<f64>,
}

impl Run<'_> {
    pub async fn execute(self) -> Outcome {
        let Self {
            client,
            params,
            pending,
            validator,
            mut initial,
            sink,
            hold,
            admission,
            mut policy,
            static_width,
            link,
            opened,
        } = self;
        let mut opened = Some(opened);
        let adaptive = params.planner_mode == Mode::Adaptive && admission.is_some();
        let shadow = params.planner_mode == Mode::Shadow && admission.is_some();
        let transfer = params.transfer_id();
        let remaining: u64 = pending.iter().map(|&(a, b)| b - a + 1).sum();
        let scheduler = Arc::new(RangeScheduler::new(&[], planner::MIB));
        let validator = validator.map(Arc::new);
        let metrics = Arc::new(Metrics::default());
        let mut pending = VecDeque::from(pending);
        let mut jobs = JoinSet::new();
        let mut active = BTreeMap::<usize, Worker>::new();
        let mut outcome = Outcome {
            segments: 0,
            fallback: false,
            error: None,
        };
        let mut refusal = None;
        let mut last_target = None;
        let mut target_observed_at = Instant::now();
        let mut last_skip = None;
        let mut allow_adoption = false;
        let mut allow_steal = adaptive;
        let start = Instant::now();
        let mut tick = tokio::time::interval(TICK);
        tick.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Skip);
        let mut previous_stalls = hold.stalls().0;
        let mut allowance = Allowance::new(static_width);
        let mut meter = Meter::new(start);
        let mut shed_skip = None;
        // Shed counts follow a range to its next owner, keyed by its last byte.
        let mut sheds = BTreeMap::<u64, (u8, f64)>::new();
        let mut endgame_hedges: u8 = 0;
        let mut lonely = 0;
        let ticking = adaptive || shadow || static_width > 1;

        if pending.front().map(|range| range.0) != Some(0) && initial.take().is_some() {
            decision(
                transfer,
                "range_probe_discarded",
                json!({"reason": "resume_offset"}),
            );
        }

        loop {
            if let Err(reason) = params.check_control() {
                if outcome.error.as_ref() != Some(&reason) {
                    decision(transfer, "range_plan_stopped", json!({"reason": reason}));
                }
                outcome.error = Some(reason);
            }
            let received = metrics.received.load(Ordering::Relaxed);
            let left = remaining.saturating_sub(received);
            let replay = admission.map(|budget| {
                let ceiling = if refusal.is_some() { 1 } else { policy.ceiling };
                budget.observe(left, ceiling, policy.flow_rate, policy.shared_rate)
            });
            let target = replay.as_ref().map_or(static_width, |(width, _, _)| *width);
            let now = Instant::now();
            if !adaptive && allowance.grow(now) {
                decision(transfer, "range_width_recovering", json!({"width": allowance.width}));
            }
            let width = if adaptive { target } else { allowance.width };
            if (adaptive || shadow) && last_target != Some(target) {
                target_observed_at = Instant::now();
                decision(
                    transfer,
                    "range_allocation",
                    json!({
                        "mode": if adaptive { "adaptive" } else { "shadow" },
                        "target": target, "active": active.len(), "remaining": left,
                        "snapshot_ms": start.elapsed().as_millis(), "valid_for_ms": TICK.as_millis(),
                        "allocator": replay.as_ref().map(|(_, snapshot, _)| snapshot),
                        "job_index": replay.as_ref().map(|(_, _, index)| index),
                    }),
                );
                last_target = Some(target);
            }
            if outcome.error.is_some() {
                for worker in active.values() {
                    worker.retire.pause();
                }
            } else {
                let retiring = active
                    .values()
                    .filter(|worker| worker.retire.check().is_err())
                    .count();
                if adaptive
                    && active.len() - retiring > width
                    && (target_observed_at.elapsed() >= TICK || refusal.is_some())
                {
                    for worker in active
                        .values()
                        .rev()
                        .filter(|worker| worker.extra && worker.retire.check().is_ok())
                        .take(active.len() - retiring - width)
                    {
                        worker.retire.pause();
                    }
                }
                while active.len() < width {
                    let extra = active.values().any(|worker| !worker.extra);
                    let lease = if adaptive && extra {
                        match admission.and_then(|budget| budget.try_lease(false)) {
                            Some(lease) => Some(lease),
                            None => {
                                log_skip(transfer, &mut last_skip, "lease_unavailable");
                                break;
                            }
                        }
                    } else {
                        None
                    };
                    let Some(connection) = opened.take().or_else(|| link.open(adaptive || !extra)) else {
                        log_skip(transfer, &mut last_skip, "host_connection_cap");
                        break;
                    };
                    let mut range = pending.pop_front();
                    if range.is_none() && allow_adoption {
                        range = scheduler.adopt();
                    }
                    let may_split = if adaptive {
                        allow_steal && refusal.is_none() && outcome.segments < 64
                    } else {
                        outcome.segments < MAX_SEGMENTS
                    };
                    if range.is_none() && may_split && hold.room() >= writer::BATCH as u64 {
                        range = if adaptive {
                            scheduler.try_priced_split(policy.flow_rate, policy.flow_rate, policy.setup())
                        } else {
                            pace::typical(active.values().filter_map(|worker| worker.track.rate())).and_then(|rate| {
                                let setup = policy.setup();
                                scheduler.split_slowest(
                                    |index| active.get(&index)?.track.planning_rate(now, setup, rate),
                                    rate,
                                    setup,
                                )
                            })
                        }
                        .map(|(start, end, gain)| {
                            decision(
                                transfer,
                                "range_split",
                                json!({"start": start, "end": end, "predicted_gain_s": gain}),
                            );
                            (start, end)
                        });
                    }
                    let Some((first, last)) = range else {
                        if !active.is_empty() {
                            let reason = if adaptive && refusal.is_some() {
                                "origin_refusal"
                            } else if adaptive && !allow_steal {
                                "waiting_for_worker_boundary"
                            } else {
                                "no_profitable_unreserved_extent"
                            };
                            log_skip(transfer, &mut last_skip, reason);
                        }
                        break;
                    };
                    last_skip = None;
                    let trackers = scheduler.add_slot(first, last);
                    let index = trackers.index;
                    let retire = Arc::new(TransferControl::default());
                    let mut track = Track::new(now);
                    if let Some((count, old_rate)) = sheds.remove(&last) {
                        track.sheds = count;
                        track.replaces = Some(old_rate);
                    }
                    let pace = track.pace.clone();
                    active.insert(
                        index,
                        Worker {
                            retire: retire.clone(),
                            extra,
                            track,
                            shed: None,
                        },
                    );
                    policy.reset_window();
                    let client = client.clone();
                    let params = params.clone();
                    let sink = sink.clone();
                    let validator = validator.clone();
                    let metrics = metrics.clone();
                    let prefetched = if first == 0 { initial.take() } else { None };
                    let range_scheduler = scheduler.clone();
                    jobs.spawn(async move {
                        let result = download_range(
                            client, params, first, sink, trackers, range_scheduler, validator,
                            metrics, retire, prefetched, connection, pace,
                        )
                        .await;
                        drop(lease);
                        (index, result)
                    });
                    outcome.segments += 1;
                }
                // Refused ranges wait for a free connection, which the allowance
                // withholds while the host is cooling down.
                allow_adoption = !adaptive;
                allow_steal = adaptive;
            }
            if jobs.is_empty() {
                break;
            }
            let result = tokio::select! {
                joined = jobs.join_next() => joined.expect("running range"),
                _ = tick.tick(), if ticking => {
                    let now = Instant::now();
                    for worker in active.values_mut() {
                        worker.track.sample(now);
                    }
                    let received = metrics.received.load(Ordering::Relaxed);
                    let left = remaining.saturating_sub(received);
                    let stalls = hold.stalls().0;
                    let comparable = metrics.streaming.load(Ordering::Acquire) == active.len()
                        && hold.room() >= writer::BATCH as u64 && stalls == previous_stalls
                        && refusal.is_none() && !params.limited();
                    if stalls != previous_stalls || hold.room() < writer::BATCH as u64 {
                        meter.held(now);
                    }
                    previous_stalls = stalls;
                    meter.observe(now, received, active.values_mut().map(|worker| &mut worker.track));
                    if !adaptive && outcome.error.is_none() {
                        let withheld = if params.limited() {
                            Some("speed_cap")
                        } else if allowance.cooling(now) {
                            Some("host_cooling")
                        } else {
                            meter.withheld(now)
                        };
                        shed_slowest(transfer, &mut active, &scheduler, &mut meter, &metrics, withheld, &mut shed_skip);
                        if active.len() == 1 && pending.is_empty() && scheduler.orphaned_bytes() == 0 && endgame_hedges < 2 {
                            if hedge_endgame(transfer, &mut active, &scheduler, &mut meter, policy.setup(), withheld, &mut shed_skip) {
                                endgame_hedges += 1;
                            }
                        }
                    }
                    if !(adaptive || shadow) {
                        continue;
                    }
                    let explore = admission.is_some_and(|budget| !budget.has_peer());
                    if let Some((reason, rate)) = policy.sample(start.elapsed(), received, active.len(), comparable, explore, left) {
                        if matches!(reason, "downshift_improved_goodput" | "downshift_preserved_goodput") {
                            link.record_optimal_width(policy.ceiling);
                        }
                        decision(transfer, "range_probe_decision", json!({
                            "reason": reason, "width": active.len(), "ceiling": policy.ceiling,
                            "goodput_bytes_per_second": rate, "remaining": left, "shadow": shadow,
                        }));
                    }
                    continue;
                }
            };
            match result {
                Ok((index, result)) => {
                    let worker = active.remove(&index);
                    let now = Instant::now();
                    policy.reset_window();
                    match result {
                        Ok(_) => {
                            scheduler.finish(index);
                            allow_adoption = true;
                            allow_steal = true;
                        }
                        Err(error) if error == RETIRED => {
                            let worker = worker.as_ref();
                            if let Some((count, rate)) = worker.and_then(|w| w.shed.map(|rate| (w.track.sheds + 1, rate))) {
                                if let Some(end) = scheduler.end(index) {
                                    sheds.insert(end, (count, rate));
                                }
                            }
                            scheduler.abandon(index);
                            allow_adoption = true;
                            decision(transfer, "range_retired", json!({"slot": index}));
                        }
                        Err(error) if error == "UNEXPECTED_200" => {
                            outcome.fallback = true;
                            jobs.abort_all();
                            while let Some(result) = jobs.join_next().await {
                                if let Err(error) = result {
                                    if !error.is_cancelled() {
                                        decision(
                                            transfer,
                                            "range_join_failed",
                                            json!({"fallback": true, "reason": error.to_string()}),
                                        );
                                    }
                                }
                            }
                            break;
                        }
                        Err(error) if is_retryable_transport_error(&error) || error.starts_with(DROPPED) => {
                            scheduler.abandon(index);
                            let wait = retry_after_refusal(&error);
                            if let (Some(budget), Some(wait)) = (admission, wait) {
                                budget.refusal(wait);
                            }
                            let cap = host_limit_signal(&error).then(|| link.refused()).flatten();
                            let dropped = error.strip_prefix(DROPPED).map(str::to_owned);
                            if dropped.is_none() {
                                allowance.refused(now, active.len(), explicit_wait(&error));
                            }
                            decision(
                                transfer,
                                if dropped.is_some() { "range_dropped" } else { "range_refused" },
                                json!({
                                    "slot": index, "signal": error.split_whitespace().next(),
                                    "width": allowance.width, "host_cap": cap,
                                }),
                            );
                            let error = dropped.unwrap_or(error);
                            if jobs.is_empty() {
                                // No sibling is left to adopt it.
                                lonely += 1;
                                if adaptive || lonely > LONELY_RETRIES {
                                    outcome.error.get_or_insert(error.clone());
                                }
                            }
                            refusal.get_or_insert(error);
                        }
                        Err(error) => {
                            outcome.error.get_or_insert(error);
                        }
                    }
                }
                Err(error) => {
                    outcome.error.get_or_insert_with(|| error.to_string());
                }
            }
        }
        if !outcome.fallback
            && outcome.error.is_none()
            && (scheduler.orphaned_bytes() > 0 || !pending.is_empty())
        {
            outcome.error =
                refusal.or_else(|| Some("range planner left an unassigned extent".into()));
        }
        if adaptive || shadow {
            decision(
                transfer,
                "range_plan_finished",
                json!({
                    "segments": outcome.segments, "received": metrics.received.load(Ordering::Relaxed),
                    "discarded_in_client": metrics.discarded.load(Ordering::Relaxed),
                    "elapsed_ms": start.elapsed().as_millis(), "shadow": shadow,
                }),
            );
        }
        outcome
    }
}

/// Retire the connection furthest below its fair share, if one is.
fn shed_slowest(
    transfer: Option<&str>,
    active: &mut BTreeMap<usize, Worker>,
    scheduler: &RangeScheduler,
    meter: &mut Meter,
    metrics: &Metrics,
    withheld: Option<&'static str>,
    last_skip: &mut Option<&'static str>,
) {
    let receiving = metrics.streaming.load(Ordering::Acquire);
    let slowest = active
        .iter()
        .filter(|(_, worker)| worker.retire.check().is_ok())
        .filter_map(|(&index, worker)| {
            let rate = meter.too_slow(&worker.track, scheduler.remaining(index), receiving)?;
            Some((index, rate))
        })
        .min_by(|a, b| a.1.total_cmp(&b.1));
    let Some((index, rate)) = slowest else {
        return;
    };
    if let Some(reason) = withheld {
        if *last_skip != Some(reason) {
            decision(transfer, "range_shed_withheld", json!({"slot": index, "reason": reason}));
            *last_skip = Some(reason);
        }
        return;
    }
    *last_skip = None;
    if let Some(worker) = active.get_mut(&index) {
        meter.sheds += 1;
        worker.shed = Some(rate);
        worker.retire.pause();
        decision(
            transfer,
            "range_shed",
            json!({
                "slot": index, "bytes_per_second": rate, "receiving": receiving,
                "remaining": scheduler.remaining(index), "shed_count": worker.track.sheds + 1,
            }),
        );
    }
}

/// Endgame tail hedge: replace a lone straggler holding an unsplittable tail (`< 2 MiB`)
/// when its ETA exceeds `3x` peer ETA and no disk/cap/cooldown constraint explains it.
fn hedge_endgame(
    transfer: Option<&str>,
    active: &mut BTreeMap<usize, Worker>,
    scheduler: &RangeScheduler,
    meter: &mut Meter,
    setup: f64,
    withheld: Option<&'static str>,
    last_skip: &mut Option<&'static str>,
) -> bool {
    let Some((&index, worker)) = active.iter().next() else {
        return false;
    };
    if worker.retire.check().is_err() {
        return false;
    }
    let rem = scheduler.remaining(index);
    let Some(rate) = meter.tail_hedge(&worker.track, rem, setup) else {
        return false;
    };
    if let Some(reason) = withheld {
        if *last_skip != Some(reason) {
            decision(transfer, "range_tail_hedge_withheld", json!({"slot": index, "reason": reason}));
            *last_skip = Some(reason);
        }
        return false;
    }
    *last_skip = None;
    if let Some(worker) = active.get_mut(&index) {
        meter.sheds += 1;
        worker.shed = Some(rate);
        worker.retire.pause();
        decision(
            transfer,
            "range_tail_hedge",
            json!({
                "slot": index, "bytes_per_second": rate, "remaining": rem,
                "setup_s": setup, "shed_count": worker.track.sheds + 1,
            }),
        );
        return true;
    }
    false
}

fn log_skip(transfer: Option<&str>, last: &mut Option<&'static str>, reason: &'static str) {
    if *last != Some(reason) {
        decision(
            transfer,
            "range_candidate_rejected",
            json!({"reason": reason}),
        );
        *last = Some(reason);
    }
}
