//! A Tor Browser or Tor service on this computer. A new user name makes Tor use another circuit.

use serde_json::{json, Value};
use std::net::{Ipv4Addr, SocketAddr, TcpStream};
use std::time::Duration;

pub(super) fn detect() -> Value {
    let found: Vec<Value> = [(9150u16, "Tor Browser (9150)"), (9050, "Tor Daemon (9050)")].into_iter().map(|(port, label)| {
        let address = SocketAddr::from((Ipv4Addr::LOCALHOST, port));
        let running = TcpStream::connect_timeout(&address, Duration::from_millis(400)).is_ok();
        json!({ "port": port, "label": label, "endpoint": format!("socks5://127.0.0.1:{port}"), "running": running })
    }).collect();
    json!({ "instances": found })
}

pub(super) fn new_sign_in() -> Result<String, String> {
    let mut random = [0u8; 8];
    getrandom::fill(&mut random).map_err(|e| format!("rng failed: {e}"))?;
    Ok(format!("mossdl-{}:rot", random.map(|byte| format!("{byte:02x}")).concat()))
}
