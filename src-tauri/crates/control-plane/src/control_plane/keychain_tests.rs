use super::*;

#[test]
fn references_are_written_as_python_writes_them() {
    let keys = Keychain::memory();
    let reference = keys.put("pä ss", "opaque", Some("site one/ü@x")).unwrap();
    assert_eq!(reference, "keychain://site%20one/%C3%BC%40x");
    assert_eq!(keys.resolve(&reference).unwrap().as_deref(), Some("pä ss"));
    assert_eq!(name_of("secret://a/b%20c").unwrap(), "a/b c");
    assert_eq!(checked("keychain:///a/b").unwrap(), "keychain://a/b");
    assert!(name_of("https://a/b").is_err() && name_of("keychain://").is_err());
    assert!(keys.put("", "opaque", None).is_err());
    assert!(keys.put("x", "opaque", None).unwrap().starts_with("keychain://opaque/"));
}

#[test]
fn provider_secrets_survive_text_that_is_not_json() {
    let keys = Keychain::memory();
    keys.set("provider-secrets/real", "not json").unwrap();
    assert!(keys.provider_secrets("real").unwrap().is_empty());
    let secrets = json!({ "token": "t" }).as_object().unwrap().clone();
    keys.set_provider_secrets(" real ", &secrets).unwrap();
    assert_eq!(keys.provider_secrets("real").unwrap(), secrets);
    assert!(keys.set_provider_secrets(" ", &secrets).is_err());
}

#[test]
fn both_text_encodings_are_read() {
    let wide: Vec<u8> = "pässword".encode_utf16().flat_map(u16::to_le_bytes).collect();
    assert_eq!(decode(&wide), "pässword");
    assert_eq!(decode(b"odd"), "odd");
    assert!(MAX_BLOB >= wide.len());
}

/// The real Windows keychain, under a service name of its own. Python's half: `tests/test_rust_keychain.py`.
#[cfg(windows)]
#[test]
fn windows_keeps_finds_and_forgets_a_secret() {
    let service = format!("mossdl-test-{}", std::process::id());
    let keys = Keychain { service: service.clone(), backend: Backend::Windows };
    keys.set("a/one", "first").unwrap();
    keys.set("b/two", "sécond").unwrap();
    // As 0.4.2 and python-keyring left them.
    windows::write(&service, "old", "from before").unwrap();
    windows::write(&format!("older@{service}"), "older", "moved aside").unwrap();
    assert_eq!(keys.get("a/one").unwrap().as_deref(), Some("first"));
    assert_eq!(keys.get("b/two").unwrap().as_deref(), Some("sécond"));
    assert_eq!(keys.get("old").unwrap().as_deref(), Some("from before"));
    assert_eq!(keys.get("older").unwrap().as_deref(), Some("moved aside"));
    keys.set("older", "new").unwrap();
    assert_eq!(keys.get("older").unwrap().as_deref(), Some("new"));
    assert_eq!(keys.get("old").unwrap().as_deref(), Some("from before"), "another secret under the shared name stays");
    assert!(keys.set("long", &"x".repeat(MAX_BLOB)).is_err());
    for name in ["a/one", "b/two", "old", "older"] {
        keys.delete(name).unwrap();
        assert_eq!(keys.get(name).unwrap(), None);
    }
    keys.delete("never there").unwrap();
}

#[cfg(windows)]
#[test]
#[ignore = "run by tests/test_rust_keychain.py, which writes one secret and reads the other"]
fn shares_with_python() {
    let service = std::env::var("MOSSDL_TEST_KEYCHAIN").unwrap();
    let keys = Keychain { service, backend: Backend::Windows };
    assert_eq!(keys.get("from/python ü").unwrap().as_deref(), Some("pässword 1"));
    keys.set("from/rust", "sécret 2").unwrap();
}
