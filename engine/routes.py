import json
import os
import re
import socket
import sys
import threading
import time
from dataclasses import asdict
from typing import Any, Callable
from urllib.parse import urlsplit

if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

from .models import RouteHealth, RouteProfile
from .telemetry import telemetry_bus
from .fallback import route_error_is_switchable
from . import route_http
from .wg_tunnels import TunnelSupervisor


SUPPORTED_KINDS = {"direct", "http_proxy", "socks5", "system_vpn", "docker_socks5", "wireguard"}

_ADAPTER_CACHE_TTL = 15.0
_cached_adapters: list[dict[str, Any]] = []
_adapter_cache_timestamp: float = 0.0

VPN_INTERFACE_PATTERN = re.compile(
    r"tunnel|wintun|wireguard|tap|vpn|tailscale|proton|mullvad|nord|express|cloudflare|warp|cyberghost|ipvanish|pia|wgpia|eddie|airvpn|ivpn|ovpn|surfshark|windscribe",
    re.IGNORECASE,
)


_GENERIC_TOKENS = {
    "vpn", "tunnel", "tap", "tun", "wireguard", "wintun", "wg", "adapter",
    "network", "connection", "client", "profile", "route", "sec", "safe",
    "fast", "default", "custom", "sys", "system"
}


def matching_adapters(profile: RouteProfile, adapters: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The connected VPN adapters that belong to this route."""
    connected = [a for a in adapters if a.get("status") == "Up"]
    specific = [t for t in re.split(r"[-_ ]+", profile.id.lower()) if len(t) >= 3 and t not in _GENERIC_TOKENS]
    if not specific:
        if profile.kind != "wireguard":
            return connected if profile.id in {"system_vpn", "vpn"} else []
        specific = ["wireguard", "wintun"]
    return [a for a in connected
            if any(t in f"{a.get('name', '')} {a.get('description', '')}".lower() for t in specific)]


class RouteManager:
    """Provider-neutral route profiles; Docker lifecycle stays user-owned."""

    def __init__(self, store):
        self.store = store
        self._health_cache: dict[str, tuple[float, dict[str, Any]]] = {}
        self._health_locks: dict[str, threading.Lock] = {}
        self._evpn_lock = threading.Lock()
        self._evpn_status: tuple[float, dict[str, Any]] = (0.0, {})
        # Set by the service: starts a core tunnel for a profile, returns its SOCKS address.
        self.tunnel_address: Callable[[dict[str, Any]], str] | None = None
        # Set by the service: resolves credential_ref secrets for proxy auth healthchecks.
        self.resolve_secret: Callable[[str], str | None] | None = None
        # Rust may have saved a proxy or tunnel before this engine ran for the first time.
        if all(profile["id"] != "direct" for profile in self.store.list_route_profiles()):
            self.save(RouteProfile("direct"))

    @staticmethod
    def parse_wireguard_conf(conf_text: str) -> dict[str, Any]:
        """Parses a standard WireGuard .conf profile (Mullvad, ProtonVPN, NordVPN, etc.)."""
        from .wireguard_conf import parse_wireguard_conf
        return parse_wireguard_conf(conf_text)

    @staticmethod
    def validate(profile: dict[str, Any]) -> RouteProfile:
        profile_id = str(profile.get("id", "")).strip()
        kind = str(profile.get("kind", "direct")).strip().lower()
        if not profile_id:
            raise ValueError("route profile id is required")
        if kind not in SUPPORTED_KINDS:
            raise ValueError(f"unsupported route kind: {kind}")
        endpoint = profile.get("endpoint")
        if kind in {"http_proxy", "socks5", "docker_socks5"}:
            if not endpoint:
                raise ValueError("proxy route requires an endpoint")
            parsed = urlsplit(str(endpoint))
            expected = "http" if kind == "http_proxy" else "socks5"
            if parsed.scheme != expected or not parsed.hostname or not parsed.port:
                raise ValueError(f"endpoint must be a {expected}://host:port URL")
            if parsed.username or parsed.password:
                raise ValueError("route credentials must use credential_ref, not endpoint userinfo")
        tunnel = profile.get("tunnel")
        if tunnel is not None and (kind != "wireguard" or tunnel not in {"core", "system"}):
            raise ValueError("tunnel is 'core' or 'system', and only for WireGuard routes")
        return RouteProfile(profile_id, kind, str(endpoint) if endpoint else None,
                            profile.get("credential_ref"), profile.get("region"),
                            profile.get("healthcheck_url"), bool(profile.get("enabled", True)), tunnel,
                            profile.get("peer_public_key"))

    def save(self, profile: RouteProfile | dict[str, Any]) -> dict[str, Any]:
        value = asdict(profile) if isinstance(profile, RouteProfile) else profile
        validated = self.validate(value)
        self.store.save_route_profile(asdict(validated))
        return validated.to_dict()

    def profiles(self) -> list[dict[str, Any]]:
        rows = self.store.list_route_profiles()
        for row in rows:
            reg = row.get("region")
            if isinstance(reg, str) and "Â·" in reg:
                row["region"] = reg.replace("Â·", "·")
        return rows

    def delete(self, profile_id: str) -> dict[str, Any]:
        if profile_id == "direct":
            raise ValueError("cannot delete direct route")
        self.store.delete_route_profile(profile_id)
        self._health_cache.pop(profile_id, None)
        return {"deleted": profile_id}

    def lost_system_vpns(self, profile_ids: set[str]) -> set[str]:
        """Which of these routes rely on a VPN app that is not connected now.

        That includes WireGuard routes the WireGuard app runs; the core runs the others."""
        watched = [self.validate(row) for row in self.profiles() if row["id"] in profile_ids
                   and (row.get("kind") == "system_vpn"
                        or row.get("kind") == "wireguard" and not TunnelSupervisor.uses_core(row))]
        if not watched:
            return set()
        adapters = detect_system_vpn_adapters(force_refresh=True)
        return {profile.id for profile in watched if not matching_adapters(profile, adapters)}

    def _expressvpn_status(self, fresh: bool) -> dict[str, Any]:
        """One ExpressVPN lookup answers for every saved region checked within a few seconds."""
        from .vpn_providers import expressvpn
        with self._evpn_lock:
            read_at, status = self._evpn_status
            if fresh or time.monotonic() - read_at >= 5.0 or not status:
                status = expressvpn.status(include_regions=False, brief=True)
                self._evpn_status = (time.monotonic(), status)
            return status

    def health(self, profile_id: str, force: bool = False, *, evpn_status: dict[str, Any] | None = None) -> dict[str, Any]:
        """Check a route. Requests for the same route at the same time share one check."""
        with self._health_locks.setdefault(profile_id, threading.Lock()):
            return self._check_health(profile_id, force, evpn_status)

    def _check_health(self, profile_id: str, force: bool, evpn_status: dict[str, Any] | None) -> dict[str, Any]:
        value = next((item for item in self.profiles() if item["id"] == profile_id), None)
        if value is None:
            raise KeyError("route profile not found")
        profile = self.validate(value)
        now = time.time()
        if not force and profile_id in self._health_cache:
            cached_at, cached_res = self._health_cache[profile_id]
            if now - cached_at < 15.0:
                return dict(cached_res)

        if profile.kind == "direct":
            try:
                import httpx
                target = profile.healthcheck_url or "https://api.ipify.org?format=json"
                with httpx.Client(timeout=3.0, follow_redirects=True) as client:
                    response = client.get(target)
                    response.raise_for_status()
                    public_ip = response.json().get("ip") if "json" in response.headers.get("content-type", "") else None
                res = RouteHealth(profile.id, True, now, public_ip).to_dict()
                self._health_cache[profile_id] = (now, res)
                return res
            except Exception as exc:
                res = RouteHealth(profile.id, False, now, error=f"Host internet unreachable: {exc}").to_dict()
                self._health_cache[profile_id] = (now, res)
                return res

        if profile.kind == "wireguard" and self.tunnel_address is not None and profile.credential_ref                 and (profile.tunnel or "core") == "core":
            # A tunnel in the core: bring it up and ask what address the world sees.
            try:
                socks = self.tunnel_address(value)
                target = profile.healthcheck_url or "https://api.ipify.org?format=json"
                with route_http.urlopen(target, timeout=8.0, proxy=f"socks5h://{socks}") as response:
                    body = response.read(4096).decode("utf-8", "replace")
                public_ip = json.loads(body).get("ip") if body.lstrip().startswith("{") else body.strip() or None
                res = RouteHealth(profile.id, True, now, public_ip).to_dict()
            except Exception as exc:
                res = RouteHealth(profile.id, False, now, error=f"Tunnel unavailable: {exc}").to_dict()
            self._health_cache[profile_id] = (now, res)
            return res

        if profile.kind in {"system_vpn", "wireguard"}:
            adapters = detect_system_vpn_adapters(force_refresh=force)
            matching = matching_adapters(profile, adapters)

            if not matching:
                err_msg = (
                    f"WireGuard tunnel '{profile.id}' is not active on Windows. Start the tunnel in your WireGuard app."
                    if profile.kind == "wireguard"
                    else f"System VPN '{profile.id}' adapter is disconnected or not installed. Please connect in your VPN app."
                )
                res = RouteHealth(profile.id, False, now, error=err_msg).to_dict()
                self._health_cache[profile_id] = (now, res)
                return res

            # Tailscale adapter is "Up" even with no exit node selected — verify an
            # online exit node is actually active so we never report false healthy.
            if "tailscale" in profile.id.lower():
                ts_err = _check_tailscale_exit_node_error()
                if ts_err:
                    res = RouteHealth(profile.id, False, now, error=ts_err).to_dict()
                    self._health_cache[profile_id] = (now, res)
                    return res

            # ExpressVPN: verify daemon reports Connected on this profile's region and record home pub_ip for leak check.
            evpn_pub_ip: str | None = None
            if "expressvpn" in profile.id.lower():
                try:
                    import re as _re
                    evpn_st = evpn_status if evpn_status is not None else self._expressvpn_status(force)
                    if evpn_st.get("installed") and not evpn_st.get("connected"):
                        res = RouteHealth(profile.id, False, now, error="ExpressVPN is disconnected. Connect in MossDL or the ExpressVPN app.").to_dict()
                        self._health_cache[profile_id] = (now, res)
                        telemetry_bus.record(level="WARN", subsystem="engine:routes", message=f"[ROUTE_HEALTH] {profile.id} unhealthy: disconnected", context={"profile_id": profile.id, "healthy": False}, tier="engine")
                        return res
                    slug = profile.id.removeprefix("sys-expressvpn-").removeprefix("expressvpn-")
                    is_smart = slug == "smart" or slug.startswith("smart-")
                    cur_region = str(evpn_st.get("region") or "")
                    cur_slug = _re.sub(r"[^a-z0-9]+", "-", cur_region.lower()).strip("-")
                    if evpn_st.get("connected") and cur_slug and not is_smart and cur_slug != slug:
                        msg = f"ExpressVPN is connected to '{cur_region}', not '{profile.region or slug}'."
                        res = RouteHealth(profile.id, False, now, error=msg).to_dict()
                        self._health_cache[profile_id] = (now, res)
                        telemetry_bus.record(level="WARN", subsystem="engine:routes", message=f"[ROUTE_HEALTH] {profile.id} region mismatch: {cur_region}", context={"profile_id": profile.id, "healthy": False, "actual_region": cur_region}, tier="engine")
                        return res
                    evpn_pub_ip = evpn_st.get("pub_ip") or None
                except Exception:
                    pass

            try:
                import httpx
                target = profile.healthcheck_url or "https://api.ipify.org?format=json"
                with httpx.Client(timeout=4.0, follow_redirects=True) as client:
                    response = client.get(target)
                    response.raise_for_status()
                    public_ip = response.json().get("ip") if "json" in response.headers.get("content-type", "") else None
                if evpn_pub_ip and public_ip and public_ip == evpn_pub_ip:
                    res = RouteHealth(
                        profile.id, False, now, public_ip,
                        error="ExpressVPN split-tunnel leak detected: MossDL traffic is exiting via your home ISP IP instead of ExpressVPN.",
                    ).to_dict()
                    self._health_cache[profile_id] = (now, res)
                    return res
                res = RouteHealth(profile.id, True, now, public_ip).to_dict()
                self._health_cache[profile_id] = (now, res)
                return res
            except Exception as exc:
                res = RouteHealth(profile.id, False, now, error=f"VPN adapter active but internet check failed: {exc}").to_dict()
                self._health_cache[profile_id] = (now, res)
                return res

        if profile.endpoint:
            parsed = urlsplit(profile.endpoint)
            # Fast TCP socket pre-check with 1.2s timeout
            if parsed.hostname and parsed.port:
                try:
                    with socket.create_connection((parsed.hostname, parsed.port), timeout=1.2):
                        pass
                except (ConnectionRefusedError, socket.timeout, OSError) as sock_err:
                    diag = f"Endpoint unreachable on {parsed.hostname}:{parsed.port} ({sock_err}). Verify proxy is running."
                    res = RouteHealth(profile.id, False, now, error=diag).to_dict()
                    self._health_cache[profile_id] = (now, res)
                    return res

        try:
            target = profile.healthcheck_url or "https://api.ipify.org?format=json"
            proxy_profile = dict(value)
            if profile.credential_ref and profile.endpoint and self.resolve_secret is not None:
                proxy_profile["endpoint"] = with_proxy_credentials(
                    profile.endpoint, self.resolve_secret(profile.credential_ref)
                )
            proxy_url = route_http.proxy_url_for(proxy_profile)
            is_tor = (
                "tor" in profile.id.lower()
                or (profile.endpoint and any(p in profile.endpoint for p in (":9050", ":9150")))
            )
            probe_timeout = 15.0 if is_tor else 4.0
            with route_http.urlopen(target, timeout=probe_timeout, proxy=proxy_url) as response:
                body = response.read(4096).decode("utf-8", "replace")
            public_ip = json.loads(body).get("ip") if body.lstrip().startswith("{") else body.strip() or None
            res = RouteHealth(profile.id, True, now, public_ip).to_dict()
            self._health_cache[profile_id] = (now, res)
            return res
        except Exception as exc:
            res = RouteHealth(profile.id, False, now, error=str(exc)).to_dict()
            self._health_cache[profile_id] = (now, res)
            return res

    @staticmethod
    def would_leak(health: dict[str, Any]) -> bool:
        """True when a check shows that requests on this VPN would leave from the home connection."""
        error = str(health.get("error") or "")
        return not health.get("healthy") and any(
            text in error for text in ("split-tunnel leak", "adapter is disconnected", "is not active on Windows"))

    def record_attempt(self, task_id: str, profile_id: str, outcome: str, reason: str | None = None) -> dict[str, Any]:
        self.store.record_route_attempt(task_id, profile_id, outcome, reason)
        return {"task_id": task_id, "profile_id": profile_id, "outcome": outcome, "reason": reason}

    def next_profile(self, task_id: str, candidates: list[str]) -> str | None:
        tried = {row["profile_id"] for row in self.store.list_route_attempts(task_id)}
        return next((profile_id for profile_id in candidates if profile_id not in tried), None)

    def next_healthy_route(
        self,
        task_id: str,
        current_route_id: str | None = None,
        exclude_routes: set[str] | None = None,
        *,
        include_proxies: bool = True,
        allow_direct: bool = True,
    ) -> RouteProfile | None:
        """
        Finds the next best available and healthy route profile from the configured pool.
        Prioritizes healthy VPN routes (WireGuard, Docker SOCKS5, System VPN) over proxies,
        and direct last. Every skipped candidate is logged with the reason.
        """
        excludes = set(exclude_routes or set())
        if current_route_id:
            excludes.add(current_route_id)

        # Retrieve route attempts for this task to avoid cycling failed routes
        tried_routes = {
            row["profile_id"] for row in self.store.list_route_attempts(task_id)
            if row.get("outcome") in {"failed", "unreachable", "blocked", "quota_exceeded"}
        }

        all_profiles = [self.validate(p) for p in self.profiles() if p.get("enabled", True)]

        def _route_sort_key(p: RouteProfile) -> int:
            if p.kind in {"wireguard", "docker_socks5", "socks5", "system_vpn"}:
                return 1
            if p.kind == "http_proxy":
                return 2
            return 3  # direct

        def _skip(candidate: RouteProfile, reason: str, **extra: Any) -> None:
            telemetry_bus.record(
                level="DEBUG", subsystem="engine:routes", tier="engine",
                message=f"route candidate {candidate.id} skipped: {reason}",
                context={"task_id": task_id, "route": candidate.id, "kind": candidate.kind, "reason": reason, **extra},
            )

        for candidate in sorted(all_profiles, key=_route_sort_key):
            if candidate.id in excludes:
                _skip(candidate, "current_or_excluded")
                continue
            if candidate.id in tried_routes:
                _skip(candidate, "already_failed_for_task")
                continue
            if not include_proxies and candidate.kind in {"http_proxy", "socks5", "docker_socks5"}:
                _skip(candidate, "proxies_disabled_by_setting")
                continue
            if not allow_direct and candidate.kind == "direct":
                _skip(candidate, "direct_fallback_disabled_by_setting")
                continue
            try:
                h = self.health(candidate.id)
            except Exception as exc:  # a broken probe must not stop failover; it is logged, not swallowed
                _skip(candidate, "health_check_error", error=repr(exc))
                continue
            if not h.get("healthy"):
                _skip(candidate, "unhealthy", error=h.get("error"))
                continue
            return candidate

        return None

    @staticmethod
    def automatic_switch_allowed(error: str = "", status_code: int | None = None,
                                 category: str | None = None) -> bool:
        return route_error_is_switchable(error, status_code, category)

    def test_proxy_download(self, endpoint: str, kind: str = "http_proxy", timeout: float = 6.0) -> dict[str, Any]:
        return test_proxy_download(endpoint, kind, timeout=timeout)


def _detect_windows_adapters() -> list[dict[str, Any]]:
    try:
        iphlpapi = ctypes.windll.iphlpapi
    except Exception:
        return []

    AF_UNSPEC = 0
    flags = 0x0001 | 0x0002 | 0x0004 | 0x0008  # skip unicast, anycast, multicast, dns
    IfOperStatusUp = 1

    class IP_ADAPTER_ADDRESSES(ctypes.Structure):
        pass

    IP_ADAPTER_ADDRESSES._fields_ = [
        ("Length", wintypes.ULONG),
        ("IfIndex", wintypes.DWORD),
        ("Next", ctypes.POINTER(IP_ADAPTER_ADDRESSES)),
        ("AdapterName", ctypes.c_char_p),
        ("FirstUnicastAddress", ctypes.c_void_p),
        ("FirstAnycastAddress", ctypes.c_void_p),
        ("FirstMulticastAddress", ctypes.c_void_p),
        ("FirstDnsServerAddress", ctypes.c_void_p),
        ("DnsSuffix", wintypes.LPWSTR),
        ("Description", wintypes.LPWSTR),
        ("FriendlyName", wintypes.LPWSTR),
        ("PhysicalAddress", wintypes.BYTE * 8),
        ("PhysicalAddressLength", wintypes.DWORD),
        ("Flags", wintypes.DWORD),
        ("Mtu", wintypes.DWORD),
        ("IfType", wintypes.DWORD),
        ("OperStatus", wintypes.DWORD),
    ]

    buf_len = wintypes.ULONG(16384)
    buf = ctypes.create_string_buffer(buf_len.value)

    ret = iphlpapi.GetAdaptersAddresses(AF_UNSPEC, flags, None, buf, ctypes.byref(buf_len))
    if ret == 111:  # ERROR_BUFFER_OVERFLOW
        buf = ctypes.create_string_buffer(buf_len.value)
        ret = iphlpapi.GetAdaptersAddresses(AF_UNSPEC, flags, None, buf, ctypes.byref(buf_len))

    if ret != 0:
        return []

    adapters: list[dict[str, Any]] = []
    curr = ctypes.cast(buf, ctypes.POINTER(IP_ADAPTER_ADDRESSES))
    while curr:
        addr = curr.contents
        friendly_name = addr.FriendlyName or ""
        description = addr.Description or ""
        status = "Up" if addr.OperStatus == IfOperStatusUp else "Down"

        if status == "Up" and (VPN_INTERFACE_PATTERN.search(friendly_name) or VPN_INTERFACE_PATTERN.search(description)):
            adapters.append({
                "name": friendly_name,
                "description": description,
                "status": status,
            })
        curr = addr.Next

    return adapters


def _check_tailscale_exit_node_error() -> str | None:
    """Return an error string if Tailscale has no online exit node selected."""
    import subprocess
    from .vpn_providers.tailscale import _find_tailscale
    exe = _find_tailscale()
    if not exe:
        return "Tailscale CLI was not found on this machine."
    try:
        from .platform import host_subprocess_env
        proc = subprocess.run(
            [exe, "status", "--json"],
            capture_output=True, text=True, timeout=4.0,
            env=host_subprocess_env(),
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if proc.returncode != 0:
            return "Tailscale daemon is not running."
        data = json.loads(proc.stdout or "{}")
        if data.get("BackendState") != "Running":
            return f"Tailscale is {data.get('BackendState') or 'not running'}."
        exit_status = data.get("ExitNodeStatus")
        if not exit_status:
            return "Tailscale is connected to your tailnet, but no Exit Node is active (internet traffic would bypass Tailscale)."
        if not exit_status.get("Online", False):
            return "Selected Tailscale Exit Node is offline."
        return None
    except Exception:
        return None


def _detect_macos_adapters() -> list[dict[str, Any]]:
    import subprocess
    adapters: list[dict[str, Any]] = []
    try:
        from .platform import host_subprocess_env
        proc = subprocess.run(["ifconfig"], capture_output=True, text=True, timeout=3.0, env=host_subprocess_env())
        if proc.returncode != 0:
            return []
        current: str | None = None
        is_up = False
        has_ipv4 = False
        for line in proc.stdout.splitlines():
            if not line.startswith(("\t", " ")) and ":" in line:
                if current and is_up and has_ipv4 and (current.startswith("utun") or VPN_INTERFACE_PATTERN.search(current)):
                    adapters.append({"name": current, "description": f"macOS Tunnel Interface ({current})", "status": "Up"})
                current = line.split(":", 1)[0].strip()
                flags_part = line.split("<", 1)[1].split(">", 1)[0] if "<" in line else ""
                is_up = "UP" in flags_part and "RUNNING" in flags_part
                has_ipv4 = False
            elif current and line.strip().startswith("inet "):
                has_ipv4 = True
        if current and is_up and has_ipv4 and (current.startswith("utun") or VPN_INTERFACE_PATTERN.search(current)):
            adapters.append({"name": current, "description": f"macOS Tunnel Interface ({current})", "status": "Up"})
    except Exception:
        pass
    return adapters


def detect_system_vpn_adapters(force_refresh: bool = False) -> list[dict[str, Any]]:
    global _cached_adapters, _adapter_cache_timestamp
    now = time.time()
    if not force_refresh and (now - _adapter_cache_timestamp) < _ADAPTER_CACHE_TTL:
        return [dict(a) for a in _cached_adapters]

    adapters: list[dict[str, Any]] = []
    if sys.platform == "win32":
        adapters = _detect_windows_adapters()
    elif sys.platform == "darwin":
        adapters = _detect_macos_adapters()
    elif sys.platform == "linux":
        try:
            sys_class_net = "/sys/class/net"
            if os.path.exists(sys_class_net):
                for iface in os.listdir(sys_class_net):
                    oper_file = os.path.join(sys_class_net, iface, "operstate")
                    status = "unknown"
                    if os.path.exists(oper_file):
                        with open(oper_file, "r") as f:
                            # Tunnels report "unknown" while they are up.
                            status = "Up" if f.read().strip().lower() in {"up", "unknown"} else "Down"
                    type_file = os.path.join(sys_class_net, iface, "type")
                    tunnel = False
                    if os.path.exists(type_file):
                        with open(type_file, "r") as f:
                            tunnel = f.read().strip() == "65534"  # tun0, wg0, whatever the name
                    if status == "Up" and (tunnel or VPN_INTERFACE_PATTERN.search(iface)):
                        adapters.append({
                            "name": iface,
                            "description": f"Linux Virtual Interface ({iface})",
                            "status": status,
                        })
        except Exception:
            pass

    _cached_adapters = adapters
    _adapter_cache_timestamp = now
    return [dict(a) for a in adapters]


_PUBLIC_PROXIES_CACHE: tuple[float, list[dict[str, Any]]] = (0.0, [])


def fetch_public_proxies(limit: int = 50, protocol: str | None = None) -> list[dict[str, Any]]:
    """Fetches fast free proxies from the GeoNode public API with memory caching."""
    global _PUBLIC_PROXIES_CACHE
    now = time.time()
    if now - _PUBLIC_PROXIES_CACHE[0] < 60.0 and _PUBLIC_PROXIES_CACHE[1]:
        proxies = _PUBLIC_PROXIES_CACHE[1]
    else:
        import json
        import urllib.request
        count = max(10, min(100, int(limit or 50)))
        url = f"https://proxylist.geonode.com/api/proxy-list?page=1&limit={count}&sort_by=responseTime&sort_type=asc"
        req = urllib.request.Request(url, headers={"User-Agent": "Transfer-Manager/0.1.0"})
        try:
            with route_http.urlopen(req, timeout=8.0) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            raw = data.get("data", [])
            proxies = []
            for item in raw:
                proxies.append({
                    "ip": str(item.get("ip", "")),
                    "port": str(item.get("port", "")),
                    "protocols": list(item.get("protocols", [])),
                    "country": str(item.get("country", "")),
                    "city": str(item.get("city", "") or ""),
                    "responseTime": int(item.get("responseTime", 0) or item.get("latency", 0) or 0),
                    "anonymityLevel": str(item.get("anonymityLevel", "") or "elite"),
                    "upTime": round(float(item.get("upTime", 0) or 0), 1),
                })
            _PUBLIC_PROXIES_CACHE = (now, proxies)
        except Exception:
            proxies = _PUBLIC_PROXIES_CACHE[1]

    if protocol:
        p_lower = protocol.lower()
        return [p for p in proxies if p_lower in [x.lower() for x in p["protocols"]]]
    return proxies


def with_proxy_credentials(endpoint: str, secret: str | None) -> str:
    """Returns the endpoint with ``user:password`` userinfo for one call.

    Route profiles store only a credential_ref; the resolved secret is added
    here at use time and must never be persisted or returned to the UI.
    """
    if not secret or not endpoint or ":" not in secret:
        return endpoint
    from urllib.parse import quote
    user, password = secret.split(":", 1)
    parts = urlsplit(endpoint if "://" in endpoint else f"http://{endpoint}")
    host = parts.hostname or ""
    if ":" in host:  # IPv6 literal
        host = f"[{host}]"
    netloc = f"{quote(user, safe='')}:{quote(password, safe='')}@{host}" + (f":{parts.port}" if parts.port else "")
    return parts._replace(netloc=netloc).geturl()


def proxy_problem(exc: BaseException) -> str:
    """Why a proxy check failed, in words for the list of proxies."""
    reason = getattr(exc, "reason", None)
    cause = reason if isinstance(reason, BaseException) else exc
    status = getattr(exc, "code", None)
    if status == 407:
        return "The proxy asks for a user name and password"
    if isinstance(status, int):
        return f"The proxy answered HTTP {status}"
    if isinstance(cause, ConnectionRefusedError):
        return "Nothing answers at this address"
    if isinstance(cause, TimeoutError):
        return "No answer in time"
    if isinstance(cause, socket.gaierror):
        return "The proxy's address was not found"
    if isinstance(cause, ConnectionError):
        return "The proxy closed the connection"
    return str(cause) or type(cause).__name__


def test_proxy_download(endpoint: str, kind: str = "http_proxy", timeout: float = 6.0) -> dict[str, Any]:
    """Tests an actual live HTTP download through the specified proxy (HTTP or SOCKS5h)."""
    t0 = time.perf_counter()
    endpoint = endpoint.strip()
    if "://" not in endpoint:
        endpoint = f"http://{endpoint}" if kind == "http_proxy" else f"socks5://{endpoint}"

    try:
        proxy_url = route_http.proxy_url_for({"kind": kind, "endpoint": endpoint})
        with route_http.urlopen("http://httpbin.org/ip", timeout=timeout, proxy=proxy_url) as resp:
            raw = resp.read(8192)
            status_code = getattr(resp, "status", 200)
        elapsed_ms = round((time.perf_counter() - t0) * 1000)
        text = raw.decode("utf-8", "replace")
        data = json.loads(text) if text.lstrip().startswith("{") else {}
        egress = data.get("origin") or text.strip()[:64]
        return {
            "ok": True,
            "latency_ms": elapsed_ms,
            "egress_ip": egress,
            "status_code": status_code,
            "bytes_received": len(raw),
        }
    except Exception as exc:
        elapsed_ms = round((time.perf_counter() - t0) * 1000)
        return {
            "ok": False,
            "latency_ms": elapsed_ms,
            "error": proxy_problem(exc),
        }


