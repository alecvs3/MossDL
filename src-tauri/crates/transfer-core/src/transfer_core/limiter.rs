//! Two-level hierarchical speed caps (Step 6C):
//! - Global `RateLimiter` shared across every transfer in the process.
//! - Per-transfer `RateLimiter` managed by `TransferLimiters` and updated live
//!   via `set_transfer_bandwidth`.
//!
//! A `HierarchicalLimiter` enforces both buckets (`transfer` then `global`), so
//! a capped task cannot exceed its individual share while uncapped siblings still
//! use the remaining global headroom. A rate of zero means unlimited.

use std::collections::HashMap;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};
use tokio::sync::Notify;

pub struct RateLimiter {
    rate: AtomicU64,
    /// When the bytes already admitted will have been paid for.
    next: Mutex<Instant>,
    changed: Notify,
}

impl Default for RateLimiter {
    fn default() -> Self {
        Self {
            rate: AtomicU64::new(0),
            next: Mutex::new(Instant::now()),
            changed: Notify::new(),
        }
    }
}

impl RateLimiter {
    pub fn with_rate(bytes_per_second: u64) -> Self {
        Self {
            rate: AtomicU64::new(bytes_per_second),
            next: Mutex::new(Instant::now()),
            changed: Notify::new(),
        }
    }

    pub fn set_rate(&self, bytes_per_second: u64) {
        if self.rate.swap(bytes_per_second, Ordering::AcqRel) != bytes_per_second {
            // Debt run up at the old rate must not delay the new one.
            *self.next.lock().unwrap() = Instant::now();
            self.changed.notify_waiters();
        }
    }

    pub fn active(&self) -> bool {
        self.rate.load(Ordering::Acquire) > 0
    }

    /// Wait until `bytes` fit under the cap. A rate change ends the wait.
    pub async fn acquire(&self, bytes: usize) {
        let changed = self.changed.notified();
        let rate = self.rate.load(Ordering::Acquire);
        if rate == 0 || bytes == 0 {
            return;
        }
        let wait = {
            let mut next = self.next.lock().unwrap();
            let now = Instant::now();
            let start = (*next).max(now);
            *next = start + Duration::from_secs_f64(bytes as f64 / rate as f64);
            start - now
        };
        if !wait.is_zero() {
            tokio::select! {
                _ = tokio::time::sleep(wait) => {}
                _ = changed => {}
            }
        }
    }
}

/// Two-level limiter handle cloned into every worker of a single transfer.
#[derive(Clone)]
pub struct HierarchicalLimiter {
    global: Arc<RateLimiter>,
    transfer: Arc<RateLimiter>,
}

impl HierarchicalLimiter {
    pub fn new(global: Arc<RateLimiter>, transfer: Arc<RateLimiter>) -> Self {
        Self { global, transfer }
    }

    pub fn active(&self) -> bool {
        self.global.active() || self.transfer.active()
    }

    pub async fn acquire(&self, bytes: usize) {
        if bytes == 0 {
            return;
        }
        self.transfer.acquire(bytes).await;
        self.global.acquire(bytes).await;
    }
}

/// Registry of per-transfer `RateLimiter` instances for live `set_transfer_bandwidth` RPCs.
#[derive(Default)]
pub struct TransferLimiters {
    by_id: Mutex<HashMap<String, Arc<RateLimiter>>>,
}

impl TransferLimiters {
    /// Register or fetch a per-transfer limiter paired with the process-wide `global` limiter.
    pub fn for_transfer(
        &self,
        global: Arc<RateLimiter>,
        transfer_id: Option<&str>,
        initial_rate: Option<u64>,
    ) -> HierarchicalLimiter {
        let Some(id) = transfer_id.filter(|s| !s.is_empty()) else {
            return HierarchicalLimiter::new(
                global,
                Arc::new(RateLimiter::with_rate(initial_rate.unwrap_or(0))),
            );
        };
        let mut map = self.by_id.lock().unwrap_or_else(|p| p.into_inner());
        let entry = map
            .entry(id.to_string())
            .or_insert_with(|| Arc::new(RateLimiter::with_rate(initial_rate.unwrap_or(0))));
        if let Some(rate) = initial_rate {
            entry.set_rate(rate);
        }
        HierarchicalLimiter::new(global, Arc::clone(entry))
    }

    /// Update a transfer's individual cap live (creating an entry if the RPC arrives slightly
    /// before the download registers so pre-set caps are never lost).
    pub fn set_transfer_rate(&self, transfer_id: &str, bytes_per_second: u64) {
        if transfer_id.is_empty() {
            return;
        }
        let mut map = self.by_id.lock().unwrap_or_else(|p| p.into_inner());
        let entry = map
            .entry(transfer_id.to_string())
            .or_insert_with(|| Arc::new(RateLimiter::with_rate(bytes_per_second)));
        entry.set_rate(bytes_per_second);
    }

    pub fn remove(&self, transfer_id: &str) {
        if let Ok(mut map) = self.by_id.lock() {
            map.remove(transfer_id);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::Arc;

    #[tokio::test]
    async fn concurrent_transfers_share_one_cap() {
        let limiter = Arc::new(RateLimiter::default());
        limiter.set_rate(1_000_000);
        let started = Instant::now();
        let transfers: Vec<_> = (0..4)
            .map(|_| {
                let limiter = limiter.clone();
                tokio::spawn(async move {
                    for _ in 0..5 {
                        limiter.acquire(20_000).await;
                    }
                })
            })
            .collect();
        for transfer in transfers {
            transfer.await.unwrap();
        }
        // 400 kB at 1 MB/s; the last chunk is admitted once 380 kB are paid.
        assert!(started.elapsed() >= Duration::from_millis(370), "{:?}", started.elapsed());
    }

    #[tokio::test]
    async fn raising_the_cap_frees_a_waiting_transfer() {
        let limiter = Arc::new(RateLimiter::default());
        limiter.set_rate(1_000);
        limiter.acquire(60_000).await; // a minute's worth of debt
        let waiting = tokio::spawn({
            let limiter = limiter.clone();
            async move { limiter.acquire(10).await }
        });
        tokio::time::sleep(Duration::from_millis(50)).await;
        assert!(!waiting.is_finished());
        limiter.set_rate(0);
        tokio::time::timeout(Duration::from_secs(1), waiting)
            .await
            .expect("released")
            .unwrap();
        assert!(!limiter.active());
    }

    #[tokio::test]
    async fn hierarchical_limiter_paces_capped_transfer_independently_of_uncapped_sibling() {
        let global = Arc::new(RateLimiter::default()); // unlimited global
        let registry = Arc::new(TransferLimiters::default());
        let slow = registry.for_transfer(Arc::clone(&global), Some("slow"), Some(200_000));
        let fast = registry.for_transfer(Arc::clone(&global), Some("fast"), None);

        let t0 = Instant::now();
        let h_fast = tokio::spawn(async move {
            for _ in 0..5 {
                fast.acquire(20_000).await;
            }
            t0.elapsed()
        });
        let h_slow = tokio::spawn(async move {
            for _ in 0..5 {
                slow.acquire(20_000).await;
            }
            t0.elapsed()
        });
        let fast_dur = h_fast.await.unwrap();
        let slow_dur = h_slow.await.unwrap();
        assert!(fast_dur < Duration::from_millis(100), "uncapped sibling was slowed: {fast_dur:?}");
        assert!(slow_dur >= Duration::from_millis(350), "capped transfer exceeded 200 kB/s: {slow_dur:?}");
    }
}
