//! Calls about this computer and the saved downloads that need no engine. Python answers none of them while Rust
//! runs the app, so the watcher, the startup entry and the keychain have one owner.

use super::router::{RouteDecision, RustControlPlane};
use super::{accounts, autostart, captchas, debrid, duplicate_rows, route_rpc, secret_rpc, timeline, verify_file, vpn, wave4_rpc};
use serde_json::{json, Value};

const SECRETS: &[&str] = &[
    "secret_put", "secret_rotate", "secret_delete", "secret_validate", "archive_password_suggestions",
    "list_site_password_origins", "forget_site_password",
];

impl RustControlPlane {
    pub(super) fn try_handle_local(&self, method: &str, params: &Value, python_running: bool) -> Result<Option<RouteDecision>, String> {
        let known = SECRETS.contains(&method)
            || matches!(method, "task_timeline" | "duplicate_tasks" | "remove_duplicate_tasks" | "verify_download")
            || accounts::CALLS.contains(&method)
            || route_rpc::CALLS.contains(&method)
            || vpn::CALLS.contains(&method)
            || captchas::CALLS.contains(&method)
            || matches!(method, "debrid_unlock" | "switch_task_host" | "use_as_other_host")
            || method.starts_with("clipboard_")
            || matches!(method, "app_get_autostart" | "app_set_autostart");
        if !known {
            return Ok(None);
        }
        let Some(store) = self.store()? else { return Ok(None) };
        if route_rpc::CALLS.contains(&method) {
            return self.try_handle_route(&store, method, params, python_running).map(Some);
        }
        if vpn::CALLS.contains(&method) {
            return self.try_handle_vpn(&store, method, params, python_running).map(Some);
        }
        if captchas::CALLS.contains(&method) {
            return self.try_handle_captchas(&store, method, params, python_running).map(Some);
        }
        let forward = |reason| Ok(Some(RouteDecision::ForwardToPython { reason }));
        let handled = |value| Ok(Some(RouteDecision::Handled(value)));
        if SECRETS.contains(&method) {
            if !self.secrets.available() {
                return forward("keychain_needs_python");
            }
            if python_running && method == "secret_put" && params["name"] == "captcha-2captcha" {
                return forward("solver_key_is_held_by_the_engine");
            }
            return Ok(secret_rpc::try_handle(&store, &self.secrets, method, params)?.map(RouteDecision::Handled));
        }
        if accounts::CALLS.contains(&method) {
            if python_running {
                return forward("python_running");
            }
            return match accounts::handle(&store, &self.secrets, method, params) {
                Ok(answer) => handled(answer),
                Err(Ok(reason)) => forward(reason),
                Err(Err(why)) => Err(why),
            };
        }
        match method {
            "debrid_unlock" => {
                if !self.secrets.available() {
                    return forward("keychain_needs_python");
                }
                match self.direct.way_for(&store, None)? {
                    Ok(way) => handled(debrid::unlock(&store, &self.secrets, way, params)?),
                    Err(reason) => forward(reason),
                }
            }
            "use_as_other_host" if python_running => forward("engine_owns_running_downloads"),
            "use_as_other_host" => self.use_as_other_host(&store, params),
            "switch_task_host" => self.switch_task_host(&store, params, python_running),
            "task_timeline" => {
                let id = params["id"].as_str().ok_or("task id is required")?;
                handled(timeline::task_timeline(&store, id, wave4_rpc::now_secs())?)
            }
            "duplicate_tasks" => handled(json!({ "ids": duplicate_rows::copies(&store)? })),
            "remove_duplicate_tasks" if python_running => forward("engine_owns_running_downloads"),
            "remove_duplicate_tasks" => self.remove_duplicates(&store, params),
            "verify_download" if python_running => forward("engine_owns_running_downloads"),
            "verify_download" => match verify_file::verify_download(&store, params)? {
                Some(report) => handled(report),
                None => forward("unusual_checksum"),
            },
            _ => {
                if let Some(answer) = self.clipboard.try_handle(&store, method, params)? {
                    return handled(answer);
                }
                Ok(autostart::try_handle(&store, method, params)?.map(RouteDecision::Handled))
            }
        }
    }

    /// Remove the copies the person was asked about, as far as they still are copies. Finished files stay.
    fn remove_duplicates(&self, store: &super::store::RustTaskStore, params: &Value) -> Result<Option<RouteDecision>, String> {
        let shown: Vec<&str> = params["ids"].as_array().into_iter().flatten().filter_map(Value::as_str).collect();
        let mut ids: Vec<String> = duplicate_rows::copies(store)?.into_iter().filter(|id| shown.contains(&id.as_str())).collect();
        ids.sort();
        let tasks = store.list_tasks()?;
        let is_copy = |task: &&Value| task["id"].as_str().is_some_and(|id| ids.iter().any(|i| i == id));
        let in_use: std::collections::HashSet<String> = tasks.iter().filter(|t| !is_copy(t) && t["state"] != "completed")
            .flat_map(duplicate_rows::partial_files).collect();
        for task in tasks.iter().filter(is_copy) {
            // Two copies of one download can have the same partial file.
            let keep = duplicate_rows::partial_files(task).iter().any(|path| in_use.contains(path));
            let delete = json!({ "id": task["id"], "delete_files": false, "keep_partial_files": keep });
            if let RouteDecision::ForwardToPython { .. } = self.try_handle_native("delete_task", &delete, false)? {
                // The engine works out again what is left, so what is already gone does not matter.
                return Ok(Some(RouteDecision::ForwardToPython { reason: "active_task_mutation" }));
            }
        }
        Ok(Some(RouteDecision::Handled(json!({ "removed": ids }))))
    }
}

#[cfg(test)]
#[path = "local_rpc_tests.rs"]
mod tests;
