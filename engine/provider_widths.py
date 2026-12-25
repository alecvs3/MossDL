"""One item width per provider, from the storage servers its files come from.

A provider such as DataNodes serves parts of one package from several servers.
The provider's item slot is shared by all of them, so the prober needs the
provider's totals, and one throttled server must not narrow the slot for the
rest: that server is already held back by its own storage limit and breaker.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ServerSample:
    host: str
    provider: str
    active: int
    goodput_bps: float
    dead: int


def update_provider_widths(samples: list[ServerSample], resources, host_control) -> dict[str, int]:
    """Tick the width prober for every server and resize each provider's slot once."""
    by_provider: dict[str, list[ServerSample]] = {}
    for sample in samples:
        by_provider.setdefault(sample.provider, []).append(sample)
    widths: dict[str, int] = {}
    for provider, servers in by_provider.items():
        policy = resources.policy
        base_floor = int(policy.provider_limits.get(provider, policy.per_provider_transfers))
        global_cap = max(base_floor, int(policy.max_active_tasks))
        waiting = resources.provider_slot_waiters(provider)
        active = sum(s.active for s in servers)
        goodput = sum(s.goodput_bps for s in servers)
        dead = sum(s.dead for s in servers)
        ticks = []
        for server in servers:
            pressure, retries = host_control.pop_item_deltas(server.host)
            ticks.append(host_control.item_width_tick(
                server.host, base_floor=base_floor, global_cap=global_cap, active_items=active,
                waiting_items=waiting, aggregate_goodput_bps=goodput, dead_streams=dead,
                pressure_delta=pressure, retries_delta=retries,
            ))
        widths[provider] = max(ticks)
        resources.resize_item_slot(provider, widths[provider])
    return widths
