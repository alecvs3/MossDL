//! VPN apps through stand-in programs. The ones on this computer are never started.

use super::*;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU64, Ordering};

/// `answers`: what the program says for its last two words, one file each. Every call is written down.
pub(super) struct Fake(pub PathBuf);

impl Fake {
    pub fn new() -> Self {
        static SEQ: AtomicU64 = AtomicU64::new(0);
        let dir = std::env::temp_dir().join(format!("mossdl_vpn_{}_{}", std::process::id(), SEQ.fetch_add(1, Ordering::Relaxed)));
        std::fs::create_dir_all(&dir).unwrap();
        for name in ["expressvpnctl", "tailscale"] {
            // The file is named after the word asked for; `connect` and `disconnect` swap the status.
            let (file, script) = if cfg!(windows) {
                (format!("{name}.cmd"), format!("@echo off\r\necho {name} %*>>\"%~dp0calls\"\r\nset w=%1\r\nif \"%1\"==\"-t\" set w=%3\r\nif \"%w%\"==\"get\" set w=%4\r\n\
                    if exist \"%~dp0after-%w%\" copy /y \"%~dp0after-%w%\" \"%~dp0{name}-status\" >nul\r\nif exist \"%~dp0{name}-%w%\" type \"%~dp0{name}-%w%\"\r\n\
                    if exist \"%~dp0fail-%w%\" exit /b 1\r\nexit /b 0\r\n"))
            } else {
                (name.to_owned(), format!("#!/bin/sh\nd=$(dirname \"$0\")\necho \"{name} $*\" >> \"$d/calls\"\nw=$1\n[ \"$1\" = -t ] && w=$3\n[ \"$w\" = get ] && w=$4\n\
                    [ -f \"$d/after-$w\" ] && cp \"$d/after-$w\" \"$d/{name}-status\"\n[ -f \"$d/{name}-$w\" ] && cat \"$d/{name}-$w\"\n[ -f \"$d/fail-$w\" ] && exit 1\nexit 0\n"))
            };
            std::fs::write(dir.join(&file), script).unwrap();
            #[cfg(unix)]
            std::fs::set_permissions(dir.join(&file), std::os::unix::fs::PermissionsExt::from_mode(0o755)).unwrap();
        }
        Self(dir)
    }

    pub fn says(&self, file: &str, text: &str) -> &Self {
        std::fs::write(self.0.join(file), text).unwrap();
        self
    }

    fn calls(&self) -> String {
        std::fs::read_to_string(self.0.join("calls")).unwrap_or_default().replace('"', "")
    }

    pub fn programs(&self) -> Programs {
        Programs::in_folder(&self.0)
    }
}

impl Drop for Fake {
    fn drop(&mut self) {
        let _ = std::fs::remove_dir_all(&self.0);
    }
}

const ON: &str = "Connected to usa-new-york\n\nProtocol in use: LightwayUdp\nNetwork Lock: enabled when connected\nSplit Tunnel: disabled\n";
const OFF: &str = "Disconnected\n\nLocation: Smart (canada-vancouver)\n";

fn express() -> Fake {
    let fake = Fake::new();
    fake.says("expressvpnctl-status", OFF).says("expressvpnctl-regions", "smart\nusa-new-york\nindia-(via-uk)\n").says("expressvpnctl-pubip", "192.0.2.9\n")
        .says("expressvpnctl-vpnip", "Unknown\n").says("expressvpnctl-connectionstate", "Connected\n").says("after-connect", ON).says("after-disconnect", OFF);
    fake
}

#[test]
fn without_a_stand_in_no_program_is_found() {
    assert_eq!(Programs::in_folder(Path::new("nowhere")).find("expressvpnctl"), None);
    assert!(std::env::var_os("MOSSDL_TEST_VPN_PROGRAMS").is_some() || Programs::system().find("expressvpnctl").is_none(), "a test may reach the real ExpressVPN");
}

#[test]
fn expressvpn_says_where_it_is() {
    let fake = express();
    let off = expressvpn::status(&fake.programs(), true, false);
    assert_eq!((&off["logged_in"], &off["connected"], &off["vpn_ip"], &off["pub_ip"]), (&json!(true), &json!(false), &json!(""), &json!("192.0.2.9")));
    assert_eq!(off["regions"], json!(["usa-new-york", "india-(via-uk)"]));
    let on = expressvpn::connect(&fake.programs(), Some("usa-new-york")).unwrap();
    assert_eq!((&on["connected"], &on["region"], &on["protocol"]), (&json!(true), &json!("usa-new-york"), &json!("LightwayUdp")));
    fake.says("expressvpnctl-status", "service is not running").says("fail-status", "");
    assert_eq!(expressvpn::state(&fake.programs())["error"], "service is not running");
}

#[test]
fn a_saved_location_is_connected_by_its_own_name_and_an_open_connection_is_kept() {
    let fake = express();
    assert!(expressvpn::connect_saved(&fake.programs(), "sys-expressvpn-atlantis").unwrap_err().contains("unavailable"));
    assert!(!fake.calls().contains("connect "), "nothing was connected: {}", fake.calls());
    let after = "Connected to india-(via-uk)\n";
    fake.says("after-connect", after);
    assert_eq!(expressvpn::connect_saved(&fake.programs(), "sys-expressvpn-expressvpn-india-via-uk").unwrap().0.as_deref(), Some("india-(via-uk)"));
    assert!(fake.calls().contains("connect india-(via-uk)"));
    assert_eq!(expressvpn::connect_saved(&fake.programs(), "sys-expressvpn-india-via-uk").unwrap().0, None);
    fake.says("expressvpnctl-status", "Not logged in\n");
    assert!(expressvpn::connect_saved(&fake.programs(), "sys-expressvpn-smart").unwrap_err().contains("sign in"));
}

#[test]
fn the_activation_code_is_not_on_the_command_line_and_its_file_goes() {
    let fake = express();
    expressvpn::log_in(&fake.programs(), " AB CD ").unwrap();
    let calls = fake.calls();
    assert!(!calls.contains("ABCD"));
    let file = calls.lines().find_map(|line| line.split_once("login ")).unwrap().1.trim().trim_matches('"').to_owned();
    assert!(file.ends_with(".txt") && !Path::new(&file).exists(), "{file}");
    assert!(expressvpn::log_in(&fake.programs(), "  ").is_err());
}

#[test]
fn a_program_that_hangs_is_ended() {
    let fake = Fake::new();
    if cfg!(windows) {
        fake.says("tailscale.cmd", "@ping -n 30 127.0.0.1 >nul\r\n");
    } else {
        fake.says("tailscale", "#!/bin/sh\nsleep 30\n");
    }
    let began = Instant::now();
    assert!(matches!(fake.programs().run("tailscale", &[], Duration::from_millis(300)), Err(program::NoRun::TooLong)));
    assert!(began.elapsed() < Duration::from_secs(10));
}

#[test]
fn tailscale_without_an_exit_node_is_no_vpn() {
    let fake = Fake::new();
    let state = |exit: Value| json!({ "BackendState": "Running", "ExitNodeStatus": exit, "Peer": {
        "b": { "ID": "2", "HostName": "b", "ExitNodeOption": true, "Online": true, "TailscaleIPs": ["100.64.0.2"], "Location": { "Country": "Sweden", "City": "Malmo" } },
        "a": { "ID": "1", "DNSName": "a.mullvad.ts.net.", "ExitNodeOption": true, "TailscaleIPs": ["100.64.0.1"] }, "c": { "ID": "3" } } }).to_string();
    fake.says("tailscale-status", &state(Value::Null));
    assert!(tailscale::exit_problem(&fake.programs()).unwrap().contains("no Exit Node"));
    fake.says("tailscale-status", &state(json!({ "ID": "1", "Online": false })));
    assert!(tailscale::exit_problem(&fake.programs()).unwrap().contains("offline"));
    fake.says("tailscale-status", &state(json!({ "ID": "1", "Online": true })));
    assert_eq!(tailscale::exit_problem(&fake.programs()), None);
    let nodes = &tailscale::status(&fake.programs())["exit_nodes"];
    assert_eq!((&nodes[0]["name"], &nodes[0]["is_mullvad"], &nodes[1]["city"], nodes.as_array().unwrap().len()), (&json!("a.mullvad.ts.net"), &json!(true), &json!("Malmo"), 2));
    fake.says("tailscale-status", "nonsense");
    assert!(tailscale::exit_problem(&fake.programs()).is_some(), "what cannot be told is not taken for a VPN");
    tailscale::set_exit_node(&fake.programs(), "100.64.0.2", true).unwrap();
    assert!(fake.calls().contains("--exit-node-allow-lan-access"));
}
