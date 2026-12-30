//! Gives memory back to Windows once nobody has seen the window for a while, as the current app does.

use std::time::{Duration, Instant};

use mossdl_platform_shell::memory::trim_working_set;

/// `TRIM_IDLE_DELAY` in `src-tauri/src/lib.rs`.
const AFTER: Duration = Duration::from_secs(30);

#[derive(Default)]
pub struct IdleMemory {
    hidden_since: Option<Instant>,
    given_back: bool,
}

impl IdleMemory {
    /// Whether it is time to give memory back: once for each time the window is hidden.
    fn due(&mut self, hidden: bool, now: Instant) -> bool {
        if !hidden {
            *self = Self::default();
            return false;
        }
        let since = *self.hidden_since.get_or_insert(now);
        !self.given_back && now.duration_since(since) >= AFTER && {
            self.given_back = true;
            true
        }
    }

    /// Called with every refresh, which goes on while the window is hidden.
    pub(crate) fn look(&mut self, hidden: bool) {
        if self.due(hidden, Instant::now()) {
            if let Err(error) = trim_working_set() {
                eprintln!("[mossdl-ui] [MEMORY] not given back: {error}");
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::{IdleMemory, AFTER};
    use std::time::Instant;

    #[test]
    fn memory_is_given_back_once_for_each_time_out_of_sight() {
        let start = Instant::now();
        let mut idle = IdleMemory::default();
        assert!(!idle.due(true, start) && !idle.due(true, start + AFTER / 2));
        assert!(idle.due(true, start + AFTER) && !idle.due(true, start + AFTER * 2));
        assert!(!idle.due(false, start + AFTER * 3) && !idle.due(true, start + AFTER * 4));
        assert!(idle.due(true, start + AFTER * 5));
    }
}
