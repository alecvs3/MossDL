use super::*;
use crate::control_plane::direct_url::DirectProbeMeta;

impl RustTaskStore {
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
     WHERE NOT EXISTS (SELECT 1 FROM tasks WHERE destination=?2 COLLATE NOCASE
         AND (display_name=?3 COLLATE NOCASE OR json_extract(resolved_json,'$[0].relative_path')=?3 COLLATE NOCASE))
     RETURNING id",
     params![url,dir.to_string_lossy(),meta.filename,meta.size,item.to_string(),stored_route,now_secs()],|r|r.get(0)).optional().map_err(|e|e.to_string())?;
        let Some(id) = id else { return Ok(None) };
        self.tasks_rev.fetch_add(1, Ordering::Relaxed);
        conn.query_row("SELECT * FROM tasks WHERE id=?1", [id], row_to_task_public)
            .optional()
            .map_err(|e| e.to_string())
    }

    pub(crate) fn start_direct(&self, id: &str, revision: i64) -> Result<(), String> {
        let conn = self.conn.lock().map_err(|_| "store poisoned")?;
        let n=conn.execute("UPDATE tasks SET state='downloading',error=NULL,paused_reason=NULL,
      started_at=?1,updated_at=?1,finished_at=NULL,attempt_count=attempt_count+1,revision=revision+1
      WHERE id=?2 AND revision=?3 AND backend='rust-direct' AND state IN ('paused','failed','canceled')",
     params![now_secs(),id,revision]).map_err(|e|e.to_string())?;
        if n != 1 {
            return Err("task changed or already running".into());
        }
        self.tasks_rev.fetch_add(1, Ordering::Relaxed);
        Ok(())
    }

    pub(crate) fn update_direct(
        &self,
        id: &str,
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
        revision=revision+(?1!='downloading') WHERE id=?7 AND backend='rust-direct' AND state='downloading'",
        params![state,bytes,total,speed,error,now,id]).map_err(|e|e.to_string())?;
        if n != 1 {
            return Err("lost ownership of direct task".into());
        }
        if state == "completed" {
            let record = tx
                .query_row("SELECT * FROM tasks WHERE id=?1", [id], row_to_task_public)
                .map_err(|e| e.to_string())?;
            tx.execute("INSERT OR REPLACE INTO download_history(task_id,finished_at,record_json) VALUES(?1,?2,?3)",
        params![id,now,record.to_string()]).map_err(|e|e.to_string())?;
        }
        tx.commit().map_err(|e| e.to_string())?;
        self.tasks_rev.fetch_add(1, Ordering::Relaxed);
        Ok(())
    }
}
