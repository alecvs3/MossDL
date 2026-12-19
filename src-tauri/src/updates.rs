//! In-app updates, when a release was built for them.
//!
//! The update signing key's public half and the feed URL are baked in at
//! release time (MOSSDL_UPDATER_PUBKEY, MOSSDL_UPDATE_URL; see
//! scripts/release.ps1). A build without them reports "not configured"
//! rather than checking an unsigned or missing feed.

use serde_json::{json, Value};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::Arc;
use std::time::{Duration, Instant};
use tauri::Emitter;
use tauri_plugin_updater::{Updater, UpdaterExt};

const PUBKEY: Option<&str> = option_env!("MOSSDL_UPDATER_PUBKEY");
const FEED: Option<&str> = option_env!("MOSSDL_UPDATE_URL");
const UPDATE_PROGRESS_EVENT: &str = "mossdl://update-progress";
const PROGRESS_EMIT_INTERVAL: Duration = Duration::from_millis(60);

fn updater(app: &tauri::AppHandle) -> Result<Option<Updater>, String> {
    let (Some(pubkey), Some(feed)) = (PUBKEY, FEED) else {
        return Ok(None);
    };
    let feed = feed.parse().map_err(|e| format!("update feed URL: {e}"))?;
    let updater = app
        .updater_builder()
        .pubkey(pubkey)
        .header("User-Agent", format!("MossDL/{}", env!("CARGO_PKG_VERSION")))
        .and_then(|builder| builder.endpoints(vec![feed]))
        .and_then(|builder| builder.build())
        .map_err(|e| e.to_string())?;
    Ok(Some(updater))
}

#[tauri::command]
pub async fn update_check(app: tauri::AppHandle) -> Result<Value, String> {
    let Some(updater) = updater(&app)? else {
        return Ok(json!({ "configured": false }));
    };
    Ok(match updater.check().await.map_err(|e| e.to_string())? {
        Some(update) => json!({
            "configured": true, "available": true, "version": update.version,
            "current": update.current_version, "notes": update.body,
        }),
        None => json!({ "configured": true, "available": false }),
    })
}

/// Downloads, verifies against the baked-in key, and installs. On Windows the
/// installer takes over and the app exits.
#[tauri::command]
pub async fn update_install(app: tauri::AppHandle) -> Result<(), String> {
    let updater = updater(&app)?.ok_or("updates are not configured in this build")?;
    let update = updater.check().await.map_err(|e| e.to_string())?.ok_or("already up to date")?;

    let downloaded_bytes = Arc::new(AtomicU64::new(0));
    let total_bytes = Arc::new(AtomicU64::new(0));

    let dl_counter = Arc::clone(&downloaded_bytes);
    let dl_total = Arc::clone(&total_bytes);
    let dl_app = app.clone();
    let mut last_emit: Option<Instant> = None;

    let fin_counter = Arc::clone(&downloaded_bytes);
    let fin_total = Arc::clone(&total_bytes);
    let fin_app = app.clone();

    update
        .download_and_install(
            move |chunk_len, content_length| {
                let downloaded =
                    dl_counter.fetch_add(chunk_len as u64, Ordering::Relaxed) + chunk_len as u64;
                if let Some(total) = content_length {
                    dl_total.store(total, Ordering::Relaxed);
                }
                let now = Instant::now();
                let finished = content_length.is_some_and(|total| downloaded >= total);
                let should_emit = finished
                    || last_emit
                        .map(|prev| now.duration_since(prev) >= PROGRESS_EMIT_INTERVAL)
                        .unwrap_or(true);
                if should_emit {
                    last_emit = Some(now);
                    let percent = content_length
                        .filter(|&total| total > 0)
                        .map(|total| ((downloaded as f64 / total as f64) * 100.0).min(100.0));
                    let _ = dl_app.emit(
                        UPDATE_PROGRESS_EVENT,
                        json!({
                            "phase": "downloading",
                            "downloadedBytes": downloaded,
                            "totalBytes": content_length,
                            "percent": percent,
                        }),
                    );
                }
            },
            move || {
                let downloaded = fin_counter.load(Ordering::Relaxed);
                let total = fin_total.load(Ordering::Relaxed);
                let total_opt = (total > 0).then_some(total);
                let _ = fin_app.emit(
                    UPDATE_PROGRESS_EVENT,
                    json!({
                        "phase": "installing",
                        "downloadedBytes": downloaded,
                        "totalBytes": total_opt,
                        "percent": 100.0,
                    }),
                );
            },
        )
        .await
        .map_err(|e| e.to_string())?;
    #[cfg(not(windows))]
    app.restart();
    #[allow(unreachable_code)]
    Ok(())
}
