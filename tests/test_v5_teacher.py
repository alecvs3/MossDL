import copy
import json
import os
import unittest

from benchmark.explore_corpus.v5_agent_harness import step_click_clearcote
from benchmark.explore_corpus.v5_clearcote_harness import AdversarialFixtureServer
from benchmark.explore_corpus.v5_completion import decide
from benchmark.explore_corpus.v5_dataset import extract_goal_features, extract_context_features, validate_record
from benchmark.explore_corpus.v5_live import annotate
from benchmark.explore_corpus.v5_teacher import alternatives, disposition, preserved_rows
from engine.explore_features import FEATURE_NAMES


class TeacherTests(unittest.TestCase):
    def test_competition_never_marks_an_unknown_wrong(self):
        candidates = [dict(index=i, base_score=s, goal_v1=[g], visible=i != 0, disabled=i == 1)
                      for i, (s, g) in enumerate([(100, 1), (100, 1), (70, .3), (70, .4), (40, 1), (90, 0)])]
        before = copy.deepcopy(candidates)
        self.assertEqual([c["index"] for c in alternatives(candidates, 2)], [5, 3, 4])
        self.assertEqual([c["index"] for c in alternatives(candidates, 2, {5})], [3, 4])
        self.assertEqual(candidates, before)

    def test_branch_outcomes_are_not_approvals(self):
        r = dict(hops=[], terminal=dict(status="provider_handoff"))
        self.assertEqual(disposition(r), "continue_provider")
        self.assertEqual(disposition(r, repeated=True), "backtrack_loop")
        r["terminal"].update(status="dead_or_empty")
        self.assertEqual(disposition(r, exhausted=True), "budget_exhausted")
        for status in ("captcha_gate", "login_gate", "blocked_gate"):
            r["terminal"]["status"] = status
            self.assertEqual(disposition(r), status)
        r["terminal"].update(status="observed_download", terminal_links=[{}])
        self.assertEqual(disposition(r), "investigate_file_identity")
        r["terminal"]["terminal_links"] = [dict(filename="unrelated.zip", size_bytes=50)]
        self.assertEqual(disposition(r), "review_file_response")
        self.assertEqual(decide(None, dict(goal="a.zip"), {}, {"a": dict(r, goal_v1="b.zip")})[0], "open")

    def test_reject_partial_vectors_and_legacy_goal_backfill(self):
        with self.assertRaises(ValueError):
            preserved_rows([dict(policy_v1=[0] * 36)])
        with self.assertRaises(ValueError):
            extract_goal_features(dict(candidates=[]))
        self.assertIsNone(preserved_rows([{}]))


@unittest.skipUnless(os.environ.get("MOSSDL_TEST_CLEARCOTE_V5") == "1", "requires Clearcote")
class TeacherBrowser(unittest.IsolatedAsyncioTestCase):
    async def test_live_policy_preservation_and_loop(self):
        with AdversarialFixtureServer() as server:
            server.pages["/start"] = """<title>Example game 4.2</title><main>
              <details open><summary>Builds</summary>
              <a href="/game-4.2-win64.zip?token=private-value">Download game 4.2</a>
              <a href="/game-4.1.exe">Windows 4.1</a></details>
              <form method="post"><button type="button">Stay</button></form></main>"""
            choices = []

            def select(step, url, raw):
                button = next(c for c in raw if c["text"] == "Stay")
                choices.append(dict(index=button["index"], role="probe", reason="Loop test"))
                return button["index"]

            record = await step_click_clearcote(server.url_for("/start"), [], goal="Game 4.2 win64 ZIP",
                                                choose=select, split="development", settle_ms=120, max_steps=3)
            self.assertEqual(record["disposition_v1"], "backtrack_loop")
            self.assertEqual([h["action"] for h in record["hops"]], ["click", "stop"])
            annotate(record, choices)
            self.assertFalse(validate_record(record))
            self.assertNotIn("private-value", json.dumps(record))
            hop = record["hops"][0]
            rows = extract_goal_features(hop)
            self.assertEqual([row[:50] for row in rows], extract_context_features(hop))
            self.assertEqual(len(rows[0]), 54)
            for name in ("base_score_norm", "spoiler_depth_norm", "is_form_post", "title_token_overlap"):
                self.assertTrue(any(row[FEATURE_NAMES.index(name)] for row in rows), name)
            self.assertEqual(rows[1][-3:], [1, 1, 1])
            self.assertEqual(rows[2][-3:], [0, 0, 0])
            hop["network_v1"] = []
            hop["labels"] = None
            self.assertEqual(rows, extract_goal_features(hop))
            hop["goal_v1"] = "Different item"
            self.assertTrue(validate_record(record))

