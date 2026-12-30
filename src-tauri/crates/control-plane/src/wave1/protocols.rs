//! Exact Rust port of `engine/protocols.py::resolve_protocol`.

use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use url::Url;

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ProtocolResolvedItem {
    pub provider: String,
    pub source_url: String,
    pub filename: String,
    pub direct_url: Option<String>,
    pub metadata: Value,
}

fn basename_or_download(path: &str) -> String {
    let base = path.rsplit('/').next().unwrap_or("");
    if base.is_empty() {
        "download".to_string()
    } else {
        base.to_string()
    }
}

/// Resolve an incoming protocol URL (`http`, `https`, `webdav`, `webdavs`, `s3`, `s3+https`, `sftp`).
pub fn resolve_protocol(
    url: &str,
    credential_ref: Option<&str>,
) -> Result<Vec<ProtocolResolvedItem>, String> {
    let parsed = Url::parse(url).map_err(|e| format!("invalid url: {e}"))?;
    let scheme = parsed.scheme().to_ascii_lowercase();
    if !parsed.username().is_empty() || parsed.password().is_some() {
        return Err("embedded protocol credentials are not allowed; use credential_ref".into());
    }
    let query_lower = parsed.query().unwrap_or("").to_ascii_lowercase();
    let filename = basename_or_download(parsed.path());

    if matches!(scheme.as_str(), "http" | "https")
        && (query_lower.contains("x-amz-signature")
            || query_lower.contains("sig")
            || query_lower.contains("token"))
    {
        return Ok(vec![ProtocolResolvedItem {
            provider: "object-storage".into(),
            source_url: url.into(),
            filename,
            direct_url: Some(url.into()),
            metadata: json!({ "protocol": "signed-object-url", "credential_ref": credential_ref }),
        }]);
    }
    if matches!(scheme.as_str(), "http" | "https" | "webdav" | "webdavs") {
        let mapped_scheme = match scheme.as_str() {
            "webdavs" => "https",
            "webdav" => "http",
            other => other,
        };
        let host = parsed.host_str().unwrap_or("");
        let port = parsed.port().map_or_else(String::new, |p| format!(":{p}"));
        let q = parsed.query().map_or_else(String::new, |q| format!("?{q}"));
        let direct = format!("{mapped_scheme}://{host}{port}{}{q}", parsed.path());
        return Ok(vec![ProtocolResolvedItem {
            provider: "webdav".into(),
            source_url: url.into(),
            filename,
            direct_url: Some(direct),
            metadata: json!({ "protocol": "webdav", "credential_ref": credential_ref }),
        }]);
    }
    if matches!(scheme.as_str(), "s3" | "s3+https") {
        let host = parsed.host_str().unwrap_or("");
        let port = parsed.port().map_or_else(String::new, |p| format!(":{p}"));
        let bucket = format!("{host}{port}");
        return Ok(vec![ProtocolResolvedItem {
            provider: "s3".into(),
            source_url: url.into(),
            filename,
            direct_url: None,
            metadata: json!({
                "protocol": "s3",
                "bucket": bucket,
                "key": parsed.path().trim_start_matches('/'),
                "credential_ref": credential_ref,
            }),
        }]);
    }
    if scheme == "sftp" {
        return Ok(vec![ProtocolResolvedItem {
            provider: "sftp".into(),
            source_url: url.into(),
            filename,
            direct_url: None,
            metadata: json!({
                "protocol": "sftp",
                "host": parsed.host_str(),
                "port": parsed.port().unwrap_or(22),
                "path": parsed.path(),
                "credential_ref": credential_ref,
            }),
        }]);
    }
    Err(format!("unsupported protocol: {scheme}"))
}
