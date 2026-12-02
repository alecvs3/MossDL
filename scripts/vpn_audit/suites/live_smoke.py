"""Tier 2: Optional live-internet smoke test (opt-in via --tier 2 --live-config <json>)."""
from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

from engine import route_http

from ..lab.wg_pool import IsolatedService
from ..runner import AuditFinding, make_finding, run_check


def run_suite(*, repro: str | None = None, live_config: str | None = None) -> list[AuditFinding]:
    suite = "live_smoke"
    findings: list[AuditFinding] = []
    cfg_path = live_config or os.environ.get("VPN_AUDIT_LIVE_CONFIG")
    if not cfg_path or not Path(cfg_path).is_file():
        findings.append(make_finding(
            f"{suite}.skipped", suite, 2, "SKIP", severity="INFO",
            summary="No --live-config or VPN_AUDIT_LIVE_CONFIG supplied (Tier 2 is opt-in)",
        ))
        return findings

    cfg = json.loads(Path(cfg_path).read_text(encoding="utf-8"))
    ip_url = str(cfg.get("ip_url") or "https://api.ipify.org?format=json")
    routes: list[dict[str, Any]] = list(cfg.get("routes") or [])

    with IsolatedService() as iso:
        svc = iso.service
        # Baseline direct IP
        direct_ip = None
        try:
            with route_http.urlopen(ip_url, timeout=8.0, proxy=None) as r:
                direct_ip = json.loads(r.read().decode("utf-8")).get("ip")
        except Exception as exc:
            findings.append(make_finding(f"{suite}.direct_baseline", suite, 2, "FAIL", severity="HIGH",
                                         summary=f"Could not fetch direct baseline IP: {exc}"))
            return findings

        for entry in routes:
            rid = str(entry["id"])
            cid = f"{suite}.{rid}"
            if repro and repro != cid:
                continue

            def _check(ent: dict[str, Any] = entry, base_ip: str | None = direct_ip):
                if ent.get("kind") == "wireguard" and ent.get("conf_path"):
                    conf_text = Path(ent["conf_path"]).read_text(encoding="utf-8")
                    svc.dispatch("route_save_wireguard", {"id": ent["id"], "conf_text": conf_text})
                else:
                    svc.dispatch("route_save", ent)
                t0 = time.perf_counter()
                iso.activate(ent["id"])
                iso.wait_connected(timeout=20.0)
                with route_http.urlopen(ip_url, timeout=10.0) as r:
                    egress_ip = json.loads(r.read().decode("utf-8")).get("ip")
                elapsed = (time.perf_counter() - t0) * 1000.0
                assert egress_ip and egress_ip != base_ip, (
                    f"Egress IP ({egress_ip}) matched direct IP ({base_ip}) — possible leak!"
                )
                return ("PASS", f"egress={egress_ip} (direct={base_ip}) in {elapsed:.0f}ms", "")

            findings.append(run_check(cid, suite, 2, _check, severity="CRITICAL",
                                      permutation={"route_id": rid, "kind": entry.get("kind")}))
        iso.activate("direct")

    return findings
