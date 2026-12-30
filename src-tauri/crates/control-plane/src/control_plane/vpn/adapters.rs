//! The network adapters of VPN apps that are connected now.

use serde_json::{json, Value};

#[derive(Debug, Clone, PartialEq, Eq)]
pub(crate) struct Adapter {
    pub name: String,
    pub description: String,
}

const TOKENS: &[&str] = &[
    "tunnel", "wintun", "wireguard", "tap", "vpn", "tailscale", "proton", "mullvad",
    "nord", "express", "cloudflare", "warp", "cyberghost", "ipvanish", "pia", "wgpia",
    "eddie", "airvpn", "ivpn", "ovpn", "surfshark", "windscribe",
];

fn of_a_vpn(text: &str) -> bool {
    let text = text.to_ascii_lowercase();
    TOKENS.iter().any(|token| text.contains(token))
}

/// What `vpn_detect_adapters` answers.
pub(super) fn listed() -> Value {
    connected().into_iter().map(|a| json!({ "name": a.name, "description": a.description, "status": "Up" })).collect()
}

/// Name and description in one, for comparing with a route's id.
pub(crate) fn names() -> Vec<String> {
    connected().into_iter().map(|a| format!("{} {}", a.name, a.description).to_ascii_lowercase()).collect()
}

#[cfg(windows)]
pub(crate) fn connected() -> Vec<Adapter> {
    use windows_sys::Win32::Foundation::ERROR_BUFFER_OVERFLOW;
    use windows_sys::Win32::NetworkManagement::IpHelper::{
        GetAdaptersAddresses, GAA_FLAG_SKIP_ANYCAST, GAA_FLAG_SKIP_DNS_SERVER, GAA_FLAG_SKIP_MULTICAST, IP_ADAPTER_ADDRESSES_LH,
    };
    use windows_sys::Win32::NetworkManagement::Ndis::IfOperStatusUp;
    use windows_sys::Win32::Networking::WinSock::AF_UNSPEC;

    let flags = GAA_FLAG_SKIP_ANYCAST | GAA_FLAG_SKIP_MULTICAST | GAA_FLAG_SKIP_DNS_SERVER;
    let mut size: u32 = 16 * 1024;
    let mut buf = vec![0u8; size as usize];
    // SAFETY: `buf` has `size` bytes; Windows writes no more and reports the size it needs.
    let ask = |buf: &mut Vec<u8>, size: &mut u32| unsafe {
        GetAdaptersAddresses(AF_UNSPEC as u32, flags, std::ptr::null(), buf.as_mut_ptr().cast(), size)
    };
    let mut code = ask(&mut buf, &mut size);
    if code == ERROR_BUFFER_OVERFLOW && size > 0 && size <= 4 * 1024 * 1024 {
        buf.resize(size as usize, 0);
        code = ask(&mut buf, &mut size);
    }
    if code != 0 {
        return Vec::new();
    }
    let mut out = Vec::new();
    let mut at = buf.as_ptr().cast::<IP_ADAPTER_ADDRESSES_LH>();
    while !at.is_null() {
        // SAFETY: the list Windows wrote into `buf`, which outlives this loop; the texts end in NUL.
        let (row, name, description) = unsafe { (&*at, text(&*(*at).FriendlyName.cast()), text(&*(*at).Description.cast())) };
        if row.OperStatus == IfOperStatusUp && (of_a_vpn(&name) || of_a_vpn(&description)) {
            out.push(Adapter { name, description });
        }
        at = row.Next;
    }
    out
}

#[cfg(target_os = "linux")]
pub(crate) fn connected() -> Vec<Adapter> {
    let Ok(entries) = std::fs::read_dir("/sys/class/net") else { return Vec::new() };
    entries.flatten().filter_map(|entry| {
        let name = entry.file_name().to_string_lossy().into_owned();
        let read = |file: &str| std::fs::read_to_string(entry.path().join(file)).unwrap_or_default().trim().to_ascii_lowercase();
        // 65534: a tunnel such as tun0 or wg0, whatever its name. Tunnels report "unknown" when up.
        let vpn = matches!(read("operstate").as_str(), "up" | "unknown") && (read("type") == "65534" || of_a_vpn(&name));
        vpn.then(|| Adapter { description: format!("Linux Virtual Interface ({name})"), name })
    }).collect()
}

#[cfg(not(any(windows, target_os = "linux")))]
pub(crate) fn connected() -> Vec<Adapter> {
    match super::program::run(std::path::Path::new("/sbin/ifconfig"), &[], std::time::Duration::from_secs(3)) {
        Ok(said) if said.code == 0 => in_ifconfig(&said.out),
        Ok(said) => {
            eprintln!("[VPN_ADAPTERS] ifconfig ended with {}", said.code);
            Vec::new()
        }
        Err(why) => {
            eprintln!("[VPN_ADAPTERS] ifconfig did not answer: {why:?}");
            Vec::new()
        }
    }
}

/// macOS keeps idle `utun` interfaces; only one with an IPv4 address carries a VPN.
#[cfg(any(test, not(any(windows, target_os = "linux"))))]
fn in_ifconfig(text: &str) -> Vec<Adapter> {
    let mut found: Vec<Adapter> = Vec::new();
    let mut now: Option<&str> = None;
    for line in text.lines() {
        if !line.starts_with(['\t', ' ']) {
            let flags = line.split_once('<').and_then(|(_, rest)| rest.split_once('>')).map_or("", |(flags, _)| flags);
            let up = ["UP", "RUNNING"].iter().all(|flag| flags.split(',').any(|f| f == *flag));
            now = line.split_once(':').map(|(name, _)| name.trim()).filter(|name| up && (name.starts_with("utun") || of_a_vpn(name)));
        } else if let Some(name) = now.filter(|_| line.trim_start().starts_with("inet ")) {
            found.push(Adapter { name: name.into(), description: format!("macOS Tunnel Interface ({name})") });
            now = None;
        }
    }
    found
}

#[cfg(windows)]
unsafe fn text(start: &u16) -> String {
    let start: *const u16 = start;
    let mut length = 0;
    while *start.add(length) != 0 && length < 512 {
        length += 1;
    }
    String::from_utf16_lossy(std::slice::from_raw_parts(start, length))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn on_a_mac_only_a_tunnel_with_an_address_counts() {
        let text = "lo0: flags=8049<UP,LOOPBACK,RUNNING,MULTICAST> mtu 16384\n\tinet 127.0.0.1 netmask 0xff000000\n\
            utun0: flags=8051<UP,POINTOPOINT,RUNNING,MULTICAST> mtu 1380\n\tinet6 fe80::1%utun0 prefixlen 64\n\
            utun4: flags=8051<UP,POINTOPOINT,RUNNING,MULTICAST> mtu 1280\n\tinet 100.64.0.1 --> 100.64.0.1\n\
            utun5: flags=8010<POINTOPOINT,MULTICAST> mtu 1280\n\tinet 100.64.0.2 --> 100.64.0.2\n";
        assert_eq!(in_ifconfig(text).into_iter().map(|a| a.name).collect::<Vec<_>>(), ["utun4"]);
    }
}
