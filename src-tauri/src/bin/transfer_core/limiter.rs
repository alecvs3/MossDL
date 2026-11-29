//! The speed cap, shared by every transfer in the process.
//!
//! One limiter paces all transfers together, so a 10 MB/s cap means 10 MB/s in
//! total rather than per file, and changing it reaches transfers already
//! running. A rate of zero is unlimited.
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::Mutex;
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
        Self { rate: AtomicU64::new(0), next: Mutex::new(Instant::now()), changed: Notify::new() }
    }
}

impl RateLimiter {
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
        tokio::time::timeout(Duration::from_secs(1), waiting).await.expect("released").unwrap();
        assert!(!limiter.active());
    }
}
