use super::*;

/// minisign's published example: the signature of the text "test".
const KEY: &str = "untrusted comment: minisign public key E7620F1842B4E81F\nRWQf6LRCGA9i53mlYecO4IzT51TGPpvWucNSCh1CBM0QTaLn73Y7GFO3";
const SIGNATURE: &str = "untrusted comment: signature from minisign secret key\nRUQf6LRCGA9i559r3g7V1qNyJDApGip8MfqcadIgT9CuhV3EMhHoN1mGTkUidF/z7SrlQgXdy8ofjb7bNJJylDOocrCo8KLzZwo=\ntrusted comment: timestamp:1633700835\tfile:test\tprehashed\nwLMDjy9FLAuxZ3q4NlEvkgtyhrr0gtTu6KC4KBJdITbbOeAi1zBIYo0v4iTgt8jJpIidRJnp94ABQkJAgAooBQ==";

fn feed(version: &str, platform: &str) -> Vec<u8> {
    format!("\u{feff}{{\"version\":\"{version}\",\"platforms\":{{\"{platform}\":{{\"signature\":\"s\",\"url\":\"https://e.test/a.exe\"}}}}}}").into_bytes()
}

#[test]
fn only_a_newer_version_for_this_system_is_offered() {
    let offered = |version: &str, current: &str| newer(&feed(version, &platform()), current).unwrap().map(|r| r.version);
    assert_eq!(offered("0.6.1", "0.6.0").as_deref(), Some("0.6.1"));
    assert_eq!(offered("v0.6.0", "0.6.0-alpha.1").as_deref(), Some("0.6.0"));
    assert_eq!(offered("0.6.0", "0.6.0"), None);
    assert_eq!(offered("0.5.1", "0.6.0"), None);
    assert!(newer(&feed("9.0.0", "other-system"), "0.6.0").unwrap_err().contains("no installer"));
    assert!(newer(b"<html>", "0.6.0").is_err());
}

#[test]
fn a_changed_file_or_another_version_is_refused() {
    let (key, signature) = (STANDARD.encode(KEY), STANDARD.encode(SIGNATURE));
    assert!(verify(b"Test", &signature, &key, "test").unwrap_err().contains("not signed by MossDL"));
    assert!(verify(b"test", &signature, &key, "1.0.0").unwrap_err().contains("not as version"));
    assert_eq!(verify(b"test", &signature, &key, "test"), Ok(()));
    assert!(verify(b"test", "", &key, "test").is_err());
}

#[test]
fn the_signed_name_tells_the_version() {
    assert!(signed_for("timestamp:1\tfile:MossDL_0.6.0_x64-setup.exe", "0.6.0"));
    assert!(!signed_for("timestamp:1\tfile:MossDL_0.6.0_x64-setup.exe", "0.6.1"));
    assert!(!signed_for("timestamp:1\tfile:MossDL_0.6.1_x64.exe\tversion:0.6.0", "0.6.1"));
    assert!(!signed_for("", "0.6.0"));
}

#[test]
fn updates_need_a_safe_connection() {
    let source = Source { feed: "http://e.test/latest.json".into(), public_key: String::new(), allow_http: false };
    assert!(check(&source, "0.6.0").unwrap_err().contains("over http"));
}
