//! A host stopped a download with a check, a sign-in or a refusal: go on from another one that has the same file.
//! The app offers those hosts in `user_challenge.other_hosts`, best first, and the person decides. Same rules as
//! `engine/other_hosts.py`.

use super::plugin_intake::{has_native_plugin, manifests, plugin_of};
use super::router::{collect_task_disk_paths, is_partial, RouteDecision, RustControlPlane};
use super::store::RustTaskStore;
use super::wave4_rpc::now_secs;
use super::win_fs;
use crate::wave1::url_cleanup::strip_tracking_params;
use mossdl_explore_rank::dom_tools::is_storage_host;
use rusqlite::params;
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use url::Url;

/// Attempts that say a host is no use for this download. "retrying" is not one: it may be tried again.
const OVER: &[&str] = &["blocked", "failed", "needs_user", "quota_exceeded", "unavailable"];
/// Best first.
const QUOTAS: &[&str] = &["none", "slows", "unknown", "limited"];
const LONG_CALL: u64 = 120;

fn hash(text: &str) -> String {
    Sha256::digest(text.as_bytes()).iter().map(|b| format!("{b:02x}")).collect()
}

fn fingerprint(url: &str) -> String {
    let clean = strip_tracking_params(url.trim());
    let clean = clean.split('#').next().unwrap_or_default();
    let lower_to = clean.find("://").map_or(0, |at| clean[at + 3..].find(['/', '?']).map_or(clean.len(), |end| at + 3 + end));
    hash(&format!("{}{}", clean[..lower_to].to_lowercase(), &clean[lower_to..]))
}

fn host_of(url: &str) -> String {
    let host = Url::parse(url.trim()).ok().and_then(|u| u.host_str().map(str::to_lowercase)).unwrap_or_default();
    host.strip_prefix("www.").map(String::from).unwrap_or(host)
}

/// The manifest of the plugin for this host or for the site it is part of. The last one listed counts, as in Python.
fn manifest(host: &str) -> Option<&'static Value> {
    let named = |name: &str| manifests().iter().rev().find(|m| m["hosts"].as_array().into_iter().flatten().any(|h| h.as_str().is_some_and(|h| h.eq_ignore_ascii_case(name))));
    let mut rest = host;
    while rest.contains('.') {
        if let Some(found) = named(rest) {
            return Some(found);
        }
        rest = rest.split_once('.').map_or("", |(_, tail)| tail);
    }
    None
}

fn recognised(host: &str) -> bool {
    is_storage_host(host) || manifest(host).is_some()
}

/// Orders the hosts of one file by the trouble they give.
fn effort(host: &str) -> (bool, bool, usize, u8, bool) {
    let plugin = manifest(host);
    let terms = plugin.map_or(&Value::Null, |m| &m["free_download"]);
    let quota = QUOTAS.iter().position(|q| terms["quota"] == *q).unwrap_or(2);
    let asks = terms["asks"].as_array().map_or(1, |asks| if asks.is_empty() { 0 } else { 2 });
    let slow = plugin.and_then(|m| m["limits"]["call_seconds"].as_u64()).unwrap_or(0) > LONG_CALL;
    (!recognised(host), plugin.is_none(), quota, asks, slow)
}

/// What the host asks for; `None` when something else stopped the download.
fn why_stopped(task: &Value) -> Option<&'static str> {
    match task["state"].as_str()? {
        "needs_user" => match task["user_action"].as_str()? {
            "captcha" | "turnstile" | "recaptcha" | "recaptcha_v2" | "recaptcha_v3" | "hcaptcha" | "cloudflare" => Some("captcha"),
            "browser_handoff" => Some("browser"),
            "login" | "account" | "session_required" => Some("sign_in"),
            _ => None,
        },
        "failed" => match task["stage_detail"]["failure_code"].as_str()? {
            "login" => Some("sign_in"),
            "denied" => Some("refused"),
            _ => None,
        },
        _ => None,
    }
}

struct Other {
    host: String,
    url: String,
    found_on: Option<String>,
}

/// The hosts that can be used now, with the file's address there, least trouble first.
fn choices(store: &RustTaskStore, task: &Value) -> Result<Vec<Other>, String> {
    if task["selected_item_ids"].as_array().is_some_and(|ids| !ids.is_empty()) {
        return Ok(Vec::new()); // It takes chosen files out of a folder, which another host would list differently.
    }
    let text = |v: &Value| v.as_str().unwrap_or_default().trim().to_owned();
    let attempts = store.rows("SELECT * FROM provider_attempts WHERE task_id=?1", task["id"].as_str().unwrap_or_default())?;
    let ended: Vec<&Value> = attempts.iter().filter(|a| OVER.iter().any(|o| a["outcome"] == *o)).collect();
    let mut off: Vec<String> = Vec::new();
    for health in store.list_plugin_health()? {
        if health["enabled"] == false {
            off.push(text(&health["plugin_id"]));
        }
    }
    let here = host_of(&text(&task["source_url"]));
    let mut found: Vec<Other> = Vec::new();
    let mut left_out: Vec<(String, &str)> = Vec::new();
    for other in task["alternate_urls"].as_array().into_iter().flatten() {
        let url = text(&other["url"]);
        let host = host_of(&url);
        let hint = text(if text(&other["host"]).is_empty() { &other["mirror_host"] } else { &other["host"] }).to_lowercase();
        let hint = hint.strip_prefix("www.").unwrap_or(&hint).to_owned();
        let hinted = !hint.is_empty() && recognised(&hint);
        let shown = if hinted { hint } else { host.clone() };
        let wrapped = hinted || other["followable"] == true;
        let provider = plugin_of(&url).filter(|id| !off.contains(id)).unwrap_or_else(|| "generic".into());
        let why = if !(url.starts_with("http://") || url.starts_with("https://")) || host.is_empty() {
            "not a web address"
        } else if shown == here || host == here && !wrapped {
            "the host that stopped"
        } else if found.iter().any(|f| f.host == shown) {
            "a second address on this host"
        } else if ended.iter().any(|a| a["source_fingerprint"] == fingerprint(&url) || a["source_fingerprint"] == hash(&url) || provider != "generic" && a["provider_id"] == provider) {
            "already failed for this download"
        } else if provider == "generic" && !mossdl_file_types::is_file_link(&url) && !wrapped {
            "no plugin downloads from it"
        } else if resting(store, &shown)? {
            "cooling down"
        } else {
            found.push(Other { host: shown, url, found_on: Some(text(&other["found_on"])).filter(|f| !f.is_empty()) });
            continue;
        };
        left_out.push((shown, why));
    }
    if !left_out.is_empty() {
        eprintln!("[OtherHosts] task={} left out: {left_out:?}", task["id"]);
    }
    found.sort_by_key(|f| effort(&f.host));
    Ok(found)
}

/// A host stopped this download: keep the hosts to go on from with it, for the app to offer.
pub(crate) fn note(store: &RustTaskStore, id: &str) {
    let offer = || -> Result<(), String> {
        let Some(task) = store.get_task(id)? else { return Ok(()) };
        if why_stopped(&task).is_none() || task["alternate_urls"].as_array().is_none_or(Vec::is_empty) {
            return Ok(());
        }
        let hosts: Vec<String> = choices(store, &task)?.into_iter().map(|other| other.host).collect();
        if hosts.is_empty() {
            return Ok(());
        }
        store.change("UPDATE tasks SET user_challenge_json=json_set(coalesce(user_challenge_json,'{}'),'$.other_hosts',json(?2)),revision=revision+1 WHERE id=?1 AND state=?3",
            &[&id, &json!(hosts).to_string(), &task["state"].as_str()]).map(drop)
    };
    if let Err(why) = offer() {
        eprintln!("[OtherHosts] task={id}: nothing can be offered: {why}");
    }
}

fn resting(store: &RustTaskStore, host: &str) -> Result<bool, String> {
    for name in [host.to_owned(), format!("www.{host}")] {
        if store.get_host_concurrency_profile(&name)?.is_some_and(|p| p.cooldown_until > now_secs()) {
            return Ok(true);
        }
    }
    Ok(false)
}

pub(super) fn event(store: &RustTaskStore, kind: &str, id: Option<&str>, payload: &Value) -> Result<(), String> {
    store.change("INSERT INTO event_outbox (event_type, task_id, payload_json, created_at) VALUES (?1,?2,?3,?4)", &[&kind, &id, &payload.to_string(), &now_secs()]).map(drop)
}

impl RustControlPlane {
    /// The person chose `host`: the same download goes on from there, with none of the old host's data.
    pub(super) fn switch_task_host(&self, store: &RustTaskStore, params: &Value, python_running: bool) -> Result<Option<RouteDecision>, String> {
        let forward = |reason| Ok(Some(RouteDecision::ForwardToPython { reason }));
        let (id, host) = (params["id"].as_str().ok_or("task id is required")?, params["host"].as_str().ok_or("host is required")?);
        let task = store.get_task(id)?.ok_or("task not found")?;
        if python_running && task["backend"] != "rust-direct" {
            return forward("engine_owns_running_downloads");
        }
        if why_stopped(&task).is_none() {
            return Err("this download is not stopped by its host".into());
        }
        let challenge = &task["user_challenge"];
        if task["state"] == "needs_user" && (challenge["solver_active"] == true || challenge["verifying"] == true) {
            return if python_running { Err("MossDL is still working on the check".into()) } else { forward("engine_left_a_check") };
        }
        let chosen = choices(store, &task)?.into_iter().find(|f| f.host == host).ok_or_else(|| format!("{host} cannot be used for this download now"))?;
        let provider = plugin_of(&chosen.url);
        let mut item = Value::Null;
        if let Some(plugin) = &provider {
            let why = if has_native_plugin(&chosen.url) { store.plugin_needs_engine(plugin)? } else { Some("no_native_plugin") };
            if let Some(why) = why {
                return forward(why);
            }
        } else if !mossdl_file_types::is_file_link(&chosen.url) {
            return forward("page_without_plugin");
        }
        // `get_task` does not tell that there is a password.
        let locked = !store.rows("SELECT id FROM tasks WHERE id=?1 AND password_ref IS NOT NULL", id)?.is_empty();
        if locked || task["package_key"].as_str().is_some_and(|k| !k.is_empty()) {
            return forward("engine_downloads_sets_and_locked_files");
        }
        let provider = provider.unwrap_or_else(|| "generic".into());
        if provider == "generic" {
            // A page saying that the file is gone would otherwise be saved under the file's name.
            let way = match self.direct.way_for(store, task["route_profile_id"].as_str().filter(|r| !r.is_empty()))? {
                Ok(way) => way,
                Err(reason) => return forward(reason),
            };
            let name = task["display_name"].as_str().unwrap_or_default();
            match crate::archive::ranges::file_size(way, &chosen.url) {
                Ok(size) if !name.is_empty() => {
                    item = json!([{ "provider": provider, "source_url": chosen.url, "display_name": name, "relative_path": name, "size": size,
                        "metadata": { "accept_ranges": true } }]);
                }
                Ok(_) => return forward("download_without_a_name"),
                Err(why) => {
                    let context = json!({ "to_host": host, "reason": why });
                    self.dev_log().record("INFO", "control_plane", "cp:other_hosts", "[OTHER_HOSTS] the engine looks at the new address", None, Some(id.into()), None, Some(context), None);
                    return forward("address_is_not_plainly_a_file");
                }
            }
        }
        let before = task["source_url"].as_str().unwrap_or_default();
        let failed = task["provider"].as_str().filter(|p| !p.is_empty()).map(String::from).or_else(|| plugin_of(before)).unwrap_or_else(|| "generic".into());
        self.move_to(store, &task, &chosen, &item, &provider, &failed)?;
        event(store, "TaskProviderFailover", Some(id), &json!({ "failed_provider": failed, "next_provider": provider, "next_url": chosen.url, "reason": "user_choice" }))?;
        let context = json!({ "from_host": host_of(before), "to_host": host });
        self.dev_log().record("INFO", "control_plane", "cp:other_hosts", "[OTHER_HOSTS] the user chose another host", None, Some(id.into()), None, Some(context), None);
        self.try_handle_native("retry_task", &json!({ "id": id }), python_running).map(Some)
    }

    /// Two hosts' bytes must never meet in one file, and the old host's sign-in is not for the new one.
    fn move_to(&self, store: &RustTaskStore, task: &Value, to: &Other, item: &Value, provider: &str, failed: &str) -> Result<(), String> {
        let id = task["id"].as_str().unwrap_or_default();
        let mut files = Vec::new();
        collect_task_disk_paths(task, &store.task_files(id)?, None, &mut files);
        files.retain(|path| is_partial(path));
        win_fs::recycle_or_delete_paths(&files, false)?;
        let route = task["route_profile_id"].as_str().filter(|r| !r.is_empty()).unwrap_or("direct");
        let revision = task["revision"].as_i64().unwrap_or(0);
        let now = now_secs();
        store.with_conn(|c| {
            let tx = c.unchecked_transaction().map_err(|e| e.to_string())?;
            let changed = tx.execute(
                "UPDATE tasks SET source_url=?2,source_fingerprint=?3,provider=?4,referrer=coalesce(?5,referrer),backend='rust-direct',resolved_json=?8,
                    completed_bytes=0,size=?9,retry_count=0,state='paused',error=NULL,user_action=NULL,user_challenge_json='{}',request_headers_json='{}',
                    account_ref=NULL,stage=NULL,stage_detail_json='{}',paused_reason=NULL,revision=revision+1,updated_at=?6,
                    browser_context_json=json_remove(coalesce(browser_context_json,'{}'),'$.account_ref','$.session_ref','$.cookies')
                 WHERE id=?1 AND revision=?7 AND lease_id IS NULL",
                params![id, to.url, hash(&to.url), provider, to.found_on, now, revision, if item.is_null() { "[]".into() } else { item.to_string() }, item[0]["size"].as_i64()],
            ).map_err(|e| e.to_string())?;
            if changed != 1 {
                return Err("the download has just started or changed; try again".into());
            }
            tx.execute(
                "UPDATE captcha_challenges SET status='skipped',error='The download was stopped',resolved_at=?2
                 WHERE task_id=?1 AND status IN ('pending','solving','verifying')",
                params![id, now],
            ).map_err(|e| e.to_string())?;
            tx.execute("DELETE FROM task_items WHERE task_id=?1", [id]).map_err(|e| e.to_string())?;
            tx.execute(
                "INSERT INTO provider_attempts (task_id,source_fingerprint,provider_id,route_profile_id,outcome,started_at,ended_at) VALUES (?1,?2,?3,?4,'blocked',?5,?5)
                 ON CONFLICT(task_id,source_fingerprint,provider_id,route_profile_id) DO UPDATE SET outcome=excluded.outcome,status_code=NULL,retry_after=NULL,
                    ended_at=excluded.ended_at,error=NULL",
                params![id, fingerprint(task["source_url"].as_str().unwrap_or_default()), failed, route, now],
            ).map_err(|e| e.to_string())?;
            tx.commit().map_err(|e| e.to_string())
        })?;
        store.change("UPDATE tasks SET updated_at=updated_at WHERE id=?1", &[&id]).map(drop)
    }

    /// The person agrees that two downloads are the same file: one leaves the list, its link becomes another host of the other.
    pub(super) fn use_as_other_host(&self, store: &RustTaskStore, params: &Value) -> Result<Option<RouteDecision>, String> {
        let (id, into) = (params["id"].as_str().ok_or("task id is required")?, params["into"].as_str().ok_or("the other task's id is required")?);
        let task = store.get_task(id)?.ok_or("task not found")?;
        let none_chosen = |t: &Value| t["selected_item_ids"].as_array().is_none_or(Vec::is_empty);
        let host = |t: &Value| host_of(t["source_url"].as_str().unwrap_or_default());
        let name = |t: &Value| t["display_name"].as_str().unwrap_or_default().to_ascii_lowercase();
        let twin = store.get_task(into)?.filter(|t| {
            id != into && !name(&task).is_empty() && name(t) == name(&task) && task["size"].as_i64().is_some_and(|size| size > 0) && t["size"] == task["size"]
                && matches!(t["state"].as_str(), Some("paused" | "needs_user" | "failed")) && host(t) != host(&task) && none_chosen(t) && none_chosen(&task)
        });
        let Some(mut twin) = twin.filter(|_| task["state"] != "completed") else { return Err("these downloads cannot be joined".into()) };
        let mut links = twin["alternate_urls"].as_array().cloned().unwrap_or_default();
        let have: Vec<Value> = links.iter().map(|l| l["url"].clone()).collect();
        let more = task["alternate_urls"].as_array().into_iter().flatten().cloned();
        links.extend(std::iter::once(json!({ "url": task["source_url"] })).chain(more).filter(|l| !have.contains(&l["url"])));
        twin["alternate_urls"] = json!(links);
        // Keep the offer in step with the hosts there are now.
        let hosts: Vec<String> = if why_stopped(&twin).is_some() { choices(store, &twin)?.into_iter().map(|f| f.host).collect() } else { Vec::new() };
        if let Some(challenge) = twin["user_challenge"].as_object_mut() {
            if hosts.is_empty() { challenge.remove("other_hosts"); } else { challenge.insert("other_hosts".into(), json!(hosts)); }
        }
        // Both could be writing the same partial file.
        let keep = !super::duplicate_rows::partial_files(&task).is_disjoint(&super::duplicate_rows::partial_files(&twin));
        super::duplicate_rows::copies(store)?; // every download has its key now
        let sql = "UPDATE tasks SET alternates_json=?2,user_challenge_json=?3,revision=revision+1,updated_at=?4 WHERE id=?1 AND revision=?5";
        let changed = store.change(sql, &[&into, &twin["alternate_urls"].to_string(), &twin["user_challenge"].to_string(), &now_secs(), &twin["revision"].as_i64().unwrap_or(0)])?;
        if changed != 1 {
            return Err("the download has just started or changed; try again".into());
        }
        store.change("INSERT OR REPLACE INTO download_keys SELECT ?1, source_url, key FROM download_keys WHERE task_id=?2", &[&into, &id])?;
        event(store, "TaskUpdated", Some(into), &json!({ "alternate_urls": twin["alternate_urls"], "user_challenge": twin["user_challenge"] }))?;
        if let RouteDecision::ForwardToPython { reason } = self.try_handle_native("delete_task", &json!({ "id": id, "delete_files": false, "keep_partial_files": keep }), false)? {
            return Err(format!("the other download could not be removed ({reason})"));
        }
        Ok(Some(RouteDecision::Handled(store.get_task(into)?.ok_or("task disappeared")?)))
    }
}

#[cfg(test)]
#[path = "other_hosts_tests.rs"]
mod tests;
