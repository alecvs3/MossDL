//! Shared schema-v8 `host_concurrency_profiles` bridge (`ORCH-G7`).
//!
//! Both Rust (`mossdl-control-plane`) and Python (`engine/db.py` / `concurrency_auditor.py`)
//! read and write the existing `host_concurrency_profiles` table so host 429/backoff
//! cooldowns and learned concurrency ceilings are shared across processes and restarts
//! without bumping the SQLite schema version.

use crate::control_plane::store::RustTaskStore;
use rusqlite::{params, OptionalExtension};
use serde::{Deserialize, Serialize};
use std::time::{SystemTime, UNIX_EPOCH};

const MAX_REJECTION_REASONS: usize = 16;

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct HostConcurrencyProfile {
    pub host: String,
    pub verified_ceiling: i64,
    pub denied_at_ceiling: Option<i64>,
    pub cooldown_until: f64,
    pub last_probe_at: f64,
    pub rejection_reasons: Vec<String>,
    pub updated_at: f64,
}

fn now_secs() -> f64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_secs_f64()
}

pub fn normalize_host(host: &str) -> String {
    host.trim().to_ascii_lowercase()
}

pub fn is_loopback_host(host: &str) -> bool {
    matches!(
        normalize_host(host).as_str(),
        "localhost" | "127.0.0.1" | "::1" | "[::1]" | "0.0.0.0"
    )
}

impl RustTaskStore {
    /// Insert or update a host profile in the schema-v8 `host_concurrency_profiles` table.
    pub fn upsert_host_concurrency_profile(
        &self,
        profile: &HostConcurrencyProfile,
    ) -> Result<(), String> {
        let host = normalize_host(&profile.host);
        if host.is_empty() {
            return Err("host cannot be empty".into());
        }
        let reasons: Vec<String> = profile
            .rejection_reasons
            .iter()
            .rev()
            .take(MAX_REJECTION_REASONS)
            .cloned()
            .collect::<Vec<_>>()
            .into_iter()
            .rev()
            .collect();
        let reasons_json = serde_json::to_string(&reasons).unwrap_or_else(|_| "[]".into());
        let updated = if profile.updated_at > 0.0 {
            profile.updated_at
        } else {
            now_secs()
        };
        self.with_conn(|conn| {
            conn.execute(
                "INSERT INTO host_concurrency_profiles (
                    host, verified_ceiling, denied_at_ceiling, cooldown_until,
                    last_probe_at, rejection_reasons_json, updated_at
                 ) VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7)
                 ON CONFLICT(host) DO UPDATE SET
                    verified_ceiling = excluded.verified_ceiling,
                    denied_at_ceiling = excluded.denied_at_ceiling,
                    cooldown_until = excluded.cooldown_until,
                    last_probe_at = excluded.last_probe_at,
                    rejection_reasons_json = excluded.rejection_reasons_json,
                    updated_at = excluded.updated_at",
                params![
                    host,
                    profile.verified_ceiling.max(1),
                    profile.denied_at_ceiling,
                    profile.cooldown_until.max(0.0),
                    profile.last_probe_at.max(0.0),
                    reasons_json,
                    updated
                ],
            )
            .map(drop)
            .map_err(|e| e.to_string())
        })
    }

    /// Read a host's persisted concurrency/cooldown profile from `host_concurrency_profiles`.
    pub fn get_host_concurrency_profile(
        &self,
        host: &str,
    ) -> Result<Option<HostConcurrencyProfile>, String> {
        let clean = normalize_host(host);
        if clean.is_empty() {
            return Ok(None);
        }
        self.with_conn(|conn| {
            conn.query_row(
                "SELECT host, verified_ceiling, denied_at_ceiling, cooldown_until,
                        last_probe_at, rejection_reasons_json, updated_at
                 FROM host_concurrency_profiles WHERE host = ?1",
                params![clean],
                |row| {
                    let reasons_raw: String = row.get(5)?;
                    let rejection_reasons =
                        serde_json::from_str::<Vec<String>>(&reasons_raw).unwrap_or_default();
                    Ok(HostConcurrencyProfile {
                        host: row.get(0)?,
                        verified_ceiling: row.get(1)?,
                        denied_at_ceiling: row.get(2)?,
                        cooldown_until: row.get(3)?,
                        last_probe_at: row.get(4)?,
                        rejection_reasons,
                        updated_at: row.get(6)?,
                    })
                },
            )
            .optional()
            .map_err(|e| e.to_string())
        })
    }

    /// List all persisted host concurrency profiles ordered by most recent update.
    pub fn list_host_concurrency_profiles(&self) -> Result<Vec<HostConcurrencyProfile>, String> {
        self.with_conn(|conn| {
            let mut stmt = conn
                .prepare(
                    "SELECT host, verified_ceiling, denied_at_ceiling, cooldown_until,
                            last_probe_at, rejection_reasons_json, updated_at
                     FROM host_concurrency_profiles ORDER BY updated_at DESC",
                )
                .map_err(|e| e.to_string())?;
            let rows = stmt
                .query_map([], |row| {
                    let reasons_raw: String = row.get(5)?;
                    let rejection_reasons =
                        serde_json::from_str::<Vec<String>>(&reasons_raw).unwrap_or_default();
                    Ok(HostConcurrencyProfile {
                        host: row.get(0)?,
                        verified_ceiling: row.get(1)?,
                        denied_at_ceiling: row.get(2)?,
                        cooldown_until: row.get(3)?,
                        last_probe_at: row.get(4)?,
                        rejection_reasons,
                        updated_at: row.get(6)?,
                    })
                })
                .map_err(|e| e.to_string())?;
            let mut out = Vec::new();
            for row in rows {
                out.push(row.map_err(|e| e.to_string())?);
            }
            Ok(out)
        })
    }

    /// Record or extend an active host cooldown in `host_concurrency_profiles` so both
    /// Rust and Python immediately observe it. Never reduces an already longer cooldown.
    pub fn record_host_cooldown(
        &self,
        host: &str,
        cooldown_until: f64,
        reason: &str,
        denied_at_ceiling: Option<i64>,
    ) -> Result<HostConcurrencyProfile, String> {
        let clean = normalize_host(host);
        if clean.is_empty() {
            return Err("host cannot be empty".into());
        }
        let now = now_secs();
        let existing = self.get_host_concurrency_profile(&clean)?;
        let mut reasons = existing
            .as_ref()
            .map(|p| p.rejection_reasons.clone())
            .unwrap_or_default();
        if !reason.trim().is_empty() {
            reasons.push(reason.trim().to_string());
            if reasons.len() > MAX_REJECTION_REASONS {
                let drop_n = reasons.len() - MAX_REJECTION_REASONS;
                reasons.drain(..drop_n);
            }
        }
        let profile = HostConcurrencyProfile {
            host: clean,
            verified_ceiling: existing
                .as_ref()
                .map(|p| p.verified_ceiling.max(1))
                .unwrap_or(1),
            denied_at_ceiling: denied_at_ceiling
                .or_else(|| existing.as_ref().and_then(|p| p.denied_at_ceiling)),
            cooldown_until: existing
                .as_ref()
                .map(|p| p.cooldown_until.max(cooldown_until))
                .unwrap_or(cooldown_until),
            last_probe_at: existing.as_ref().map(|p| p.last_probe_at).unwrap_or(now),
            rejection_reasons: reasons,
            updated_at: now,
        };
        self.upsert_host_concurrency_profile(&profile)?;
        Ok(profile)
    }

    /// Returns remaining cooldown seconds (> 0.0) if `host` is currently cooling down.
    /// Loopback hosts are always exempt.
    pub fn active_host_cooldown_remaining(
        &self,
        host: &str,
        now_epoch_secs: f64,
    ) -> Result<Option<f64>, String> {
        if is_loopback_host(host) {
            return Ok(None);
        }
        let Some(profile) = self.get_host_concurrency_profile(host)? else {
            return Ok(None);
        };
        let remaining = profile.cooldown_until - now_epoch_secs;
        if remaining > 0.0 {
            Ok(Some(remaining))
        } else {
            Ok(None)
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use rusqlite::Connection;
    use std::path::PathBuf;
    use std::sync::atomic::{AtomicU64, Ordering};

    const SCHEMA_SQL: &str = include_str!("../../../../../engine/schema.sql");
    static SEQ: AtomicU64 = AtomicU64::new(1);

    fn temp_store() -> (RustTaskStore, PathBuf) {
        let dir = std::env::temp_dir().join(format!(
            "mossdl-host-profiles-{}-{}",
            std::process::id(),
            SEQ.fetch_add(1, Ordering::Relaxed)
        ));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        let db = dir.join("downloads.sqlite3");
        let conn = Connection::open(&db).unwrap();
        conn.execute_batch(SCHEMA_SQL).unwrap();
        conn.pragma_update(None, "user_version", 8_i64).unwrap();
        drop(conn);
        let store = RustTaskStore::open(&db).unwrap();
        (store, dir)
    }

    #[test]
    fn host_profile_upsert_cooldown_and_loopback_exemption() {
        let (store, dir) = temp_store();
        let now = 1_750_000_000.0;
        let saved = store
            .record_host_cooldown("Example.COM", now + 45.0, "http_429", Some(4))
            .unwrap();
        assert_eq!(saved.host, "example.com");
        assert_eq!(saved.denied_at_ceiling, Some(4));
        assert_eq!(saved.rejection_reasons, vec!["http_429".to_string()]);

        // Shorter cooldown must not shorten an active longer cooldown.
        let merged = store
            .record_host_cooldown("example.com", now + 10.0, "http_503", None)
            .unwrap();
        assert!((merged.cooldown_until - (now + 45.0)).abs() < 1e-6);
        assert_eq!(merged.rejection_reasons, vec!["http_429", "http_503"]);

        let remain = store
            .active_host_cooldown_remaining("example.com", now + 15.0)
            .unwrap()
            .unwrap();
        assert!((remain - 30.0).abs() < 1e-6);
        assert!(store
            .active_host_cooldown_remaining("example.com", now + 50.0)
            .unwrap()
            .is_none());

        // Loopback hosts are exempt even if persisted.
        store
            .record_host_cooldown("127.0.0.1", now + 60.0, "test", None)
            .unwrap();
        assert!(store
            .active_host_cooldown_remaining("127.0.0.1", now)
            .unwrap()
            .is_none());

        drop(store);
        let _ = std::fs::remove_dir_all(&dir);
    }
}
