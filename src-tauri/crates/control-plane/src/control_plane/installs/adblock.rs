//! The filter lists that uBlock Origin uses. The engine compiles them when it needs them.

use super::log;
use crate::archive::ranges::{Way, Web};
use crate::control_plane::browser_status::ADBLOCK_FULL_LISTS;
use crate::control_plane::dev_log::DevLogSink;
use crate::control_plane::router::{RouteDecision, RustControlPlane};
use crate::control_plane::store::RustTaskStore;
use crate::control_plane::vpn::api::place;
use serde_json::{json, Map, Value};
use std::path::Path;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use std::time::Duration;

const REFRESH_AFTER: Duration = Duration::from_secs(7 * 24 * 3600);
const MOST: usize = 16 << 20;
const AGENT: &str = "MossDL/0.1 (filter list update; +https://github.com/alecvs3/MossDL)";

fn address(name: &str) -> &'static str {
    match name {
        "easylist" => "https://easylist.to/easylist/easylist.txt",
        "easyprivacy" => "https://easylist.to/easylist/easyprivacy.txt",
        "ublock-filters" => "https://ublockorigin.github.io/uAssets/filters/filters.txt",
        "ublock-badware" => "https://ublockorigin.github.io/uAssets/filters/badware.txt",
        _ => "https://pgl.yoyo.org/adservers/serverlist.php?hostformat=adblockplus&showintro=0&mimetype=plaintext",
    }
}

pub(crate) fn changed(patch: &Value) -> bool {
    patch["network"].as_object().is_some_and(|network| network.keys().any(|key| key.starts_with("adblock")))
}

fn stale(folder: &Path) -> bool {
    ADBLOCK_FULL_LISTS.iter().any(|name| {
        let changed = std::fs::metadata(folder.join(format!("{name}.txt"))).and_then(|m| m.modified());
        changed.map_or(true, |at| at.elapsed().is_ok_and(|age| age > REFRESH_AFTER))
    })
}

fn one(web: &Web, folder: &Path, name: &str) -> Result<usize, String> {
    let (status, data, _) = web.ask_long(|client| client.get(place(address(name))).header("User-Agent", AGENT), Duration::from_secs(30), MOST)?;
    if status >= 400 {
        return Err(format!("HTTP Error {status}"));
    }
    if !data.contains(&b'\n') {
        return Err(format!("{} bytes does not look like a filter list", data.len()));
    }
    let temp = folder.join(format!("{name}.part"));
    std::fs::write(&temp, &data).and_then(|()| std::fs::rename(&temp, folder.join(format!("{name}.txt")))).map_err(|e| e.to_string())?;
    Ok(data.len())
}

/// Every list; the old copy of one that fails stays.
fn update(way: Way, folder: &Path, dev_log: &DevLogSink) -> Result<Value, String> {
    std::fs::create_dir_all(folder).map_err(|e| e.to_string())?;
    let (web, mut results) = (Web::new(way)?, Map::new());
    for name in ADBLOCK_FULL_LISTS {
        results.insert((*name).to_owned(), match one(&web, folder, name) {
            Ok(bytes) => json!({ "ok": true, "bytes": bytes }),
            Err(why) => {
                log(dev_log, "WARN", &format!("[ADBLOCK_LIST_FAILED] {name}: {why}"), json!({ "url": address(name) }));
                json!({ "ok": false, "error": why })
            }
        });
    }
    let results = Value::Object(results);
    log(dev_log, "INFO", "[ADBLOCK_LISTS_UPDATED]", results.clone());
    Ok(results)
}

struct Busy(Arc<AtomicBool>);

impl Drop for Busy {
    fn drop(&mut self) {
        self.0.store(false, Ordering::Release);
    }
}

impl RustControlPlane {
    /// While the engine runs it holds the compiled lists, so it updates them itself.
    pub(in crate::control_plane) fn update_filter_lists(&self, store: &RustTaskStore) -> Result<RouteDecision, String> {
        let way = match self.direct.way_for(store, None)? {
            Ok(way) => way,
            Err(reason) => return Ok(RouteDecision::ForwardToPython { reason }),
        };
        let Some(_busy) = self.filter_lists_free() else { return Ok(RouteDecision::Handled(json!({ "updating": true }))) };
        update(way, &self.data_dir().join("adblock"), &self.dev_log()).map(RouteDecision::Handled)
    }

    fn filter_lists_free(&self) -> Option<Busy> {
        let lists = Arc::clone(&self.installs.lists);
        (!lists.swap(true, Ordering::AcqRel)).then(|| Busy(lists))
    }

    /// After the switches for it changed: fetch in the background what is missing or a week old.
    pub(in crate::control_plane) fn refresh_filter_lists(&self, store: &RustTaskStore) -> Result<(), String> {
        let network = store.get_settings()?["network"].take();
        let folder = self.data_dir().join("adblock");
        if network["adblock"] == false || network["adblockFullLists"] == false || !stale(&folder) {
            return Ok(());
        }
        let dev_log = self.dev_log();
        let way = match self.direct.way_for(store, None)? {
            Ok(way) => way,
            Err(reason) => {
                log(&dev_log, "INFO", "[ADBLOCK_LISTS_WAIT] The Python engine updates them at its next start", json!({ "reason": reason }));
                return Ok(());
            }
        };
        let Some(busy) = self.filter_lists_free() else { return Ok(()) };
        std::thread::spawn(move || {
            let _busy = busy;
            if let Err(why) = update(way, &folder, &dev_log) {
                log(&dev_log, "WARN", &format!("[ADBLOCK_LIST_FAILED] {why}"), Value::Null);
            }
        });
        Ok(())
    }
}
