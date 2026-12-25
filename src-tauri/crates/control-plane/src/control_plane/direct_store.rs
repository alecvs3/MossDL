use super::*;
use crate::control_plane::direct_url::DirectProbeMeta;
use crate::control_plane::failure_reason;

impl RustTaskStore {
    /// None when the link or the file may already be in the list: Python's duplicate check then decides.
    pub(crate) fn add_direct(
        &self,
        url: &str,
        dir: &Path,
        meta: &DirectProbeMeta,
        route_profile_id: &str,
    ) -> Result<Option<Value>, String> {
        let conn = self.conn.lock().map_err(|_| "store poisoned")?;
        let item = json!([{"provider":"generic","source_url":url,"display_name":meta.filename,
      "relative_path":meta.filename,"size":meta.size,"metadata":{"accept_ranges":meta.accept_ranges}}]);
        let stored_route: Option<&str> = if route_profile_id == "direct" { None } else { Some(route_profile_id) };
        let id:Option<String>=conn.query_row("INSERT INTO tasks
     (id,source_url,destination,display_name,provider,state,size,resolved_json,backend,route_profile_id,created_at,updated_at)
     SELECT lower(hex(randomblob(16))),?1,?2,?3,'generic','paused',?4,?5,'rust-direct',?6,?7,?7
     WHERE NOT EXISTS (SELECT 1 FROM tasks WHERE source_url=?1 OR destination=?2 COLLATE NOCASE
         AND (display_name=?3 COLLATE NOCASE OR json_extract(resolved_json,'$[0].relative_path')=?3 COLLATE NOCASE))
     RETURNING id",
     params![url,dir.to_string_lossy(),meta.filename,meta.size,item.to_string(),stored_route,now_secs()],|r|r.get(0)).optional().map_err(|e|e.to_string())?;
        let Some(id) = id else { return Ok(None) };
        self.tasks_rev.fetch_add(1, Ordering::Relaxed);
        conn.query_row("SELECT * FROM tasks WHERE id=?1", [id], row_to_task_public)
            .optional()
            .map_err(|e| e.to_string())
    }

    pub(crate) fn start_direct(&self, id: &str, revision: i64) -> Result<i64, String> {
        let conn = self.conn.lock().map_err(|_| "store poisoned")?;
        let attempt = conn.query_row(
            "UPDATE tasks SET state='downloading',error=NULL,paused_reason=NULL,
             started_at=?1,updated_at=?1,finished_at=NULL,attempt_count=attempt_count+1,revision=revision+1
             WHERE id=?2 AND revision=?3 AND backend='rust-direct' AND state IN ('paused','failed','canceled')
             RETURNING attempt_count",
            params![now_secs(), id, revision],
            |row| row.get(0),
        ).optional().map_err(|e| e.to_string())?.ok_or("task changed or already running")?;
        self.tasks_rev.fetch_add(1, Ordering::Relaxed);
        Ok(attempt)
    }

    /// Tell the UI that a chosen VPN is off and downloads go on without it. Once in ten minutes per route,
    /// also counting what the Python engine said.
    pub(crate) fn tell_vpn_off(&self, route_id: &str, vpn: &str) -> Result<(), String> {
        let conn = self.conn.lock().map_err(|_| "store poisoned")?;
        conn.execute(
            "INSERT INTO event_outbox (event_type, task_id, payload_json, created_at)
             SELECT 'VpnOffUsingDirect', NULL, ?1, ?2 WHERE NOT EXISTS (
                SELECT 1 FROM event_outbox WHERE event_type='VpnOffUsingDirect' AND created_at > ?2 - 600
                  AND json_extract(payload_json, '$.route_id') = ?3)",
            params![json!({ "route_id": route_id, "vpn": vpn }).to_string(), now_secs(), route_id],
        )
        .map(drop)
        .map_err(|e| e.to_string())
    }

    /// A start that was refused: the download waits, and says for what.
    pub(crate) fn hold_direct(&self, id: &str, reason: &str) -> Result<(), String> {
        let conn = self.conn.lock().map_err(|_| "store poisoned")?;
        conn.execute(
            "UPDATE tasks SET state='paused', paused_reason=?1, error=?1, revision=revision+1, updated_at=?2
             WHERE id=?3 AND backend='rust-direct' AND state IN ('paused','failed','canceled')",
            params![reason, now_secs(), id],
        )
        .map_err(|e| e.to_string())?;
        self.tasks_rev.fetch_add(1, Ordering::Relaxed);
        Ok(())
    }

    pub(crate) fn explain_pause(&self, id: &str, attempt: i64, reason: &str) -> Result<(), String> {
        let conn = self.conn.lock().map_err(|_| "store poisoned")?;
        conn.execute(
            "UPDATE tasks SET paused_reason=?1, error=?1, revision=revision+1, updated_at=?2
             WHERE id=?3 AND attempt_count=?4 AND state='paused'",
            params![reason, now_secs(), id, attempt],
        )
        .map_err(|e| e.to_string())?;
        self.tasks_rev.fetch_add(1, Ordering::Relaxed);
        Ok(())
    }

    pub(crate) fn update_direct(
        &self,
        id: &str,
        attempt: i64,
        state: &str,
        bytes: Option<u64>,
        total: Option<u64>,
        speed: f64,
        error: Option<&str>,
    ) -> Result<(), String> {
        let mut conn = self.conn.lock().map_err(|_| "store poisoned")?;
        let tx = conn.transaction().map_err(|e| e.to_string())?;
        let now = now_secs();
        let n=tx.execute("UPDATE tasks SET state=?1,completed_bytes=coalesce(?2,completed_bytes),
        size=coalesce(?3,size),speed_bytes_per_second=?4,error=?5,updated_at=?6,telemetry_updated_at=?6,
        finished_at=CASE WHEN ?1='completed' THEN ?6 END,
        revision=revision+(?1!='downloading') WHERE id=?7 AND attempt_count=?8 AND backend='rust-direct' AND state='downloading'",
        params![state,bytes,total,speed,error,now,id,attempt]).map_err(|e|e.to_string())?;
        if n != 1 {
            return Err("lost ownership of direct task".into());
        }
        if state == "failed" {
            let detail = serde_json::json!({ "failure_code": failure_reason::classify(error.unwrap_or("")) });
            tx.execute("UPDATE tasks SET stage_detail_json=?1 WHERE id=?2", params![detail.to_string(), id])
                .map_err(|e| e.to_string())?;
        }
        if state == "completed" {
            let record = tx
                .query_row("SELECT * FROM tasks WHERE id=?1", [id], row_to_task_public)
                .map_err(|e| e.to_string())?;
            tx.execute("INSERT OR REPLACE INTO download_history(task_id,finished_at,record_json) VALUES(?1,?2,?3)",
        params![id,now,record.to_string()]).map_err(|e|e.to_string())?;
        }
        tx.commit().map_err(|e| e.to_string())?;
        if state != "downloading" {
            self.clear_live_progress(id, attempt);
        }
        self.tasks_rev.fetch_add(1, Ordering::Relaxed);
        Ok(())
    }
}
