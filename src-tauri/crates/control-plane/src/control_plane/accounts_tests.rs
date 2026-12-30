//! The secret of an account is in the keychain exactly as long as the account is in the list.

use super::*;

fn store(name: &str) -> (std::path::PathBuf, RustTaskStore) {
    let dir = std::env::temp_dir().join(format!("mossdl_accounts_{name}_{}", std::process::id()));
    let _ = std::fs::remove_dir_all(&dir);
    std::fs::create_dir_all(&dir).unwrap();
    let store = RustTaskStore::open_or_bootstrap(&dir.join("downloads.sqlite3")).unwrap();
    (dir, store)
}

#[test]
fn the_secret_lives_and_goes_with_the_account() {
    let (dir, store) = store("secret");
    let keys = Keychain::memory();
    let made = handle(&store, &keys, "account_create", &json!({ "provider_id": "1fichier", "label": "Me", "account_type": "api_key", "secret_value": "S3CRET" })).unwrap();
    let reference = made["credential_ref"].as_str().unwrap().to_owned();
    assert_eq!((keys.resolve(&reference).unwrap().as_deref(), &made["state"]), (Some("S3CRET"), &json!("unverified")));
    let events = store.rows("SELECT * FROM event_outbox WHERE event_type=?1", "AccountChanged").unwrap();
    assert!(!made.to_string().contains("S3CRET") && events.len() == 1 && !events[0].to_string().contains("S3CRET"));
    handle(&store, &keys, "account_delete", &json!({ "account_id": made["id"] })).unwrap();
    assert_eq!(keys.resolve(&reference).unwrap(), None);
    drop(store);
    let _ = std::fs::remove_dir_all(dir);
}

#[test]
fn only_a_plugin_that_signs_in_needs_the_engine() {
    let (dir, store) = store("plugin");
    let keys = Keychain::memory();
    let create = json!({ "provider_id": "webshare", "secret_value": "{}", "verify": true });
    assert_eq!(handle(&store, &keys, "account_create", &create), Err(Ok("plugin_signs_in")));
    save(&store, &json!({ "id": "w", "provider_id": "webshare", "credential_ref": "keychain://x" })).unwrap();
    assert_eq!(handle(&store, &keys, "refresh_account", &json!({ "account_id": "w" })), Err(Ok("plugin_signs_in")));
    drop(store);
    let _ = std::fs::remove_dir_all(dir);
}
