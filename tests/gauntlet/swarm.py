"""Deterministic density-swept swarm runner (Csmith p=rand() + TigerBeetle Git-SHA seed).

Runs seeded combinations of orthogonal HTTP/proxy/restart faults against MossDL's real
download & extraction pipeline, grouping failures by root signature.
"""

from __future__ import annotations

import argparse
import collections
import hashlib
import json
import random
import tempfile
from pathlib import Path
from typing import Any

from tests.gauntlet.adv_server import AdvRoute, AdversarialServer
from tests.gauntlet.contract import WorldManifest
from tests.gauntlet.runner import ROOT, run_single_stage

FAULT_AXES: tuple[str, ...] = (
    "raw_20b",
    "trickle",
    "die_after",
    "ignore_range",
    "limit_429",
    "flip_etag",
    "restart_mid_download",
)


def parse_seed(raw: str) -> int:
    """TigerBeetle fuzz.zig pattern: accept integer OR 40-char Git commit SHA."""
    text = raw.strip()
    if len(text) == 40 and all(c in "0123456789abcdefABCDEF" for c in text):
        return int(text[:16], 16)
    return int(text)


def sample_swarm_profile(rng: random.Random) -> dict[str, Any]:
    """Csmith driver/random_test density-swept sampling: pick master density p first."""
    density = rng.random()
    enabled = [axis for axis in FAULT_AXES if rng.random() < density]
    if not enabled:
        enabled = [rng.choice(FAULT_AXES)]
    pipes: list[str] = []
    if "raw_20b" in enabled:
        pipes.append("raw_20b")
    if "trickle" in enabled:
        pipes.append(f"trickle(0.02,{rng.choice([4096, 8192, 16384])})")
    if "die_after" in enabled:
        pipes.append(f"die_after({rng.choice([16384, 49152, 98304])},1)")
    if "ignore_range" in enabled:
        pipes.append("ignore_range")
    if "limit_429" in enabled:
        pipes.append("limit_429(1.0,0)")
    if "flip_etag" in enabled:
        pipes.append("flip_etag(1)")
    return {
        "density": round(density, 3),
        "enabled": enabled,
        "pipe": "|".join(pipes),
        "restart_mid_download": "restart_mid_download" in enabled,
    }


def run_swarm(base_seed: int, runs: int, out_dir: Path) -> dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    bookkeeper: collections.Counter[str] = collections.Counter()
    clusters: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
    passed = 0

    for i in range(runs):
        seed = base_seed + i
        rng = random.Random(seed)
        profile = sample_swarm_profile(rng)
        for ax in profile["enabled"]:
            bookkeeper[ax] += 1

        size = rng.choice([65536, 196608, 393216])
        payload = rng.randbytes(size)
        sha = hashlib.sha256(payload).hexdigest()

        with tempfile.TemporaryDirectory(prefix=f"mossdl_swarm_{seed}_") as td:
            srv_log = Path(td) / "server.jsonl"
            srv = AdversarialServer(log_path=srv_log)
            try:
                srv.set_route("/swarm.bin", AdvRoute(body=payload, etag=f'"v-{seed}"', accept_ranges=True))
                qs = f"?pipe={profile['pipe']}" if profile["pipe"] else ""
                url = f"{srv.base_url}/swarm.bin{qs}"
                manifest = WorldManifest(
                    world_id=f"swarm_{seed}",
                    title=f"Swarm seed {seed}",
                    entry_url=url,
                    direct_download={"url": url, "filename": "swarm.bin"},
                    expected_files={"swarm.bin": {"size": size, "sha256": sha}},
                )
                res = run_single_stage(
                    manifest,
                    stage="direct",
                    server_log_path=srv_log,
                    artifact_dir=out_dir / f"seed_{seed}",
                    timeout_s=30.0,
                    restart_mid_download=profile["restart_mid_download"],
                )
                res["profile"] = profile
                if res["verdict"] == "pass":
                    passed += 1
                    print(f"[PASS] seed={seed} faults={profile['enabled']} ({res['elapsed_s']}s)")
                else:
                    sig = res["issues"][0].split(":")[0] if res["issues"] else "unknown"
                    clusters[sig].append(res)
                    print(f"[FAIL] seed={seed} faults={profile['enabled']} sig={sig} issues={res['issues']}")
            finally:
                srv.close()

    report = {
        "base_seed": base_seed,
        "runs": runs,
        "passed": passed,
        "failed": runs - passed,
        "bookkeeper": dict(bookkeeper),
        "clusters": {k: len(v) for k, v in clusters.items()},
        "failures": dict(clusters),
    }
    (out_dir / "swarm_report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run density-swept swarm tests against MossDL.")
    parser.add_argument("--seed", default="20261225", help="Integer seed or 40-char Git SHA.")
    parser.add_argument("--runs", type=int, default=8)
    parser.add_argument("--out", default=str(ROOT / "scratch" / "gauntlet" / "swarm_latest"))
    args = parser.parse_args(argv)
    rep = run_swarm(parse_seed(args.seed), args.runs, Path(args.out))
    print(f"\nSwarm: {rep['passed']}/{rep['runs']} passed | bookkeeper={rep['bookkeeper']} | clusters={rep['clusters']}")
    return 0 if rep["failed"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
