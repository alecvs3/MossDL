//! Captchas that an earlier engine left in the database. Nobody waits for their answers any more, so "Solve" starts
//! the download again: with its Rust plugin and the shared browser, or else in the engine.

use crate::control_plane::other_hosts::event;
use crate::control_plane::plugin_intake::{has_native_plugin, plugin_of};
use crate::control_plane::router::{RouteDecision, RustControlPlane};
use crate::control_plane::store::RustTaskStore;
use crate::control_plane::wave4_rpc::now_secs;
use crate::wave2::challenge_lifecycle::{self as lifecycle, ChallengeLifecycle};
use serde_json::{json, Value};

struct Challenge {
    row: Value,
    params: Value,
    life: ChallengeLifecycle,
}

fn parsed(row: &Value, column: &str) -> Value {
    row[column].as_str().and_then(|text| serde_json::from_str(text).ok()).unwrap_or_default()
}

impl Challenge {
    fn new(row: Value) -> Self {
        let mut params = parsed(&row, "params_json");
        if !params.is_object() {
            params = json!({});
        }
        let life = serde_json::from_value(params["lifecycle"].clone()).unwrap_or_else(|_| ChallengeLifecycle::new(now_secs()));
        Self { row, params, life }
    }

    fn get(store: &RustTaskStore, id: &str) -> Result<Option<Self>, String> {
        Ok(store.rows("SELECT * FROM captcha_challenges WHERE id=?1", id)?.pop().map(Self::new))
    }

    fn id(&self) -> &str {
        self.row["id"].as_str().unwrap_or_default()
    }

    /// Why a click must not act. It names the attempt it was meant for.
    fn refused(&self, generation: &Value) -> Option<&'static str> {
        lifecycle::command_outcome(Some(&self.life), generation.as_u64())
    }

    fn projection(&self) -> Value {
        json!({
            "challenge_id": self.row["id"], "task_id": self.row["task_id"], "provider": self.row["provider_id"], "type": self.row["captcha_type"],
            "state": self.life.state, "generation": self.life.generation, "reason": self.life.reason, "expires_at": self.row["expires_at"],
            "next_action": lifecycle::next_action(&self.life.state),
        })
    }

    fn shown(&self) -> Value {
        let row = &self.row;
        let mut params = self.params.clone();
        params["lifecycle"] = json!(self.life);
        let left = (row["expires_at"].as_f64().unwrap_or(0.0) - now_secs()).max(0.0);
        json!({
            "id": row["id"], "task_id": row["task_id"], "provider_id": row["provider_id"], "captcha_type": row["captcha_type"], "params": params,
            "timeout_seconds": row["timeout_seconds"], "created_at": row["created_at"], "expires_at": row["expires_at"],
            "time_remaining": (left * 10.0).round() / 10.0, "status": row["status"], "solution": parsed(row, "solution_json"),
            "solver_used": row["solver_id"], "error": row["error"], "resolved_at": row["resolved_at"], "retry_count": row["retry_count"],
            "lifecycle": self.projection(),
        })
    }

    /// Close it, with the reason that the history shows.
    fn close(&mut self, store: &RustTaskStore, state: &str, reason: &str, status: &str, error: &str) -> Result<(), String> {
        let now = now_secs();
        lifecycle::advance(&mut self.life, state, reason, now);
        self.params["lifecycle"] = json!(self.life);
        let ended = (status != "expired").then_some(now);
        store.change("UPDATE captcha_challenges SET status=?2,error=?3,params_json=?4,resolved_at=COALESCE(?5,resolved_at) WHERE id=?1",
            &[&self.id(), &status, &error, &self.params.to_string(), &ended]).map(drop)
    }
}

/// Those that still can be answered; the others are closed first.
pub(in crate::control_plane) fn waiting(store: &RustTaskStore, task: Option<&str>) -> Result<Vec<Value>, String> {
    let rows = store.rows("SELECT * FROM captcha_challenges WHERE status IN ('pending','solving') AND ?1='' ORDER BY created_at DESC", "")?;
    let mut open = Vec::new();
    for mut challenge in rows.into_iter().map(Challenge::new) {
        if challenge.row["expires_at"].as_f64().unwrap_or(0.0) <= now_secs() {
            challenge.close(store, lifecycle::EXPIRED, "no answer before the deadline", "expired", "Challenge expired")?;
        } else if task.is_none_or(|task| challenge.row["task_id"] == task) {
            let mut shown = challenge.shown();
            (shown["is_active_in_ui"], shown["loopback_url"]) = (json!(false), Value::Null);
            open.push(shown);
        }
    }
    Ok(open)
}

/// Whether a plugin in Rust can start this download over, or why the engine has to.
fn restartable(store: &RustTaskStore, task: &Value) -> Result<Result<String, &'static str>, String> {
    let page = task["source_url"].as_str().unwrap_or_default();
    let Some(plugin) = plugin_of(page).filter(|_| has_native_plugin(page)) else { return Ok(Err("no_native_plugin")) };
    if let Some(why) = store.plugin_needs_engine(&plugin)? {
        return Ok(Err(why));
    }
    let empty = |value: &Value| value.is_null() || value.as_array().is_some_and(Vec::is_empty) || value.as_object().is_some_and(|o| o.is_empty());
    Ok(if task["state"] != "needs_user" {
        Err("download_does_not_wait")
    } else if task["completed_bytes"].as_i64().unwrap_or(0) > 0 || !empty(&task["resolved"]) {
        Err("download_already_began")
    } else if !empty(&task["selected_item_ids"]) || !empty(&task["browser_context"]) {
        Err("download_has_options_of_the_engine")
    } else if crate::control_plane::direct_transfer::direct_names::is_volume(task["display_name"].as_str().unwrap_or_default()) {
        Err("part_of_a_set")
    } else {
        Ok(plugin)
    })
}

impl RustControlPlane {
    pub(super) fn captcha_desk(&self, store: &RustTaskStore, method: &str, params: &Value) -> Result<RouteDecision, String> {
        let handled = |answer| Ok(RouteDecision::Handled(answer));
        let forward = |reason| Ok(RouteDecision::ForwardToPython { reason });
        match method {
            "captcha_list_pending" => return handled(json!(waiting(store, params["task_id"].as_str())?)),
            "captcha_get_active_ui" => return handled(Value::Null), // No download waits in a sleeping engine.
            _ => {}
        }
        let id = params["challenge_id"].as_str().ok_or("challenge_id is required")?;
        let challenge = Challenge::get(store, id)?;
        match (method, challenge) {
            ("captcha_get_challenge", Some(challenge)) => handled(challenge.shown()),
            ("captcha_get_challenge", None) => Err("captcha challenge not found".into()),
            ("captcha_skip", None) => handled(json!({ "success": false, "challenge_id": id, "scope": params["scope"].as_str().unwrap_or("single") })),
            ("captcha_skip", Some(mut challenge)) => {
                let scope = params["scope"].as_str().unwrap_or("single");
                if let Some(why) = challenge.refused(&params["generation"]).filter(|why| !params["generation"].is_null() && *why != "duplicate") {
                    return handled(json!({ "success": false, "challenge_id": id, "outcome": why }));
                }
                if scope == "host" {
                    return forward("engine_remembers_skipped_hosts");
                }
                challenge.close(store, lifecycle::SKIPPED, &format!("skipped by user ({scope})"), "skipped", &format!("Skipped by user ({scope})"))?;
                event(store, "CaptchaSkipped", challenge.row["task_id"].as_str(), &json!({ "challenge_id": id, "scope": scope }))?;
                handled(json!({ "success": true, "challenge_id": id, "scope": scope }))
            }
            ("captcha_handoff_open", challenge) => {
                let told = |outcome: &str, why: &str| handled(json!({ "outcome": outcome, "challenge_id": id, "detail": why }));
                let Some(challenge) = challenge else { return told("unavailable", "unknown_challenge") };
                if let Some(why) = challenge.refused(&params["generation"]) {
                    return told("denied", why);
                }
                let page = ["page_url", "url"].iter().find_map(|key| challenge.params[*key].as_str().filter(|page| !page.is_empty()));
                if !page.is_some_and(|page| url::Url::parse(page).is_ok_and(|url| matches!(url.scheme(), "http" | "https") && url.host_str().is_some())) {
                    return told("unavailable", "the challenge has no web page to open");
                }
                forward("engine_waits_for_the_browser")
            }
            (_, challenge) => self.solve_again(store, id, challenge, params),
        }
    }

    fn solve_again(&self, store: &RustTaskStore, id: &str, challenge: Option<Challenge>, params: &Value) -> Result<RouteDecision, String> {
        let handled = |answer| Ok(RouteDecision::Handled(answer));
        let forward = |reason| Ok(RouteDecision::ForwardToPython { reason });
        if let Some(challenge) = &challenge {
            if let Some(why) = challenge.refused(&params["generation"]).filter(|_| !params["generation"].is_null()) {
                return handled(json!({ "success": false, "challenge_id": id, "outcome": why, "lifecycle": challenge.projection() }));
            }
        }
        // A download that waits for the browser has no captcha of its own; the call names the download then.
        let task = store.get_task(challenge.as_ref().map_or(Some(id), |c| c.row["task_id"].as_str()).unwrap_or_default())?;
        let stopped = |task: &Value| matches!(task["state"].as_str(), Some("paused" | "canceled"));
        if challenge.as_ref().is_some_and(|c| c.life.state == lifecycle::CANCELLED) || task.as_ref().is_some_and(stopped) {
            return handled(json!({ "success": false, "challenge_id": id, "outcome": "closed" }));
        }
        let answered = match &params["solution"] {
            Value::Object(fields) => fields.values().any(|v| !matches!(v, Value::Null | Value::Bool(false)) && v != "" && v != 0),
            Value::String(text) => !text.is_empty(),
            _ => false,
        };
        if answered {
            return forward("answer_is_for_the_engines_plugin");
        }
        if challenge.as_ref().is_some_and(|c| c.params["image_data"].as_str().is_some_and(|data| !data.is_empty())) {
            return handled(json!({ "success": false, "challenge_id": id, "outcome": "text_required" }));
        }
        if challenge.as_ref().is_some_and(|c| c.params["group_id"].as_str().is_some_and(|group| !group.is_empty())) {
            return forward("captcha_of_a_package");
        }
        let Some(task) = task else { return forward("download_is_gone") };
        let plugin = match restartable(store, &task)? {
            Ok(plugin) => plugin,
            Err(reason) => return forward(reason),
        };
        let download = task["id"].as_str().unwrap_or_default();
        let Some(before) = store.rows("SELECT * FROM tasks WHERE id=?1", download)?.pop() else { return forward("download_is_gone") };
        store.change("UPDATE tasks SET backend='rust-direct',provider=?2,state='paused',user_action=NULL,user_challenge_json='{}',error=NULL,
                      revision=revision+1,updated_at=?3 WHERE id=?1 AND state='needs_user'", &[&download, &plugin, &now_secs()])?;
        store.bump_tasks_rev();
        let started = self.try_handle_native("resume_task", &json!({ "id": download }), false);
        if !matches!(started, Ok(RouteDecision::Handled(_))) {
            let text = |column: &str| before[column].as_str().map(String::from);
            store.change("UPDATE tasks SET backend=?2,provider=?3,state='needs_user',user_action=?4,user_challenge_json=?5,error=?6,revision=revision+1
                          WHERE id=?1 AND state='paused'", &[&download, &text("backend"), &text("provider"), &text("user_action"), &text("user_challenge_json"), &text("error")])?;
            store.bump_tasks_rev();
            return started; // The engine takes it, or the person reads why it cannot start.
        }
        if let Some(mut challenge) = challenge {
            challenge.close(store, lifecycle::CANCELLED, "the download was started again", "skipped", "The download was started again")?;
        }
        self.dev_log().record("INFO", "control_plane", "cp:captchas", "[CAPTCHA_SOLVE_NATIVE] The download starts again with its Rust plugin", None,
            Some(download.to_owned()), None, Some(json!({ "challenge_id": id, "plugin": plugin })), None);
        handled(json!({ "success": true, "challenge_id": id, "started": true, "solver_active": true }))
    }
}
