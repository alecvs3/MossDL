"""Run configuration: defaults (runs/headline.sh), validation, and the runner's argv.

Nothing from the browser reaches a command line unless it matched a whitelist here, and
the command line is always an argument list (never a shell string).
"""

from __future__ import annotations

import os
import re
import sys
import time
from pathlib import Path

import psutil

from .. import adapters, isolation, scenarios
from . import paths
from .paths import BadRequest

HEADLINE_SCENARIOS = ["lan-1g-single", "many-100x10m", "filehost-throttled", "high-latency", "flaky-drops"]
HEADLINE_CLIENTS = ["mossdl", "aria2", "motrix", "mister", "xdm", "abdm", "fdm", "jdownloader"]
POLICIES = ("defaults", "equalized", "both")
PRIORITIES = ("below_normal", "normal", "above_normal", "high")
NO_CONFIRM = ("mossdl", "aria2")  # the runner asks no confirmation for these (runner._run)
_TEXT = re.compile(r"[A-Za-z0-9 ._()+-]{1,60}")
_CPUS = re.compile(r"\d{1,3}(-\d{1,3})?(,\d{1,3}(-\d{1,3})?)*")
_PUBLIC = {"public_url": re.compile(r"https?://[A-Za-z0-9._~:/?@!$&()*+,;=%-]{4,500}"),
           "public_sha256": re.compile(r"[0-9a-fA-F]{64}"), "public_size": re.compile(r"\d{1,15}")}


def _text(value: str) -> str:
    if not _TEXT.fullmatch(value):
        raise BadRequest(f"{value!r} has characters that are not allowed here")
    return value


def _port(value: str) -> str:
    if not re.fullmatch(r"[0-9]{4,5}", value) or not 1024 <= int(value) <= 65535:
        raise BadRequest(f"port must be 1024-65535, got {value!r}")
    return value


def _choice(*allowed: str):
    def check(value: str) -> str:
        if value not in allowed:
            raise BadRequest(f"must be one of {', '.join(allowed)}, got {value!r}")
        return value
    return check


def _existing(name: str | None = None, directory: bool = False):
    what = f"{'folder' if directory else 'file'}{f' named {name}' if name else ''}"

    def check(value: str) -> str:
        path = Path(value)
        if value.startswith(("\\\\", "//")) or not path.is_absolute() or (name and path.name.lower() != name):
            raise BadRequest(f"{value!r} must be an absolute local path to a {what}")
        if not (path.is_dir() if directory else path.is_file()):
            raise BadRequest(f"{value!r}: no such {what}")
        return value
    return check


# The only --opt keys the browser may set. Executable overrides are deliberately absent;
# core_path is held to a file called transfer-core.exe.
OPTIONS = {"mossdl.mode": _choice("engine", "core"), "mossdl.core_path": _existing("transfer-core.exe"),
           "aria2.port": _port, "motrix.version": _text, "mister.ipc": _existing("ipc.json"), "xdm.version": _text,
           "jdownloader.jd_home": _existing(directory=True),
           **{f"{name}.confirmed": _choice("1") for name in adapters.REGISTRY if name not in NO_CONFIRM}}


def defaults() -> dict:
    """What runs/headline.sh passes. core_path starts at the local release build, if there is one."""
    env = os.environ
    core = next((str(p) for p in (Path(env.get("TRANSFER_CORE_PATH") or "-"),
                                  paths.BENCHMARK.parent / "src-tauri" / "target" / "release" / "transfer-core.exe")
                 if p.is_file()), "")
    opts = {"mossdl.mode": "engine", "mossdl.core_path": core, "motrix.version": "Motrix 1.8.19",
            "mister.ipc": f"{env.get('APPDATA', '')}\\misterdownloadmanager\\ipc.json", "xdm.version": "9.0.12",
            "jdownloader.jd_home": f"{env.get('LOCALAPPDATA', '')}\\JDownloader 2",
            **{f"{c}.confirmed": "1" for c in HEADLINE_CLIENTS if c not in NO_CONFIRM}}
    return {"run_id": time.strftime("run-%Y%m%d-%H%M%S"), "scenarios": list(HEADLINE_SCENARIOS),
            "clients": list(HEADLINE_CLIENTS), "policy": "defaults", "trials": 0, "warmup": 1,
            "connections": 8, "concurrent": 4, "adaptive": False, "max_trials": 5, "ci_target": 0.05, "slow_cap": None,
            "desktop": True, "manage_apps": True,
            "priority": "above_normal", "cpus": "4-15", "harness_priority": "above_normal",
            "harness_cpus": "4-15", "max_outside_cpu": 40, "noise_retries": 2, "opts": opts,
            "public_url": "", "public_sha256": "", "public_size": ""}


def meta() -> dict:
    return {"scenarios": [{"name": s.name, "kind": s.kind, "description": s.description, "trials": s.trials}
                          for s in scenarios.catalogue().values()],
            "clients": [{"id": cls.name, "name": cls.display_name} for cls in adapters.REGISTRY.values()],
            "policies": POLICIES, "priorities": PRIORITIES, "options": sorted(OPTIONS),
            "logical_cpus": psutil.cpu_count(), "defaults": defaults()}


# ---- validation ----------------------------------------------------------------------
def _pick(data: dict, key: str, allowed) -> list[str]:
    chosen = data.get(key)
    if not isinstance(chosen, list) or not chosen:
        raise BadRequest(f"pick at least one of: {key}")
    unknown = [item for item in chosen if not isinstance(item, str) or item not in allowed]
    if unknown:
        raise BadRequest(f"unknown {key}: {unknown}")
    return list(dict.fromkeys(chosen))


def _int(data: dict, key: str, low: int, high: int) -> int:
    value = data.get(key)
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise BadRequest(f"{key} must be a whole number from {low} to {high}")
    return value


def _number(data: dict, key: str, above: float, most: float, optional: bool = False) -> float | None:
    value = data.get(key)
    if value is None and optional:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not above < value <= most:
        raise BadRequest(f"{key} must be more than {above} and at most {most}")
    return value


def _cpu_set(data: dict, key: str) -> str | None:
    value = data.get(key) or None
    if value is None:
        return None
    if not isinstance(value, str) or not _CPUS.fullmatch(value):
        raise BadRequest(f"{key} must look like 4-15 or 0,2,4-7")
    try:
        isolation.parse_cpus(value)
    except ValueError as exc:
        raise BadRequest(f"{key}: {exc}") from exc
    return value


def _priority(data: dict, key: str) -> str | None:
    value = data.get(key) or None
    if value is not None and value not in PRIORITIES:
        raise BadRequest(f"{key} must be one of {', '.join(PRIORITIES)}")
    return value


def _public(data: dict) -> dict:
    out = {key: str(data.get(key) or "") for key in _PUBLIC}
    for key, rule in _PUBLIC.items():
        if out[key] and not rule.fullmatch(out[key]):
            raise BadRequest(f"{key} is not valid")
    if not out["public_url"]:
        raise BadRequest("public-cdn needs a public URL")
    return out


def _options(data: dict, clients: list[str]) -> dict:
    opts, clean = data.get("opts") or {}, {}
    if not isinstance(opts, dict):
        raise BadRequest("opts must be an object")
    for key, value in opts.items():
        if key not in OPTIONS:
            raise BadRequest(f"option {key!r} is not one the dashboard may set")
        if key.partition(".")[0] not in clients or value in (None, ""):
            continue  # option of a client outside this run, or left blank in the form: the adapter default applies
        try:
            clean[key] = OPTIONS[key](str(value))
        except BadRequest as exc:
            raise BadRequest(f"{key}: {exc}") from exc
    return clean


def validate(data: object) -> dict:
    """A clean config dict, or BadRequest naming the first field that is not acceptable."""
    if not isinstance(data, dict):
        raise BadRequest("expected a JSON object")
    clean = {"run_id": paths.run_id(data.get("run_id")),
             "scenarios": _pick(data, "scenarios", scenarios.catalogue()),
             "clients": _pick(data, "clients", adapters.REGISTRY),
             "policy": data.get("policy"), "trials": _int(data, "trials", 0, 100),
             "warmup": _int(data, "warmup", 0, 5), "connections": _int(data, "connections", 1, 64),
             "concurrent": _int(data, "concurrent", 1, 64), "noise_retries": _int(data, "noise_retries", 0, 10),
             "adaptive": data.get("adaptive") is True, "max_trials": _int(data, "max_trials", 1, 100),
             "ci_target": _number(data, "ci_target", 0, 0.99),
             "slow_cap": _number(data, "slow_cap", 0, 86400, optional=True),
             "max_outside_cpu": _number(data, "max_outside_cpu", 0, 100, optional=True),
             "desktop": data.get("desktop") is True, "manage_apps": data.get("manage_apps") is True,
             "priority": _priority(data, "priority"), "harness_priority": _priority(data, "harness_priority"),
             "cpus": _cpu_set(data, "cpus"), "harness_cpus": _cpu_set(data, "harness_cpus")}
    if clean["policy"] not in POLICIES:
        raise BadRequest(f"policy must be one of {', '.join(POLICIES)}")
    clean["opts"] = _options(data, clean["clients"])
    clean.update(_public(data) if "public-cdn" in clean["scenarios"] else {})
    return clean


# ---- command line --------------------------------------------------------------------
def argv(config: dict, resume: bool = False) -> list[str]:
    """The runner command line for a validated config."""
    out = [sys.executable, "-m", "harness.runner"]
    for name in config["scenarios"]:
        out += ["--scenario", name]
    for name in config["clients"]:
        out += ["--client", name]
    if config["policy"] != "defaults":
        out += ["--policy", config["policy"]]
    if config["policy"] != "defaults" or (config["connections"], config["concurrent"]) != (8, 4):
        out += ["--connections", str(config["connections"]), "--concurrent", str(config["concurrent"])]
    out += ["--desktop"] * config["desktop"] + ["--manage-apps"] * config["manage_apps"]
    for key in ("priority", "cpus", "harness_priority", "harness_cpus", "max_outside_cpu"):
        if config[key] is not None:
            out += [f"--{key.replace('_', '-')}", str(config[key])]
    out += ["--noise-retries", str(config["noise_retries"]), "--warmup", str(config["warmup"])]
    if config["trials"]:
        out += ["--trials", str(config["trials"])]
    if config["adaptive"]:
        out += ["--adaptive", "--max-trials", str(config["max_trials"]), "--ci-target", str(config["ci_target"])]
        out += ["--slow-cap", str(config["slow_cap"])] if config["slow_cap"] else []
    for key, value in config["opts"].items():
        out += ["--opt", f"{key}={value}"]
    for key in _PUBLIC:
        if config.get(key):
            out += [f"--{key.replace('_', '-')}", config[key]]
    return [*out, "--run-id", config["run_id"], *(["--resume"] if resume else [])]


def saved(rid: str) -> dict:
    """A run's config: what the dashboard stored at Start, else rebuilt from the runner's env.json."""
    stored = paths.read_json(paths.file(rid, "dashboard.json")).get("config")
    if stored:
        return validate(stored)
    args = paths.read_json(paths.file(rid, "env.json")).get("argv")
    if not args:
        raise BadRequest(f"{rid}: no env.json, so its settings are unknown")
    if args.get("server_url"):
        raise BadRequest(f"{rid}: it used an external server ({args['server_url']}); resume it from the command line")
    if args.get("desktop") not in (None, "MossDLBench"):
        raise BadRequest(f"{rid}: it used a custom desktop name; resume it from the command line")
    data = {**defaults(), **{k: args.get(k) for k in defaults() if k in args}, "run_id": rid,
            "scenarios": args["scenario"], "clients": args["client"], "desktop": bool(args.get("desktop")),
            "opts": dict(p.split("=", 1) for p in args.get("opt", []))}
    return validate(data)
