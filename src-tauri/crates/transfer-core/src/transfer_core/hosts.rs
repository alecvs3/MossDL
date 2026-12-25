//! What each host has shown it will accept, shared by every transfer.
//!
//! A host that refuses extra connections while others are receiving has told
//! us its limit. Two such refusals set a cap, which later transfers start at
//! instead of rediscovering it; the cap is forgotten after `DECAY`, and raised
//! as soon as more connections than it allows are seen receiving at once.
//! Without refusals only `SHARED_LIMIT` applies, split between the transfers
//! running on the host. Only connection-limit style answers
//! teach: an expired link or a login wall (403/401) says nothing about how
//! many connections are welcome.
use super::range_budget::Scope;
use std::collections::{HashMap, VecDeque};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};
use tokio::sync::Notify;

/// Connections all transfers to one host may hold together: four files at the
/// default eight each. Half of this made four files take twice as long on
/// hosts that limit the speed of each connection.
pub const SHARED_LIMIT: usize = 32;
/// Refusals needed before a cap applies; one can be a hiccup.
const NEEDED: usize = 2;
/// How long a cap lasts without being confirmed.
const DECAY: Duration = Duration::from_secs(10 * 60);
/// How long a host may still count a connection we hung up on mid-response.
const CLOSING: Duration = Duration::from_millis(400);
/// Longest a new transfer waits for room before asking a full host anyway.
const ROOM_WAIT: Duration = Duration::from_secs(30);

#[derive(Default)]
pub struct Hosts {
    state: Mutex<HashMap<Scope, Host>>,
    changed: Notify,
}

/// Opportunistically sweep expired entries once the map grows past this mark.
const OPPORTUNISTIC_PRUNE_THRESHOLD: usize = 256;

impl Hosts {
    /// Evict idle host entries whose learned limits/telemetry have aged past `DECAY`.
    pub fn prune_stale(&self) -> usize {
        self.prune_stale_at(Instant::now())
    }

    fn prune_stale_at(&self, now: Instant) -> usize {
        let mut state = self.state.lock().unwrap_or_else(|p| p.into_inner());
        let before = state.len();
        state.retain(|_, host| {
            host.prune_expired(now);
            !host.is_evictable()
        });
        before.saturating_sub(state.len())
    }
}

#[derive(Default)]
struct Host {
    live: usize,
    streaming: usize,
    transfers: usize,
    /// New transfers waiting for their first connection; they go before another
    /// transfer's extra one.
    waiting: usize,
    /// Hung up on, possibly not yet noticed by the host.
    closing: Vec<Instant>,
    /// Connections receiving at each of the latest refusals.
    refusals: VecDeque<usize>,
    refused_at: Option<Instant>,
    /// Learned optimal width when overload downshift improved/preserved goodput.
    optimal_width: Option<(usize, Instant)>,
    /// Recent mid-stream byte counts before a TCP reset/EOF drop on this host.
    /// Used to detect periodic drop intervals (e.g., proxy/CDN per-request caps).
    drop_lengths: VecDeque<u64>,
    drop_at: Option<Instant>,
    /// EWMA of warm range TTFB (seconds) on pooled connections to this host.
    warm_rtt_s: Option<(f64, Instant)>,
}

/// Recent drop samples retained per host for periodic-drop detection.
const DROP_WINDOW: usize = 8;
/// Minimum delivered bytes before a mid-stream drop counts toward periodic-drop detection.
const DROP_SAMPLE_MIN_BYTES: u64 = 512 * 1024;
/// Minimum fault-learned chunk cap (aligned to 4 KiB).
const MIN_FAULT_CHUNK_CAP: u64 = 256 * 1024;

impl Host {
    /// Room for one more connection under the cap, if there is one.
    fn has_room(&mut self, now: Instant) -> bool {
        self.closing.retain(|at| now.duration_since(*at) < CLOSING);
        let taken = self.live + self.closing.len();
        self.cap(now).is_none_or(|cap| taken < cap)
    }

    fn cap(&mut self, now: Instant) -> Option<usize> {
        if self.refused_at.is_some_and(|at| now.duration_since(at) >= DECAY) {
            self.refusals.clear();
            self.refused_at = None;
        }
        (self.refusals.len() >= NEEDED).then(|| self.refusals.iter().copied().max().unwrap_or(1).max(1))
    }

    fn optimal_width(&mut self, now: Instant) -> Option<usize> {
        if self.optimal_width.is_some_and(|(_, at)| now.duration_since(at) >= DECAY) {
            self.optimal_width = None;
        }
        self.optimal_width.map(|(w, _)| w)
    }

    fn fault_chunk_cap(&mut self, now: Instant) -> Option<u64> {
        if self.drop_at.is_some_and(|at| now.duration_since(at) >= DECAY) {
            self.drop_lengths.clear();
            self.drop_at = None;
        }
        if self.drop_lengths.len() < 2 {
            return None;
        }
        let n = self.drop_lengths.len() as f64;
        let mean = self.drop_lengths.iter().map(|&d| d as f64).sum::<f64>() / n;
        if mean <= 0.0 {
            return None;
        }
        let var = self
            .drop_lengths
            .iter()
            .map(|&d| {
                let diff = d as f64 - mean;
                diff * diff
            })
            .sum::<f64>()
            / n;
        let cv = var.sqrt() / mean;
        if cv >= 0.35 {
            return None;
        }
        let min_d = *self.drop_lengths.iter().min()?;
        let margin = (64 * 1024).max(min_d / 50);
        let cap = (min_d.saturating_sub(margin) / 4096) * 4096;
        (cap >= MIN_FAULT_CHUNK_CAP).then_some(cap)
    }

    fn warm_rtt(&mut self, now: Instant) -> Option<f64> {
        if self.warm_rtt_s.is_some_and(|(_, at)| now.duration_since(at) >= DECAY) {
            self.warm_rtt_s = None;
        }
        self.warm_rtt_s.map(|(rtt, _)| rtt)
    }

    fn prune_expired(&mut self, now: Instant) {
        self.closing.retain(|at| now.duration_since(*at) < CLOSING);
        if self.refused_at.is_some_and(|at| now.duration_since(at) >= DECAY) {
            self.refusals.clear();
            self.refused_at = None;
        }
        if self.optimal_width.is_some_and(|(_, at)| now.duration_since(at) >= DECAY) {
            self.optimal_width = None;
        }
        if self.drop_at.is_some_and(|at| now.duration_since(at) >= DECAY) {
            self.drop_lengths.clear();
            self.drop_at = None;
        }
        if self.warm_rtt_s.is_some_and(|(_, at)| now.duration_since(at) >= DECAY) {
            self.warm_rtt_s = None;
        }
    }

    fn is_evictable(&self) -> bool {
        self.live == 0
            && self.streaming == 0
            && self.waiting == 0
            && self.transfers == 0
            && self.closing.is_empty()
            && self.refusals.is_empty()
            && self.optimal_width.is_none()
            && self.drop_lengths.is_empty()
            && self.warm_rtt_s.is_none()
    }
}

/// One transfer's view of the host its bytes come from.
#[derive(Clone)]
pub struct Link {
    hosts: Arc<Hosts>,
    scope: Scope,
}

impl Link {
    pub fn new(hosts: Arc<Hosts>, scope: Scope) -> Self {
        Self { hosts, scope }
    }

    fn with<T>(&self, act: impl FnOnce(&mut Host) -> T) -> T {
        let mut state = self.hosts.state.lock().unwrap();
        if state.len() >= OPPORTUNISTIC_PRUNE_THRESHOLD && !state.contains_key(&self.scope) {
            let now = Instant::now();
            state.retain(|_, host| {
                host.prune_expired(now);
                !host.is_evictable()
            });
        }
        let host = state.entry(self.scope.clone()).or_default();
        let result = act(host);
        let idle = host.live == 0 && host.streaming == 0 && host.waiting == 0 && host.transfers == 0;
        if idle
            && host.refusals.is_empty()
            && host.optimal_width.is_none()
            && host.drop_lengths.is_empty()
            && host.warm_rtt_s.is_none()
        {
            state.remove(&self.scope);
        }
        result
    }

    /// Remember an optimal concurrency width learned by the overload challenger.
    pub fn record_optimal_width(&self, width: usize) {
        let now = Instant::now();
        self.with(|host| {
            host.optimal_width = Some((width.max(1), now));
        });
    }

    /// Previously learned optimal width for this `(origin, route)`, if still fresh.
    pub fn optimal_width(&self) -> Option<usize> {
        self.with(|host| host.optimal_width(Instant::now()))
    }

    /// Record how many bytes a connection delivered before dropping mid-stream.
    /// When a host drops periodically (low CV), `fault_chunk_cap()` returns a
    /// chunk size just below the drop ceiling so future requests finish cleanly.
    pub fn record_drop_length(&self, bytes: u64) {
        if bytes < DROP_SAMPLE_MIN_BYTES {
            return;
        }
        let now = Instant::now();
        self.with(|host| {
            if host.drop_at.is_some_and(|at| now.duration_since(at) >= DECAY) {
                host.drop_lengths.clear();
            }
            host.drop_lengths.push_back(bytes);
            if host.drop_lengths.len() > DROP_WINDOW {
                host.drop_lengths.pop_front();
            }
            host.drop_at = Some(now);
        });
    }

    /// Learned safe chunk cap when this host exhibits periodic mid-stream drops.
    pub fn fault_chunk_cap(&self) -> Option<u64> {
        self.with(|host| host.fault_chunk_cap(Instant::now()))
    }

    /// Record a warm range TTFB sample (on a keep-alive / pooled connection).
    pub fn record_warm_rtt(&self, secs: f64) {
        if !secs.is_finite() || secs <= 0.0 {
            return;
        }
        let clamped = secs.clamp(0.001, 2.0);
        let now = Instant::now();
        self.with(|host| {
            let prev = host.warm_rtt(now);
            let next = match prev {
                Some(old) => 0.35 * clamped + 0.65 * old,
                None => clamped,
            };
            host.warm_rtt_s = Some((next, now));
        });
    }

    /// EWMA of warm range TTFB (seconds) for this host, if observed recently.
    pub fn warm_rtt(&self) -> Option<f64> {
        self.with(|host| host.warm_rtt(Instant::now()))
    }

    /// Register an active transfer on this host/route scope until dropped.
    pub fn enter_transfer(&self) -> TransferGuard {
        self.with(|host| host.transfers += 1);
        TransferGuard(self.clone())
    }

    /// Number of transfers currently active on this host/route scope.
    pub fn active_transfers(&self) -> usize {
        self.with(|host| host.transfers)
    }

    pub fn cap(&self) -> Option<usize> {
        self.with(|host| host.cap(Instant::now()))
    }

    /// A connection to the host, unless its cap is filled. A transfer's only
    /// connection is `required`, so a cap never stops a transfer outright.
    pub fn open(&self, required: bool) -> Option<Connection> {
        self.with(|host| {
            let yields = host.waiting > 0 && host.cap(Instant::now()).is_some();
            if !required && (yields || !host.has_room(Instant::now())) {
                return None;
            }
            Some(self.opened(host))
        })
    }

    /// This transfer's share of `limit` connections to the host. It grows as
    /// other transfers finish.
    pub fn share(&self, limit: usize) -> usize {
        self.with(|host| limit.div_ceil(host.transfers.max(1)).max(1))
    }

    /// One more connection for a transfer already holding `own`, within the
    /// host's learned cap, its shared `limit` and this transfer's share of it.
    pub fn open_extra(&self, own: usize, limit: usize) -> Option<Connection> {
        let share = self.share(limit);
        if own >= share || self.with(|host| host.live) >= limit {
            return None;
        }
        self.open(false)
    }

    fn opened(&self, host: &mut Host) -> Connection {
        host.live += 1;
        Connection { link: self.clone(), hung_up: AtomicBool::new(false) }
    }

    /// A transfer's first connection, waiting a while for room on a full host.
    pub async fn first(&self) -> Connection {
        let try_open = || self.with(|host| host.has_room(Instant::now()).then(|| self.opened(host)));
        if let Some(connection) = try_open() {
            return connection;
        }
        let _waiting = Waiting::new(self.clone());
        let deadline = Instant::now() + ROOM_WAIT;
        while Instant::now() < deadline {
            let changed = self.hosts.changed.notified();
            if let Some(connection) = try_open() {
                return connection;
            }
            // The timeout covers closing connections, which age out silently.
            let _ = tokio::time::timeout(CLOSING / 2, changed).await;
        }
        self.with(|host| self.opened(host))
    }

    /// The scope this link's connections count against.
    pub fn covers(&self, scope: &Scope) -> bool {
        self.scope == *scope
    }

    /// The host refused a connection. Returns the cap once one applies.
    pub fn refused(&self) -> Option<usize> {
        let now = Instant::now();
        self.with(|host| {
            let before = host.cap(now);
            if host.streaming == 0 {
                return before; // refused outright, not for having too many
            }
            host.refusals.push_back(host.streaming);
            if host.refusals.len() > NEEDED {
                host.refusals.pop_front();
            }
            host.refused_at = Some(now);
            host.cap(now)
        })
    }
}

/// An active transfer on a host/route scope; decrements `transfers` on drop.
pub struct TransferGuard(Link);

impl Drop for TransferGuard {
    fn drop(&mut self) {
        self.0.with(|host| host.transfers = host.transfers.saturating_sub(1));
    }
}

/// An open (or opening) connection, counted against the host until dropped.
pub struct Connection {
    link: Link,
    hung_up: AtomicBool,
}

struct Waiting(Link);

impl Waiting {
    fn new(link: Link) -> Self {
        link.with(|host| host.waiting += 1);
        Self(link)
    }
}

impl Drop for Waiting {
    fn drop(&mut self) {
        self.0.with(|host| host.waiting -= 1);
    }
}

impl Connection {
    /// The last response was abandoned part way, closing its socket.
    pub fn hung_up(&self) {
        self.hung_up.store(true, Ordering::Release);
    }

    /// Counts this connection as receiving for as long as the guard lives.
    pub fn streaming(&self) -> Streaming<'_> {
        self.link.with(|host| {
            host.streaming += 1;
            let working = host.streaming;
            if host.cap(Instant::now()).is_some_and(|cap| working > cap) {
                host.refusals.iter_mut().for_each(|seen| *seen = working);
            }
        });
        Streaming { connection: self }
    }
}

impl Drop for Connection {
    fn drop(&mut self) {
        let hung_up = self.hung_up.load(Ordering::Acquire);
        self.link.with(|host| {
            host.live -= 1;
            if hung_up {
                host.closing.push(Instant::now());
            }
        });
        self.link.hosts.changed.notify_waiters();
    }
}

pub struct Streaming<'a> {
    connection: &'a Connection,
}

impl Drop for Streaming<'_> {
    fn drop(&mut self) {
        self.connection.link.with(|host| host.streaming -= 1);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn link(hosts: &Arc<Hosts>, url: &str) -> Link {
        Link::new(hosts.clone(), Scope::new(&url.parse().unwrap(), None, None))
    }

    #[test]
    fn two_refusals_cap_the_host_for_every_transfer() {
        let hosts = Arc::new(Hosts::default());
        let first = link(&hosts, "https://files.example/a");
        let open: Vec<_> = (0..3).map(|_| first.open(false).unwrap()).collect();
        let receiving: Vec<_> = open.iter().map(Connection::streaming).collect();
        assert_eq!(first.refused(), None, "one refusal can be a hiccup");
        assert_eq!(first.refused(), Some(3));
        let second = link(&hosts, "https://files.example/b");
        assert_eq!(second.cap(), Some(3));
        assert!(second.open(false).is_none(), "the cap counts other transfers' connections");
        assert!(second.open(true).is_some(), "a transfer's only connection is always allowed");
        assert_eq!(link(&hosts, "https://other.example/a").cap(), None);
        drop(receiving);
    }

    #[test]
    fn a_refusal_with_nothing_receiving_teaches_no_limit() {
        let hosts = Arc::new(Hosts::default());
        let link = link(&hosts, "https://files.example/a");
        let _open = link.open(true).unwrap();
        assert_eq!((link.refused(), link.refused(), link.cap()), (None, None, None));
    }

    #[test]
    fn more_working_connections_raise_the_cap() {
        let hosts = Arc::new(Hosts::default());
        let link = link(&hosts, "https://files.example/a");
        let open: Vec<_> = (0..4).map(|_| link.open(true).unwrap()).collect();
        let mut receiving = vec![open[0].streaming()];
        link.refused();
        assert_eq!(link.refused(), Some(1));
        receiving.extend(open[1..].iter().map(Connection::streaming));
        assert_eq!(link.cap(), Some(4));
    }

    #[tokio::test]
    async fn a_new_transfer_waits_its_turn_ahead_of_extra_connections() {
        let hosts = Arc::new(Hosts::default());
        let link = link(&hosts, "https://files.example/a");
        let open: Vec<_> = (0..2).map(|_| link.open(true).unwrap()).collect();
        let receiving: Vec<_> = open.iter().map(Connection::streaming).collect();
        link.refused();
        assert_eq!(link.refused(), Some(2));
        drop(receiving);
        let newcomer = tokio::spawn({
            let link = link.clone();
            async move { link.first().await }
        });
        tokio::time::sleep(Duration::from_millis(50)).await;
        assert!(!newcomer.is_finished(), "the host is full");
        let mut open = open.into_iter();
        drop(open.next());
        assert!(link.open(false).is_none(), "the freed place is the newcomer's");
        let held = tokio::time::timeout(Duration::from_secs(1), newcomer).await.unwrap().unwrap();
        // A hung-up connection keeps its place until the host has noticed.
        held.hung_up();
        drop(held);
        assert!(link.open(false).is_none());
        tokio::time::sleep(CLOSING).await;
        assert!(link.open(false).is_some());
    }

    #[test]
    fn a_stale_cap_is_forgotten_and_idle_hosts_are_dropped() {
        let hosts = Arc::new(Hosts::default());
        let link = link(&hosts, "https://files.example/a");
        {
            let open = link.open(true).unwrap();
            let _receiving = open.streaming();
            link.refused();
            link.refused();
        }
        assert_eq!(link.cap(), Some(1));
        let long_ago = Instant::now() + DECAY;
        link.with(|host| assert_eq!(host.cap(long_ago), None));
        assert!(hosts.state.lock().unwrap().is_empty());
    }

    #[test]
    fn active_transfers_are_counted_per_scope_and_cleaned_up_on_drop() {
        let hosts = Arc::new(Hosts::default());
        let a = link(&hosts, "https://files.example/a");
        let b = link(&hosts, "https://other.example/b");
        assert_eq!(a.active_transfers(), 0);
        {
            let _g1 = a.enter_transfer();
            assert_eq!(a.active_transfers(), 1);
            assert_eq!(b.active_transfers(), 0);
            let _g2 = a.enter_transfer();
            assert_eq!(a.active_transfers(), 2);
        }
        assert_eq!(a.active_transfers(), 0);
        assert!(hosts.state.lock().unwrap().is_empty());
    }

    #[test]
    fn transfers_share_a_hosts_connections_and_inherit_them_when_one_finishes() {
        let hosts = Arc::new(Hosts::default());
        let link = link(&hosts, "https://files.example/a");
        let mut guards: Vec<_> = (0..4).map(|_| link.enter_transfer()).collect();
        assert_eq!(link.share(16), 4);
        let mut open: Vec<_> = (0..4).map(|_| link.open(true).unwrap()).collect();
        assert!(link.open_extra(4, 16).is_none(), "its share is used");
        open.extend((1..4).map(|own| link.open_extra(own, 16).unwrap()));
        guards.truncate(2);
        assert_eq!(link.share(16), 8);
        open.push(link.open_extra(4, 16).expect("a finished transfer's connections are free"));
        assert!(link.open_extra(1, open.len()).is_none(), "the host's limit holds");
    }

    #[test]
    fn learned_optimal_width_applies_until_decay() {
        let hosts = Arc::new(Hosts::default());
        let a = link(&hosts, "https://overload.example/file.bin");
        assert_eq!(a.optimal_width(), None);
        a.record_optimal_width(2);
        assert_eq!(a.optimal_width(), Some(2));
        let long_ago = Instant::now() + DECAY;
        a.with(|host| assert_eq!(host.optimal_width(long_ago), None));
        assert!(hosts.state.lock().unwrap().is_empty());
    }

    #[test]
    fn periodic_drops_teach_a_safe_fault_chunk_cap() {
        let hosts = Arc::new(Hosts::default());
        let a = link(&hosts, "https://flaky.example/file.bin");
        let mib = 1024 * 1024;
        assert_eq!(a.fault_chunk_cap(), None);
        a.record_drop_length(10 * mib);
        assert_eq!(a.fault_chunk_cap(), None, "one drop is not yet a pattern");
        a.record_drop_length(10 * mib + 64 * 1024);
        let cap = a.fault_chunk_cap().expect("two consistent drops should teach a cap");
        assert!(cap < 10 * mib && cap >= 9 * mib, "unexpected cap: {cap}");
        assert_eq!(cap % 4096, 0, "cap must be 4 KiB aligned");

        // Wildly erratic drops (high CV) should not trigger a false cap.
        let b = link(&hosts, "https://random.example/file.bin");
        b.record_drop_length(mib);
        b.record_drop_length(50 * mib);
        assert_eq!(b.fault_chunk_cap(), None);
    }

    #[test]
    fn warm_rtt_updates_via_ewma_and_decays() {
        let hosts = Arc::new(Hosts::default());
        let a = link(&hosts, "https://warm.example/file.bin");
        assert_eq!(a.warm_rtt(), None);
        a.record_warm_rtt(0.010);
        assert!((a.warm_rtt().unwrap() - 0.010).abs() < 1e-6);
        a.record_warm_rtt(0.030);
        // 0.35 * 0.030 + 0.65 * 0.010 = 0.017
        assert!((a.warm_rtt().unwrap() - 0.017).abs() < 1e-6);
        let long_ago = Instant::now() + DECAY;
        a.with(|host| assert_eq!(host.warm_rtt(long_ago), None));
        assert!(hosts.state.lock().unwrap().is_empty());
    }

    #[test]
    fn prune_stale_evicts_decayed_hosts_and_keeps_active_ones() {
        let hosts = Arc::new(Hosts::default());
        let stale_a = link(&hosts, "https://stale-a.example/file.bin");
        let stale_b = link(&hosts, "https://stale-b.example/file.bin");
        let active = link(&hosts, "https://active.example/file.bin");
        stale_a.record_warm_rtt(0.02);
        stale_b.record_optimal_width(4);
        let _guard = active.enter_transfer();
        assert_eq!(hosts.state.lock().unwrap().len(), 3);

        // Before DECAY, nothing is evicted.
        assert_eq!(hosts.prune_stale_at(Instant::now()), 0);
        assert_eq!(hosts.state.lock().unwrap().len(), 3);

        // After DECAY, idle stale hosts are evicted while the active host stays.
        let future = Instant::now() + DECAY + Duration::from_secs(1);
        assert_eq!(hosts.prune_stale_at(future), 2);
        assert_eq!(hosts.state.lock().unwrap().len(), 1);
    }
}
