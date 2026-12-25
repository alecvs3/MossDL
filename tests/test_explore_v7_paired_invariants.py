"""V7 Tier S & Tier A Unit + Paired-Opposite Anti-Whack-a-Mole Invariant Tests (Track #14).

Covers all 8 paired-opposite regression invariants from EXPLORE_V7_FUTURE_ROADMAP.md Track #14
plus unit contracts for Tracks #1, #5, #9, #10, #12, #13, and #14.
"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from engine.explore_boilerplate import BoilerplateTracker
from engine.explore_features_route import ROUTE_FEATURE_COUNT, extract_route_features
from engine.explore_features_v2 import V2_FEATURE_NAMES, extract_v2_features
from engine.explore_goal import EvolvingGoalState
from engine.explore_policy import apply_multiroute_runtime_policy, evaluate_page_policy
from engine.explore_set_select import classify_pair_relation, select_submodular_set
from engine.explore_voi import is_safe_http_peek_target, plan_voi_lookahead, propagate_peek_observation


class TestV7TierSAndTierAContracts(unittest.TestCase):
    # Track #9 + Track #14 Paired Invariant: sequential card headings vs identical nav buttons
    def test_track9_paired_card_contrast_vs_nav_buttons(self) -> None:
        self.assertEqual(len(V2_FEATURE_NAMES), 32)
        cards = [
            {
                "url": f"https://unknown-locker.example/f/{i:08d}",
                "text": "HSA 1",
                "filename_hint": "",
                "host": "unknown-locker.example",
                "dom_region": "main",
                "section_heading": f"Episode {i}",
            }
            for i in range(1, 7)
        ]
        nav = [
            {
                "url": "https://index.example/",
                "text": "HSA 1",
                "filename_hint": "",
                "host": "index.example",
                "dom_region": "nav",
                "section_heading": f"Episode {i}",
            }
            for i in range(1, 7)
        ]
        vc = extract_v2_features(cards, page_title="Series S03", source_url="https://index.example/s3")
        vn = extract_v2_features(nav, page_title="Series S03", source_url="https://index.example/s3")
        # Cards: anchor_uniformity=1.0, context_diversity=1.0, anchor_context_contrast=1.0, has_distinct_container_heading=1.0
        self.assertAlmostEqual(vc[0][28], 1.0, places=4)
        self.assertAlmostEqual(vc[0][29], 1.0, places=4)
        self.assertAlmostEqual(vc[0][30], 1.0, places=4)
        self.assertEqual(vc[0][31], 1.0)
        # Nav chrome: all C1 contrast features strictly gated to 0.0
        self.assertEqual(vn[0][28], 0.0)
        self.assertEqual(vn[0][29], 0.0)
        self.assertEqual(vn[0][30], 0.0)
        self.assertEqual(vn[0][31], 0.0)

        # Non-English headings (Japanese / Russian) still trigger C1 variation contrast
        jp_cards = [{**c, "section_heading": f"第{i}話"} for i, c in enumerate(cards, 1)]
        vjp = extract_v2_features(jp_cards, page_title="アニメ", source_url="https://index.example/s3")
        self.assertAlmostEqual(vjp[0][30], 1.0, places=4)

    # Track #10 & #12 Paired Invariant: empty page abstains while keeping low-confidence routes visible
    def test_track10_12_abstention_vs_confident_recommendation_and_visibility(self) -> None:
        # Pair A: Empty / low-answerability page must abstain (no star, no auto-follow) YET remain visible
        empty_dec = evaluate_page_policy(
            [0.92, 0.85, 0.40],
            page_answerable_prob=0.12,
            page_state="no_useful_candidate",
        )
        self.assertTrue(empty_dec.abstain)
        self.assertEqual(empty_dec.banner_mode, "possible")
        self.assertTrue(all(not c.recommended and not c.auto_follow_allowed for c in empty_dec.candidates))
        self.assertTrue(any(c.visible for c in empty_dec.candidates))

        # Pair B: Confident direct-download page recommends & allows automation ONLY on top clean item
        good_dec = evaluate_page_policy(
            [0.95, 0.30, 0.90],
            page_answerable_prob=0.96,
            page_state="direct_downloads",
            is_ad_or_auth=[False, False, True],  # item 2 is an ad/auth trap -> must be blocked
        )
        self.assertFalse(good_dec.abstain)
        self.assertEqual(good_dec.banner_mode, "confident")
        self.assertTrue(good_dec.candidates[0].recommended)
        self.assertTrue(good_dec.candidates[0].auto_follow_allowed)
        self.assertFalse(good_dec.candidates[2].recommended)
        self.assertFalse(good_dec.candidates[2].visible)

        # Gate page must never auto-follow even with high conditional score
        gate_dec = evaluate_page_policy([0.95], page_answerable_prob=0.90, page_state="verification_gate")
        self.assertTrue(gate_dec.abstain)
        self.assertEqual(gate_dec.banner_mode, "gate")
        self.assertFalse(gate_dec.candidates[0].auto_follow_allowed)

    # Track #13: Cold-start safe Beta-smoothed cross-page boilerplate detection (in-memory & SQLite)
    def test_track13_boilerplate_cold_start_and_multipage_recurrence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bp = BoilerplateTracker(Path(tmp) / "bp.sqlite", alpha=0.5, beta=2.0)
            shared_video = {"url": "https://site.example/bg-loop.mp4", "text": "Watch Video", "dom_region": "main"}
            shared_help = {"url": "https://site.example/how-to-download", "text": "How To Download ?", "dom_region": "main"}
            ep_p1 = {"url": "https://host.example/ep1.mkv", "text": "Episode 01", "dom_region": "main"}
            ep_p2 = {"url": "https://host.example/ep2.mkv", "text": "Episode 02", "dom_region": "main"}
            ep_p3 = {"url": "https://host.example/ep3.mkv", "text": "Episode 03", "dom_region": "main"}

            # Cold start (n=1): must return all 0.0
            bp.observe_page("https://site.example/post-1", [shared_video, shared_help, ep_p1])
            self.assertEqual(bp.score_page("https://site.example/post-2", [shared_video, ep_p2]), [0.0, 0.0])

            # After 2 prior pages, recurring chrome gets high B_hat while unique episode stays 0.0
            bp.observe_page("https://site.example/post-2", [shared_video, shared_help, ep_p2])
            scores = bp.score_page("https://site.example/post-3", [shared_video, shared_help, ep_p3])
            self.assertGreater(scores[0], 0.50)
            self.assertGreater(scores[1], 0.50)
            self.assertEqual(scores[2], 0.0)

    # Track #5: Evolving Goal State G_t sharpens on directory path & rejects ad/interstitial drift
    def test_track5_evolving_goal_sharpens_and_rejects_drift(self) -> None:
        g = EvolvingGoalState.from_hop0("https://softdir.example/video-editors", page_title="Free Video Editors")
        self.assertTrue(g.update(next_url="https://softdir.example/video-editors/blender-4.5", next_title="Blender 4.5 Windows Installer"))
        self.assertIn("blender", g.current_tokens)
        self.assertIn("4.5", g.version_tokens)
        # Interstitial / ad redirect must be rejected and NEVER overwrite goal
        self.assertFalse(g.update(next_url="https://adfoc.us/x9999", next_title="Please Wait - Free VPN"))
        self.assertFalse(g.update(next_url="https://locker.example/wait", next_title="Your Download Is Ready"))
        self.assertNotIn("vpn", g.current_tokens)
        self.assertGreater(g.token_overlap("Blender-4.5.0-windows-x64.msi"), 0.25)

    # Track #1: Pairwise relations & submodular set selection collapses mirrors/dups, completes multipart
    def test_track1_pairwise_relations_and_submodular_selection(self) -> None:
        m1 = {"url": "https://hostA.example/game.part1.rar", "filename_hint": "game.part1.rar", "host": "hostA.example"}
        m2 = {"url": "https://hostA.example/game.part2.rar", "filename_hint": "game.part2.rar", "host": "hostA.example"}
        m1_alt = {"url": "https://hostB.example/game.part1.rar", "filename_hint": "game.part1.rar", "host": "hostB.example"}
        m2_alt = {"url": "https://hostB.example/game.part2.rar", "filename_hint": "game.part2.rar", "host": "hostB.example"}
        dup = {"url": "https://hostA.example/game.part1.rar", "filename_hint": "game.part1.rar", "host": "hostA.example"}
        win = {"url": "https://dl.example/app-2.0-win64.exe", "filename_hint": "app-2.0-win64.exe", "host": "dl.example"}
        lin = {"url": "https://dl.example/app-2.0-linux.AppImage", "filename_hint": "app-2.0-linux.AppImage", "host": "dl.example"}

        self.assertEqual(classify_pair_relation(m1, m2), "required_part")
        self.assertEqual(classify_pair_relation(m1, m1_alt), "mirror")
        self.assertEqual(classify_pair_relation(m1, dup), "duplicate")
        self.assertEqual(classify_pair_relation(win, lin), "variant")

        sel = select_submodular_set([m1, m2, m1_alt, m2_alt, dup], [0.92, 0.90, 0.80, 0.78, 0.85])
        # Keeps both required parts on hostA, collapses duplicate & hostB mirror bundle
        self.assertEqual(set(sel.selected_indices), {0, 1})
        self.assertEqual(sel.duplicates_collapsed, 1)
        self.assertEqual(sel.mirrors_collapsed, 2)
        self.assertEqual(sel.multipart_groups_completed, 1)

        # Distinct query-parameterized files & generic "Download" labels on the SAME host must NEVER collapse
        q1 = {"url": "https://site.example/dl.php?file=ep1", "text": "Download", "host": "site.example"}
        q2 = {"url": "https://site.example/dl.php?file=ep2", "text": "Download", "host": "site.example"}
        q1_utm = {"url": "https://site.example/dl.php?file=ep1&utm_source=x", "text": "Download", "host": "site.example"}
        self.assertNotEqual(classify_pair_relation(q1, q2), "duplicate")
        self.assertEqual(classify_pair_relation(q1, q1_utm), "duplicate")
        sel_q = select_submodular_set([q1, q2, q1_utm], [0.85, 0.82, 0.70])
        self.assertEqual(set(sel_q.selected_indices), {0, 1})
        self.assertEqual(sel_q.duplicates_collapsed, 1)
        self.assertEqual(sel_q.mirrors_collapsed, 0)

    # Track #14: Budgeted VOI lookahead guardrails & cautious sibling propagation
    def test_track14_voi_guardrails_and_sibling_propagation(self) -> None:
        # Hard guardrails reject POST, logout/buy URLs, and already-visited URLs
        self.assertFalse(is_safe_http_peek_target({"tag": "button", "method": "POST", "url": "https://a.example/go"})[0])
        self.assertFalse(is_safe_http_peek_target({"tag": "a", "method": "GET", "url": "https://a.example/logout"})[0])
        self.assertFalse(is_safe_http_peek_target({"tag": "a", "method": "GET", "url": "https://a.example/f1"}, {"https://a.example/f1"})[0])

        # Ambiguous sibling cluster triggers 1-hop peek; confident page & gate page do NOT
        sibs = [{"tag": "a", "method": "GET", "url": f"https://locker.example/ep{i}"} for i in range(1, 5)]
        dec = plan_voi_lookahead(sibs, [0.45, 0.44, 0.43, 0.42], page_answerable_prob=0.75, page_state="intermediate_nav")
        self.assertTrue(dec.should_peek)
        self.assertEqual(dec.representative_index, 0)
        self.assertEqual(dec.sibling_indices, (1, 2, 3))

        post = propagate_peek_observation([0.45, 0.44, 0.43, 0.42], dec, observed_file_or_route=True)
        self.assertGreater(post[0], 0.60)
        # Unvisited siblings get prior lift capped strictly below auto-verify threshold 0.85
        self.assertTrue(all(0.45 < p <= 0.80 for p in post[1:]))

        gate_dec = plan_voi_lookahead(sibs, [0.45, 0.44, 0.43, 0.42], page_answerable_prob=0.75, page_state="verification_gate")
        self.assertFalse(gate_dec.should_peek)

    # V7.2 Track R1 + Runtime Anti-Loop Policy paired invariants
    def test_v72_r1_route_features_and_antiloop_policy(self) -> None:
        self.assertEqual(ROUTE_FEATURE_COUNT, 16)
        cands = [
            {"url": "https://pcsx2.net/downloads/", "text": "Download", "tag": "a", "dom_region": "nav"},
            {"url": "https://pcsx2.net/downloads/nightly", "text": "Latest Stable", "tag": "button", "dom_region": "main"},
            {"url": "https://i.imgur.com/LuBpp.png", "text": "here", "tag": "a", "dom_region": "main"},
            {"url": "https://sanet.st/faq/show/1", "text": "How to download", "tag": "a", "dom_region": "aside"},
            {"url": "https://github.com/org/pcsx2/releases", "text": "Get PCSX2 Releases", "tag": "a", "dom_region": "main"},
            {"url": "https://github.com/org/pcsx2/zipball/master", "text": "Download Source .zip", "tag": "a", "dom_region": "aside"},
        ]
        feats = extract_route_features(cands, source_url="https://pcsx2.net/downloads/")
        self.assertEqual(feats[0][0], 1.0)     # self-loop
        self.assertEqual(feats[1][2], 1.0)     # path depth advances
        self.assertEqual(feats[1][9], 1.0)     # interactive button
        self.assertEqual(feats[2][4], 0.0)     # png is NOT deliverable
        self.assertEqual(feats[2][5], 1.0)     # png IS non-deliverable asset
        self.assertEqual(feats[3][3], 1.0)     # FAQ/help trap
        self.assertEqual(feats[3][12], 1.0)    # aside trap
        self.assertEqual(feats[4][7], 1.0)     # release hub route
        self.assertGreater(feats[4][11], 0.4)  # URL product token overlap ("pcsx2")
        self.assertEqual(feats[5][6], 1.0)     # source zipball caught
        self.assertEqual(feats[0][13], 0.0)    # page has no real non-source deliverable

        # Runtime anti-loop policy demotes self-loops and already-visited URLs while leaving cold-start B_hat untouched
        raw = [1.5, 0.8, 1.4]
        adj_cold = apply_multiroute_runtime_policy(
            raw, is_self_url=[1.0, 0.0, 0.0], visited_mask=[False, False, True],
            boilerplate_bhat=[0.9, 0.9, 0.9], domain_pages_seen=1,
        )
        self.assertGreater(adj_cold[1], adj_cold[0])
        self.assertGreater(adj_cold[1], adj_cold[2])
        self.assertAlmostEqual(adj_cold[1], 0.8, places=5)  # cold start (n<2) applies zero boilerplate penalty


if __name__ == "__main__":
    unittest.main()
