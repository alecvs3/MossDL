//! The list's side of downloads whose address is found at the start, and of what the engine does afterwards.
use super::*;
use crate::control_plane::direct_url::DirectProbeMeta;

/// A run of the native path, or one the scheduler holds. Every start has its own attempt number.
const OURS: &str = "id=?1 AND attempt_count=?2 AND (backend='rust-direct' OR lease_id LIKE 'rust:%')";

impl RustTaskStore {
    pub(crate) fn change(&self, sql: &str, values: &[&dyn rusqlite::ToSql]) -> Result<usize, String> {
        let conn = self.conn.lock().map_err(|_| "store poisoned")?;
        let changed = conn.execute(sql, values).map_err(|e| e.to_string())?;
        self.tasks_rev.fetch_add(1, Ordering::Relaxed);
        Ok(changed)
    }

    /// Show how far finding the address got. Ignored once the download has moved on or stopped.
    pub(crate) fn link_stage(&self, id: &str, attempt: i64, stage: &str, detail: &Value) -> Result<(), String> {
        self.change(
            &format!("UPDATE tasks SET state='resolving',stage=?3,stage_detail_json=?4,speed_bytes_per_second=0,updated_at=?5
                      WHERE {OURS} AND state IN ('resolving','downloading')"),
            &[&id, &attempt, &stage, &detail.to_string(), &now_secs()],
        ).map(drop)
    }

    /// The address was found again; name and size stay as they are.
    pub(crate) fn link_ready(&self, id: &str, attempt: i64) -> Result<(), String> {
        let changed = self.change(
            &format!("UPDATE tasks SET state='downloading',stage=NULL,stage_detail_json='{{}}',updated_at=?3
                      WHERE {OURS} AND state='resolving'"),
            &[&id, &attempt, &now_secs()],
        )?;
        if changed == 1 { Ok(()) } else { Err("lost ownership of direct task".into()) }
    }

    /// `false` when another download already writes a file of this name.
    pub(crate) fn link_found(&self, id: &str, attempt: i64, provider: &str, meta: &DirectProbeMeta) -> Result<bool, String> {
        let item = |url: &str| json!([{ "provider": provider, "source_url": url, "display_name": meta.filename,
            "relative_path": meta.filename, "size": meta.size, "metadata": { "accept_ranges": meta.accept_ranges } }]);
        let conn = self.conn.lock().map_err(|_| "store poisoned")?;
        let (url, taken): (String, bool) = conn.query_row(
            &format!("SELECT source_url, EXISTS (SELECT 1 FROM tasks o WHERE o.id<>t.id AND o.destination=t.destination COLLATE NOCASE
                        AND (o.display_name=?3 COLLATE NOCASE OR json_extract(o.resolved_json,'$[0].relative_path')=?3 COLLATE NOCASE))
                      FROM tasks t WHERE {OURS} AND state IN ('resolving','downloading')"),
            params![id, attempt, meta.filename],
            |r| Ok((r.get(0)?, r.get(1)?)),
        ).optional().map_err(|e| e.to_string())?.ok_or("lost ownership of direct task")?;
        if taken {
            return Ok(false);
        }
        conn.execute(
            "UPDATE tasks SET state='downloading',stage=NULL,stage_detail_json='{}',provider=?1,display_name=?2,
                 size=coalesce(?3,size),resolved_json=?4,updated_at=?5,revision=revision+1 WHERE id=?6",
            params![provider, meta.filename, meta.size, item(&url).to_string(), now_secs(), id],
        ).map_err(|e| e.to_string())?;
        self.tasks_rev.fetch_add(1, Ordering::Relaxed);
        Ok(true)
    }

    /// Leave the download to the Python engine, which looks up the page itself.
    pub(crate) fn release_to_engine(&self, id: &str, attempt: i64) -> Result<bool, String> {
        self.change(
            &format!("UPDATE tasks SET backend='rust',state='paused',stage=NULL,stage_detail_json='{{}}',resolved_json='[]',
                          error=NULL,paused_reason=NULL,speed_bytes_per_second=0,revision=revision+1,updated_at=?3
                      WHERE {OURS} AND state IN ('resolving','downloading','paused')"),
            &[&id, &attempt, &now_secs()],
        ).map(|changed| changed == 1)
    }

    /// The engine did not take it. It is native again, so Retry starts here once more.
    pub(crate) fn engine_refused(&self, id: &str, attempt: i64, why: &str) -> Result<(), String> {
        self.change(
            "UPDATE tasks SET backend='rust-direct',state='failed',error=?3,finished_at=?4,revision=revision+1,updated_at=?4
             WHERE id=?1 AND attempt_count=?2 AND backend='rust' AND state='paused'",
            &[&id, &attempt, &why, &now_secs()],
        ).map(drop)
    }

    /// Why the engine has to handle this plugin's pages: the user turned it off, the engine paused it
    /// after repeated faults, or there is an account to sign in with, which native plugins cannot do.
    pub(crate) fn plugin_needs_engine(&self, plugin_id: &str) -> Result<Option<&'static str>, String> {
        let conn = self.conn.lock().map_err(|_| "store poisoned")?;
        let (off, account): (bool, bool) = conn.query_row(
            "SELECT EXISTS (SELECT 1 FROM plugin_health WHERE plugin_id=?1 AND (enabled=0 OR quarantined=1)),
                    EXISTS (SELECT 1 FROM provider_accounts WHERE provider_id=?1 AND enabled=1)",
            [plugin_id], |r| Ok((r.get(0)?, r.get(1)?)),
        ).map_err(|e| e.to_string())?;
        Ok(if off { Some("plugin_turned_off") } else if account { Some("plugin_has_account") } else { None })
    }

    /// Whether this download, or else the settings, asks for unpacking.
    pub(crate) fn wants_unpack(&self, id: &str) -> Result<bool, String> {
        let own: Option<bool> = {
            let conn = self.conn.lock().map_err(|_| "store poisoned")?;
            conn.query_row("SELECT json_extract(browser_context_json,'$.auto_extract') FROM tasks WHERE id=?1", [id], |r| r.get(0))
                .optional().map_err(|e| e.to_string())?.flatten()
        };
        Ok(match own {
            Some(own) => own,
            None => self.get_settings()?["general"]["autoExtractArchives"] != false,
        })
    }

    /// Remembered until the engine has taken it over, so closing MossDL in between loses nothing.
    pub(crate) fn mark_unpack(&self, id: &str) -> Result<(), String> {
        self.change(
            "UPDATE tasks SET browser_context_json=json_set(coalesce(browser_context_json,'{}'),'$.unpack_pending',json('true')) WHERE id=?1",
            &[&id],
        ).map(drop)
    }

    /// Unpacked, or the user stopped it.
    pub(crate) fn clear_unpack(&self, id: &str) -> Result<(), String> {
        self.change(
            "UPDATE tasks SET browser_context_json=json_remove(browser_context_json,'$.unpack_pending')
             WHERE id=?1 AND json_valid(browser_context_json)",
            &[&id],
        ).map(drop)
    }

    /// `mark_unpack` for a file the orchestrator downloaded, with what the engine looks at before it unpacks:
    /// the file's name, which may have come from a page, and that its size is right. The page's address is
    /// stored, never the file's own. False when the download is gone or was started again.
    pub(crate) fn hand_unpack(&self, id: &str, file: &str, size_checked: bool) -> Result<bool, String> {
        self.change(
            "UPDATE tasks SET browser_context_json=json_set(coalesce(browser_context_json,'{}'),'$.unpack_pending',json('true')),
                 resolved_json=CASE WHEN coalesce(json_extract(resolved_json,'$[0].relative_path'),json_extract(resolved_json,'$[0].display_name'))=?2
                     THEN resolved_json
                     ELSE json_array(json_object('provider',provider,'source_url',source_url,'display_name',?2,'relative_path',?2,
                                                 'size',completed_bytes,'metadata',json('{}'))) END,
                 display_name=CASE WHEN coalesce(display_name,'')='' THEN ?2 ELSE display_name END,
                 integrity_state=CASE WHEN ?3 AND integrity_state!='verified' THEN 'size_verified' ELSE integrity_state END,
                 revision=revision+1
             WHERE id=?1 AND state='completed'",
            &[&id, &file, &size_checked],
        ).map(|changed| changed == 1)
    }

    pub(crate) fn forget_archive_job(&self, job_id: &str) -> Result<(), String> {
        self.change("DELETE FROM archive_jobs WHERE id=?1", &[&job_id]).map(drop)
    }

    /// The name the user gave a download before its file was complete; see `rename_file.rs`.
    pub(crate) fn chosen_name(&self, id: &str) -> Result<Option<String>, String> {
        let conn = self.conn.lock().map_err(|_| "store poisoned")?;
        let name = "SELECT json_extract(browser_context_json,'$.new_name') FROM tasks WHERE id=?1 AND json_valid(browser_context_json)";
        match conn.query_row(name, [id], |row| row.get(0)) {
            Err(rusqlite::Error::QueryReturnedNoRows) => Ok(None),
            name => name.map_err(|e| e.to_string()),
        }
    }

    pub(crate) fn pending_unpacks(&self) -> Result<Vec<String>, String> {
        let conn = self.conn.lock().map_err(|_| "store poisoned")?;
        let mut rows = conn.prepare(
            "SELECT id FROM tasks WHERE state='completed' AND json_extract(browser_context_json,'$.unpack_pending')",
        ).map_err(|e| e.to_string())?;
        let ids = rows.query_map([], |r| r.get(0)).map_err(|e| e.to_string())?;
        ids.collect::<Result<_, _>>().map_err(|e| e.to_string())
    }
}
