//! Session-owned connection leases and snapshots of the pure allocator.
use super::planner::{self, Demand, Mode};
use std::collections::{BTreeMap, HashMap};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};
use tokio::sync::Notify;

pub const GLOBAL_LIMIT: usize = 16;
pub const ORIGIN_LIMIT: usize = 8;

#[derive(Default)]
pub struct Budget {
    state: Mutex<State>,
    changed: Notify,
}

#[derive(Default)]
struct State {
    next_id: u64,
    jobs: BTreeMap<u64, Job>,
    cooldowns: HashMap<Scope, Instant>,
}

#[derive(Clone, PartialEq, Eq, Hash)]
pub struct Scope {
    origin: String,
    route: Option<String>,
    proxy: Option<String>,
}

impl Scope {
    pub fn new(url: &reqwest::Url, route: Option<String>, proxy: Option<String>) -> Self {
        Self {
            origin: url.origin().ascii_serialization(),
            route,
            proxy,
        }
    }
}

struct Job {
    scope: Scope,
    global_limit: usize,
    origin_limit: usize,
    demand: Demand,
    mode: Mode,
    live: usize,
}

pub struct Admission {
    budget: Arc<Budget>,
    id: u64,
}

pub struct Lease {
    budget: Arc<Budget>,
    id: u64,
}

impl Drop for Lease {
    fn drop(&mut self) {
        if let Some(job) = self.budget.state.lock().unwrap().jobs.get_mut(&self.id) {
            job.live -= 1;
        }
        self.budget.changed.notify_waiters();
    }
}

impl Drop for Admission {
    fn drop(&mut self) {
        self.budget.state.lock().unwrap().jobs.remove(&self.id);
        self.budget.changed.notify_waiters();
    }
}

impl Budget {
    pub fn register(
        self: &Arc<Self>,
        scope: Scope,
        mode: Mode,
        global_limit: usize,
        origin_limit: usize,
        priority: u8,
    ) -> Admission {
        let mut state = self.state.lock().unwrap();
        let id = state.next_id;
        state.next_id += 1;
        state
            .cooldowns
            .retain(|_, deadline| *deadline > Instant::now());
        state.jobs.insert(
            id,
            Job {
                scope,
                mode,
                global_limit: global_limit.clamp(1, GLOBAL_LIMIT),
                origin_limit: origin_limit.clamp(1, ORIGIN_LIMIT),
                live: 0,
                demand: Demand {
                    remaining: 0,
                    priority,
                    ceiling: 1,
                    flow_rate: 1.0,
                    shared_rate: None,
                    scope: 0,
                },
            },
        );
        self.changed.notify_waiters();
        Admission {
            budget: self.clone(),
            id,
        }
    }
}

fn snapshot(state: &State, id: u64) -> (planner::Snapshot, usize) {
    let current = &state.jobs[&id];
    let mut scopes = HashMap::new();
    let mut caps = Vec::new();
    let mut demands = Vec::new();
    let mut global = GLOBAL_LIMIT;
    let mut index = 0;
    let now = Instant::now();
    for (&key, job) in state
        .jobs
        .iter()
        .filter(|(_, job)| job.mode == current.mode)
    {
        let new_index = scopes.len();
        let scope = *scopes.entry(&job.scope).or_insert_with(|| {
            caps.push(ORIGIN_LIMIT);
            new_index
        });
        caps[scope] = caps[scope].min(job.origin_limit);
        global = global.min(job.global_limit);
        if key == id {
            index = demands.len();
        }
        let mut demand = job.demand;
        demand.scope = scope;
        if state
            .cooldowns
            .get(&job.scope)
            .is_some_and(|deadline| *deadline > now)
        {
            demand.ceiling = 1;
        }
        demands.push(demand);
    }
    (
        planner::Snapshot {
            version: 1,
            demands,
            budget: global,
            scope_caps: caps,
        },
        index,
    )
}

fn target(snapshot: &planner::Snapshot, index: usize) -> usize {
    planner::allocate(&snapshot.demands, snapshot.budget, &snapshot.scope_caps)[index]
}

impl Admission {
    pub fn observe(
        &self,
        remaining: u64,
        ceiling: usize,
        flow_rate: f64,
        shared_rate: Option<f64>,
    ) -> (usize, planner::Snapshot, usize) {
        let mut state = self.budget.state.lock().unwrap();
        let demand = &mut state.jobs.get_mut(&self.id).unwrap().demand;
        *demand = Demand {
            remaining,
            ceiling,
            flow_rate,
            shared_rate,
            ..*demand
        };
        let (snapshot, index) = snapshot(&state, self.id);
        (target(&snapshot, index), snapshot, index)
    }

    pub fn has_peer(&self) -> bool {
        let state = self.budget.state.lock().unwrap();
        let current = &state.jobs[&self.id];
        state.jobs.iter().any(|(&id, job)| {
            id != self.id && job.mode == current.mode && job.scope == current.scope
        })
    }

    pub fn refusal(&self, cooldown: Duration) {
        let mut state = self.budget.state.lock().unwrap();
        let scope = state.jobs[&self.id].scope.clone();
        let until = Instant::now() + cooldown;
        state
            .cooldowns
            .entry(scope)
            .and_modify(|old| *old = (*old).max(until))
            .or_insert(until);
    }

    pub fn try_lease(&self, primary: bool) -> Option<Lease> {
        let mut state = self.budget.state.lock().unwrap();
        let job = &state.jobs[&self.id];
        let jobs = state.jobs.values().filter(|other| other.mode == job.mode);
        let same_scope = jobs.clone().filter(|other| other.scope == job.scope);
        let global_cap = jobs.clone().map(|other| other.global_limit).min()?;
        let scope_cap = same_scope.clone().map(|other| other.origin_limit).min()?;
        let global_live = jobs.map(|other| other.live).sum::<usize>();
        let scope_live = same_scope.map(|other| other.live).sum::<usize>();
        let allowed = if primary {
            job.live == 0
                && !state.jobs.range(..self.id).any(|(_, older)| {
                    older.mode == job.mode && older.scope == job.scope && older.live == 0
                })
        } else {
            let (snapshot, index) = snapshot(&state, self.id);
            job.live < target(&snapshot, index)
        };
        if !allowed || global_live >= global_cap || scope_live >= scope_cap {
            return None;
        }
        state.jobs.get_mut(&self.id).unwrap().live += 1;
        Some(Lease {
            budget: self.budget.clone(),
            id: self.id,
        })
    }

    pub async fn primary(&self) -> Lease {
        loop {
            let changed = self.budget.changed.notified();
            if let Some(lease) = self.try_lease(true) {
                return lease;
            }
            changed.await;
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn primary_and_extra_permits_share_a_budget_and_release_on_drop() {
        let budget = Arc::new(Budget::default());
        let scope = Scope::new(&"https://test.invalid/".parse().unwrap(), None, None);
        let a = budget.register(scope.clone(), Mode::Adaptive, 3, 2, 0);
        let base = a.try_lease(true).unwrap();
        assert_eq!(a.observe(1024, 4, 1.0, Some(10.0)).0, 2);
        let extra = a.try_lease(false).unwrap();
        let b = budget.register(scope, Mode::Adaptive, 3, 2, 0);
        assert!(b.try_lease(true).is_none());
        assert_eq!(a.observe(1024, 4, 1.0, Some(10.0)).0, 1);
        drop(extra);
        let _b = b.try_lease(true).unwrap();
        assert!(a.try_lease(false).is_none());
        drop(base);
    }
}
