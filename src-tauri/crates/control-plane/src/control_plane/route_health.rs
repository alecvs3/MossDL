//! Whether a route works, and which address the internet sees over it. The words are those of `engine/routes.py`.

use super::direct_transfer::wireguard_app_up;
use super::route_rpc::{through, with_sign_in};
use super::router::RustControlPlane;
use super::store::RustTaskStore;
use super::tunnels::{runs_here, NoTunnel};
use super::vpn::{expressvpn, tailscale};
use super::wave4_rpc::now_secs;
use crate::archive::ranges::{Way, Web};
use serde_json::{json, Value};
use std::collections::HashMap;
use std::net::{TcpStream, ToSocketAddrs};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

const ADDRESS: &str = "https://api.ipify.org?format=json";
const KEEP: Duration = Duration::from_secs(15);

pub(super) enum NoCheck {
    Engine(&'static str),
    Failed(String),
}

/// The address seen, and what is wrong although there is one.
type Seen = (Option<String>, Option<String>);

type Last = Arc<Mutex<Option<(Instant, Value)>>>;

/// The last answers. Checks of one route at the same time share one.
#[derive(Default)]
pub(super) struct Checks(Mutex<HashMap<String, Last>>);

impl Checks {
    fn of(&self, id: &str) -> Last {
        Arc::clone(self.0.lock().unwrap_or_else(|p| p.into_inner()).entry(id.to_owned()).or_default())
    }

    pub fn forget(&self, id: &str) {
        self.0.lock().unwrap_or_else(|p| p.into_inner()).remove(id);
    }
}

impl RustControlPlane {
    pub(super) fn check_route(&self, store: &RustTaskStore, id: &str) -> Result<Value, NoCheck> {
        self.check_route_as(store, id, false, None)
    }

    /// Checked now, whatever was seen before. `express` is ExpressVPN's state when it was just asked for.
    pub(super) fn check_route_now(&self, store: &RustTaskStore, id: &str, express: Option<&Value>) -> Result<Value, NoCheck> {
        self.check_route_as(store, id, true, express)
    }

    /// The address last seen over a working route.
    pub(super) fn last_address(&self, id: &str) -> Option<String> {
        let last = self.route_checks.of(id);
        let last = last.lock().unwrap_or_else(|p| p.into_inner());
        last.as_ref().filter(|(_, answer)| answer["healthy"] == true).and_then(|(_, answer)| answer["public_ip"].as_str().map(String::from))
    }

    fn check_route_as(&self, store: &RustTaskStore, id: &str, fresh: bool, express: Option<&Value>) -> Result<Value, NoCheck> {
        let route = store.get_route_profile(id).map_err(NoCheck::Failed)?.ok_or_else(|| NoCheck::Failed("route profile not found".into()))?;
        let last = self.route_checks.of(id);
        let mut last = last.lock().unwrap_or_else(|p| p.into_inner());
        if let Some((_, answer)) = last.as_ref().filter(|(at, _)| !fresh && at.elapsed() < KEEP) {
            return Ok(answer.clone());
        }
        let now = now_secs();
        let (healthy, ip, error) = match self.look(&route, id, fresh, express) {
            Ok((ip, problem)) => (problem.is_none(), ip, problem),
            Err(NoCheck::Failed(why)) => (false, None, Some(why)),
            Err(engine) => return Err(engine),
        };
        let answer = json!({ "profile_id": id, "healthy": healthy, "checked_at": now, "public_ip": ip, "error": error });
        *last = Some((Instant::now(), answer.clone()));
        Ok(answer)
    }

    /// The address seen over the route, or why it does not work.
    fn look(&self, route: &Value, id: &str, fresh: bool, express: Option<&Value>) -> Result<Seen, NoCheck> {
        let text = |key: &str| route[key].as_str().map(str::trim).filter(|v| !v.is_empty());
        let (kind, target) = (text("kind").unwrap_or("direct"), text("healthcheck_url").unwrap_or(ADDRESS));
        let lower = id.to_lowercase();
        match kind {
            "direct" => seen(Way::plain(None), target, 3, false).map(works).map_err(|why| NoCheck::Failed(format!("Host internet unreachable: {why}"))),
            "wireguard" if runs_here(route) => {
                let down = |why: String| NoCheck::Failed(format!("Tunnel unavailable: {why}"));
                let socks = self.tunnels.ensure(route, None).map_err(|why| match why {
                    NoTunnel::Engine(reason) => NoCheck::Engine(reason),
                    NoTunnel::Failed(why) => down(why),
                })?;
                seen(Way::plain(Some(format!("socks5h://{socks}"))), target, 8, true).map(works).map_err(down)
            }
            "wireguard" | "system_vpn" => {
                if kind == "wireguard" && !wireguard_app_up(id) {
                    return Err(NoCheck::Failed(format!("WireGuard tunnel '{id}' is not active on Windows. Start the tunnel in your WireGuard app.")));
                }
                let up = self.direct.vpn_probe().up;
                if kind == "system_vpn" && !up(id) {
                    return Err(NoCheck::Failed(format!("System VPN '{id}' adapter is disconnected or not installed. Please connect in your VPN app.")));
                }
                // Its adapter is up without an exit node too, and then everything leaves directly.
                if let Some(why) = lower.contains("tailscale").then(|| tailscale::exit_problem(&self.vpn.programs)).flatten() {
                    return Err(NoCheck::Failed(why));
                }
                let home = if lower.contains("expressvpn") {
                    let now = express.cloned().unwrap_or_else(|| self.vpn.express_now(fresh));
                    express_problem(&now, id, text("region")).map_err(NoCheck::Failed)?
                } else {
                    None
                };
                let ip = seen(Way::plain(None), target, 4, false).map_err(|why| NoCheck::Failed(format!("VPN adapter active but internet check failed: {why}")))?;
                let leak = ip.is_some() && ip == home;
                Ok((ip, leak.then(|| "ExpressVPN split-tunnel leak detected: MossDL traffic is exiting via your home ISP IP instead of ExpressVPN.".to_owned())))
            }
            _ => {
                let endpoint = text("endpoint").unwrap_or_default();
                answers(endpoint).map_err(NoCheck::Failed)?;
                let secret = match text("credential_ref") {
                    Some(_) if !self.secrets.available() => return Err(NoCheck::Engine("keychain_needs_python")),
                    Some(reference) => self.secrets.resolve(reference).map_err(NoCheck::Failed)?,
                    None => None,
                };
                let tor = lower.contains("tor") || endpoint.contains(":9050") || endpoint.contains(":9150");
                through(kind, &with_sign_in(endpoint, secret.as_deref()))
                    .and_then(|way| seen(way, target, if tor { 15 } else { 4 }, true)).map(works).map_err(NoCheck::Failed)
            }
        }
    }
}

fn works(ip: Option<String>) -> Seen {
    (ip, None)
}

/// The home address when ExpressVPN is connected where this route wants it, else what is wrong.
fn express_problem(now: &Value, id: &str, region: Option<&str>) -> Result<Option<String>, String> {
    if now["installed"] != true {
        return Ok(None); // the adapter is another program's
    }
    if now["connected"] != true {
        return Err("ExpressVPN is disconnected. Connect in MossDL or the ExpressVPN app.".into());
    }
    let (place, at) = (expressvpn::place_of(id), now["region"].as_str().unwrap_or_default());
    if !at.is_empty() && !expressvpn::is_smart(place) && expressvpn::slug(at) != place {
        return Err(format!("ExpressVPN is connected to '{at}', not '{}'.", region.unwrap_or(place)));
    }
    Ok(now["pub_ip"].as_str().filter(|ip| !ip.is_empty()).map(String::from))
}

/// A proxy that is not there is told apart quickly from one that does not work.
fn answers(endpoint: &str) -> Result<(), String> {
    let Some((host, port)) = url::Url::parse(endpoint).ok().and_then(|u| Some((u.host_str()?.trim_matches(['[', ']']).to_owned(), u.port_or_known_default()?))) else {
        return Ok(());
    };
    let reached = (host.as_str(), port).to_socket_addrs().and_then(|mut found| {
        let first = found.next().ok_or(std::io::ErrorKind::NotFound)?;
        TcpStream::connect_timeout(&first, Duration::from_millis(1200))
    });
    reached.map(drop).map_err(|why| format!("Endpoint unreachable on {host}:{port} ({why}). Verify proxy is running."))
}

/// The address the check's page names. `any_text`: it may also be the whole answer.
fn seen(way: Way, target: &str, seconds: u64, any_text: bool) -> Result<Option<String>, String> {
    let (status, body) = Web::new(way)?.ask(|client| client.get(target), Duration::from_secs(seconds))?;
    if status >= 400 {
        return Err(format!("HTTP {status}"));
    }
    let body = String::from_utf8_lossy(&body[..body.len().min(4096)]).into_owned();
    if body.trim_start().starts_with('{') {
        let told: Value = serde_json::from_str(&body).map_err(|_| "the answer cannot be read")?;
        return Ok(told["ip"].as_str().map(String::from));
    }
    Ok(Some(body.trim().to_owned()).filter(|text| any_text && !text.is_empty()))
}
