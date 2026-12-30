//! Collects copied links into the link list, only while the person has turned it on.

use super::store::RustTaskStore;
use super::{link_text, wave4_rpc};
use rusqlite::params;
use serde_json::{json, Value};
use std::sync::mpsc::{channel, RecvTimeoutError, Sender};
use std::sync::{Arc, Mutex};
use std::time::Duration;
use url::Url;

const INTERVAL: Duration = Duration::from_millis(800);
const SETTING: &str = "clipboard_watcher_enabled";

/// The watcher runs as long as this holds a sender.
#[derive(Default)]
pub struct ClipboardWatcher(Mutex<Option<Sender<()>>>);

impl ClipboardWatcher {
    pub fn running(&self) -> bool {
        self.0.lock().is_ok_and(|slot| slot.is_some())
    }

    /// Follow the saved choice; called when the database becomes ready.
    pub fn restore(&self, store: &Arc<RustTaskStore>) {
        if store.flag(SETTING).unwrap_or(false) {
            self.start(store);
        }
    }

    pub fn try_handle(&self, store: &Arc<RustTaskStore>, method: &str, params: &Value) -> Result<Option<Value>, String> {
        match method {
            "clipboard_get_status" => Ok(Some(json!({ "enabled": self.running(), "supported": cfg!(windows) }))),
            "clipboard_set_enabled" => {
                let enabled = params["enabled"] == true;
                store.set_setting(SETTING, &json!(enabled))?;
                if enabled { self.start(store) } else { self.stop() }
                Ok(Some(json!({ "enabled": enabled })))
            }
            _ => Ok(None),
        }
    }

    pub fn stop(&self) {
        self.0.lock().unwrap_or_else(|e| e.into_inner()).take();
    }

    fn start(&self, store: &Arc<RustTaskStore>) {
        let mut slot = self.0.lock().unwrap_or_else(|e| e.into_inner());
        if slot.is_some() {
            return;
        }
        let (keep, stopped) = channel::<()>();
        let store = Arc::downgrade(store);
        std::thread::spawn(move || {
            let (mut number, mut last) = (None, String::new());
            while stopped.recv_timeout(INTERVAL) == Err(RecvTimeoutError::Timeout) {
                let Some(store) = store.upgrade() else { return };
                let now = sequence();
                if number == Some(now) {
                    continue;
                }
                // Another program may hold the clipboard; then the next round tries again.
                let Ok(text) = read() else { continue };
                number = Some(now);
                if !text.is_empty() && text != last {
                    if let Err(err) = ingest(&store, &text) {
                        eprintln!("[CLIPBOARD_LINKS_NOT_SAVED] {err}");
                    }
                    last = text;
                }
            }
        });
        *slot = Some(keep);
    }
}

fn ingest(store: &RustTaskStore, text: &str) -> Result<usize, String> {
    let rows = wave4_rpc::save_links(store, &link_text::extract(text), "clipboard", Some("system clipboard"))?;
    store.with_conn(|c| {
        for row in &rows {
            let host = row["url"].as_str().and_then(|u| Url::parse(u).ok()).and_then(|u| u.host_str().map(String::from));
            c.execute(
                "INSERT INTO event_outbox (event_type, task_id, payload_json, created_at) VALUES ('LinkGrabberAdded', NULL, ?1, ?2)",
                params![json!({ "link_id": row["id"], "host": host }).to_string(), wave4_rpc::now_secs()],
            ).map_err(|e| e.to_string())?;
        }
        Ok(())
    })?;
    Ok(rows.len())
}

/// Changes with every copy, and can be asked without opening the clipboard.
#[cfg(windows)]
fn sequence() -> u32 {
    // SAFETY: takes nothing and has no preconditions.
    unsafe { windows_sys::Win32::System::DataExchange::GetClipboardSequenceNumber() }
}

#[cfg(windows)]
fn read() -> Result<String, ()> {
    use windows_sys::Win32::System::DataExchange::{CloseClipboard, GetClipboardData, OpenClipboard};
    use windows_sys::Win32::System::Memory::{GlobalLock, GlobalSize, GlobalUnlock};
    const CF_UNICODETEXT: u32 = 13;
    // SAFETY: the data belongs to the clipboard and is copied while the clipboard is open and the memory locked;
    // reading stops at the size Windows gives.
    unsafe {
        if OpenClipboard(std::ptr::null_mut()) == 0 {
            return Err(());
        }
        let handle = GetClipboardData(CF_UNICODETEXT);
        let mut text = String::new();
        if !handle.is_null() {
            let start = GlobalLock(handle) as *const u16;
            if !start.is_null() {
                let all = std::slice::from_raw_parts(start, GlobalSize(handle) / 2);
                text = String::from_utf16_lossy(all.split(|c| *c == 0).next().unwrap_or(&[]));
                GlobalUnlock(handle);
            }
        }
        CloseClipboard();
        Ok(text)
    }
}

#[cfg(not(windows))]
fn sequence() -> u32 {
    0
}

#[cfg(not(windows))]
fn read() -> Result<String, ()> {
    Ok(String::new())
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Without reading the clipboard of whoever runs the tests.
    #[test]
    fn copied_links_are_listed_once_and_announced() {
        let dir = std::env::temp_dir().join(format!("mossdl_clip_{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        let store = Arc::new(RustTaskStore::open_or_bootstrap(&dir.join("downloads.sqlite3")).unwrap());
        assert_eq!(ingest(&store, "nothing here, setup.zip").unwrap(), 0);
        assert_eq!(ingest(&store, "example.com/a https://b.example.org/x").unwrap(), 2);
        assert_eq!(ingest(&store, "example.com/a").unwrap(), 1);
        let links = store.list_links().unwrap();
        assert_eq!(links.len(), 2);
        assert!(links.iter().all(|l| l["source"] == "clipboard" && l["state"] == "pending"));
        assert!(store.list_events_since(0, 10).unwrap().iter().any(|e| e["event_type"] == "LinkGrabberAdded"));
        let watcher = ClipboardWatcher::default();
        watcher.restore(&store);
        assert!(!watcher.running(), "off until it is turned on");
        drop(store);
        let _ = std::fs::remove_dir_all(&dir);
    }
}
