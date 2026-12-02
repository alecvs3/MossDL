"""Tier 0: AST static scanner for unrouted HTTP/socket/browser bypasses in engine/."""
from __future__ import annotations

import ast
from pathlib import Path
from typing import Any

from .runner import ROOT, AuditFinding, make_finding

# Files legitimately allowed to touch raw HTTP/socket APIs directly:
# - route_http.py IS the routing wrapper
# - rpc_server.py / local IPC / rust_session.py talk only to localhost
# - routes.py has intentional direct healthcheck + TCP pre-check (audited separately)
# - flaresolverr_client.py talks only to the local FlareSolverr sidecar API
#   (127.0.0.1:8191) and passes the active proxy into the browser session payload
ALLOWLIST_FILES = {
    "route_http.py",
    "rpc_server.py",
    "rust_session.py",
    "routes.py",
    "local_server.py",
    "health.py",
    "flaresolverr_client.py",
}

BYPASS_PATTERNS: list[tuple[str, str, str]] = [
    ("urllib.request.urlopen", "CRITICAL", "Direct urllib.request.urlopen bypasses active VPN/proxy route"),
    ("urllib.request.build_opener", "HIGH", "Raw urllib build_opener ignores route_http active proxy"),
    ("httpx.Client", "HIGH", "Unrouted httpx.Client() can leak direct IP unless proxy= is explicitly bound"),
    ("httpx.AsyncClient", "HIGH", "Unrouted httpx.AsyncClient() can leak direct IP unless proxy= is explicitly bound"),
    ("httpx.get", "CRITICAL", "Direct httpx.get() bypasses route_http"),
    ("httpx.post", "CRITICAL", "Direct httpx.post() bypasses route_http"),
    ("requests.get", "CRITICAL", "Direct requests.get() bypasses route_http"),
    ("requests.post", "CRITICAL", "Direct requests.post() bypasses route_http"),
    ("requests.request", "CRITICAL", "Direct requests.request() bypasses route_http"),
    ("requests.Session", "HIGH", "Direct requests.Session() may bypass route_http"),
]


def _dotted_name(node: ast.AST) -> str:
    parts: list[str] = []
    cur: ast.AST | None = node
    while isinstance(cur, ast.Attribute):
        parts.append(cur.attr)
        cur = cur.value
    if isinstance(cur, ast.Name):
        parts.append(cur.id)
        return ".".join(reversed(parts))
    return ""


def _has_proxy_kwarg(call: ast.Call) -> bool:
    for kw in call.keywords:
        if kw.arg in {"proxy", "proxies"}:
            return True
    return False


def _is_localhost_call(call: ast.Call) -> bool:
    for arg in call.args[:1]:
        if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
            low = arg.value.lower()
            if "127.0.0.1" in low or "localhost" in low or "[::1]" in low:
                return True
    return False


def run_suite(*, repro: str | None = None, live_config: str | None = None) -> list[AuditFinding]:
    suite = "static_leaks"
    engine_dir = ROOT / "engine"
    findings: list[AuditFinding] = []
    hits_by_file: dict[str, list[dict[str, Any]]] = {}

    for py_file in sorted(engine_dir.rglob("*.py")):
        rel = py_file.relative_to(engine_dir).as_posix()
        if py_file.name in ALLOWLIST_FILES:
            continue
        try:
            source = py_file.read_text(encoding="utf-8", errors="replace")
            tree = ast.parse(source, filename=rel)
        except SyntaxError:
            continue

        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            name = _dotted_name(node.func)
            for pattern, severity, desc in BYPASS_PATTERNS:
                if name == pattern or name.endswith("." + pattern):
                    if _has_proxy_kwarg(node) or _is_localhost_call(node):
                        continue
                    hits_by_file.setdefault(rel, []).append({
                        "line": getattr(node, "lineno", 0),
                        "call": name,
                        "severity": severity,
                        "desc": desc,
                    })

    if not hits_by_file:
        case_id = f"{suite}.clean"
        if not repro or repro == case_id:
            findings.append(make_finding(case_id, suite, 0, "PASS", severity="INFO",
                                         summary="No unrouted HTTP bypass calls found in engine/"))
        return findings

    for rel, hits in sorted(hits_by_file.items()):
        case_id = f"{suite}.{rel.replace('/', '_').replace('.py', '')}"
        if repro and repro != case_id:
            continue
        worst = min(hits, key=lambda h: 0 if h["severity"] == "CRITICAL" else 1)
        detail_lines = [f"L{h['line']}: {h['call']} — {h['desc']}" for h in hits]
        findings.append(make_finding(
            case_id, suite, 0, "WARN",
            severity=worst["severity"],
            summary=f"{len(hits)} potential unrouted HTTP call(s) in engine/{rel}",
            permutation={"file": f"engine/{rel}", "count": len(hits)},
            details="\n".join(detail_lines),
        ))
    return findings
