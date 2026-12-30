//! Keeps the computer from going to sleep while files download.

use std::sync::mpsc::{self, Sender};
use std::sync::Mutex;

/// Keeps the system awake (allowing display dimming) while downloads are active
/// using a dedicated holder thread that owns `SetThreadExecutionState`.
#[derive(Default)]
pub struct KeepAwakeController {
    holder: Mutex<Option<Sender<()>>>,
}

impl KeepAwakeController {
    pub fn set_active(&self, active: bool) -> bool {
        let Ok(mut guard) = self.holder.lock() else {
            return false;
        };
        match (active, guard.is_some()) {
            (true, false) => {
                let (tx, rx) = mpsc::channel::<()>();
                let spawned = std::thread::Builder::new()
                    .name("mossdl-keep-awake".into())
                    .spawn(move || {
                        #[cfg(windows)]
                        {
                            use windows_sys::Win32::System::Power::{
                                SetThreadExecutionState, ES_CONTINUOUS, ES_SYSTEM_REQUIRED,
                            };
                            unsafe {
                                SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED);
                            }
                            let _ = rx.recv();
                            unsafe {
                                SetThreadExecutionState(ES_CONTINUOUS);
                            }
                        }
                        #[cfg(not(windows))]
                        {
                            let _ = rx.recv();
                        }
                    });
                if spawned.is_ok() {
                    *guard = Some(tx);
                }
            }
            (false, true) => {
                *guard = None;
            }
            _ => {}
        }
        guard.is_some()
    }

    pub fn is_active(&self) -> bool {
        self.holder.lock().map(|g| g.is_some()).unwrap_or(false)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn keep_awake_controller_toggles_cleanly() {
        let ctrl = KeepAwakeController::default();
        assert!(!ctrl.is_active());
        assert!(ctrl.set_active(true));
        assert!(ctrl.is_active());
        assert!(!ctrl.set_active(false));
        assert!(!ctrl.is_active());
    }
}
