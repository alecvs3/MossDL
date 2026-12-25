"""Unit tests for MossDL V5 Pillar 1: V5HopRecorder & button_follower.follow(on_hop=...)."""
from __future__ import annotations

import asyncio
import math
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from typing import Any

from benchmark.explore_corpus.v5_hop_recorder import (
    V5HopRecorder,
    compute_temporal_diffs,
    redact_url,
)
from engine.button_follower import _CANDIDATES, follow
from engine.explore_features import FEATURE_COUNT, FEATURE_NAMES, extract_page_features


def _cand(
    *,
    index: int = 0,
    tag: str = "button",
    text: str = "Download",
    href: str = "",
    elem_id: str = "",
    classes: list[str] | None = None,
    dom_region: str = "main",
    disabled: bool = False,
    visible: bool = True,
    area: float = 8000.0,
    frame_index: int = -1,
    in_shadow: bool = False,
    bbox_top: float | None = 200.0,
    bbox_width: float | None = 200.0,
    bbox_height: float | None = 40.0,
) -> dict[str, Any]:
    return {
        "index": index,
        "tag": tag,
        "text": text,
        "href": href,
        "id": elem_id,
        "classes": list(classes or []),
        "dom_region": dom_region,
        "disabled": disabled,
        "visible": visible,
        "area": area,
        "frame_index": frame_index,
        "in_shadow": in_shadow,
        "bbox_top": bbox_top,
        "bbox_width": bbox_width,
        "bbox_height": bbox_height,
    }


class TestRedactUrl(unittest.TestCase):
    def test_strips_query_fragment_and_userinfo(self) -> None:
        redacted, host = redact_url(
            "https://user:supersecret@www.files.example.com/dl/archive-v1.2.zip?token=SECRET_TOK&sig=ABC#section"
        )
        self.assertEqual(redacted, "https://www.files.example.com/dl/archive-v1.2.zip")
        self.assertEqual(host, "files.example.com")
        self.assertNotIn("SECRET_TOK", redacted)
        self.assertNotIn("supersecret", redacted)
        self.assertNotIn("#section", redacted)

    def test_special_and_relative_urls(self) -> None:
        self.assertEqual(redact_url(""), ("", ""))
        self.assertEqual(redact_url("#download"), ("", ""))
        self.assertEqual(redact_url("javascript:void(0)"), ("javascript:", ""))
        self.assertEqual(redact_url("/dl/file.zip?auth=xyz#top"), ("/dl/file.zip", ""))


class TestComputeTemporalDiffs(unittest.TestCase):
    def test_hop_zero_sets_temporal_fields_none_and_above_fold(self) -> None:
        c0 = _cand(index=0, elem_id="btn-top", bbox_top=120.0)
        c1 = _cand(index=1, elem_id="btn-below", bbox_top=800.0)
        c2 = _cand(index=2, elem_id="btn-neg", bbox_top=-10.0)
        c3 = _cand(index=3, elem_id="btn-none", bbox_top=None)

        out = compute_temporal_diffs(None, [c0, c1, c2, c3], hop_index=0, viewport_height=800)
        self.assertEqual(len(out), 4)
        # Input dicts must not be mutated.
        self.assertNotIn("newly_appeared", c0)
        for item in out:
            self.assertIsNone(item["newly_appeared"])
            self.assertIsNone(item["became_enabled"])
            self.assertIsNone(item["href_mutated"])
            self.assertEqual(item["hop_index"], 0)

        self.assertIs(out[0]["above_fold"], True)
        self.assertIs(out[1]["above_fold"], False)
        self.assertIs(out[2]["above_fold"], False)
        self.assertIsNone(out[3]["above_fold"])

    def test_became_enabled_newly_appeared_and_href_mutated(self) -> None:
        hop0 = [
            _cand(index=0, tag="button", elem_id="dl-btn", text="Wait 5s...", disabled=True),
            _cand(
                index=1,
                tag="a",
                elem_id="mirror-link",
                text="Get Link",
                href="https://host.example/pending",
            ),
            _cand(
                index=2,
                tag="a",
                elem_id="",
                text="  Terms  Of Service ",
                href="https://host.example/terms",
                dom_region="footer",
            ),
        ]
        hop1 = [
            # Matched by (tag, id, frame_index, in_shadow) even though text changed!
            _cand(index=0, tag="button", elem_id="dl-btn", text="Download Now", disabled=False),
            # Matched by id; href mutated to a new non-empty URL.
            _cand(
                index=1,
                tag="a",
                elem_id="mirror-link",
                text="Get Link",
                href="https://cdn.example/files/game.zip?token=xyz",
            ),
            # Matched by fallback key (tag, normalized_text, dom_region, frame_index, in_shadow).
            _cand(
                index=2,
                tag="a",
                elem_id="",
                text="terms of service",
                href="https://host.example/terms",
                dom_region="footer",
            ),
            # Brand new element inside shadow DOM.
            _cand(
                index=3,
                tag="a",
                elem_id="direct-shadow",
                text="Direct Mirror",
                href="https://cdn.example/files/game.zip",
                in_shadow=True,
                bbox_top=350.0,
            ),
        ]

        out = compute_temporal_diffs(hop0, hop1, hop_index=1, viewport_height=900)
        # 0: became_enabled
        self.assertIs(out[0]["newly_appeared"], False)
        self.assertIs(out[0]["became_enabled"], True)
        self.assertIs(out[0]["href_mutated"], False)
        self.assertEqual(out[0]["hop_index"], 1)

        # 1: href_mutated
        self.assertIs(out[1]["newly_appeared"], False)
        self.assertIs(out[1]["became_enabled"], False)
        self.assertIs(out[1]["href_mutated"], True)

        # 2: fallback key match, unchanged
        self.assertIs(out[2]["newly_appeared"], False)
        self.assertIs(out[2]["became_enabled"], False)
        self.assertIs(out[2]["href_mutated"], False)

        # 3: newly appeared
        self.assertIs(out[3]["newly_appeared"], True)
        self.assertIsNone(out[3]["became_enabled"])
        self.assertIsNone(out[3]["href_mutated"])
        self.assertIs(out[3]["above_fold"], True)


class TestV5HopRecorder(unittest.TestCase):
    def test_multi_hop_persistence_redaction_replay_stats_and_gbdt_parity(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "v5_hops.sqlite"
            rec = V5HopRecorder(db_path)

            attempt_id = "att-multi-001"
            cb = rec.make_callback(
                attempt_id,
                site_id="site-alpha",
                start_url="https://files.example.org/entry?session=SECRET_SESSION_99",
            )

            # Hop 0: countdown button is disabled; mirror link points to placeholder.
            hop0_cands = [
                _cand(
                    index=0,
                    tag="button",
                    elem_id="free-dl",
                    text="Free Download",
                    classes=["btn", "primary"],
                    disabled=False,
                    bbox_top=240.0,
                    bbox_width=220.0,
                    bbox_height=48.0,
                ),
                _cand(
                    index=1,
                    tag="button",
                    elem_id="countdown-btn",
                    text="Wait 3s",
                    classes=["btn"],
                    disabled=True,
                    bbox_top=320.0,
                    bbox_width=220.0,
                    bbox_height=48.0,
                ),
                _cand(
                    index=2,
                    tag="a",
                    elem_id="dl-link",
                    text="Download Archive",
                    href="https://files.example.org/wait?tok=SECRET_H0",
                    classes=["download-btn"],
                    bbox_top=920.0,
                    bbox_width=180.0,
                    bbox_height=40.0,
                ),
            ]
            cb({
                "hop_index": 0,
                "page_url": "https://files.example.org/entry?session=SECRET_SESSION_99",
                "next_url": "https://files.example.org/step2?token=SECRET_NEXT_0",
                "viewport_height": 800,
                "candidates": hop0_cands,
                "chosen_index": 0,
                "action": "click",
                "outcome": "dom_mutated",
            })

            # Hop 1: countdown-btn became enabled, dl-link href mutated, shadow CTA newly appeared.
            hop1_cands = [
                _cand(
                    index=0,
                    tag="button",
                    elem_id="countdown-btn",
                    text="Create Download Link",
                    classes=["btn", "primary"],
                    disabled=False,
                    bbox_top=320.0,
                    bbox_width=220.0,
                    bbox_height=48.0,
                ),
                _cand(
                    index=1,
                    tag="a",
                    elem_id="dl-link",
                    text="Download Archive (142 MB)",
                    href="https://cdn.example.org/builds/release-v2.1.zip?sig=SECRET_SIG_1&expires=99999",
                    classes=["download-btn", "cta"],
                    bbox_top=380.0,
                    bbox_width=260.0,
                    bbox_height=52.0,
                ),
                _cand(
                    index=2,
                    tag="a",
                    elem_id="shadow-dl",
                    text="Direct Download",
                    href="https://cdn.example.org/builds/release-v2.1.zip?token=SECRET_SHADOW_TOK",
                    classes=["btn"],
                    in_shadow=True,
                    bbox_top=460.0,
                    bbox_width=200.0,
                    bbox_height=44.0,
                ),
            ]
            cb({
                "hop_index": 1,
                "page_url": "https://files.example.org/step2?token=SECRET_NEXT_0",
                "next_url": "https://cdn.example.org/builds/release-v2.1.zip?sig=SECRET_SIG_1",
                "viewport_height": 800,
                "candidates": hop1_cands,
                "chosen_index": 1,
                "action": "click",
                "outcome": "captured:route_probe",
            })
            rec.finish_attempt(attempt_id, outcome="direct_file")

            # 1. Privacy check: no secret tokens anywhere in the SQLite database.
            with closing(sqlite3.connect(db_path)) as db:
                dump = "\n".join(db.iterdump())
            for secret in ("SECRET_SESSION_99", "SECRET_NEXT_0", "SECRET_H0", "SECRET_SIG_1", "SECRET_SHADOW_TOK"):
                self.assertNotIn(secret, dump)

            # 2. Replay check.
            replayed = rec.get_attempt_hops(attempt_id)
            self.assertEqual(len(replayed), 2)
            self.assertEqual(replayed[0]["page_url_redacted"], "https://files.example.org/entry")
            self.assertEqual(replayed[0]["chosen_index"], 0)
            self.assertEqual(len(replayed[0]["candidates"]), 3)
            self.assertTrue(replayed[0]["candidates"][0]["is_chosen"])
            self.assertIsNone(replayed[0]["candidates"][0]["newly_appeared"])

            self.assertEqual(replayed[1]["hop_index"], 1)
            self.assertEqual(replayed[1]["outcome"], "captured:route_probe")
            h1_cands = replayed[1]["candidates"]
            self.assertIs(h1_cands[0]["became_enabled"], True)
            self.assertIs(h1_cands[1]["href_mutated"], True)
            self.assertIs(h1_cands[1]["is_chosen"], True)
            self.assertIs(h1_cands[1]["has_signed_token_params"], True)
            self.assertIs(h1_cands[2]["newly_appeared"], True)
            self.assertIs(h1_cands[2]["in_shadow"], True)

            # 3. Feature coverage stats check.
            stats = rec.feature_coverage_stats()
            self.assertEqual(stats["total_attempts"], 1)
            self.assertEqual(stats["total_hops"], 2)
            self.assertEqual(stats["total_candidates"], 6)
            self.assertEqual(stats["bbox_width_non_null"], 6)
            self.assertEqual(stats["is_visible_non_null"], 6)
            self.assertEqual(stats["became_enabled_true"], 1)
            self.assertEqual(stats["newly_appeared_true"], 1)
            self.assertEqual(stats["href_mutated_true"], 1)
            self.assertEqual(stats["in_shadow_true"], 1)
            self.assertEqual(stats["chosen_count"], 2)

            # 4. 100% parity with 36-feature GBDT extractor.
            feat_cands = rec.to_feature_candidates(attempt_id, hop_index=1)
            self.assertEqual(len(feat_cands), 3)
            vectors = extract_page_features(
                feat_cands,
                {
                    "page_title": "Release v2.1 Download",
                    "source_url": "https://files.example.org/step2",
                    "viewport_height": 800,
                },
            )
            self.assertEqual(len(vectors), 3)
            idx_newly = FEATURE_NAMES.index("newly_appeared")
            idx_enabled = FEATURE_NAMES.index("became_enabled")
            idx_mutated = FEATURE_NAMES.index("href_mutated")
            idx_hop = FEATURE_NAMES.index("hop_index_norm")

            for vec in vectors:
                self.assertEqual(len(vec), FEATURE_COUNT)
                self.assertEqual(len(vec), 36)
                for val in vec:
                    self.assertIsInstance(val, float)
                    self.assertTrue(math.isfinite(val))

            self.assertEqual(vectors[0][idx_enabled], 1.0)
            self.assertEqual(vectors[1][idx_mutated], 1.0)
            self.assertEqual(vectors[2][idx_newly], 1.0)
            self.assertAlmostEqual(vectors[0][idx_hop], 1.0 / 5.0)


class _FakeDownload:
    def __init__(self, url: str, suggested_filename: str) -> None:
        self.url = url
        self.suggested_filename = suggested_filename

    async def cancel(self) -> None:
        return None


class _FakeFollowPage:
    """Minimal async fake Playwright Page for testing follow(..., on_hop=...)."""

    def __init__(self) -> None:
        self.url = "about:blank"
        self.viewport_size = {"width": 1280, "height": 800}
        self.main_frame = object()
        self.frames: list[Any] = []
        self.context = None
        self._listeners: dict[str, list[Any]] = {}
        self._hop = 0

    def on(self, event: str, fn: Any) -> None:
        self._listeners.setdefault(event, []).append(fn)

    def remove_listener(self, event: str, fn: Any) -> None:
        if event in self._listeners and fn in self._listeners[event]:
            self._listeners[event].remove(fn)

    async def goto(self, url: str, wait_until: str = "domcontentloaded") -> None:
        self.url = url

    async def wait_for_event(self, event: str, timeout: int = 10_000) -> None:
        await asyncio.sleep(0.05)

    def locator(self, selector: str) -> Any:
        page = self

        class _Loc:
            async def evaluate(self, _script: str) -> None:
                return None

            async def click(self, timeout: int = 5000, no_wait_after: bool = True) -> None:
                if page._hop == 0:
                    page._hop = 1
                    page.url = "https://files.example.org/step2?tok=PAGE_SECRET"
                else:
                    for fn in list(page._listeners.get("download", [])):
                        fn(_FakeDownload("https://cdn.example.org/file.zip?token=LIVE_SECRET", "file.zip"))

        return _Loc()

    async def evaluate(self, script: str, arg: Any = None) -> Any:
        if script == _CANDIDATES:
            if self._hop == 0:
                return [
                    _cand(
                        index=0,
                        tag="button",
                        elem_id="step1-btn",
                        text="Free Download",
                        classes=["btn", "primary"],
                        disabled=False,
                        bbox_top=200.0,
                        bbox_width=220.0,
                        bbox_height=48.0,
                    ),
                    _cand(
                        index=1,
                        tag="a",
                        elem_id="final-dl",
                        text="Get Link",
                        href="",
                        disabled=True,
                        bbox_top=300.0,
                        bbox_width=220.0,
                        bbox_height=48.0,
                    ),
                ]
            return [
                _cand(
                    index=0,
                    tag="a",
                    elem_id="final-dl",
                    text="Download Now",
                    href="https://cdn.example.org/file.zip?token=LIVE_SECRET",
                    classes=["btn", "download"],
                    disabled=False,
                    bbox_top=300.0,
                    bbox_width=220.0,
                    bbox_height=48.0,
                ),
            ]
        # Click JS script
        if arg is not None:
            if self._hop == 0:
                self._hop = 1
                self.url = "https://files.example.org/step2?tok=PAGE_SECRET"
                return True
            for fn in list(self._listeners.get("download", [])):
                fn(_FakeDownload("https://cdn.example.org/file.zip?token=LIVE_SECRET", "file.zip"))
            return True
        # Text/captcha/dom-signature probes
        if "CAPTCHA_HOSTS" in script:
            return False
        if "2166136261" in script:
            return f"sig_{self._hop}"
        return ""


class TestButtonFollowerOnHopIntegration(unittest.TestCase):
    def test_follow_invokes_v5_recorder_callback_across_hops(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "live_follow.sqlite"
            rec = V5HopRecorder(db_path)
            cb = rec.make_callback("follow-att-1", site_id="fake-host", start_url="https://files.example.org/start?k=S1")

            page = _FakeFollowPage()
            res = asyncio.run(
                follow(
                    page,
                    "https://files.example.org/start?k=S1",
                    max_steps=4,
                    on_hop=cb,
                )
            )
            self.assertEqual(res.filename, "file.zip")
            self.assertEqual(res.direct_url, "https://cdn.example.org/file.zip?token=LIVE_SECRET")

            hops = rec.get_attempt_hops("follow-att-1")
            self.assertEqual(len(hops), 2)
            self.assertEqual(hops[0]["action"], "click")
            self.assertEqual(hops[0]["outcome"], "navigated")
            self.assertEqual(hops[1]["action"], "click")
            self.assertEqual(hops[1]["outcome"], "captured:download_event")

            # On hop 1, final-dl transitioned from disabled=True, href="" to disabled=False, href=<url>.
            c_final = hops[1]["candidates"][0]
            self.assertIs(c_final["newly_appeared"], False)
            self.assertIs(c_final["became_enabled"], True)
            self.assertIs(c_final["href_mutated"], True)
            self.assertEqual(c_final["href_redacted"], "https://cdn.example.org/file.zip")

            # Extracted features have 36 finite floats.
            vectors = extract_page_features(rec.to_feature_candidates("follow-att-1", 1))
            self.assertEqual(len(vectors), 1)
            self.assertEqual(len(vectors[0]), 36)
            self.assertTrue(all(math.isfinite(x) for x in vectors[0]))

    def test_failing_on_hop_callback_never_breaks_follow(self) -> None:
        def _boom(_event: dict[str, Any]) -> None:
            raise RuntimeError("recorder disk full")

        page = _FakeFollowPage()
        res = asyncio.run(
            follow(
                page,
                "https://files.example.org/start",
                max_steps=4,
                on_hop=_boom,
            )
        )
        self.assertEqual(res.filename, "file.zip")
        self.assertIsNone(res.error)

    def test_four_level_semantic_capture_and_goal_propagation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            rec = V5HopRecorder(Path(tmp) / "v5_4level.sqlite")
            aid = rec.start_attempt(
                "att-4lvl",
                site_id="anime.example",
                start_url="https://anime.example/sunohara-s01-bluray?tok=SECRET",
            )
            rec.record_hop(
                aid,
                {
                    "hop_index": 0,
                    "page_url": "https://anime.example/sunohara-s01-bluray?tok=SECRET",
                    "page_title": "Sunohara-sou S01 1080p BluRay",
                    "h1_text": "Sunohara-sou Season 1 Dual Audio",
                    "meta_description": "Full season BluRay mirrors",
                    "canonical_url": "https://anime.example/sunohara-s01-bluray?utm=drop",
                    "page_state": "collection",
                    "candidates": [
                        {
                            "index": 0,
                            "tag": "a",
                            "text": "Episode 01 Mirror 1",
                            "href": "https://host.example/ep01?key=SECRET",
                            "section_heading": "Download Mirrors",
                            "container_snippet": "Row 1: Episode 01 MKV 1.4 GB",
                            "aria_label": "Download Episode 01",
                            "title_attr": "Episode 01 1080p",
                            "size_hint": "1.4 GB",
                        }
                    ],
                    "chosen_index": 0,
                    "action": "click",
                    "outcome": "navigated",
                },
            )
            rec.record_hop(
                aid,
                {
                    "hop_index": 1,
                    "page_url": "https://host.example/wait/123",
                    "page_title": "Please Wait - File Host",
                    "page_state": "intermediate_nav",
                    "candidates": [
                        {
                            "index": 0,
                            "tag": "button",
                            "text": "Continue",
                            "href": "",
                        }
                    ],
                    "chosen_index": 0,
                    "action": "click",
                    "outcome": "download_captured",
                },
            )
            hops = rec.get_attempt_hops(aid)
            self.assertEqual(len(hops), 2)
            self.assertEqual(hops[1]["goal_title"], "Sunohara-sou S01 1080p BluRay")
            self.assertEqual(hops[1]["goal_h1"], "Sunohara-sou Season 1 Dual Audio")
            self.assertEqual(hops[0]["page_state"], "collection")
            self.assertEqual(hops[1]["page_state"], "intermediate_nav")
            self.assertEqual(hops[0]["canonical_url_redacted"], "https://anime.example/sunohara-s01-bluray")
            self.assertTrue(len(hops[0]["candidates_digest"]) == 24)
            c0 = hops[0]["candidates"][0]
            self.assertEqual(c0["section_heading"], "Download Mirrors")
            self.assertEqual(c0["container_snippet"], "Row 1: Episode 01 MKV 1.4 GB")
            self.assertEqual(c0["aria_label"], "Download Episode 01")
            self.assertEqual(c0["size_hint"], "1.4 GB")
            with self.assertRaises(ValueError):
                rec.record_hop(aid, {"hop_index": 2, "page_state": "bogus_state", "candidates": []})


if __name__ == "__main__":
    unittest.main()
