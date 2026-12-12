"""Terminal-Host & Plugin-Gap Analyzer for Explore v2 evaluation results."""
from __future__ import annotations

import fnmatch
import json
import urllib.parse
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

DEFAULT_PLUGINS_INDEX = Path(__file__).resolve().parents[2] / "plugins" / "plugins_index.json"
_CATCHALL_PLUGIN_IDS: frozenset[str] = frozenset({"generic", "media", "page", "shortlink"})


def _normalize_host(host_or_url: str) -> str:
    raw = (host_or_url or "").strip().lower()
    if not raw:
        return ""
    if "://" in raw:
        raw = urllib.parse.urlsplit(raw).hostname or ""
    return raw.removeprefix("www.").rstrip(".")


class PluginIndexMatcher:
    """Matches terminal hosts against plugins/plugins_index.json and optional PluginRegistry."""

    def __init__(
        self,
        index_path: Path | str = DEFAULT_PLUGINS_INDEX,
        *,
        plugin_manager: Any | None = None,
    ) -> None:
        self.index_path = Path(index_path)
        self.plugin_manager = plugin_manager
        self._exact_hosts: dict[str, str] = {}
        self._wildcard_patterns: list[tuple[str, str]] = []
        self._load_index()

    def _load_index(self) -> None:
        if not self.index_path.is_file():
            return
        data = json.loads(self.index_path.read_text(encoding="utf-8"))
        for entry in data.get("plugins", []):
            manifest = entry.get("manifest") or {}
            pid = str(manifest.get("id") or entry.get("dir") or "").strip()
            if not pid or pid in _CATCHALL_PLUGIN_IDS:
                continue
            for host_pat in manifest.get("hosts") or []:
                pat = str(host_pat).strip().lower()
                if not pat or pat == "*":
                    continue
                if "*" in pat or "?" in pat:
                    self._wildcard_patterns.append((pat, pid))
                else:
                    norm = pat.removeprefix("www.")
                    self._exact_hosts.setdefault(norm, pid)

    def match(self, host_or_url: str) -> tuple[bool, str | None]:
        """Return (matched, plugin_id) for a terminal host or URL."""
        host = _normalize_host(host_or_url)
        if not host:
            return False, None

        if self.plugin_manager is not None and hasattr(self.plugin_manager, "provider_for"):
            url = host_or_url if "://" in host_or_url else f"https://{host}/"
            try:
                pid = self.plugin_manager.provider_for(url)
                if pid and pid not in _CATCHALL_PLUGIN_IDS:
                    return True, str(pid)
            except Exception:
                pass

        # Exact or parent-domain suffix match
        parts = host.split(".")
        for i in range(len(parts)):
            suffix = ".".join(parts[i:])
            if suffix in self._exact_hosts:
                return True, self._exact_hosts[suffix]

        # Wildcard pattern match (e.g., *.sharepoint.com, *nextcloud*)
        for pat, pid in self._wildcard_patterns:
            if fnmatch.fnmatch(host, pat):
                return True, pid

        return False, None


@dataclass(frozen=True)
class TerminalHostRecord:
    site_id: str
    source_domain: str
    terminal_host: str
    terminal_url: str = ""
    plugin_matched: bool | None = None
    plugin_id: str | None = None
    resolution_succeeded: bool = False
    outcome: str = ""
    error: str = ""

    @classmethod
    def from_eval_result(cls, item: dict[str, Any] | "TerminalHostRecord") -> "TerminalHostRecord":
        if isinstance(item, cls):
            return item
        terminal_url = str(item.get("terminal_url") or item.get("first_url") or "")
        th = _normalize_host(str(item.get("terminal_host") or item.get("expected_terminal_host") or ""))
        if not th and terminal_url:
            th = _normalize_host(terminal_url)
        outcome = str(item.get("outcome") or "")
        if "resolution_succeeded" in item:
            succeeded = bool(item["resolution_succeeded"])
        else:
            succeeded = outcome in ("resolved_file", "resolved_collection", "known_hoster_landing", "provider_handoff")
        return cls(
            site_id=str(item.get("site_id") or item.get("id") or item.get("name") or ""),
            source_domain=_normalize_host(str(item.get("source_domain") or item.get("domain") or item.get("host") or "")),
            terminal_host=th,
            terminal_url=terminal_url,
            plugin_matched=item.get("plugin_matched") if "plugin_matched" in item else None,
            plugin_id=item.get("plugin_id") if item.get("plugin_id") else None,
            resolution_succeeded=succeeded,
            outcome=outcome,
            error=str(item.get("error") or ""),
        )


def _priority_label(count: int) -> str:
    if count >= 5:
        return "P0"
    if count >= 2:
        return "P1"
    return "P2"


class PluginGapAnalyzer:
    """Ranks missing or broken terminal-host plugins from Explore evaluation results."""

    def __init__(
        self,
        matcher: PluginIndexMatcher | None = None,
        *,
        index_path: Path | str = DEFAULT_PLUGINS_INDEX,
        plugin_manager: Any | None = None,
    ) -> None:
        self.matcher = matcher or PluginIndexMatcher(index_path=index_path, plugin_manager=plugin_manager)

    def analyze(self, results: Iterable[dict[str, Any] | TerminalHostRecord]) -> dict[str, Any]:
        records = [TerminalHostRecord.from_eval_result(r) for r in results]

        missing_by_host: dict[str, list[TerminalHostRecord]] = defaultdict(list)
        supported_by_host: dict[str, list[tuple[str, TerminalHostRecord]]] = defaultdict(list)

        with_terminal = 0
        supported_hits = 0
        unsupported_hits = 0
        broken_supported_hits = 0

        for rec in records:
            if not rec.terminal_host:
                continue
            with_terminal += 1
            if rec.plugin_matched is not None:
                matched = bool(rec.plugin_matched)
                pid = rec.plugin_id
            else:
                matched, pid = self.matcher.match(rec.terminal_url or rec.terminal_host)

            if matched:
                supported_hits += 1
                supported_by_host[rec.terminal_host].append((pid or "unknown", rec))
                if not rec.resolution_succeeded:
                    broken_supported_hits += 1
            else:
                unsupported_hits += 1
                missing_by_host[rec.terminal_host].append(rec)

        missing_ranked = []
        for host, items in sorted(missing_by_host.items(), key=lambda kv: (-len(kv[1]), kv[0])):
            missing_ranked.append({
                "host": host,
                "count": len(items),
                "suggested_priority": _priority_label(len(items)),
                "sites": sorted({i.site_id for i in items if i.site_id}),
                "sample_urls": [i.terminal_url for i in items if i.terminal_url][:3],
            })

        broken_ranked = []
        healthy_supported = []
        for host, pairs in sorted(supported_by_host.items(), key=lambda kv: kv[0]):
            plugin_id = pairs[0][0]
            total_hits = len(pairs)
            failed = [r for _, r in pairs if not r.resolution_succeeded]
            if failed:
                broken_ranked.append({
                    "host": host,
                    "plugin_id": plugin_id,
                    "total_hits": total_hits,
                    "failed_hits": len(failed),
                    "failure_rate": round(len(failed) / total_hits, 4),
                    "sites": sorted({r.site_id for r in failed if r.site_id}),
                    "errors": sorted({r.error or r.outcome for r in failed if (r.error or r.outcome)})[:5],
                })
            else:
                healthy_supported.append({
                    "host": host,
                    "plugin_id": plugin_id,
                    "hits": total_hits,
                })

        broken_ranked.sort(key=lambda r: (-r["failed_hits"], -r["failure_rate"], r["host"]))
        healthy_supported.sort(key=lambda r: (-r["hits"], r["host"]))

        return {
            "summary": {
                "total_results": len(records),
                "with_terminal_host": with_terminal,
                "supported_hits": supported_hits,
                "unsupported_hits": unsupported_hits,
                "broken_supported_hits": broken_supported_hits,
                "unique_missing_hosts": len(missing_ranked),
                "unique_broken_hosts": len(broken_ranked),
                "unique_healthy_hosts": len(healthy_supported),
            },
            "missing_hosts": missing_ranked,
            "broken_supported_hosts": broken_ranked,
            "healthy_supported_hosts": healthy_supported,
        }

    @staticmethod
    def to_json(report: dict[str, Any]) -> str:
        return json.dumps(report, indent=2, ensure_ascii=False) + "\n"

    @staticmethod
    def to_markdown(report: dict[str, Any]) -> str:
        s = report["summary"]
        lines = [
            "# Explore v2 Terminal-Host & Plugin-Gap Report",
            "",
            "## Summary",
            f"- Total evaluated sites: **{s['total_results']}**",
            f"- Reached terminal host: **{s['with_terminal_host']}**",
            f"- Supported plugin hits: **{s['supported_hits']}** (broken: **{s['broken_supported_hits']}**)",
            f"- Unsupported (missing plugin) hits: **{s['unsupported_hits']}** across **{s['unique_missing_hosts']}** unique hosts",
            "",
            "## Missing Terminal Hosts (Ranked by Frequency)",
        ]
        if report["missing_hosts"]:
            lines.extend([
                "| Rank | Priority | Terminal Host | Hits | Affected Sites |",
                "| ---: | :---: | :--- | ---: | :--- |",
            ])
            for idx, item in enumerate(report["missing_hosts"], start=1):
                sites_str = ", ".join(item["sites"][:5])
                if len(item["sites"]) > 5:
                    sites_str += f" (+{len(item['sites']) - 5})"
                lines.append(
                    f"| {idx} | {item['suggested_priority']} | `{item['host']}` | {item['count']} | {sites_str} |"
                )
        else:
            lines.append("_No missing terminal hosts detected._")

        lines.extend(["", "## Broken or Degraded Supported Plugins"])
        if report["broken_supported_hosts"]:
            lines.extend([
                "| Terminal Host | Plugin ID | Failed / Total | Failure Rate | Errors / Outcomes |",
                "| :--- | :--- | :---: | ---: | :--- |",
            ])
            for item in report["broken_supported_hosts"]:
                errs = ", ".join(item["errors"]) or "unknown"
                lines.append(
                    f"| `{item['host']}` | `{item['plugin_id']}` | "
                    f"{item['failed_hits']}/{item['total_hits']} | "
                    f"{100.0 * item['failure_rate']:.1f}% | {errs} |"
                )
        else:
            lines.append("_All matched plugins resolved cleanly._")

        return "\n".join(lines) + "\n"
