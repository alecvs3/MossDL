//! RFC 8305 Happy Eyeballs DNS & TCP connect racer with winning-IP cache.
//!
//! When a CDN returns multiple A/AAAA addresses and the first address is dead
//! or blackholed, hyper's sequential connect loop can stall for 15 s per new
//! connection. This resolver interleaves IPv6/IPv4 addresses, races staggered
//! TCP connects on port 443 for multi-homed public hosts, and caches the
//! fastest responding IP for `CACHE_TTL` so subsequent connections connect
//! immediately. Single-address and loopback hosts bypass racing completely.
use reqwest::dns::{Addrs, Name, Resolve, Resolving};
use std::collections::HashMap;
use std::net::{IpAddr, SocketAddr};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};
use tokio::net::TcpStream;
use tokio::task::JoinSet;

/// How long a winning IP stays pinned to the front of a host's address list.
const CACHE_TTL: Duration = Duration::from_secs(5 * 60);
/// RFC 8305 stagger delay between successive address-family connection attempts.
const STAGGER: Duration = Duration::from_millis(250);
/// Overall cap on a Happy Eyeballs race before falling back to interleaved order.
const RACE_TIMEOUT: Duration = Duration::from_secs(2);
/// Maximum distinct candidates raced for one host.
const MAX_RACE_CANDIDATES: usize = 6;

#[derive(Default)]
pub struct HappyEyeballsResolver {
    winners: Arc<Mutex<HashMap<String, (IpAddr, Instant)>>>,
}

impl HappyEyeballsResolver {
    fn cached_winner(&self, host: &str) -> Option<IpAddr> {
        let mut map = self.winners.lock().unwrap_or_else(|p| p.into_inner());
        match map.get(host) {
            Some(&(ip, at)) if at.elapsed() < CACHE_TTL => Some(ip),
            Some(_) => {
                map.remove(host);
                None
            }
            None => None,
        }
    }

    fn record_winner(&self, host: &str, ip: IpAddr) {
        let mut map = self.winners.lock().unwrap_or_else(|p| p.into_inner());
        if map.len() >= 256 {
            let now = Instant::now();
            map.retain(|_, (_, at)| now.duration_since(*at) < CACHE_TTL);
        }
        map.insert(host.to_string(), (ip, Instant::now()));
    }
}

/// RFC 8305 family interleaving: alternate IPv6 and IPv4, deduplicating IPs.
pub fn interleave_families(addrs: &[IpAddr]) -> Vec<IpAddr> {
    let mut v6 = Vec::new();
    let mut v4 = Vec::new();
    for &ip in addrs {
        match ip {
            IpAddr::V6(_) if !v6.contains(&ip) => v6.push(ip),
            IpAddr::V4(_) if !v4.contains(&ip) => v4.push(ip),
            _ => {}
        }
    }
    let mut out = Vec::with_capacity(v6.len() + v4.len());
    let mut i6 = v6.into_iter();
    let mut i4 = v4.into_iter();
    loop {
        match (i6.next(), i4.next()) {
            (Some(a), Some(b)) => {
                out.push(a);
                out.push(b);
            }
            (Some(a), None) => out.push(a),
            (None, Some(b)) => out.push(b),
            (None, None) => break,
        }
    }
    out
}

/// Promote `winner` to the front of `ordered` if present.
pub fn promote(mut ordered: Vec<IpAddr>, winner: IpAddr) -> Vec<IpAddr> {
    if let Some(pos) = ordered.iter().position(|&ip| ip == winner) {
        ordered.remove(pos);
        ordered.insert(0, winner);
    }
    ordered
}

/// Race staggered TCP connects to `targets`, returning the first address that connects.
async fn race_targets(targets: &[SocketAddr], stagger: Duration, timeout: Duration) -> Option<SocketAddr> {
    if targets.len() <= 1 {
        return targets.first().copied();
    }
    let race = async {
        let mut set = JoinSet::new();
        for (idx, &addr) in targets.iter().take(MAX_RACE_CANDIDATES).enumerate() {
            let delay = stagger.saturating_mul(idx as u32);
            set.spawn(async move {
                if !delay.is_zero() {
                    tokio::time::sleep(delay).await;
                }
                TcpStream::connect(addr).await.ok().map(|_| addr)
            });
        }
        while let Some(joined) = set.join_next().await {
            if let Ok(Some(winner)) = joined {
                set.abort_all();
                return Some(winner);
            }
        }
        None
    };
    tokio::time::timeout(timeout, race).await.ok().flatten()
}

impl Resolve for HappyEyeballsResolver {
    fn resolve(&self, name: Name) -> Resolving {
        let host = name.as_str().to_ascii_lowercase();
        let winners = self.winners.clone();
        Box::pin(async move {
            let looked_up: Vec<IpAddr> = tokio::net::lookup_host((host.as_str(), 0))
                .await?
                .map(|sa| sa.ip())
                .collect();
            let ordered = interleave_families(&looked_up);
            let final_ips = if ordered.len() <= 1 || ordered.iter().all(|ip| ip.is_loopback()) {
                ordered
            } else {
                let resolver = HappyEyeballsResolver { winners: winners.clone() };
                if let Some(cached) = resolver.cached_winner(&host) {
                    if ordered.contains(&cached) {
                        promote(ordered, cached)
                    } else {
                        ordered
                    }
                } else {
                    let targets: Vec<SocketAddr> = ordered.iter().map(|&ip| SocketAddr::new(ip, 443)).collect();
                    if let Some(winner) = race_targets(&targets, STAGGER, RACE_TIMEOUT).await {
                        resolver.record_winner(&host, winner.ip());
                        promote(ordered, winner.ip())
                    } else {
                        ordered
                    }
                }
            };
            let addrs: Addrs = Box::new(final_ips.into_iter().map(|ip| SocketAddr::new(ip, 0)));
            Ok(addrs)
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::net::{Ipv4Addr, Ipv6Addr};
    use tokio::net::TcpListener;

    #[test]
    fn interleave_families_alternates_v6_and_v4_without_duplicates() {
        let v6a = IpAddr::V6(Ipv6Addr::LOCALHOST);
        let v6b = IpAddr::V6("2001:db8::1".parse().unwrap());
        let v4a = IpAddr::V4(Ipv4Addr::new(1, 1, 1, 1));
        let v4b = IpAddr::V4(Ipv4Addr::new(8, 8, 8, 8));
        let interleaved = interleave_families(&[v4a, v4b, v6a, v4a, v6b]);
        assert_eq!(interleaved, vec![v6a, v4a, v6b, v4b]);
    }

    #[test]
    fn winner_is_promoted_to_front_and_cached() {
        let resolver = HappyEyeballsResolver::default();
        let a = IpAddr::V4(Ipv4Addr::new(10, 0, 0, 1));
        let b = IpAddr::V4(Ipv4Addr::new(10, 0, 0, 2));
        resolver.record_winner("cdn.example", b);
        assert_eq!(resolver.cached_winner("cdn.example"), Some(b));
        assert_eq!(promote(vec![a, b], b), vec![b, a]);
    }

    #[tokio::test]
    async fn race_picks_live_listener_over_closed_port() {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let live = listener.local_addr().unwrap();
        // Reserve and drop a listener to obtain a closed loopback port.
        let dead = {
            let tmp = TcpListener::bind("127.0.0.1:0").await.unwrap();
            tmp.local_addr().unwrap()
        };
        let winner = race_targets(&[dead, live], Duration::from_millis(20), Duration::from_secs(2)).await;
        assert_eq!(winner, Some(live));
    }
}
