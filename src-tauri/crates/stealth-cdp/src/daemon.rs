//! Warm Clearcote daemon actor: multi-lane semaphore, launch stagger,
//! idle reaper, and bounded warm-tab handoff pool (`(url, route)` -> 25s TTL).

use std::collections::HashMap;
use std::sync::Arc;
use std::time::{Duration, Instant};

use tokio::sync::{Mutex, OwnedSemaphorePermit, Semaphore};

#[derive(Debug, Clone)]
pub struct DaemonConfig {
    pub max_lanes: usize,
    pub launch_stagger: Duration,
    pub idle_timeout: Duration,
    pub warm_tab_ttl: Duration,
    pub max_warm_tabs: usize,
}

impl Default for DaemonConfig {
    fn default() -> Self {
        Self {
            max_lanes: 3,
            launch_stagger: Duration::from_millis(250),
            idle_timeout: Duration::from_secs(120),
            warm_tab_ttl: Duration::from_secs(25),
            max_warm_tabs: 8,
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq, Hash)]
pub struct WarmTabKey {
    pub url: String,
    pub route: String,
}

impl WarmTabKey {
    pub fn new(url: impl Into<String>, route: impl Into<String>) -> Self {
        Self {
            url: url.into(),
            route: route.into(),
        }
    }
}

#[derive(Debug, Clone)]
pub struct WarmTabEntry {
    pub target_id: String,
    pub session_id: String,
    pub context_id: String,
    pub created_at: Instant,
}

impl WarmTabEntry {
    pub fn is_expired(&self, now: Instant, ttl: Duration) -> bool {
        now.saturating_duration_since(self.created_at) >= ttl
    }
}

/// Bounded LRU-ish warm-tab handoff pool keyed by `(url, route)` with TTL eviction.
#[derive(Debug)]
pub struct WarmTabPool {
    ttl: Duration,
    max_entries: usize,
    entries: HashMap<WarmTabKey, WarmTabEntry>,
}

impl WarmTabPool {
    pub fn new(ttl: Duration, max_entries: usize) -> Self {
        Self {
            ttl,
            max_entries: max_entries.max(1),
            entries: HashMap::new(),
        }
    }

    pub fn put(&mut self, key: WarmTabKey, entry: WarmTabEntry) -> Option<WarmTabEntry> {
        self.evict_expired_at(Instant::now());
        if !self.entries.contains_key(&key) && self.entries.len() >= self.max_entries {
            // Evict the oldest entry when full
            if let Some(oldest_key) = self
                .entries
                .iter()
                .min_by_key(|(_, v)| v.created_at)
                .map(|(k, _)| k.clone())
            {
                self.entries.remove(&oldest_key);
            }
        }
        self.entries.insert(key, entry)
    }

    pub fn take(&mut self, key: &WarmTabKey) -> Option<WarmTabEntry> {
        self.take_at(key, Instant::now())
    }

    pub fn take_at(&mut self, key: &WarmTabKey, now: Instant) -> Option<WarmTabEntry> {
        let entry = self.entries.remove(key)?;
        if entry.is_expired(now, self.ttl) {
            None
        } else {
            Some(entry)
        }
    }

    pub fn evict_expired(&mut self) -> Vec<WarmTabEntry> {
        self.evict_expired_at(Instant::now())
    }

    pub fn evict_expired_at(&mut self, now: Instant) -> Vec<WarmTabEntry> {
        let expired_keys: Vec<WarmTabKey> = self
            .entries
            .iter()
            .filter(|(_, v)| v.is_expired(now, self.ttl))
            .map(|(k, _)| k.clone())
            .collect();
        let mut evicted = Vec::with_capacity(expired_keys.len());
        for k in expired_keys {
            if let Some(v) = self.entries.remove(&k) {
                evicted.push(v);
            }
        }
        evicted
    }

    pub fn len(&self) -> usize {
        self.entries.len()
    }

    pub fn is_empty(&self) -> bool {
        self.entries.is_empty()
    }
}

/// Multi-lane concurrency coordinator, launch stagger, idle reaper, and warm-tab pool.
pub struct StealthDaemon {
    config: DaemonConfig,
    lanes: Arc<Semaphore>,
    last_launch: Mutex<Option<Instant>>,
    last_activity: Mutex<Instant>,
    warm_tabs: Mutex<WarmTabPool>,
}

pub struct LaneGuard {
    _permit: OwnedSemaphorePermit,
}

impl StealthDaemon {
    pub fn new(config: DaemonConfig) -> Self {
        let max_lanes = config.max_lanes.max(1);
        let pool = WarmTabPool::new(config.warm_tab_ttl, config.max_warm_tabs);
        Self {
            config,
            lanes: Arc::new(Semaphore::new(max_lanes)),
            last_launch: Mutex::new(None),
            last_activity: Mutex::new(Instant::now()),
            warm_tabs: Mutex::new(pool),
        }
    }

    pub fn config(&self) -> &DaemonConfig {
        &self.config
    }

    pub fn available_lanes(&self) -> usize {
        self.lanes.available_permits()
    }

    /// Acquire a concurrency lane and enforce launch stagger spacing.
    pub async fn acquire_lane(&self) -> Result<LaneGuard, String> {
        let permit = Arc::clone(&self.lanes)
            .acquire_owned()
            .await
            .map_err(|_| "StealthDaemon semaphore closed".to_owned())?;

        // Enforce launch stagger between consecutive acquisitions
        let wait = {
            let mut last = self.last_launch.lock().await;
            let now = Instant::now();
            let sleep_dur = match *last {
                Some(prev) => self
                    .config
                    .launch_stagger
                    .checked_sub(now.saturating_duration_since(prev))
                    .unwrap_or(Duration::ZERO),
                None => Duration::ZERO,
            };
            *last = Some(now + sleep_dur);
            sleep_dur
        };
        if !wait.is_zero() {
            tokio::time::sleep(wait).await;
        }
        self.record_activity().await;
        Ok(LaneGuard { _permit: permit })
    }

    pub async fn record_activity(&self) {
        *self.last_activity.lock().await = Instant::now();
    }

    pub async fn is_idle_expired(&self) -> bool {
        let active_lanes = self.config.max_lanes.saturating_sub(self.lanes.available_permits());
        if active_lanes > 0 {
            return false;
        }
        let last = *self.last_activity.lock().await;
        last.elapsed() >= self.config.idle_timeout
    }

    pub async fn stash_warm_tab(&self, key: WarmTabKey, entry: WarmTabEntry) -> Option<WarmTabEntry> {
        self.record_activity().await;
        self.warm_tabs.lock().await.put(key, entry)
    }

    pub async fn take_warm_tab(&self, key: &WarmTabKey) -> Option<WarmTabEntry> {
        self.record_activity().await;
        self.warm_tabs.lock().await.take(key)
    }

    pub async fn reap_expired_tabs(&self) -> Vec<WarmTabEntry> {
        self.warm_tabs.lock().await.evict_expired()
    }

    pub async fn warm_tab_count(&self) -> usize {
        self.warm_tabs.lock().await.len()
    }
}
