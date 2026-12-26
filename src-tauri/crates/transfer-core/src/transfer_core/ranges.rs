//! Executes range decisions against current transfer and session constraints.
use super::{
    download_range, hosts, is_retryable_transport_error,
    pace::{self, Meter, Track},
    planner::{self, Mode},
    range_budget,
    range_policy::{decision, Policy, TICK, TICK_JITTER},
    refusals::{explicit_wait, host_limit_signal, retry_after_refusal, Allowance},
    scheduler::RangeScheduler,
    session::TransferControl,
    writer, DownloadParams,
};
use reqwest::{header::HeaderMap, Client, Response};
use serde_json::json;
use std::collections::{BTreeMap, VecDeque};
use std::sync::atomic::{AtomicBool, AtomicU64, AtomicUsize, Ordering};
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
/// Cold probe latency cutoff below which Bi-Directional Factoring beats a
/// single equal wave. Above this (e.g., 200 ms WAN), a single equal wave avoids
/// extra RTT waves unless a periodic fault cap is detected.
const FACTORING_MAX_COLD_RTT_S: f64 = 0.080;
/// Minimum file size for Bi-Directional Factoring (smaller segmented files like
/// 32 MiB finish cleanly in a single equal wave of 8 x 4 MiB segments).
const FACTORING_MIN_SIZE: u64 = 64 * 1024 * 1024;

/// Most bytes worker 0 may fetch again when it takes over the whole file.
const TAKEOVER_MAX_REPEAT: u64 = 16 * 1024 * 1024;

#[derive(Default)]
pub struct Metrics {
    pub streaming: Arc<AtomicUsize>,
    pub received: AtomicU64,
    pub discarded: AtomicU64,
    /// Set once byte 0 has been inspected in memory for an HTML error page.
    pub html_checked: AtomicBool,
    /// Latest warm 206 TTFB observed by a secondary range worker (nanoseconds).
    pub warm_ttfb_ns: AtomicU64,
}

pub struct Run<'a> {
    pub client: &'a Client,
    pub params: &'a DownloadParams,
    pub request_headers: Arc<HeaderMap>,
    pub total_size: u64,
    pub fresh_start: bool,
    pub pending: Vec<(u64, u64)>,
    pub version: super::checkpoint::FileVersion,
    pub initial: Option<Response>,
    pub sink: writer::Sink,
    pub hold: &'a writer::Hold,
    pub admission: Option<&'a range_budget::Admission>,
    pub policy: Policy,
    pub static_width: usize,
    pub link: hosts::Link,
    /// Connections all transfers to this host may hold together.
    pub host_limit: usize,
    /// The connection the probe's response arrived on.
    pub opened: hosts::Connection,
}

pub struct Outcome {
    pub segments: usize,
    pub fallback: bool,
    pub error: Option<String>,
    pub html_checked: bool,
}

struct Worker {
    retire: Arc<TransferControl>,
    extra: bool,
    track: Track,
    /// Retired for being slow, not because its permit was withdrawn.
    shed: Option<f64>,
    /// If `Some(target)`, this worker is a non-destructive endgame tail hedge
    /// racing the same byte range as incumbent slot `target`.
    hedge_of: Option<usize>,
    /// If `Some(hedge)`, this incumbent currently has a racing tail hedge at slot `hedge`.
    hedged_by: Option<usize>,
}

impl Run<'_> {
    pub async fn execute(self) -> Outcome {
        let Self {
            client,
            params,
            request_headers,
            total_size,
            fresh_start,
            pending,
            version,
            mut initial,
            sink,
            hold,
            admission,
            mut policy,
            static_width,
            link,
            host_limit,
            opened,
        } = self;
        let mut opened = Some(opened);
        let adaptive = params.planner_mode == Mode::Adaptive && admission.is_some();
        let shadow = params.planner_mode == Mode::Shadow && admission.is_some();
        let transfer = params.transfer_id();
        let remaining: u64 = pending.iter().map(|&(a, b)| b - a + 1).sum();
        let scheduler = Arc::new(RangeScheduler::new(&[], planner::MIB));
        let metrics = Arc::new(Metrics::default());

        // Seed policy warm RTT from host history if available.
        if let Some(warm) = link.warm_rtt() {
            policy.observe_warm_rtt(warm);
        }

        // Bi-Directional Factoring v3: on fresh multi-range starts with low RTT
        // (or a known periodic-drop host), Worker 0 streams forward from byte 0
        // on the probe response while Workers 1..k-1 pull decaying self-terminating
        // chunks backward from the end of the file.
        let factoring_mode = !adaptive
            && fresh_start
            && static_width > 1
            && total_size > 0
            && remaining == total_size
            && initial.is_some()
            && ((total_size >= FACTORING_MIN_SIZE && policy.cold_setup() < FACTORING_MAX_COLD_RTT_S)
                || link.fault_chunk_cap().is_some());
        let mut pending = if factoring_mode {
            decision(
                transfer,
                "range_factoring_enabled",
                json!({
                    "size": total_size,
                    "width": static_width,
                    "cold_setup_s": policy.cold_setup(),
                    "fault_chunk_cap": link.fault_chunk_cap(),
                }),
            );
            VecDeque::from(vec![(0, total_size - 1)])
        } else {
            VecDeque::from(pending)
        };
        let mut forward_slot: Option<usize> = None;
        let mut single_stream_takeover = false;

        let mut jobs = JoinSet::new();
        let mut active = BTreeMap::<usize, Worker>::new();
        let mut outcome = Outcome {
            segments: 0,
            fallback: false,
            error: None,
            html_checked: false,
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
        let mut last_warm_ns = 0u64;
        let preexisting_bytes = total_size.saturating_sub(remaining);
        let mut last_reported = preexisting_bytes;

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
            let warm_ns = metrics.warm_ttfb_ns.load(Ordering::Relaxed);
            if warm_ns != 0 && warm_ns != last_warm_ns {
                last_warm_ns = warm_ns;
                policy.observe_warm_rtt(warm_ns as f64 / 1e9);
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
            let width = if single_stream_takeover {
                1
            } else if adaptive {
                target
            } else {
                allowance.width
            };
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
            } else if !single_stream_takeover {
                let retiring = active
                    .values()
                    .filter(|worker| worker.retire.check().is_err())
                    .count();
                if adaptive
                    && active.len() - retiring > width
                    && (target_observed_at.elapsed() >= TICK.saturating_sub(TICK_JITTER)
                        || refusal.is_some())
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
                    let Some(connection) = opened.take().or_else(|| {
                        if adaptive || !extra { link.open(true) } else { link.open_extra(active.len(), host_limit) }
                    }) else {
                        log_skip(transfer, &mut last_skip, "host_connection_cap");
                        break;
                    };
                    let mut range = pending.pop_front();
                    if range.is_none() && allow_adoption {
                        range = scheduler.adopt();
                    }
                    // Bi-Directional Factoring pull from the back of Worker 0's forward slot.
                    if range.is_none()
                        && factoring_mode
                        && outcome.segments < MAX_SEGMENTS
                        && hold.room() >= writer::BATCH as u64
                    {
                        if let Some(fwd) = forward_slot {
                            let fwd_rem = scheduler.remaining(fwd);
                            let per_worker = pace::typical(
                                active.values().filter_map(|w| w.track.fast_rate()),
                            )
                            .unwrap_or(0.0);
                            let (chunk_size, min_chunk) = planner::factoring_chunk_size(
                                fwd_rem,
                                total_size,
                                width,
                                per_worker,
                                policy.setup(),
                                link.fault_chunk_cap(),
                            );
                            range = scheduler.pull_back_chunk(fwd, chunk_size, min_chunk);
                        }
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
                            pace::typical(active.values().filter_map(|worker| worker.track.fast_rate()))
                                .and_then(|rate| {
                                    let setup = policy.setup();
                                    scheduler.split_slowest(
                                        |index| {
                                            active.get(&index).and_then(|w| {
                                                w.track
                                                    .fast_rate()
                                                    .map(|r| r.max(1.0))
                                                    .or_else(|| w.track.planning_rate(now, setup, rate))
                                            })
                                        },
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
                    if factoring_mode && index == 0 && first == 0 {
                        forward_slot = Some(0);
                    }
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
                            hedge_of: None,
                            hedged_by: None,
                        },
                    );
                    policy.reset_window();
                    let client = client.clone();
                    let params = params.clone();
                    let req_headers = request_headers.clone();
                    let sink = sink.clone();
                    let version = version.clone();
                    let metrics = metrics.clone();
                    let prefetched = if first == 0 { initial.take() } else { None };
                    let range_scheduler = scheduler.clone();
                    let worker_link = link.clone();
                    jobs.spawn(async move {
                        let result = download_range(
                            client,
                            params,
                            req_headers,
                            first,
                            sink,
                            trackers,
                            range_scheduler,
                            version,
                            metrics,
                            retire,
                            prefetched,
                            connection,
                            worker_link,
                            pace,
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
                _ = tick.tick() => {
                    let received = metrics.received.load(Ordering::Relaxed);
                    // Emit live socket-metered progress on each 250 ms tick (capped below
                    // `total_size` so completion is only reported once the disk writer flushes).
                    if total_size > 0 {
                        let live = preexisting_bytes
                            .saturating_add(received)
                            .min(total_size.saturating_sub(1));
                        if live > last_reported {
                            last_reported = live;
                            super::emit_progress(transfer, live, Some(total_size));
                        }
                    }
                    if !ticking {
                        continue;
                    }
                    let now = Instant::now();
                    for worker in active.values_mut() {
                        worker.track.sample(now);
                    }
                    let warm_ns = metrics.warm_ttfb_ns.load(Ordering::Relaxed);
                    if warm_ns != 0 && warm_ns != last_warm_ns {
                        last_warm_ns = warm_ns;
                        policy.observe_warm_rtt(warm_ns as f64 / 1e9);
                    }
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
                    if !adaptive && !single_stream_takeover && outcome.error.is_none() {
                        let withheld = if params.limited() {
                            Some("speed_cap")
                        } else if allowance.cooling(now) {
                            Some("host_cooling")
                        } else {
                            meter.withheld(now)
                        };
                        shed_slowest(transfer, &mut active, &scheduler, &mut meter, &metrics, withheld, &mut shed_skip);
                        // Non-destructive endgame tail hedge: when idle slots sit unused
                        // and remaining stragglers cannot be profitably split, race a
                        // duplicate socket on the slowest unhedged tail (< 16 MiB).
                        if !active.is_empty()
                            && active.len() < width
                            && (active.len() == 1 || last_skip == Some("no_profitable_unreserved_extent"))
                            && pending.is_empty()
                            && scheduler.orphaned_bytes() == 0
                            && endgame_hedges < 3
                            && outcome.segments < MAX_SEGMENTS
                        {
                            if let Some((incumbent_idx, cur, end, old_rate)) = check_endgame_hedge(
                                transfer,
                                &active,
                                &scheduler,
                                &meter,
                                policy.setup(),
                                withheld,
                                &mut shed_skip,
                            ) {
                                if let Some(connection) = link.open_extra(active.len(), host_limit) {
                                    let trackers = scheduler.add_slot(cur, end);
                                    let hedge_idx = trackers.index;
                                    let retire = Arc::new(TransferControl::default());
                                    let mut track = Track::new(now);
                                    track.replaces = Some(old_rate);
                                    if let Some(inc) = active.get_mut(&incumbent_idx) {
                                        inc.hedged_by = Some(hedge_idx);
                                        track.sheds = inc.track.sheds + 1;
                                    }
                                    let pace = track.pace.clone();
                                    active.insert(
                                        hedge_idx,
                                        Worker {
                                            retire: retire.clone(),
                                            extra: true,
                                            track,
                                            shed: None,
                                            hedge_of: Some(incumbent_idx),
                                            hedged_by: None,
                                        },
                                    );
                                    meter.sheds += 1;
                                    endgame_hedges += 1;
                                    outcome.segments += 1;
                                    decision(
                                        transfer,
                                        "range_tail_hedge",
                                        json!({
                                            "mode": "duplicate_race",
                                            "incumbent": incumbent_idx,
                                            "hedge": hedge_idx,
                                            "start": cur,
                                            "end": end,
                                            "bytes_per_second": old_rate,
                                            "setup_s": policy.setup(),
                                        }),
                                    );
                                    let client = client.clone();
                                    let params = params.clone();
                                    let req_headers = request_headers.clone();
                                    let sink = sink.clone();
                                    let version = version.clone();
                                    let metrics = metrics.clone();
                                    let range_scheduler = scheduler.clone();
                                    let worker_link = link.clone();
                                    jobs.spawn(async move {
                                        let result = download_range(
                                            client,
                                            params,
                                            req_headers,
                                            cur,
                                            sink,
                                            trackers,
                                            range_scheduler,
                                            version,
                                            metrics,
                                            retire,
                                            None,
                                            connection,
                                            worker_link,
                                            pace,
                                        )
                                        .await;
                                        (hedge_idx, result)
                                    });
                                }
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
                    if forward_slot == Some(index) {
                        forward_slot = None;
                    }
                    let hedge_of = worker.as_ref().and_then(|w| w.hedge_of);
                    let hedged_by = worker.as_ref().and_then(|w| w.hedged_by);
                    match result {
                        Ok(_) => {
                            scheduler.finish(index);
                            // If part of a duplicate endgame race, cancel the slower partner.
                            if let Some(incumbent_idx) = hedge_of {
                                scheduler.finish(incumbent_idx);
                                if let Some(inc) = active.get_mut(&incumbent_idx) {
                                    inc.hedged_by = None;
                                    inc.retire.pause();
                                }
                            }
                            if let Some(hedge_idx) = hedged_by {
                                scheduler.finish(hedge_idx);
                                if let Some(hedge) = active.get_mut(&hedge_idx) {
                                    hedge.hedge_of = None;
                                    hedge.retire.pause();
                                }
                            }
                            allow_adoption = true;
                            allow_steal = true;
                        }
                        Err(error) if single_stream_takeover && index != 0 => {
                            // Sibling workers retired after Worker 0 took over the full file.
                            scheduler.finish(index);
                            let _ = error;
                        }
                        Err(_) if hedge_of.is_some() => {
                            // Duplicate hedge failed or lost the race: leave incumbent undisturbed.
                            scheduler.finish(index);
                            if let Some(inc_idx) = hedge_of {
                                if let Some(inc) = active.get_mut(&inc_idx) {
                                    inc.hedged_by = None;
                                }
                            }
                        }
                        Err(_) if hedged_by.is_some() && active.contains_key(&hedged_by.unwrap()) => {
                            // Incumbent stopped while its duplicate hedge is still racing the same range.
                            scheduler.finish(index);
                            if let Some(hedge_idx) = hedged_by {
                                if let Some(hedge) = active.get_mut(&hedge_idx) {
                                    hedge.hedge_of = None;
                                }
                            }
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
                            // Zero-restart takeover: if Worker 0 is still streaming cleanly from byte 0,
                            // extend its bound to total_size - 1 and retire every secondary worker!
                            if !single_stream_takeover
                                && fresh_start
                                && total_size > 0
                                && index != 0
                                && active.contains_key(&0)
                                && fetched_elsewhere(&scheduler, &metrics) < TAKEOVER_MAX_REPEAT
                                && scheduler.extend_slot_to(0, total_size - 1)
                            {
                                single_stream_takeover = true;
                                forward_slot = None;
                                pending.clear();
                                scheduler.finish(index);
                                for (&idx, w) in active.iter() {
                                    if idx != 0 {
                                        w.retire.pause();
                                    }
                                }
                                decision(
                                    transfer,
                                    "range_unexpected_200_takeover",
                                    json!({"slot": 0, "total_size": total_size}),
                                );
                                continue;
                            }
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
        outcome.html_checked = metrics.html_checked.load(Ordering::Acquire);
        if single_stream_takeover && outcome.error.is_none() {
            outcome.segments = 1;
        } else if !outcome.fallback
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

/// Bytes received outside worker 0's own range: a takeover fetches them again.
fn fetched_elsewhere(scheduler: &RangeScheduler, metrics: &Metrics) -> u64 {
    let own = scheduler.slot_bounds(0).map_or(0, |(current, _)| current);
    metrics.received.load(Ordering::Relaxed).saturating_sub(own)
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
        .filter(|(_, worker)| worker.retire.check().is_ok() && worker.hedge_of.is_none())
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

/// Decide whether any active unhedged straggler holding an unsplittable tail
/// (`< 16 MiB`) warrants a non-destructive duplicate endgame tail hedge,
/// selecting the candidate with the longest remaining ETA.
fn check_endgame_hedge(
    transfer: Option<&str>,
    active: &BTreeMap<usize, Worker>,
    scheduler: &RangeScheduler,
    meter: &Meter,
    setup: f64,
    withheld: Option<&'static str>,
    last_skip: &mut Option<&'static str>,
) -> Option<(usize, u64, u64, f64)> {
    let (index, cur, end, rate) = active
        .iter()
        .filter(|(_, worker)| {
            worker.retire.check().is_ok()
                && worker.hedged_by.is_none()
                && worker.hedge_of.is_none()
        })
        .filter_map(|(&index, worker)| {
            let (cur, end) = scheduler.slot_bounds(index)?;
            let rem = end - cur + 1;
            let rate = meter.tail_hedge(&worker.track, rem, setup)?;
            Some((index, cur, end, rate, rem as f64 / rate))
        })
        .max_by(|a, b| a.4.total_cmp(&b.4))
        .map(|(index, cur, end, rate, _)| (index, cur, end, rate))?;
    if let Some(reason) = withheld {
        if *last_skip != Some(reason) {
            decision(
                transfer,
                "range_tail_hedge_withheld",
                json!({"slot": index, "reason": reason}),
            );
            *last_skip = Some(reason);
        }
        return None;
    }
    *last_skip = None;
    Some((index, cur, end, rate))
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
