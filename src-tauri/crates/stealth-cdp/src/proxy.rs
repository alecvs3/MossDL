//! A route's proxy in the form Chromium takes. Ports `route_http.playwright_proxy`.

use url::Url;

use crate::intercept::ProxyAuth;
use crate::links::percent_decode;

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct BrowserProxy {
    pub server: String,
    pub auth: Option<ProxyAuth>,
}

/// `None` for no proxy. A proxy the browser cannot use is an error, never a silent direct connection.
pub fn browser_proxy(raw: Option<&str>) -> Result<Option<BrowserProxy>, String> {
    let Some(raw) = raw.map(str::trim).filter(|s| !s.is_empty()) else { return Ok(None) };
    let url = Url::parse(raw).map_err(|e| format!("proxy_invalid: {e}"))?;
    let host = url.host_str().ok_or("proxy_invalid: no host")?;
    // Chromium already resolves names at the far end of a SOCKS5 proxy.
    let scheme = match url.scheme() {
        "socks5" | "socks5h" => "socks5",
        "socks4" | "socks4a" => "socks4",
        s @ ("http" | "https") => s,
        other => return Err(format!("proxy_unsupported: {other}")),
    };
    let signed_in = !url.username().is_empty();
    if signed_in && scheme.starts_with("socks") {
        return Err("proxy_unsupported: the browser cannot sign in to a SOCKS proxy; use an HTTP proxy or a tunnel for browser steps".into());
    }
    let port = url.port_or_known_default().unwrap_or(1080);
    Ok(Some(BrowserProxy {
        server: format!("{scheme}://{host}:{port}"),
        auth: signed_in.then(|| ProxyAuth {
            username: percent_decode(url.username()),
            password: percent_decode(url.password().unwrap_or_default()),
        }),
    }))
}
