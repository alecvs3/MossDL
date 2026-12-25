//! Fail-closed route resolution for pure-Rust direct probes and transfers.
//!
//! A proxy is never replaced by a direct socket. A VPN app that is off is, when `routes.allowDirectFallback` is on.
use super::vpn_watch::{may_go_direct, off_reason};
use crate::control_plane::store::RustTaskStore;
use serde_json::Value;
use std::process::Command;
use std::sync::{Arc, Mutex};
use url::Url;

static EXPRESSVPN_CLI_LOCK: Mutex<()> = Mutex::new(());

#[derive(Debug, Clone, PartialEq, Eq)]
pub(super) struct ResolvedRoute {
    pub profile_id: String,
    pub kind: String,
    pub proxy_url: Option<String>,
    pub verify_not_ip: Option<String>,
    pub healthcheck_url: Option<String>,
    /// How the VPN is called in messages.
    pub vpn_name: String,
    /// Why this download uses the normal connection although a VPN is chosen.
    pub vpn_off: Option<String>,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub(super) enum RouteCheck {
    Ready(ResolvedRoute),
    Fallback(&'static str),
    Blocked(String),
    /// The VPN is off and may not be replaced by the normal connection.
    Held { reason: String, detail: String },
}

/// How this computer's VPN is asked. Tests put their own in place.
pub(in crate::control_plane) struct VpnProbe {
    /// Whether an adapter of the route's VPN app is connected.
    pub up: Arc<dyn Fn(&str) -> bool + Send + Sync>,
    /// The address to avoid seeing in a leak check, or why the VPN is off.
    pub ready: Arc<dyn Fn(&str) -> Result<Option<String>, String> + Send + Sync>,
}

impl Default for VpnProbe {
    fn default() -> Self {
        Self { up: Arc::new(system_vpn_up), ready: Arc::new(system_vpn_ready) }
    }
}

const GENERIC_TOKENS: &[&str] = &[
    "vpn", "tunnel", "tap", "tun", "wireguard", "wintun", "wg", "adapter", "network",
    "connection", "client", "profile", "route", "sec", "safe", "fast", "default",
    "custom", "sys", "system",
];

const VPN_ADAPTER_TOKENS: &[&str] = &[
    "tunnel", "wintun", "wireguard", "tap", "vpn", "tailscale", "proton", "mullvad",
    "nord", "express", "cloudflare", "warp", "cyberghost", "ipvanish", "pia", "wgpia",
    "eddie", "airvpn", "ivpn", "ovpn", "surfshark", "windscribe",
];

pub(super) fn resolve_route(
    store: &RustTaskStore,
    settings: &Value,
    requested_profile_id: Option<&str>,
    vpn: &VpnProbe,
) -> Result<RouteCheck, String> {
    if settings["network"]["speedLimit"] == true {
        return Ok(RouteCheck::Fallback("route_or_bandwidth_policy"));
    }
    let active_setting = settings["routes"]["activeLocation"]
        .as_str()
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .unwrap_or("direct");
    let profile_id = requested_profile_id
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .unwrap_or(active_setting);

    let Some(profile) = store.get_route_profile(profile_id)? else {
        return Ok(RouteCheck::Fallback("route_or_bandwidth_policy"));
    };
    if settings["network"]["proxy"] == true {
        let ok_settings_proxy = profile_id == "settings-proxy"
            && profile["kind"].as_str() == Some("http_proxy")
            && profile["enabled"].as_bool().unwrap_or(true);
        if !ok_settings_proxy {
            return Ok(RouteCheck::Fallback("route_or_bandwidth_policy"));
        }
    }
    let kind = profile["kind"].as_str().unwrap_or("direct").to_string();
    let enabled = profile["enabled"].as_bool().unwrap_or(true);
    let healthcheck_url = profile["healthcheck_url"]
        .as_str()
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .map(str::to_owned);

    if kind == "direct" {
        return Ok(RouteCheck::Ready(ResolvedRoute {
            profile_id: "direct".into(),
            kind,
            proxy_url: None,
            verify_not_ip: None,
            healthcheck_url,
            vpn_name: String::new(),
            vpn_off: None,
        }));
    }
    if !enabled {
        return Ok(RouteCheck::Blocked(format!("Route profile '{profile_id}' is disabled.")));
    }
    if matches!(kind.as_str(), "http_proxy" | "socks5" | "docker_socks5") {
        if profile["credential_ref"].as_str().is_some_and(|s| !s.trim().is_empty()) {
            return Ok(RouteCheck::Fallback("route_requires_credentials"));
        }
        let endpoint = profile["endpoint"].as_str().map(str::trim).unwrap_or_default();
        if let Err(err) = validate_proxy_endpoint(&kind, endpoint) {
            return Ok(RouteCheck::Blocked(err));
        }
        return Ok(RouteCheck::Ready(ResolvedRoute {
            profile_id: profile_id.to_owned(),
            kind,
            proxy_url: Some(endpoint.to_owned()),
            verify_not_ip: None,
            healthcheck_url,
            vpn_name: String::new(),
            vpn_off: None,
        }));
    }
    if kind == "system_vpn" {
        let lower_id = profile_id.to_ascii_lowercase();
        if lower_id.contains("tailscale") {
            return Ok(RouteCheck::Fallback("tailscale_check_requires_python"));
        }
        if cfg!(target_os = "macos") {
            // Only the engine can list macOS tunnel interfaces.
            return Ok(RouteCheck::Fallback("macos_vpn_check_requires_python"));
        }
        let vpn_name = vpn_name(profile_id, profile["region"].as_str());
        let (verify_not_ip, vpn_off) = match (vpn.ready)(profile_id) {
            Ok(home_ip) => (home_ip, None),
            Err(detail) if may_go_direct(settings) => (None, Some(detail)),
            Err(detail) => return Ok(RouteCheck::Held { reason: off_reason(&vpn_name), detail }),
        };
        return Ok(RouteCheck::Ready(ResolvedRoute {
            profile_id: profile_id.to_owned(),
            kind,
            proxy_url: None,
            verify_not_ip,
            healthcheck_url,
            vpn_name,
            vpn_off,
        }));
    }
    if kind == "wireguard" {
        return Ok(RouteCheck::Fallback("wireguard_requires_python"));
    }
    Ok(RouteCheck::Fallback("unsupported_route_kind"))
}

pub(super) fn validate_proxy_endpoint(kind: &str, endpoint: &str) -> Result<(), String> {
    let parsed = Url::parse(endpoint).map_err(|_| format!("Invalid {kind} endpoint URL."))?;
    let expected = if kind == "http_proxy" { &["http", "https"][..] } else { &["socks5", "socks5h"][..] };
    if !expected.contains(&parsed.scheme()) {
        return Err(format!("Unsupported {kind} scheme '{}'.", parsed.scheme()));
    }
    if parsed.host_str().is_none() || parsed.port().is_none() {
        return Err(format!("{kind} endpoint must include host and port."));
    }
    if !parsed.username().is_empty() || parsed.password().is_some() {
        return Err(format!("{kind} endpoint must store credentials in keychain, not URL."));
    }
    Ok(())
}

/// "ExpressVPN" for the region "ExpressVPN · USA - Seattle", else the route's id.
fn vpn_name(profile_id: &str, region: Option<&str>) -> String {
    region
        .and_then(|region| region.split('·').next())
        .map(str::trim)
        .filter(|name| !name.is_empty())
        .unwrap_or(profile_id)
        .to_owned()
}

pub(super) fn parse_expressvpn_status(output: &str) -> (bool, bool) {
    let lower = output.to_ascii_lowercase();
    let logged_in = !lower.contains("not logged in") && !lower.contains("please log in") && !lower.contains("signed out");
    let connected = lower.lines().any(|line| line.trim().strip_prefix("connected to ").is_some_and(|region| !region.is_empty()));
    (logged_in, connected)
}

fn run_evpn(exe: &str, args: &[&str]) -> Result<String, String> {
    let mut cmd = Command::new(exe);
    cmd.args(args);
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        cmd.creation_flags(0x0800_0000);
    }
    let out = cmd.output().map_err(|e| format!("ExpressVPN CLI failed: {e}"))?;
    if !out.status.success() {
        let err = String::from_utf8_lossy(&out.stderr).trim().to_string();
        return Err(if err.is_empty() { "ExpressVPN service is not responding.".into() } else { err });
    }
    Ok(String::from_utf8_lossy(&out.stdout).to_string())
}

fn find_expressvpn_cli() -> Option<String> {
    #[cfg(windows)]
    let candidates = [
        r"C:\Program Files (x86)\ExpressVPN\services\ExpressVPN.CLI.exe",
        r"C:\Program Files\ExpressVPN\services\ExpressVPN.CLI.exe",
        r"C:\Program Files\ExpressVPN\expressvpnctl.exe",
        r"C:\Program Files (x86)\ExpressVPN\expressvpnctl.exe",
    ];
    #[cfg(not(windows))]
    let candidates = [
        "/usr/local/bin/expressvpnctl",
        "/usr/bin/expressvpnctl",
        "/opt/expressvpn/bin/expressvpnctl",
    ];
    for c in candidates {
        if std::path::Path::new(c).is_file() {
            return Some(c.to_string());
        }
    }
    None
}

/// Any location counts: the traffic is inside the VPN either way.
fn system_vpn_ready(profile_id: &str) -> Result<Option<String>, String> {
    if !system_vpn_up(profile_id) {
        return Err("no connected VPN adapter belongs to this route".into());
    }
    if !profile_id.to_ascii_lowercase().contains("expressvpn") {
        return Ok(None);
    }
    let _guard = EXPRESSVPN_CLI_LOCK.lock().map_err(|_| "ExpressVPN CLI lock poisoned")?;
    let exe = find_expressvpn_cli().ok_or("ExpressVPN CLI not found")?;
    expressvpn_on(&run_evpn(&exe, &["status"])?)?;
    let pub_ip = run_evpn(&exe, &["get", "pubip"]).ok().and_then(|s| {
        let t = s.trim();
        (!t.is_empty() && !t.eq_ignore_ascii_case("unknown") && t.len() <= 64).then(|| t.to_owned())
    });
    Ok(pub_ip)
}

fn expressvpn_on(status: &str) -> Result<(), String> {
    match parse_expressvpn_status(status) {
        (false, _) => Err("ExpressVPN is signed out".into()),
        (true, false) => Err("ExpressVPN is disconnected".into()),
        (true, true) => Ok(()),
    }
}

/// Whether the VPN app's network adapter for this route is connected right now.
pub(super) fn system_vpn_up(profile_id: &str) -> bool {
    adapter_matches_profile(profile_id, &detect_up_vpn_adapters())
}

pub(super) fn adapter_matches_profile(profile_id: &str, up_adapters: &[String]) -> bool {
    let specific: Vec<String> = profile_id
        .to_ascii_lowercase()
        .split(['-', '_', ' '])
        .filter(|t| t.len() >= 3 && !GENERIC_TOKENS.contains(t))
        .map(str::to_owned)
        .collect();
    if !specific.is_empty() {
        return up_adapters.iter().any(|name| specific.iter().any(|t| name.contains(t)));
    }
    if matches!(profile_id, "system_vpn" | "vpn") {
        return !up_adapters.is_empty();
    }
    false
}

#[cfg(windows)]
fn detect_up_vpn_adapters() -> Vec<String> {
    use windows_sys::Win32::Foundation::ERROR_BUFFER_OVERFLOW;
    use windows_sys::Win32::NetworkManagement::IpHelper::{
        GetAdaptersAddresses, GAA_FLAG_SKIP_ANYCAST, GAA_FLAG_SKIP_DNS_SERVER,
        GAA_FLAG_SKIP_MULTICAST, IP_ADAPTER_ADDRESSES_LH,
    };
    use windows_sys::Win32::NetworkManagement::Ndis::IfOperStatusUp;
    use windows_sys::Win32::Networking::WinSock::AF_UNSPEC;

    let flags = GAA_FLAG_SKIP_ANYCAST | GAA_FLAG_SKIP_MULTICAST | GAA_FLAG_SKIP_DNS_SERVER;
    let mut size: u32 = 16 * 1024;
    let mut buf = vec![0u8; size as usize];
    let mut rc = unsafe {
        GetAdaptersAddresses(AF_UNSPEC as u32, flags, std::ptr::null(), buf.as_mut_ptr() as *mut IP_ADAPTER_ADDRESSES_LH, &mut size)
    };
    if rc == ERROR_BUFFER_OVERFLOW && size > 0 && size <= 4 * 1024 * 1024 {
        buf.resize(size as usize, 0);
        rc = unsafe {
            GetAdaptersAddresses(AF_UNSPEC as u32, flags, std::ptr::null(), buf.as_mut_ptr() as *mut IP_ADAPTER_ADDRESSES_LH, &mut size)
        };
    }
    if rc != 0 {
        return Vec::new();
    }
    let mut out = Vec::new();
    let mut ptr = buf.as_ptr() as *const IP_ADAPTER_ADDRESSES_LH;
    while !ptr.is_null() {
        let row = unsafe { &*ptr };
        if row.OperStatus == IfOperStatusUp {
            let desc = unsafe { pwstr_to_string(row.Description) };
            let friendly = unsafe { pwstr_to_string(row.FriendlyName) };
            let combined = format!("{friendly} {desc}").to_ascii_lowercase();
            if VPN_ADAPTER_TOKENS.iter().any(|t| combined.contains(t)) {
                out.push(combined);
            }
        }
        ptr = row.Next;
    }
    out
}

#[cfg(windows)]
unsafe fn pwstr_to_string(p: *const u16) -> String {
    if p.is_null() {
        return String::new();
    }
    let mut len = 0;
    while *p.add(len) != 0 && len < 512 {
        len += 1;
    }
    String::from_utf16_lossy(std::slice::from_raw_parts(p, len))
}

#[cfg(not(windows))]
fn detect_up_vpn_adapters() -> Vec<String> {
    let mut out = Vec::new();
    if let Ok(entries) = std::fs::read_dir("/sys/class/net") {
        for entry in entries.flatten() {
            let name = entry.file_name().to_string_lossy().to_ascii_lowercase();
            let state = std::fs::read_to_string(entry.path().join("operstate")).unwrap_or_default();
            // 65534: a tunnel such as tun0 or wg0, whatever its name. Tunnels report "unknown" when up.
            let tunnel = std::fs::read_to_string(entry.path().join("type")).is_ok_and(|t| t.trim() == "65534");
            if matches!(state.trim(), "up" | "unknown") && (tunnel || VPN_ADAPTER_TOKENS.iter().any(|t| name.contains(t))) {
                out.push(name);
            }
        }
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn expressvpn_counts_at_any_location_but_not_signed_out() {
        assert_eq!(expressvpn_on("Connected to USA - Anchorage\n"), Ok(()));
        assert!(expressvpn_on("Not logged in").unwrap_err().contains("signed out"));
        assert!(expressvpn_on("Disconnected").unwrap_err().contains("disconnected"));
    }

    #[test]
    fn vpn_names_match_the_python_engine() {
        assert_eq!(vpn_name("sys-expressvpn-usa-seattle", Some("ExpressVPN · USA - Seattle")), "ExpressVPN");
        assert_eq!(vpn_name("sys-mullvad", Some("Mullvad")), "Mullvad");
        assert_eq!(vpn_name("sys-mullvad", Some(" · x")), "sys-mullvad");
        assert_eq!(vpn_name("sys-mullvad", None), "sys-mullvad");
    }

    #[test]
    fn proxy_validation_and_adapter_matching() {
        assert!(validate_proxy_endpoint("http_proxy", "http://127.0.0.1:8080").is_ok());
        assert!(validate_proxy_endpoint("socks5", "socks5://127.0.0.1:1080").is_ok());
        assert!(validate_proxy_endpoint("http_proxy", "http://user:pw@127.0.0.1:8080").is_err());
        assert!(validate_proxy_endpoint("http_proxy", "ftp://127.0.0.1:8080").is_err());
        assert!(adapter_matches_profile("sys-expressvpn-usa-anchorage", &["expressvpn wintun driver".into()]));
        assert!(!adapter_matches_profile("sys-expressvpn-usa-anchorage", &["mullvad wintun".into()]));
    }
}
