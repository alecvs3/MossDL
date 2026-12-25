"""What the engine does while the VPN app behind a chosen route is off.

A system VPN carries traffic for the whole computer, so with it off the same
sockets simply use the normal connection. By default that is what happens:
downloads carry on and the user is told once. Only when the user turned
`routes.allowDirectFallback` off is such a route held: nothing is sent on it
and its downloads pause until the VPN is back.
"""
from __future__ import annotations

import asyncio
import threading
import time
from typing import Any

from . import route_http, task_stops
from .route_http import VpnOff
from .telemetry import telemetry_bus

RUNNING_STATES = {"resolving", "preflight", "downloading", "retrying"}
_UNGUARDED = {None, "", "direct", "auto"}


class VpnGuard:
    def __init__(self, service: Any) -> None:
        self.service = service
        self._lock = threading.Lock()
        self._seen: dict[str, tuple[float, bool]] = {}
        self._announced: dict[str, str] = {}  # route id -> VPN name, while that VPN stays off

    def install(self) -> None:
        route_http.set_vpn_gate(self.check)

    def uninstall(self) -> None:
        route_http.clear_vpn_gate(self.check)

    def holding(self) -> bool:
        """The user asked for traffic to wait for the VPN instead of going without it."""
        return not self.service._ui_settings()["routes"]["allowDirectFallback"]

    def off(self, route_id: str | None, max_age: float = 0.5) -> bool:
        """Whether this route relies on a VPN app that is not connected now."""
        if route_id in _UNGUARDED:
            return False
        with self._lock:
            read_at, value = self._seen.get(str(route_id), (0.0, False))
            if read_at and time.monotonic() - read_at < max_age:
                return value
        value = bool(self.service.routes.lost_system_vpns({route_id}))
        self._remember({str(route_id)}, {str(route_id)} if value else set())
        return value

    def _remember(self, route_ids: set[str], off: set[str]) -> None:
        now = time.monotonic()
        with self._lock:
            self._seen.update({route_id: (now, route_id in off) for route_id in route_ids})

    def name(self, route_id: str) -> str:
        """The VPN's name as the user knows it: "ExpressVPN" for "ExpressVPN · USA"."""
        row = next((r for r in self.service.routes.profiles() if r["id"] == route_id), {})
        return str(row.get("region") or route_id).split("·")[0].strip() or route_id

    def reason(self, route_id: str) -> str:
        return f"{self.name(route_id)} is off. Reconnect it, then press Resume"

    def check(self, route_id: str | None) -> None:
        """Raise when this route must not be used now (see route_http.active_proxy)."""
        if route_id not in _UNGUARDED and self.holding() and self.off(route_id):
            raise VpnOff(self.reason(str(route_id)))

    async def enter(self, task: Any, control: Any) -> None:
        """A download starts on its route: hold it, or say once that the VPN is off."""
        route_id = task.route_profile_id
        control.vpn_off = await asyncio.to_thread(self.off, route_id)
        if control.vpn_off:
            self.check(route_id)
            self.announce(route_id)

    def connection_changed(self, task: Any, control: Any) -> bool:
        """The VPN went off or came back since this attempt started, killing its sockets."""
        before, now = control.vpn_off, self.off(task.route_profile_id, max_age=0.0)
        control.vpn_off = now
        return before is not None and before != now

    def announce(self, route_id: str) -> None:
        name = self.name(route_id)
        with self._lock:
            known = name in self._announced.values()
            self._announced[route_id] = name
        if known:
            return
        telemetry_bus.record(level="INFO", subsystem="engine:routes", tier="engine",
                             message=f"[VPN_OFF] {name} is off; downloads carry on over the normal connection",
                             context={"route_id": route_id, "vpn": name})
        self.service.events.emit("VpnOffUsingDirect", None, {"route_id": route_id, "vpn": name})

    async def watch(self) -> None:
        """Follow the VPN apps that running downloads rely on.

        The desktop shell does the same for its own downloads (`vpn_watch.rs`).
        """
        while True:
            holding = False
            try:
                holding = self.holding()
                await self._tick(holding)
            except Exception as exc:
                telemetry_bus.record(level="ERROR", subsystem="engine:routes",
                                     message=f"[VPN_WATCH_FAILED] {type(exc).__name__}: {str(exc)[:300]}")
            await asyncio.sleep(0.25 if holding else 1.0)

    async def _tick(self, holding: bool) -> None:
        running = [t for t in self.service.store.list_non_terminal()
                   if t.backend != "rust-direct" and t.route_profile_id not in _UNGUARDED
                   and (t.state in RUNNING_STATES or holding and task_stops.captcha_open(t))]
        route_ids = {str(t.route_profile_id) for t in running} | set(self._announced)
        if not route_ids:
            return
        lost = await asyncio.to_thread(self.service.routes.lost_system_vpns, route_ids)
        self._remember(route_ids, lost)
        with self._lock:
            for route_id in set(self._announced) - lost:
                del self._announced[route_id]
        for task in running:
            if task.route_profile_id not in lost:
                continue
            if not holding:
                self.announce(task.route_profile_id)
                continue
            await asyncio.to_thread(self.service.dispatch, "pause_task",
                                    {"id": task.id, "reason": self.reason(task.route_profile_id)})
            self.service._log_task(task, "warning", "route", "[VPN_LOST] Paused the download: the VPN is off",
                                   {"route": task.route_profile_id})
