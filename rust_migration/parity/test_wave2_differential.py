"""Python half of the Wave 2 cross-language differential parity oracle.

Verifies Python (`engine/`) matches every case in `src-tauri/crates/control-plane/tests/cases/wave2_parity_cases.json`,
which `crates/control-plane/tests/wave2_parity.rs` verifies simultaneously in Rust.
"""
from __future__ import annotations

import json
import types
import unittest
from pathlib import Path

from engine.capture import (
    canonical_source,
    noise_reason,
    normalize_candidate,
    rank_candidates,
    redacted_url,
    source_fingerprint,
)
from engine.challenge_lifecycle import (
    NEXT_ACTION,
    advance,
    command_outcome,
    generation_of,
    recover_after_restart,
    state_of,
)
from engine.challenge_routing import Health, SolverCapability, route
from engine.lifecycle import (
    ARCHIVE_EVENT_STAGE_MAP,
    SOLVER_STAGE_MAP,
    STATE_STAGE_SYNC,
    is_legal_transition,
    stage_label,
)
from engine.multipart_gate import Member, out_of_leaders, payload_decision, pick_leader, sibling_decision
from engine.reliability import RetryPolicy, classify_transport_signal, decide_retry, parse_retry_after

CASES = json.loads((Path(__file__).resolve().parents[2] / "src-tauri/crates/control-plane/tests/cases/wave2_parity_cases.json").read_text(encoding="utf-8"))


class _StubChallenge:
    def __init__(self, cid: str = "ch-0", ctype: str = "turnstile", params: dict | None = None) -> None:
        self.id = cid
        self.task_id = None
        self.captcha_type = ctype
        self.params = {} if params is None else dict(params)


class _StubSolver:
    def __init__(self, spec: dict) -> None:
        self.solver_id = spec["solver_id"]
        self.enabled = spec["enabled"]
        self._health = Health(spec["health"]["healthy"], spec["health"].get("reason", ""))
        self._can_solve = spec.get("can_solve", True)
        raw_cap = spec["capability"]
        if raw_cap is None:
            self._cap = None
        else:
            inputs = {k: tuple(frozenset(g) for g in v) for k, v in raw_cap.get("inputs", {}).items()}
            self._cap = SolverCapability(
                challenge_types=frozenset(raw_cap["challenge_types"]),
                output=raw_cap["output"],
                artifact_scope=raw_cap["artifact_scope"],
                inputs=inputs,
                identity_bound=raw_cap.get("identity_bound", False),
                production=raw_cap.get("production", True),
                manual=raw_cap.get("manual", False),
            )

    def capability(self) -> SolverCapability | None:
        return self._cap

    def health(self) -> Health:
        return self._health

    def can_solve(self, _challenge: object) -> bool:
        return self._can_solve


class Wave2PythonRustParityTests(unittest.TestCase):
    def test_lifecycle(self) -> None:
        section = CASES["lifecycle"]
        for c in section["stage_labels"]:
            self.assertEqual(stage_label(c["stage"]), c["expected"])
        for c in section["transitions"]:
            self.assertEqual(is_legal_transition(c["from"], c["to"]), c["expected"], f"{c['from']} -> {c['to']}")
        for c in section["state_stage_sync"]:
            self.assertEqual(STATE_STAGE_SYNC.get(c["state"]), c["expected"])
        for c in section["solver_stage_map"]:
            self.assertEqual(SOLVER_STAGE_MAP.get(c["step"]), c["expected"])
        for c in section["archive_event_stage_map"]:
            self.assertEqual(ARCHIVE_EVENT_STAGE_MAP.get(c["event"]), c["expected"])

    def test_challenge_lifecycle(self) -> None:
        section = CASES["challenge_lifecycle"]
        for c in section["next_action"]:
            self.assertEqual(NEXT_ACTION.get(c["state"], "none"), c["expected"])
        for seq in section["sequences"]:
            ch = _StubChallenge(cid=seq["name"])
            for idx, step in enumerate(seq["steps"]):
                if step["op"] == "advance":
                    ok = advance(ch, step["to"], step["reason"])
                else:
                    ok = recover_after_restart(ch)
                self.assertEqual(ok, step["ok"], f"{seq['name']}[{idx}] ok")
                self.assertEqual(state_of(ch), step["state"], f"{seq['name']}[{idx}] state")
                self.assertEqual(generation_of(ch), step["generation"], f"{seq['name']}[{idx}] gen")
                self.assertEqual(len(ch.params["lifecycle"]["history"]), step["history_len"], f"{seq['name']}[{idx}] hist")
        for c in section["command_outcomes"]:
            if c["present"]:
                ch = types.SimpleNamespace(
                    id="ch",
                    params={"lifecycle": {"state": c["state"], "generation": c["current_gen"], "reason": "", "updated_at": 0.0, "history": []}},
                )
                self.assertEqual(command_outcome(ch, c["cmd_gen"]), c["expected"])
            else:
                self.assertEqual(command_outcome(None, c["cmd_gen"]), c["expected"])

    def test_challenge_routing(self) -> None:
        for case in CASES["challenge_routing"]:
            ch_spec = case["challenge"]
            ch = _StubChallenge(ch_spec["id"], ch_spec["captcha_type"], ch_spec.get("params", {}))
            solvers = [_StubSolver(s) for s in case["solvers"]]
            plan = route(ch, solvers, automation_enabled=case["automation_enabled"], type_enabled=case["type_enabled"], log=False)
            exp = case["expected"]
            self.assertEqual([s.solver_id for s in plan.automated], exp["automated"], case["name"])
            self.assertEqual([s.solver_id for s in plan.shadow], exp["shadow"], case["name"])
            self.assertEqual([s.solver_id for s in plan.manual], exp["manual"], case["name"])
            self.assertEqual(plan.manual_required, exp["manual_required"], case["name"])
            self.assertEqual([d.__dict__ for d in plan.decisions], exp["decisions"], case["name"])

    def test_multipart_gate(self) -> None:
        section = CASES["multipart_gate"]
        for c in section["pick_leader"]:
            members = [Member(**m) for m in c["members"]]
            leader = pick_leader(members)
            self.assertEqual(leader.id if leader else None, c["expected"])
        for c in section["out_of_leaders"]:
            members = [Member(**m) for m in c["members"]]
            self.assertEqual(out_of_leaders(members), c["expected"])
        for c in section["sibling_decision"]:
            members = [Member(**m) for m in c["members"]]
            got = sibling_decision(
                members, c["part1_id"], part1_proven=c["part1_proven"],
                since_last_release=c["since_last_release"], stagger=c["stagger"],
                leader_settled=c["leader_settled"], max_lanes=c["max_lanes"],
            )
            exp = c["expected"]
            self.assertEqual(got.part1_released, exp["part1_released"], c["name"])
            self.assertEqual(got.hold, exp["hold"], c["name"])
            self.assertEqual(got.release, exp["release"], c["name"])
            self.assertEqual(got.active_lanes, exp["active_lanes"], c["name"])
            self.assertEqual(got.max_lanes, exp["max_lanes"], c["name"])
        for c in section["payload_decision"]:
            members = [Member(**m) for m in c["members"]]
            got = payload_decision(c["task_id"], members, timed_out=c["timed_out"])
            exp = c["expected"]
            self.assertEqual(got.release, exp["release"], c["name"])
            self.assertEqual(got.reason, exp["reason"], c["name"])
            self.assertEqual(got.pending, exp["pending"], c["name"])

    def test_capture(self) -> None:
        section = CASES["capture"]
        for c in section["redacted_url"]:
            self.assertEqual(redacted_url(c["url"]), c["expected"])
            self.assertEqual(canonical_source(c["url"]), c["expected"])
            self.assertEqual(source_fingerprint(c["url"]), source_fingerprint(c["expected"]))
        for c in section["normalize_valid"]:
            got = normalize_candidate(c["raw"])
            exp = c["expected"]
            self.assertEqual(got.url, exp["url"])
            self.assertEqual(got.method, exp["method"])
            self.assertEqual(got.headers, exp["headers"])
            self.assertEqual(got.referrer, exp["referrer"])
            self.assertEqual(got.mime, exp["mime"])
            self.assertEqual(got.filename, exp["filename"])
            self.assertAlmostEqual(got.confidence, exp["confidence"], places=9)
            self.assertEqual(got.page_url, exp["page_url"])
        for c in section["normalize_invalid"]:
            with self.assertRaises(ValueError):
                normalize_candidate(c)
        rank = section["rank_candidates"]
        ranked = rank_candidates(rank["inputs"], page_url=rank["page_url"], limit=rank["limit"])
        self.assertEqual(len(ranked), len(rank["expected"]))
        for got, exp in zip(ranked, rank["expected"]):
            self.assertEqual(got.url, exp["url"])
            self.assertEqual(got.method, exp["method"])
            self.assertAlmostEqual(got.confidence, exp["confidence"], places=9)
        for c in section["noise_reason"]:
            self.assertEqual(noise_reason(c["url"]), c["expected"])

    def test_reliability(self) -> None:
        section = CASES["reliability"]
        for c in section["parse_retry_after"]:
            got = parse_retry_after(c["value"])
            if c["expected"] is None:
                self.assertIsNone(got, f"parse_retry_after({c['value']!r})")
            else:
                self.assertAlmostEqual(got, c["expected"], places=9)
        for c in section["classify_transport_signal"]:
            sig = classify_transport_signal(c["status"], c["text"], c["headers"])
            exp = c["expected"]
            self.assertEqual(sig.category, exp["category"])
            self.assertEqual(sig.retry_after_seconds, exp["retry_after_seconds"])
            self.assertEqual(sig.status_code, exp["status_code"])
            self.assertEqual(sig.retryable, exp["retryable"])
            self.assertEqual(sig.failure_class.value, exp["failure_class"])
            self.assertEqual(sig.evidence, exp["evidence"])
        for c in section["decide_retry"]:
            policy = RetryPolicy(**c["policy"])
            got = decide_retry(c["error"], c["attempt"], policy=policy, status_code=c["status_code"], retry_after=c["retry_after"])
            exp = c["expected"]
            self.assertEqual(got.failure.value, exp["failure"], c["name"])
            self.assertEqual(got.retry, exp["retry"], c["name"])
            self.assertEqual(got.refresh_session, exp["refresh_session"], c["name"])
            self.assertEqual(got.switch_account, exp["switch_account"], c["name"])
            self.assertEqual(got.switch_candidate, exp["switch_candidate"], c["name"])
            self.assertAlmostEqual(got.delay_seconds, exp["delay_seconds"], places=9, msg=c["name"])
            self.assertEqual(got.reason, exp["reason"], c["name"])


if __name__ == "__main__":
    unittest.main()
