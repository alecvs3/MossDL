//! Error texts come from sites and transfer-core and can quote signed links. They are stored without them.

use crate::control_plane::dev_log_redact::redact_string;
use crate::orchestrator::db_actor::contains_ephemeral_secret;
use regex::Regex;
use std::sync::LazyLock;

/// A link keeps its host and path; login, query and fragment go.
static LINK: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r#"(?i)\b((?:https?|ftp|socks5h?)://)(?:[^\s/@"'<>]*@)?([^\s?#"'<>]+)[^\s"'<>]*"#).expect("valid pattern")
});
static PAIR: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r#"(?i)\b(sig|auth|session|[\w-]*(?:token|secret|password|signature|api_?key)[\w-]*)\s*=\s*[^\s&"',;]+"#).expect("valid pattern")
});
static FIELD: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r#"(?i)"(cookies?|authorization|direct_url)"\s*:\s*("[^"]*"|\{[^}]*\}|[^,}\s]+)"#).expect("valid pattern")
});

pub(super) fn storable(text: &str) -> String {
    let text = LINK.replace_all(text, "$1$2");
    let text = PAIR.replace_all(&text, "$1: [REDACTED]");
    let text = redact_string(&FIELD.replace_all(&text, "$1: [REDACTED]"));
    if contains_ephemeral_secret(&text) {
        return "The error text is not shown because it contains a private link".into();
    }
    text
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn secrets_go_and_the_reason_stays() {
        for (raw, stored) in [
            ("HTTP 403 for https://me:pw@cdn.example/f.bin?token=abc&e=1#x now", "HTTP 403 for https://cdn.example/f.bin now"),
            ("expired: sig=deadbeef&x=1", "expired: sig: [REDACTED]&x=1"),
            ("access_token=abc rejected", "access_token: [REDACTED] rejected"),
            (r#"{"direct_url":"https://cdn.example/f?sig=1","code":5}"#, r#"{direct_url: [REDACTED],"code":5}"#),
            ("Connection reset by peer (signal=9)", "Connection reset by peer (signal=9)"),
        ] {
            assert_eq!(storable(raw), stored);
        }
        assert!(!storable("odd xsig=abc").contains("abc"));
        assert!(!storable("Cookie: a=b; c=d").contains("a=b"));
    }
}
