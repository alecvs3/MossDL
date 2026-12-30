//! Accounts at download sites. The secret goes to the keychain, the row holds only a reference to it.

use super::keychain::Keychain;
use super::plugin_intake::{signs_in, SignIn};
use super::store::RustTaskStore;
use super::wave4_rpc::{new_uuid_v4, now_secs};
use rusqlite::{params, types::Value as Sql};
use serde_json::{json, Map, Value};

const GOOGLE_CLIENT: &str = "1072944744833-av34e3vvh4h86uh3g3289v9qf461v8ve.apps.googleusercontent.com";

pub(super) const CALLS: &[&str] = &[
    "account_create", "account_update", "save_account", "account_delete", "delete_account", "account_select", "select_account", "refresh_account",
    "google_oauth_get_auth_url",
];

fn text<'a>(value: &'a Value, key: &str) -> Option<&'a str> {
    value[key].as_str().filter(|s| !s.is_empty())
}

/// `Err(Ok(reason))` when only the Python engine can do it.
pub(super) fn handle(store: &RustTaskStore, keys: &Keychain, method: &str, params: &Value) -> Result<Value, Result<&'static str, String>> {
    let answer = match method {
        "account_create" | "account_update" => return create(store, keys, method, params),
        "refresh_account" => return refresh(store, params),
        "save_account" => {
            if text(params, "id").is_none() || text(params, "provider_id").is_none() || text(params, "credential_ref").is_none() {
                return Err(Err("account id, provider_id, and credential_ref are required".into()));
            }
            checked_reference(params).and_then(|()| save(store, params)).and_then(|()| get(store, params["id"].as_str().unwrap_or_default()))
        }
        "account_delete" | "delete_account" => delete(store, keys, params),
        "account_select" | "select_account" => select(store, params),
        _ => Ok(google_address(params)),
    };
    answer.map_err(Err)
}

fn get(store: &RustTaskStore, id: &str) -> Result<Value, String> {
    store.list_accounts()?.into_iter().find(|a| a["id"] == id).ok_or_else(|| "account not found".into())
}

fn checked_reference(account: &Value) -> Result<(), String> {
    let fine = text(account, "credential_ref").is_some_and(|r| r.starts_with("keychain://") || r.starts_with("secret://"));
    if fine { Ok(()) } else { Err("credential_ref must be an opaque keychain:// or secret:// reference".into()) }
}

fn changed(store: &RustTaskStore, payload: &Value) -> Result<(), String> {
    let sql = "INSERT INTO event_outbox (event_type, task_id, payload_json, created_at) VALUES ('AccountChanged', NULL, ?1, ?2)";
    store.with_conn(|c| c.execute(sql, params![payload.to_string(), now_secs()]).map(drop).map_err(|e| e.to_string()))
}

fn create(store: &RustTaskStore, keys: &Keychain, method: &str, given: &Value) -> Result<Value, Result<&'static str, String>> {
    let mut account: Map<String, Value> = given.as_object().cloned().unwrap_or_default();
    let verify = account.remove("verify").is_some_and(|v| v == true);
    let secret = account.remove("secret_value").filter(|v| !v.is_null());
    let mut new_reference = None;
    if let Some(secret) = secret {
        let secret = secret.as_str().map_or_else(|| secret.to_string(), String::from);
        if secret.trim().is_empty() {
            return Err(Err("secret_value must not be empty".into()));
        }
        if verify && text(given, "provider_id").is_some() {
            return Err(Ok("plugin_signs_in"));
        }
        if !keys.available() {
            return Err(Ok("keychain_needs_python"));
        }
        if text(given, "provider_id").is_none() {
            return Err(Err("provider_id and credential_ref are required".into())); // before anything is stored
        }
        let reference = keys.put(&secret, text(given, "account_type").unwrap_or("credential"), None).map_err(Err)?;
        account.insert("credential_ref".into(), json!(reference));
        new_reference = Some(reference);
    }
    let saved = (|| {
        if text(given, "id").is_none() {
            account.insert("id".into(), json!(new_uuid_v4()?));
        }
        if method == "account_create" {
            account.entry("state").or_insert_with(|| json!("unverified"));
        }
        let account = Value::Object(account);
        if text(&account, "provider_id").is_none() || text(&account, "credential_ref").is_none() {
            return Err("provider_id and credential_ref are required".into());
        }
        checked_reference(&account)?;
        save(store, &account)?;
        changed(store, &json!({ "account_id": account["id"], "provider_id": account["provider_id"], "operation": method }))?;
        get(store, account["id"].as_str().unwrap_or_default())
    })();
    if let (Err(_), Some(reference)) = (&saved, &new_reference) {
        // Nothing points to it, so nobody could ever remove it.
        if let Err(e) = super::keychain::name_of(reference).and_then(|name| keys.delete(&name)) {
            eprintln!("[Accounts] the secret of an account that was not saved stays in the keychain: {e}");
        }
    }
    saved.map_err(Err)
}

/// Every column is written; what the call leaves out gets its default, as in `engine/db.py::save_account`.
fn save(store: &RustTaskStore, account: &Value) -> Result<(), String> {
    let or = |key: &str, default: Value| account.get(key).cloned().unwrap_or(default);
    let plain = |key: &str, default: Value| match or(key, default) {
        Value::Null => Sql::Null,
        Value::Bool(b) => Sql::Integer(b.into()),
        Value::Number(n) => n.as_i64().map_or_else(|| Sql::Real(n.as_f64().unwrap_or_default()), Sql::Integer),
        Value::String(s) => Sql::Text(s),
        other => Sql::Text(other.to_string()),
    };
    let whole = |key: &str, default: i64| match or(key, json!(default)) {
        Value::Bool(b) => i64::from(b),
        other => other.as_i64().or(other.as_f64().map(|n| n as i64)).or(other.as_str().and_then(|s| s.trim().parse().ok())).unwrap_or(default),
    };
    store.with_conn(|c| {
        c.execute(
            "INSERT INTO provider_accounts
              (id,provider_id,label,credential_ref,enabled,state,expires_at,quota_bytes,used_bytes,last_error,updated_at,config_json,
               account_type,last_checked_at,quota_reset_at,health_json,refresh_state,scope_json,quarantine_until,priority)
             VALUES (?1,?2,?3,?4,?5,?6,?7,?8,?9,?10,?11,?12,?13,?14,?15,?16,?17,?18,?19,?20)
             ON CONFLICT(id) DO UPDATE SET provider_id=excluded.provider_id,label=excluded.label,credential_ref=excluded.credential_ref,
              enabled=excluded.enabled,state=excluded.state,expires_at=excluded.expires_at,quota_bytes=excluded.quota_bytes,
              used_bytes=excluded.used_bytes,last_error=excluded.last_error,updated_at=excluded.updated_at,config_json=excluded.config_json,
              account_type=excluded.account_type,last_checked_at=excluded.last_checked_at,quota_reset_at=excluded.quota_reset_at,
              health_json=excluded.health_json,refresh_state=excluded.refresh_state,scope_json=excluded.scope_json,
              quarantine_until=excluded.quarantine_until,priority=excluded.priority",
            params![
                account["id"].as_str(), account["provider_id"].as_str(), plain("label", account["id"].clone()), account["credential_ref"].as_str(),
                whole("enabled", 1), plain("state", json!("unknown")), plain("expires_at", Value::Null), plain("quota_bytes", Value::Null),
                plain("used_bytes", json!(0)), plain("last_error", Value::Null), now_secs(), or("config", json!({})).to_string(),
                plain("account_type", json!("credential")), plain("last_checked_at", Value::Null), plain("quota_reset_at", Value::Null),
                or("health", json!({})).to_string(), plain("refresh_state", json!("unknown")), or("scope", json!([])).to_string(),
                plain("quarantine_until", Value::Null), whole("priority", 0)
            ],
        ).map(drop).map_err(|e| e.to_string())
    })
}

/// The secret goes first: a row without one can be deleted again, a secret without a row cannot.
fn delete(store: &RustTaskStore, keys: &Keychain, params: &Value) -> Result<Value, String> {
    let id = text(params, "account_id").or(text(params, "id")).ok_or("account_id is required")?;
    let Ok(account) = get(store, id) else { return Ok(json!({ "deleted": null })) };
    if let Some(reference) = text(&account, "credential_ref") {
        if let Err(e) = super::keychain::name_of(reference).and_then(|name| keys.delete(&name)) {
            eprintln!("[Accounts] the secret of a deleted account stays in the keychain: {e}");
        }
    }
    store.with_conn(|c| c.execute("DELETE FROM provider_accounts WHERE id=?1", [id]).map(drop).map_err(|e| e.to_string()))?;
    changed(store, &json!({ "account_id": id, "operation": "account_delete" }))?;
    Ok(json!({ "deleted": id }))
}

/// The best usable account of a site: healthy first, then by priority, then the least used.
fn select(store: &RustTaskStore, params: &Value) -> Result<Value, String> {
    let provider = params["provider_id"].as_str().ok_or("provider_id is required")?;
    let now = now_secs();
    let used = |a: &Value| a["used_bytes"].as_i64().unwrap_or(0);
    let mut usable: Vec<Value> = store.list_accounts()?.into_iter().filter(|a| {
        a["provider_id"] == provider && a["enabled"] != false
            && !matches!(a["state"].as_str(), Some("disabled" | "expired" | "invalid"))
            && a["quarantine_until"].as_f64().is_none_or(|until| until <= now)
            && a["expires_at"].as_f64().is_none_or(|end| end > now)
            && a["quota_bytes"].as_i64().is_none_or(|quota| used(a) < quota)
            && text(params, "account_id").is_none_or(|id| a["id"] == id)
    }).collect();
    usable.sort_by_key(|a| (a["state"] != "healthy", -a["priority"].as_i64().unwrap_or(0), used(a), a["id"].as_str().unwrap_or_default().to_owned()));
    Ok(usable.into_iter().next().unwrap_or(Value::Null))
}

/// Only a plugin can ask its site again.
fn refresh(store: &RustTaskStore, params: &Value) -> Result<Value, Result<&'static str, String>> {
    let id = params["account_id"].as_str().ok_or(Err("account_id is required".into()))?;
    let account = get(store, id).map_err(Err)?;
    if text(params, "provider_id").is_some_and(|provider| account["provider_id"] != provider) {
        return Err(Err("account not found".into()));
    }
    let why = match signs_in(account["provider_id"].as_str().unwrap_or_default()) {
        SignIn::Never => "plugin does not provide account authentication",
        SignIn::Plugin => return Err(Ok("plugin_signs_in")),
        SignIn::Unknown => return Err(Ok("plugin_not_built_in")),
    };
    let sql = "UPDATE provider_accounts SET refresh_state='failed',quarantine_until=NULL,last_error=?2,updated_at=?3 WHERE id=?1";
    store.with_conn(|c| c.execute(sql, params![id, why, now_secs()]).map(drop).map_err(|e| e.to_string())).map_err(Err)?;
    Err(Err(why.into()))
}

fn google_address(params: &Value) -> Value {
    let client = text(params, "client_id").unwrap_or(GOOGLE_CLIENT);
    let back = text(params, "redirect_uri").unwrap_or("urn:ietf:wg:oauth:2.0:oob");
    let address = format!(
        "https://accounts.google.com/o/oauth2/v2/auth?client_id={}&redirect_uri={}&response_type=code&scope={}&access_type=offline&prompt=consent",
        quoted(client), quoted(back), quoted("https://www.googleapis.com/auth/drive.readonly"),
    );
    json!({ "auth_url": address, "client_id": client, "scope": "drive.readonly" })
}

fn quoted(text: &str) -> String {
    let encoded: String = url::form_urlencoded::byte_serialize(text.as_bytes()).collect();
    encoded.replace('+', "%20").replace("%2F", "/").replace("%7E", "~").replace('*', "%2A")
}

#[cfg(test)]
#[path = "accounts_tests.rs"]
mod tests;
