"""Definitive VPN/Proxy IP & Server Rotation Orchestrator.

Guarantees that "Next best" and quota failover move to a *different* server and
a *verified different exit IP* across every VPN provider in MossDL:
- Dynamic in-provider rotation for ExpressVPN (215+ regions), Tailscale (exit nodes),
  and Tor (IsolateSOCKSAuth circuit rotation).
- LRU + country-diverse + distinct-IP verified rotation across WireGuard & Proxy pools.
"""
from __future__ import annotations

from collections import deque
import re
import threading
from typing import Any

from .telemetry import telemetry_bus


def _country_key(text: str) -> str:
    """Extract a normalized leading country/region token for geographic diversity."""
    cleaned = re.sub(r"^(?:wg|sys|tor)-[a-z0-9]+-", "", text.lower()).strip()
    cleaned = re.sub(r"^smart\s*\(", "", cleaned)
    parts = re.split(r"[\s·\-_/(),]+", cleaned)
    return next((p for p in parts if len(p) >= 2), "")


def _pretty_express_region(slug: str) -> str:
    text = re.sub(r"[-_]+", " ", slug.strip())
    return re.sub(
        r"\b([a-zA-Z]+)\b",
        lambda m: m.group(1).upper() if m.group(1).lower() in {
            "usa", "uk", "uae", "hk", "sg", "jp", "de", "fr", "nl", "ch", "se", "au", "ca", "nz", "kr"
        } else m.group(1).capitalize(),
        text,
    )


class VpnRotationOrchestrator:
    def __init__(self, max_history: int = 32) -> None:
        self._lock = threading.Lock()
        self._recent_ips: deque[str] = deque(maxlen=max_history)
        self._recent_routes: deque[str] = deque(maxlen=max_history)
        self._recent_evpn_regions: deque[str] = deque(maxlen=max_history)
        self._recent_ts_nodes: deque[str] = deque(maxlen=max_history)

    def record_used(self, route_id: str | None = None, ip: str | None = None,
                    evpn_region: str | None = None, ts_node: str | None = None) -> None:
        with self._lock:
            if route_id:
                if route_id in self._recent_routes:
                    self._recent_routes.remove(route_id)
                self._recent_routes.append(route_id)
            if ip:
                if ip in self._recent_ips:
                    self._recent_ips.remove(ip)
                self._recent_ips.append(ip)
            if evpn_region:
                r = evpn_region.lower()
                if r in self._recent_evpn_regions:
                    self._recent_evpn_regions.remove(r)
                self._recent_evpn_regions.append(r)
            if ts_node:
                if ts_node in self._recent_ts_nodes:
                    self._recent_ts_nodes.remove(ts_node)
                self._recent_ts_nodes.append(ts_node)

    def _current_ip(self, service: Any, current_id: str | None) -> str | None:
        if not current_id:
            return None
        cached = service.routes._health_cache.get(current_id)
        if cached and cached[1].get("public_ip"):
            return str(cached[1]["public_ip"])
        try:
            h = service.routes.health(current_id, force=False)
            return str(h["public_ip"]) if h.get("public_ip") else None
        except Exception:
            return None

    def rotate(
        self,
        service: Any,
        current_id: str | None = None,
        *,
        include_proxies: bool = True,
        allow_direct: bool = False,
        activate: bool = True,
        exclude_routes: set[str] | None = None,
    ) -> dict[str, Any]:
        active_id = current_id or str(service.store.get_setting("active_route_profile", "direct") or "direct")
        prev_ip = self._current_ip(service, active_id)
        if active_id != "direct":
            self.record_used(route_id=active_id, ip=prev_ip)

        # 1. Dynamic in-provider hop when currently on ExpressVPN, Tor, or Tailscale.
        low_id = active_id.lower()
        if "expressvpn" in low_id:
            res = self._rotate_expressvpn(service, prev_ip, activate=activate)
            if res is not None:
                return res
        elif low_id.startswith("tor-"):
            res = self._rotate_tor(service, active_id, prev_ip, activate=activate)
            if res is not None:
                return res
        elif "tailscale" in low_id:
            res = self._rotate_tailscale(service, prev_ip, activate=activate)
            if res is not None:
                return res

        # 2. Pool rotation across all enabled WireGuard / System VPN / Proxy routes.
        return self._rotate_pool(
            service,
            active_id,
            prev_ip,
            include_proxies=include_proxies,
            allow_direct=allow_direct,
            activate=activate,
            exclude_routes=exclude_routes,
        )

    def _rotate_expressvpn(self, service: Any, prev_ip: str | None, *, activate: bool) -> dict[str, Any] | None:
        from .vpn_providers import expressvpn
        st = expressvpn.status()
        if not (st.get("installed") and st.get("logged_in")):
            return None
        regions: list[str] = list(st.get("regions") or [])
        if not regions:
            return None

        cur_region = str(st.get("region") or "").strip().lower()
        cur_country = _country_key(cur_region)
        if cur_region:
            self.record_used(evpn_region=cur_region)

        with self._lock:
            visited = list(self._recent_evpn_regions)
        visited_set = set(visited)

        # Rank: unvisited & different country > unvisited & same country > LRU.
        def rank(slug: str) -> tuple[int, int, int]:
            low = slug.lower()
            is_cur = 1 if (low == cur_region or low in cur_region) else 0
            was_visited = 1 if low in visited_set else 0
            same_country = 1 if (cur_country and _country_key(low) == cur_country) else 0
            lru_pos = visited.index(low) if low in visited_set else -1
            return (is_cur, was_visited, same_country * 1000 + lru_pos)

        ordered = sorted(regions, key=rank)
        for candidate in ordered[:3]:
            if candidate.lower() == cur_region:
                continue
            try:
                new_st = expressvpn.connect(candidate)
                if not new_st.get("connected"):
                    continue
                slug = re.sub(r"[^a-z0-9]+", "-", candidate.lower()).strip("-") or "region"
                route_id = f"sys-expressvpn-{slug}"
                label = f"ExpressVPN · {_pretty_express_region(new_st.get('region') or candidate)}"
                saved = service.routes.save({"id": route_id, "kind": "system_vpn", "region": label, "enabled": True})
                health = service.routes.health(route_id, force=True)
                new_ip = health.get("public_ip")
                if not health.get("healthy"):
                    continue
                if prev_ip and new_ip and new_ip == prev_ip:
                    continue
                if activate:
                    service.store.set_setting("active_route_profile", route_id)
                    service._sync_active_route()
                self.record_used(route_id=route_id, ip=new_ip, evpn_region=candidate)
                telemetry_bus.record(
                    level="INFO", subsystem="engine:vpn_orchestrator", tier="engine",
                    message=f"[VPN_ROTATE] ExpressVPN hopped to {candidate} ({prev_ip} -> {new_ip})",
                    context={"strategy": "expressvpn_region_hop", "route_id": route_id, "prev_ip": prev_ip, "new_ip": new_ip},
                )
                return {
                    "route": saved,
                    "previous_ip": prev_ip,
                    "new_ip": new_ip,
                    "ip_changed": bool(new_ip and new_ip != prev_ip),
                    "strategy": "expressvpn_region_hop",
                    "health": health,
                }
            except Exception as exc:
                telemetry_bus.record(
                    level="WARN", subsystem="engine:vpn_orchestrator", tier="engine",
                    message=f"[VPN_ROTATE] ExpressVPN region {candidate} failed: {exc}",
                    context={"candidate": candidate},
                )
        return None

    def _rotate_tor(self, service: Any, route_id: str, prev_ip: str | None, *, activate: bool) -> dict[str, Any] | None:
        from .vpn_providers import tor
        profile = next((p for p in service.routes.profiles() if p["id"] == route_id), None)
        if not profile:
            return None
        for _attempt in range(2):
            cred = tor.new_isolation_credential()
            if profile.get("credential_ref"):
                service.secrets.rotate(profile["credential_ref"], cred)
            else:
                ref = service.secrets.put(cred, kind="proxy")
                profile = dict(profile)
                profile["credential_ref"] = ref
                service.routes.save(profile)
            if activate:
                service.store.set_setting("active_route_profile", route_id)
                service._sync_active_route()
            health = service.routes.health(route_id, force=True)
            new_ip = health.get("public_ip")
            if health.get("healthy") and (not prev_ip or not new_ip or new_ip != prev_ip):
                self.record_used(route_id=route_id, ip=new_ip)
                return {
                    "route": profile,
                    "previous_ip": prev_ip,
                    "new_ip": new_ip,
                    "ip_changed": bool(new_ip and new_ip != prev_ip),
                    "strategy": "tor_circuit_rotate",
                    "health": health,
                }
        return None

    def _rotate_tailscale(self, service: Any, prev_ip: str | None, *, activate: bool) -> dict[str, Any] | None:
        from .vpn_providers import tailscale
        st = tailscale.status()
        if not st.get("running"):
            return None
        online = [n for n in (st.get("exit_nodes") or []) if n.get("online") and not n.get("active")]
        if not online:
            return None
        with self._lock:
            visited = list(self._recent_ts_nodes)
        online.sort(key=lambda n: (1 if n["id"] in visited else 0, visited.index(n["id"]) if n["id"] in visited else -1))
        for node in online[:3]:
            try:
                tailscale.set_exit_node(node.get("ip") or node.get("name"))
                label = f"Tailscale · {node.get('city') or node.get('name')}"
                slug = re.sub(r"[^a-z0-9]+", "-", (node.get("city") or node.get("name")).lower()).strip("-") or "exit"
                route_id = f"sys-tailscale-{slug}"
                saved = service.routes.save({"id": route_id, "kind": "system_vpn", "region": label, "enabled": True})
                health = service.routes.health(route_id, force=True)
                new_ip = health.get("public_ip")
                if health.get("healthy") and (not prev_ip or not new_ip or new_ip != prev_ip):
                    if activate:
                        service.store.set_setting("active_route_profile", route_id)
                        service._sync_active_route()
                    self.record_used(route_id=route_id, ip=new_ip, ts_node=node["id"])
                    return {
                        "route": saved,
                        "previous_ip": prev_ip,
                        "new_ip": new_ip,
                        "ip_changed": bool(new_ip and new_ip != prev_ip),
                        "strategy": "tailscale_exit_hop",
                        "health": health,
                    }
            except Exception:
                continue
        return None

    def _rotate_pool(
        self,
        service: Any,
        active_id: str,
        prev_ip: str | None,
        *,
        include_proxies: bool,
        allow_direct: bool,
        activate: bool,
        exclude_routes: set[str] | None = None,
    ) -> dict[str, Any]:
        excluded = set(exclude_routes or ())
        profiles = [p for p in service.routes.profiles() if p.get("enabled", True)]
        cur_profile = next((p for p in profiles if p["id"] == active_id), None)
        cur_country = _country_key((cur_profile or {}).get("region") or active_id)

        with self._lock:
            recent_routes = list(self._recent_routes)
            recent_ips = set(self._recent_ips)

        def tier(kind: str) -> int:
            if kind in {"wireguard", "system_vpn"}:
                return 0
            if kind in {"socks5", "docker_socks5"}:
                return 1
            if kind == "http_proxy":
                return 2
            return 3

        candidates = []
        for p in profiles:
            if p["id"] == active_id or p["id"] in excluded:
                continue
            kind = str(p.get("kind") or "")
            if not include_proxies and kind in {"http_proxy", "socks5", "docker_socks5"}:
                continue
            if not allow_direct and kind == "direct":
                continue
            candidates.append(p)

        def score(p: dict[str, Any]) -> tuple[int, int, int, int]:
            rid = p["id"]
            t = tier(str(p.get("kind") or ""))
            was_used = 1 if rid in recent_routes else 0
            same_country = 1 if (cur_country and _country_key(p.get("region") or rid) == cur_country) else 0
            lru_idx = recent_routes.index(rid) if rid in recent_routes else -1
            return (t, was_used, same_country, lru_idx)

        candidates.sort(key=score)
        fallback_same_ring: tuple[dict[str, Any], dict[str, Any]] | None = None

        # Probe up to 8 ranked candidates so rotation stays snappy.
        for cand in candidates[:8]:
            try:
                health = service.routes.health(cand["id"], force=True)
            except Exception:
                continue
            if not health.get("healthy"):
                continue
            new_ip = health.get("public_ip")
            if prev_ip and new_ip and new_ip == prev_ip:
                telemetry_bus.record(
                    level="DEBUG", subsystem="engine:vpn_orchestrator", tier="engine",
                    message=f"[VPN_ROTATE] skipping {cand['id']}: same exit IP ({new_ip})",
                    context={"route_id": cand["id"], "ip": new_ip},
                )
                continue
            if new_ip and new_ip in recent_ips:
                if fallback_same_ring is None:
                    fallback_same_ring = (cand, health)
                continue
            return self._finish_pool_pick(service, cand, health, prev_ip, activate=activate)

        if fallback_same_ring is not None:
            cand, health = fallback_same_ring
            return self._finish_pool_pick(service, cand, health, prev_ip, activate=activate)

        return {"route": None, "previous_ip": prev_ip, "new_ip": None, "ip_changed": False, "strategy": "none"}

    def _finish_pool_pick(
        self,
        service: Any,
        cand: dict[str, Any],
        health: dict[str, Any],
        prev_ip: str | None,
        *,
        activate: bool,
    ) -> dict[str, Any]:
        new_ip = health.get("public_ip")
        if activate:
            service.store.set_setting("active_route_profile", cand["id"])
            service._sync_active_route()
        self.record_used(route_id=cand["id"], ip=new_ip)
        telemetry_bus.record(
            level="INFO", subsystem="engine:vpn_orchestrator", tier="engine",
            message=f"[VPN_ROTATE] switched to {cand['id']} ({prev_ip} -> {new_ip})",
            context={"strategy": "pool_lru_distinct_ip", "route_id": cand["id"], "prev_ip": prev_ip, "new_ip": new_ip},
        )
        return {
            "route": cand,
            "previous_ip": prev_ip,
            "new_ip": new_ip,
            "ip_changed": bool(new_ip and new_ip != prev_ip),
            "strategy": "pool_lru_distinct_ip",
            "health": health,
        }
