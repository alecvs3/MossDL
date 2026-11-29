//! RFC 8305 family-interleaving DNS resolver with TTL-bounded address cache.
//!
//! Interleaves IPv6 and IPv4 addresses and caches DNS answers for `CACHE_TTL`
//! so subsequent range connections skip redundant OS `getaddrinfo` lookups.
//! Actual TCP Happy Eyeballs racing is delegated to hyper/reqwest's native
//! `happy_eyeballs_timeout`, which races AND keeps the winning socket instead
//! of opening and discarding a throwaway port-443 connection.
use reqwest::dns::{Addrs, Name, Resolve, Resolving};
use std::collections::HashMap;
use std::net::{IpAddr, SocketAddr};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

/// How long resolved & interleaved DNS answers stay cached per hostname.
const CACHE_TTL: Duration = Duration::from_secs(5 * 60);

#[derive(Default)]
pub struct HappyEyeballsResolver {
    winners: Arc<Mutex<HashMap<String, (IpAddr, Instant)>>>,
    dns_cache: Arc<Mutex<HashMap<String, (Vec<IpAddr>, Instant)>>>,
}

impl HappyEyeballsResolver {
    fn cached_addrs(&self, host: &str) -> Option<Vec<IpAddr>> {
        let mut map = self.dns_cache.lock().unwrap_or_else(|p| p.into_inner());
        match map.get(host) {
            Some((ips, at)) if at.elapsed() < CACHE_TTL => Some(ips.clone()),
            Some(_) => {
                map.remove(host);
                None
            }
            None => None,
        }
    }

    fn store_addrs(&self, host: &str, ips: Vec<IpAddr>) {
        let mut map = self.dns_cache.lock().unwrap_or_else(|p| p.into_inner());
        if map.len() >= 256 {
            let now = Instant::now();
            map.retain(|_, (_, at)| now.duration_since(*at) < CACHE_TTL);
        }
        map.insert(host.to_string(), (ips, Instant::now()));
    }

    #[cfg(test)]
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

    #[cfg(test)]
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
#[cfg_attr(not(test), allow(dead_code))]
pub fn promote(mut ordered: Vec<IpAddr>, winner: IpAddr) -> Vec<IpAddr> {
    if let Some(pos) = ordered.iter().position(|&ip| ip == winner) {
        ordered.remove(pos);
        ordered.insert(0, winner);
    }
    ordered
}

impl Resolve for HappyEyeballsResolver {
    fn resolve(&self, name: Name) -> Resolving {
        let host = name.as_str().to_ascii_lowercase();
        let resolver = HappyEyeballsResolver {
            winners: self.winners.clone(),
            dns_cache: self.dns_cache.clone(),
        };
        Box::pin(async move {
            let final_ips = if let Some(cached) = resolver.cached_addrs(&host) {
                cached
            } else {
                let looked_up: Vec<IpAddr> = tokio::net::lookup_host((host.as_str(), 0))
                    .await?
                    .map(|sa| sa.ip())
                    .collect();
                let ordered = interleave_families(&looked_up);
                if !ordered.is_empty() && !ordered.iter().all(|ip| ip.is_loopback()) {
                    resolver.store_addrs(&host, ordered.clone());
                }
                ordered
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

    #[test]
    fn dns_cache_stores_and_returns_interleaved_addrs() {
        let resolver = HappyEyeballsResolver::default();
        let ips = vec![
            IpAddr::V6("2001:db8::1".parse().unwrap()),
            IpAddr::V4(Ipv4Addr::new(1, 1, 1, 1)),
        ];
        resolver.store_addrs("cdn.example", ips.clone());
        assert_eq!(resolver.cached_addrs("cdn.example"), Some(ips));
    }
}
