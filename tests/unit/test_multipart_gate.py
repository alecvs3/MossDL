"""Migration step 6: the multi-part package holds as pure decisions, and Python/Rust agreement."""
from __future__ import annotations

import unittest
from unittest.mock import patch

from engine.host_control import HostControl
from engine.multipart_gate import Member, payload_decision, sibling_decision
from engine.rust_session import find_transfer_core

SIBLING_CASES = [
    # (name, members, part1_proven, since_last_release, stagger)
    ("part 1 still solving: queued parts are held",
     [("p1", 1, "needs_user"), ("p2", 2, "queued"), ("p3", 3, "queued")], False, 99.0, 2.0),
    ("part 1 proven: lowest held part is released",
     [("p1", 1, "preflight"), ("p2", 2, "pending_probe"), ("p3", 3, "pending_probe")], True, 5.0, 2.0),
    ("inside the stagger: nothing released yet",
     [("p1", 1, "preflight"), ("p2", 2, "pending_probe")], True, 1.0, 2.0),
    ("three lanes busy: nothing released",
     [("p1", 1, "resolving"), ("p2", 2, "resolving"), ("p3", 3, "needs_user"), ("p4", 4, "pending_probe")], True, 9.0, 2.0),
    ("a streamed part unlocks the package even if part 1 retries",
     [("p1", 1, "retrying"), ("p2", 2, "completed"), ("p3", 3, "pending_probe")], False, 9.0, 2.0),
    ("small package: lanes capped at its size",
     [("p1", 1, "resolving"), ("p2", 2, "pending_probe")], True, 9.0, 2.0),
    ("queued sibling counts as an active lane and prevents cascade leak",
     [("p1", 1, "downloading"), ("p2", 2, "queued"), ("p3", 3, "pending_probe")], True, 9.0, 2.0),
]

PAYLOAD_CASES = [
    # (name, members, timed_out)
    ("a sibling still resolving holds the payload",
     [("p1", 1, "preflight"), ("p2", 2, "resolving"), ("p3", 3, "needs_user")], False),
    ("a sibling already streaming releases at once",
     [("p1", 1, "preflight"), ("p2", 2, "downloading"), ("p3", 3, "resolving")], False),
    ("abandoned and deferred siblings never block",
     [("p1", 1, "preflight"), ("p2", 2, "failed"), ("p3", 3, "queued"), ("p4", 4, "retrying")], False),
    ("the hold is bounded",
     [("p1", 1, "preflight"), ("p2", 2, "resolving")], True),
]


def members(rows: list[tuple[str, int, str]]) -> list[Member]:
    return [Member(*row) for row in rows]


class MultipartGateRuleTests(unittest.TestCase):
    """The rules, unchanged from the inline code they were lifted out of."""

    def test_sibling_rules(self) -> None:
        held = sibling_decision(members(SIBLING_CASES[0][1]), "p1", part1_proven=False, since_last_release=99, stagger=2)
        self.assertEqual((held.part1_released, sorted(held.hold), held.release), (False, ["p2", "p3"], None))
        self.assertEqual(sibling_decision(members(SIBLING_CASES[1][1]), "p1", part1_proven=True,
                                          since_last_release=5, stagger=2).release, "p2")
        self.assertIsNone(sibling_decision(members(SIBLING_CASES[2][1]), "p1", part1_proven=True,
                                           since_last_release=1, stagger=2).release)
        self.assertIsNone(sibling_decision(members(SIBLING_CASES[3][1]), "p1", part1_proven=True,
                                           since_last_release=9, stagger=2).release)
        streamed = sibling_decision(members(SIBLING_CASES[4][1]), "p1", part1_proven=False, since_last_release=9, stagger=2)
        self.assertEqual((streamed.part1_released, streamed.release), (True, "p3"))
        self.assertEqual(sibling_decision(members(SIBLING_CASES[5][1]), "p1", part1_proven=True,
                                          since_last_release=9, stagger=2).max_lanes, 2)

    def test_payload_rules(self) -> None:
        waiting = payload_decision("p1", members(PAYLOAD_CASES[0][1]), timed_out=False)
        self.assertEqual((waiting.release, waiting.pending), (False, ["p2"]))
        self.assertEqual(payload_decision("p1", members(PAYLOAD_CASES[1][1]), timed_out=False).reason, "already_streaming")
        self.assertEqual(payload_decision("p1", members(PAYLOAD_CASES[2][1]), timed_out=False).reason, "all_ready")
        self.assertEqual(payload_decision("p1", members(PAYLOAD_CASES[3][1]), timed_out=True).reason, "timeout")


class MultipartGateRoutingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.calls: list[dict] = []
        self.answer: dict = {}
        self.control = HostControl(request=lambda method, params: (self.calls.append(params) or self.answer, 1))
        self.events: list[str] = []
        self._rec = patch("engine.host_control._record", lambda level, message, context: self.events.append(message))
        self._rec.start()

    def tearDown(self) -> None:
        self._rec.stop()

    def test_python_mode_never_asks_rust(self) -> None:
        self.control.configure(lambda: "python")
        decision = self.control.package_siblings("pkg", members(SIBLING_CASES[1][1]), "p1", part1_proven=True,
                                                 since_last_release=5, stagger=2)
        self.assertEqual(decision.release, "p2")
        self.assertEqual(self.calls, [])

    def test_rust_mode_uses_rusts_answer_and_shadow_logs_disagreement(self) -> None:
        self.answer = {"part1_released": True, "hold": [], "release": "p3", "active_lanes": 1, "max_lanes": 3}
        self.control.configure(lambda: "rust")
        decision = self.control.package_siblings("pkg", members(SIBLING_CASES[1][1]), "p1", part1_proven=True,
                                                 since_last_release=5, stagger=2)
        self.assertEqual(decision.release, "p3")
        self.control.configure(lambda: "shadow")
        decision = self.control.package_siblings("pkg", members(SIBLING_CASES[1][1]), "p1", part1_proven=True,
                                                 since_last_release=5, stagger=2)
        self.assertEqual(decision.release, "p2", "Python decides in shadow")
        self.assertTrue(any("DIVERGENCE] siblings pkg" in e for e in self.events), self.events)

    def test_unreachable_core_falls_back_to_python(self) -> None:
        def offline(method, params):
            raise RuntimeError("core offline")
        control = HostControl(request=offline)
        control.configure(lambda: "rust")
        with patch("engine.host_control._record"):
            gate = control.package_payload("pkg", "p1", members(PAYLOAD_CASES[0][1]), timed_out=False)
        self.assertEqual((gate.release, gate.pending), (False, ["p2"]))


@unittest.skipUnless(find_transfer_core(), "transfer-core binary not built")
class MultipartGateRustAgreementTests(unittest.TestCase):
    """Every rule case gives the same answer from the real transfer-core."""

    def test_rust_matches_python_on_every_case(self) -> None:
        events: list[str] = []
        control = HostControl()
        control.configure(lambda: "shadow")
        with patch("engine.host_control._record", lambda level, message, context: events.append(message)):
            for name, rows, proven, since, stagger in SIBLING_CASES:
                control.package_siblings(f"siblings:{name}", members(rows), "p1", part1_proven=proven,
                                         since_last_release=since, stagger=stagger)
            for name, rows, timed_out in PAYLOAD_CASES:
                control.package_payload(f"payload:{name}", "p1", members(rows), timed_out=timed_out)
        self.assertFalse([e for e in events if "RUST_UNAVAILABLE" in e],
                         f"transfer-core did not answer; rebuild it (cargo build --release --features helper-bins): {events}")
        self.assertEqual([e for e in events if "DIVERGENCE" in e], [], "Rust and Python disagree")


if __name__ == "__main__":
    unittest.main()
