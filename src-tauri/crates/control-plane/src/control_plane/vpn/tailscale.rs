//! Tailscale's own command-line program: its state and the exit node internet traffic leaves through.

use super::program::{NoRun, Programs, Said};
use serde_json::{json, Value};
use std::time::Duration;

pub(super) const NAME: &str = "tailscale";

fn none(installed: bool, error: Option<String>) -> Value {
    let mut answer = json!({ "installed": installed, "running": false, "exit_nodes": [], "active_exit_node": null });
    if let Some(error) = error {
        answer["error"] = json!(error);
    }
    answer
}

fn said_or(said: &Said, otherwise: &str) -> String {
    [&said.err, &said.out].into_iter().find(|text| !text.is_empty()).map_or(otherwise, |text| text.as_str()).trim().to_owned()
}

pub(super) fn status(programs: &Programs) -> Value {
    let said = match programs.run(NAME, &["status", "--json"], Duration::from_secs(6)) {
        Ok(said) => said,
        Err(NoRun::NotInstalled) => return none(false, None),
        Err(NoRun::TooLong) => return none(true, Some("Timed out waiting for Tailscale daemon.".into())),
        Err(NoRun::Failed(why)) => return none(true, Some(why)),
    };
    if said.code != 0 {
        return none(true, Some(said_or(&said, "Tailscale daemon is not running")));
    }
    match serde_json::from_str::<Value>(if said.out.is_empty() { "{}" } else { &said.out }) {
        Ok(data) => describe(&data),
        Err(why) => none(true, Some(format!("Invalid Tailscale status JSON: {why}"))),
    }
}

fn describe(data: &Value) -> Value {
    let text = |value: &Value| value.as_str().unwrap_or_default().to_owned();
    let exit = data["ExitNodeStatus"].as_object().filter(|exit| !exit.is_empty()).map(|_| &data["ExitNodeStatus"]);
    let active = exit.and_then(|exit| exit["ID"].as_str()).filter(|id| !id.is_empty());
    let mut nodes: Vec<Value> = data["Peer"].as_object().into_iter().flat_map(|peers| peers.values()).filter(|peer| peer["ExitNodeOption"] == true).map(|peer| {
        let dns = text(&peer["DNSName"]);
        let name = peer["HostName"].as_str().filter(|name| !name.is_empty()).unwrap_or(&dns);
        json!({
            "id": text(&peer["ID"]), "name": name.trim_end_matches('.'), "dns_name": dns.trim_end_matches('.'),
            "ip": peer["TailscaleIPs"][0].as_str().unwrap_or_default(), "online": peer["Online"] == true,
            "active": peer["ExitNode"] == true || active.is_some_and(|id| peer["ID"] == id),
            "country": text(&peer["Location"]["Country"]), "city": text(&peer["Location"]["City"]),
            "is_mullvad": dns.contains(".mullvad.ts.net"),
        })
    }).collect();
    nodes.sort_by_cached_key(|n| (n["active"] != true, n["online"] != true, text(&n["country"]), text(&n["city"]), text(&n["name"]).to_lowercase()));
    let state = text(&data["BackendState"]);
    json!({
        "installed": true, "running": state == "Running", "backend_state": state, "exit_nodes": nodes,
        "active_exit_node": exit.map(|exit| json!({
            "id": exit["ID"], "online": exit["Online"] == true,
            "ips": if exit["TailscaleIPs"].is_array() { exit["TailscaleIPs"].clone() } else { json!([]) },
        })),
    })
}

pub(super) fn set_exit_node(programs: &Programs, node: &str, allow_lan: bool) -> Result<Value, String> {
    let choice = format!("--exit-node={}", node.trim());
    let mut args = vec!["set", choice.as_str()];
    if !node.trim().is_empty() && allow_lan {
        args.push("--exit-node-allow-lan-access=true");
    }
    let said = programs.run(NAME, &args, Duration::from_secs(10)).map_err(|why| match why {
        NoRun::NotInstalled => "Tailscale CLI not found. Install Tailscale from tailscale.com first.".into(),
        NoRun::TooLong => "Tailscale: it did not answer in time".into(),
        NoRun::Failed(why) => format!("Tailscale: {why}"),
    })?;
    if said.code != 0 {
        return Err(format!("Tailscale: {}", said_or(&said, "Failed to update Tailscale exit node")));
    }
    Ok(status(programs))
}

/// Why internet traffic would not leave through Tailscale. Its adapter is up without an exit node too, so
/// anything that cannot be told counts as a reason.
pub(crate) fn exit_problem(programs: &Programs) -> Option<String> {
    let said = match programs.run(NAME, &["status", "--json"], Duration::from_secs(4)) {
        Ok(said) if said.code == 0 => said,
        Ok(_) => return Some("Tailscale daemon is not running.".into()),
        Err(NoRun::NotInstalled) => return Some("Tailscale CLI was not found on this machine.".into()),
        Err(_) => return Some("Tailscale did not say whether an Exit Node is active.".into()),
    };
    let Ok(data) = serde_json::from_str::<Value>(&said.out) else {
        return Some("Tailscale did not say whether an Exit Node is active.".into());
    };
    let state = data["BackendState"].as_str().filter(|state| !state.is_empty()).unwrap_or("not running");
    if state != "Running" {
        return Some(format!("Tailscale is {state}."));
    }
    match data["ExitNodeStatus"].as_object().filter(|exit| !exit.is_empty()) {
        None => Some("Tailscale is connected to your tailnet, but no Exit Node is active (internet traffic would bypass Tailscale).".into()),
        Some(exit) if exit.get("Online") != Some(&json!(true)) => Some("Selected Tailscale Exit Node is offline.".into()),
        Some(_) => None,
    }
}
