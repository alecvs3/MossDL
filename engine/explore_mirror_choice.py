"""Which of a file's mirrors to try first: hosts whose free downloads have no quota, then those that ask for the least.

What a host limits or asks for is in its plugin's manifest, under `free_download`. Nothing here uses the network.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Iterable

from .element_scorer import ElementScorer
from .host_control import host_control
from .plugin_catalog import FREE_QUOTAS, ManifestError, load_manifest, load_plugin_index
from .telemetry import telemetry_bus

_QUALITY = (1.6, 1.2, 0.0, -1.0)  # Rust's bonus for a host, in the order of FREE_QUOTAS: 0 for any it is not told about
_LONG_CALL = 120  # seconds; a plugin that asks for more has to wait for the host


def log(message: str, **context: object) -> None:
    telemetry_bus.record(level="INFO", subsystem="engine:explore", tier="engine", message=f"[EXPLORE_MIRRORS] {message}", context=context)


def on_host(host: str, hosts: frozenset[str]) -> bool:
    return any(host == known or host.endswith("." + known) for known in hosts)


@lru_cache(maxsize=1)
def _plugins() -> dict[str, dict]:
    """The manifest of the built-in plugin for each host."""
    root = Path(__file__).resolve().parents[1] / "plugins"
    entries, why = load_plugin_index(root)
    manifests = [manifest for _, _, manifest in entries or ()]
    if entries is None:  # the index is out of date while a plugin is being added
        for path in sorted(root.glob("*/manifest.jsonc")):
            try:
                manifests.append(load_manifest(path.parent))
            except (ManifestError, OSError, ValueError) as exc:
                log("skipped a plugin whose manifest cannot be read", plugin=path.parent.name, error=str(exc)[:160])
        log("read the plugin manifests one by one", reason=why, count=len(manifests))
    return {str(host).lower(): manifest for manifest in manifests for host in manifest.get("hosts") or ()}


def _plugin(host: str) -> dict | None:
    """The host's own manifest, or that of the site it is part of: "www.mediafire.com"."""
    parts = host.lower().split(".")
    return next((found for at in range(len(parts) - 1) if (found := _plugins().get(".".join(parts[at:])))), None)


def recognised(host: str) -> bool:
    return ElementScorer.is_storage_host(host) or _plugin(host) is not None


def host_terms(host: str) -> dict | None:
    """What a free download from the host usually meets, for a row in Explore. None without a plugin that says so."""
    terms = (_plugin(host) or {}).get("free_download")
    return {"quota": terms["quota"], "asks": terms.get("asks")} if terms else None


def host_trouble(host: str) -> tuple:
    """Orders rows that may be different files: not cooling down now, no quota, no check or wait, quick.

    A site's own file or one on GitHub is not put last for having no plugin; only mirrors are compared on that.
    """
    plugin = _plugin(host) or {}
    terms = plugin.get("free_download") or {"quota": "unknown"}
    asks = terms.get("asks")
    return (bool(host_control.cooldown(host).in_cooldown), FREE_QUOTAS.index(terms["quota"]),
            1 if asks is None else 2 * bool(asks), ((plugin.get("limits") or {}).get("call_seconds") or 0) > _LONG_CALL)


def effort(host: str) -> tuple:
    """Orders the mirrors of one file: as host_trouble, but a known host first, and one with a plugin before its quota."""
    cooling, *rest = host_trouble(host)
    return (not recognised(host), cooling, _plugin(host) is None, *rest)


def host_quality(hosts: Iterable[str]) -> dict[str, float]:
    """The same order for Rust, which picks among mirrors listed by file name or in parts.

    Only file hosts with a plugin are in it. A page with one host has nothing to choose between, so it gets none.
    """
    out: dict[str, float] = {}
    for host in {host.lower().removeprefix("www.") for host in hosts if host}:
        if host_terms(host):
            cooling, quota, asks, slow = host_trouble(host)
            out[host] = -2.0 if cooling else _QUALITY[quota] + 0.2 * (1 - asks) - 0.1 * slow
    return out if len({id(_plugin(host)) for host in out}) > 1 else {}
