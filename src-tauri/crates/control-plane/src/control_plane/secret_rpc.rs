//! Calls about secrets: keeping one, and the archive passwords remembered per site (`engine/archive_passwords.py`).
//! The database holds references only; no value is ever logged.

use super::keychain::{checked, name_of, Keychain};
use super::store::RustTaskStore;
use serde_json::{json, Map, Value};
use sha2::{Digest, Sha256};
use url::Url;

const SITE_PASSWORDS: &str = "site_password_origins";
const MAX_HINTS: usize = 5;

pub fn try_handle(store: &RustTaskStore, keys: &Keychain, method: &str, params: &Value) -> Result<Option<Value>, String> {
    let given = |key: &str| params[key].as_str().ok_or(format!("{key} is required"));
    Ok(Some(match method {
        "secret_put" => json!({ "credential_ref":
            keys.put(given("value")?, params["kind"].as_str().unwrap_or("opaque"), params["name"].as_str())? }),
        "secret_rotate" => {
            let (reference, value) = (checked(given("credential_ref")?)?, given("value")?);
            if value.is_empty() {
                return Err("secret value must be a non-empty string".into());
            }
            keys.set(&name_of(&reference)?, value)?;
            json!({ "credential_ref": reference })
        }
        "secret_delete" => {
            let reference = checked(given("credential_ref")?)?;
            keys.delete(&name_of(&reference)?)?;
            json!({ "deleted": reference })
        }
        "secret_validate" => json!({ "credential_ref": checked(given("credential_ref")?)? }),
        "archive_password_suggestions" => suggestions(store, keys, given("job_id")?)?,
        "list_site_password_origins" => {
            let mut origins: Vec<Value> = saved(store)?.iter().filter(|(_, entry)| entry["ref"].as_str().is_some_and(|r| !r.is_empty()))
                .map(|(origin, entry)| json!({ "origin": origin, "updated_at": entry["updated_at"].as_f64().unwrap_or(0.0) as i64 }))
                .collect();
            origins.sort_by(|a, b| a["origin"].as_str().cmp(&b["origin"].as_str()));
            json!({ "persistent": keys.persistent(), "origins": origins })
        }
        "forget_site_password" => {
            let origin = params["origin"].as_str().unwrap_or("").trim();
            json!({ "forgotten": forget(store, keys, origin)?, "origin": origin })
        }
        _ => return Ok(None),
    }))
}

fn saved(store: &RustTaskStore) -> Result<Map<String, Value>, String> {
    Ok(store.get_setting(SITE_PASSWORDS)?.and_then(|v| v.as_object().cloned()).unwrap_or_default())
}

/// `scheme://host[:port]` of a web address, without the usual port.
pub fn origin_of(url: &str) -> Option<String> {
    let parsed = Url::parse(url.trim()).ok().filter(|u| matches!(u.scheme(), "http" | "https"))?;
    let host = parsed.host_str()?.trim_end_matches('.').to_lowercase();
    Some(match parsed.port() {
        Some(port) => format!("{}://{host}:{port}", parsed.scheme()),
        None => format!("{}://{host}", parsed.scheme()),
    })
}

fn forget(store: &RustTaskStore, keys: &Keychain, origin: &str) -> Result<bool, String> {
    let Some(origin) = origin_of(origin) else { return Ok(false) };
    let mut all = saved(store)?;
    let Some(entry) = all.remove(&origin) else { return Ok(false) };
    if let Some(name) = entry["ref"].as_str().and_then(|r| name_of(r).ok()) {
        keys.delete(&name)?;
    }
    store.set_setting(SITE_PASSWORDS, &Value::Object(all))?;
    Ok(true)
}

/// Remember a password that opened an archive for the site it came from.
pub(crate) fn remember(store: &RustTaskStore, keys: &Keychain, origin: &str, password: &str) -> Result<(), String> {
    let Some(origin) = origin_of(origin) else { return Ok(()) };
    let digest: String = Sha256::digest(origin.as_bytes()).iter().map(|b| format!("{b:02x}")).collect();
    let reference = keys.put(password, "archive_site_password", Some(&format!("archive-site-password/{}", &digest[..32])))?;
    let mut all = saved(store)?;
    all.insert(origin, json!({ "ref": reference, "updated_at": super::wave4_rpc::now_secs() as i64 }));
    store.set_setting(SITE_PASSWORDS, &Value::Object(all))
}

/// The page a download came from, never the address of the file host.
pub(crate) fn origin_of_task(store: &RustTaskStore, task_id: &str) -> Result<(Option<String>, Vec<String>), String> {
    let row = store.rows("SELECT browser_context_json, referrer FROM tasks WHERE id=?1", task_id)?.into_iter().next().unwrap_or(Value::Null);
    let context: Value = row["browser_context_json"].as_str().and_then(|s| serde_json::from_str(s).ok()).unwrap_or(Value::Null);
    let origin = ["source_origin", "page_origin", "page_url"].iter()
        .find_map(|key| context[*key].as_str().and_then(origin_of))
        .or_else(|| row["referrer"].as_str().and_then(origin_of));
    let hints = context["password_hint_refs"].as_array().into_iter().flatten().filter_map(Value::as_str)
        .filter(|r| r.starts_with("keychain://") || r.starts_with("secret://")).map(String::from).collect();
    Ok((origin, hints))
}

/// The password saved for the site a download came from, then those found on its page.
pub(crate) fn known_references(store: &RustTaskStore, task_id: &str) -> Result<Vec<String>, String> {
    let (origin, hints) = origin_of_task(store, task_id)?;
    let site = match origin {
        Some(origin) => saved(store)?.get(&origin).and_then(|e| e["ref"].as_str()).map(String::from),
        None => None,
    };
    Ok(site.into_iter().chain(hints).collect())
}

fn suggestions(store: &RustTaskStore, keys: &Keychain, job_id: &str) -> Result<Value, String> {
    let job = store.rows("SELECT task_id FROM archive_jobs WHERE id=?1", job_id)?.into_iter().next().ok_or("archive job not found")?;
    let (origin, hint_refs) = match job["task_id"].as_str() {
        Some(id) => origin_of_task(store, id)?,
        None => (None, Vec::new()),
    };
    let site = match &origin {
        Some(origin) => saved(store)?.get(origin).and_then(|e| e["ref"].as_str()).map(String::from),
        None => None,
    };
    let mut hints: Vec<String> = Vec::new();
    for reference in site.iter().chain(&hint_refs) {
        // One unreadable secret must not hide the others.
        match keys.resolve(reference) {
            Ok(Some(value)) if !value.is_empty() && !hints.contains(&value) => hints.push(value),
            Ok(_) => {}
            Err(err) => eprintln!("[ARCHIVE_PW_UNREADABLE] {err}"),
        }
        if hints.len() >= MAX_HINTS {
            break;
        }
    }
    Ok(json!({ "source_origin": origin, "persistent": keys.persistent(), "saved_for_origin": site.is_some(), "hints": hints }))
}
