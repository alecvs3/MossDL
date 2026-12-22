//! A VPN app that disconnects leaves its downloads on the normal connection. Pause them instead.
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Condvar, Mutex};
use std::time::Duration;

pub(super) const REASON: &str = "The VPN disconnected. Reconnect it, then press Resume";
const EVERY: Duration = Duration::from_secs(1);

/// Check the VPN until the download is done. The flag becomes true when it was lost.
pub(super) fn start(
    done: Arc<(Mutex<bool>, Condvar)>,
    vpn_up: impl Fn() -> bool + Send + 'static,
    pause: impl Fn() -> Result<(), String> + Send + 'static,
) -> Arc<AtomicBool> {
    let lost = Arc::new(AtomicBool::new(false));
    let flag = Arc::clone(&lost);
    std::thread::spawn(move || {
        let (lock, finished) = &*done;
        loop {
            let guard = lock.lock().unwrap_or_else(|p| p.into_inner());
            let (guard, _) = finished
                .wait_timeout_while(guard, EVERY, |finished| !*finished)
                .unwrap_or_else(|p| p.into_inner());
            if *guard {
                return;
            }
            drop(guard);
            if !vpn_up() {
                flag.store(true, Ordering::Release);
                // Keep asking until the download has stopped.
                if let Err(e) = pause() {
                    eprintln!("[VPN_LOST] pause failed: {e}");
                }
            }
        }
    });
    lost
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::AtomicUsize;

    #[test]
    fn pauses_when_the_vpn_goes_and_ends_with_the_download() {
        let done = Arc::new((Mutex::new(false), Condvar::new()));
        let (checks, finish) = (AtomicUsize::new(0), Arc::clone(&done));
        let lost = start(
            Arc::clone(&done),
            move || checks.fetch_add(1, Ordering::Relaxed) == 0,
            move || {
                *finish.0.lock().unwrap() = true;
                finish.1.notify_all();
                Ok(())
            },
        );
        let guard = done.0.lock().unwrap();
        let (guard, _) = done.1.wait_timeout_while(guard, Duration::from_secs(10), |finished| !*finished).unwrap();
        assert!(*guard && lost.load(Ordering::Acquire));
    }
}
