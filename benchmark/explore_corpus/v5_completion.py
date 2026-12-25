"""Reconcile reviewed V5 outcomes against the original site manifest, fail open work."""
from __future__ import annotations

import argparse
import hashlib
import json
from collections import Counter, defaultdict
from pathlib import Path
import re

from engine.button_follower import is_verification_resource
from .split_audit import audit_snapshots
from .v5_dataset import validate_record

DELIVERY = "verified_delivery"
RESPONSE = "verified_file_response"
GATE = "unavoidable_gate"
OPEN = "open"
GATE_KINDS = {"login", "payment", "entitlement", "unavailable", "access_denied", "mandatory_verification"}


def _read(path: Path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _delivery(root, ledger, approval, captures):
    # A multipart pin must verify every item independently. Never infer a complete
    # package from the first part or from multiple interchangeable mirrors.
    targets = ledger.get("parts", [ledger["goal"]])
    proofs = approval.get("parts", [approval])
    if not targets or len(set(targets)) != len(targets) or len(proofs) != len(targets):
        return "Missing or duplicate package parts"
    remaining = set(targets)
    for item in proofs:
        name = item.get("proof")
        if not _text(name) or Path(name).name != name or not name.endswith(".json") or not (root / name).is_file():
            return "Missing local verification proof"
        proof = _read(root / name)
        if proof.get("goal") not in remaining or not _text(proof.get("source")):
            return "Unmatched goal or missing independent reference"
        remaining.remove(proof["goal"])
        digest, size = proof.get("expected_sha256"), proof.get("expected_size")
        if not (_text(digest) and re.fullmatch("[a-f0-9]{64}", digest) and type(size) is int and size > 0
                and proof.get("measured_sha256") == digest and proof.get("measured_size") == size):
            return "Missing or mismatched byte verification"
        record = captures.get(item.get("shard_sha256"))
        if not record or not (record["record_id"] == item.get("record_id") == proof.get("record_id")):
            return "Stale capture or record binding"
        terminal = record["terminal"]
        if terminal["status"] != "verified_download" or not any(
            link.get("verified") is True and link.get("sha256") == digest and link.get("size_bytes") == size
            and link.get("filename") == proof.get("filename", proof["goal"])
            for link in terminal["terminal_links"]
        ):
            return "Verified terminal does not match the pinned artifact"
    return ""


def _response(ledger, approval, captures):
    """A reviewed response establishes navigation only, never payload integrity."""
    if ledger.get("parts") or approval.get("goal") != ledger["goal"]:
        return "Missing full goal coverage"
    record = captures.get(approval.get("shard_sha256"))
    if not record or approval.get("record_id") != record["record_id"]:
        return "Stale file response review"
    size = approval.get("size_bytes")
    name = approval.get("filename")
    if not _text(name) or type(size) is not int or size <= 0:
        return "Missing reviewed filename or byte count"
    if _outcome(record) != "observed_download" or not record["hops"]:
        return "No eligible file response"
    links = record["terminal"]["terminal_links"]
    if len(links) != 1 or links[0].get("filename") != name or links[0].get("size_bytes") != size:
        return "File identity disagrees with observed response"
    mime = (links[0].get("content_type") or "").partition(";")[0].strip().lower()
    if mime.startswith("text/") or mime in {"application/json", "application/xhtml+xml", "application/xml"}:
        return "Non-binary response"
    hop = record["hops"][-1]
    if hop.get("action") != "click" or hop.get("chosen_index") is None:
        return "No attributable click"
    for event in hop.get("network_v1", []):
        if event["kind"] == "download":
            return ""
        if event["kind"] == "file" and 200 <= event["status"] < 300 and (event["attachment"] or mime):
            return ""
    return "No successful network or download event"


def _gate(ledger, approval, captures):
    branches = ledger.get("branches", [])
    gates = approval.get("gates", [])
    if not branches or approval.get("all_routes_checked") is not True or approval.get("goal") != ledger["goal"]:
        return "Unconfirmed goal or remaining alternatives"
    if any(not _text(b.get("route")) or not _text(b.get("evidence")) for b in branches):
        return "Missing route evidence"
    if Counter(g.get("route") for g in gates) != Counter(b["route"] for b in branches):
        return "Unreviewed routes remain"
    if {g.get("shard_sha256") for g in gates} != set(captures):
        return "Missing or stale route reviews"
    for g in gates:
        record = captures[g["shard_sha256"]]
        status = record["terminal"]["status"]
        if g.get("kind") not in GATE_KINDS or not _text(g.get("evidence")):
            return "Gate type or direct evidence missing"
        if status not in {"blocked_gate", "login_gate"}:
            return "A retry, timeout, unresolved challenge or file signal cannot prove a mandatory gate"
        if (status == "login_gate") != (g["kind"] == "login"):
            return "Login evidence does not match gate type"
    return ""


def decide(root, ledger, approval, captures):
    """Only an independent, evidence-bound approval can close a site."""
    if not captures:
        return OPEN, "No fresh capture"
    if not _text(ledger.get("goal")):
        return OPEN, "Pin an intended artifact"
    if any("goal_v1" in r and r["goal_v1"] != ledger["goal"] for r in captures.values()):
        return OPEN, "Captured goal conflicts with ledger"
    if not _text(approval.get("reviewer")) or not _text(approval.get("reason")):
        return OPEN, ledger.get("next_step") or "Independent review required"
    decision = approval.get("decision")
    if decision == DELIVERY:
        error = _delivery(root, ledger, approval, captures)
    elif decision == RESPONSE:
        error = _response(ledger, approval, captures)
    elif decision == GATE:
        error = _gate(ledger, approval, captures)
    else:
        return OPEN, "No approved terminal decision"
    return (OPEN, error) if error else (decision, approval["reason"])


def _outcome(record):
    terminal = record["terminal"]
    if terminal["status"] == "observed_download" and any(
        is_verification_resource(link["url_redacted"]) for link in terminal["terminal_links"]
    ):
        return "quarantined_verification_traffic"
    return terminal["status"]


def reconcile(root: Path):
    groups = _read(root / "manifest.json")["assignments"]
    expected = [site for group in groups.values() for site in group]
    if not expected or len(set(expected)) != len(expected):
        raise ValueError("Manifest must name each assigned site once")
    ledgers = {}
    for path in sorted(root.glob("*_sites.json")):
        batch = _read(path)
        if ledgers.keys() & batch.keys():
            raise ValueError(f"Duplicate site ledger in {path.name}")
        ledgers.update(batch)
    approvals = _read(root / "approvals.json") if (root / "approvals.json").exists() else {}
    response_file = root / "response_reviews.json"
    if response_file.exists():
        for site, review in _read(response_file).items():
            if review.get("decision") != RESPONSE:
                raise ValueError("Unexpected response review type")
            if site in approvals and approvals[site].get("decision") != DELIVERY:
                raise ValueError("Contradictory site reviews")
            approvals.setdefault(site, review)
    if (set(ledgers) | set(approvals)) - set(expected):
        raise ValueError("Ledger or review outside assignment")
    audit = audit_snapshots()
    by_site = defaultdict(dict)
    seen = set()
    for path in sorted(root.glob("*.jsonl")):
        data = path.read_bytes()
        record = json.loads(data)
        errors = validate_record(record, train_only=True, audit=audit)
        # Distinct replays may have identical record IDs (e.g. a zero-click gate).
        # Byte-identical copies are not additional attempts.
        digest = hashlib.sha256(data).hexdigest()
        if errors or record["site_id"] not in expected or digest in by_site[record["site_id"]]:
            raise ValueError(f"{path.name}: {errors or 'unexpected site or duplicate file'}")
        seen.add(record["record_id"])
        by_site[record["site_id"]][digest] = record
    sites = {}
    pending = defaultdict(list)
    for site in expected:
        captures = by_site[site]
        ledger = ledgers.get(site, {})
        status, reason = decide(root, ledger, approvals.get(site, {}), captures)
        outcomes = Counter(_outcome(r) for r in captures.values())
        if status == OPEN:
            if not captures or not _text(ledger.get("goal")):
                stage = "pin_or_capture"
            elif "verified_download" in outcomes or site in approvals:
                stage = "review_evidence"
            elif "observed_download" in outcomes:
                stage = "verify_identity"
            elif "provider_handoff" in outcomes:
                stage = "follow_provider"
            else:
                stage = "inspect_remaining_routes"
            pending[stage].append(site)
        sites[site] = dict(status=status, reason=reason, goal=ledger.get("goal"), attempts=len(captures),
                           outcomes=outcomes, distinct_records=len({r["record_id"] for r in captures.values()}))
    counts = Counter(row["status"] for row in sites.values())
    return dict(assigned=len(expected), attempts=sum(map(len, by_site.values())), distinct_records=len(seen),
                counts={k: counts[k] for k in (DELIVERY, RESPONSE, GATE, OPEN)},
                pending=dict(pending), sites=sites)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--write-report", action="store_true",
                        help="Atomically refresh completion.json and the open work queue beside the manifest")
    args = parser.parse_args()
    report = reconcile(args.directory)
    if args.write_report:
        from tempfile import TemporaryDirectory
        with TemporaryDirectory(dir=args.directory) as temp:
            path = Path(temp) / "completion.json"
            path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf8")
            path.replace(args.directory / path.name)
        print(json.dumps({k: v for k, v in report.items() if k != "sites"}, indent=2))
    else:
        print(json.dumps(report, indent=2, ensure_ascii=True))
    return int(report["counts"][OPEN] > 0)


if __name__ == "__main__":
    raise SystemExit(main())
