"""Regression tests for YouTube shortlink bypass and Tier-0 plugin Explore metadata."""
from __future__ import annotations

import unittest
from unittest.mock import MagicMock

from engine.element_scorer import MatrixElement
from engine.errors import NeedsUser
from engine.explore_orchestrator import orchestrate_explore
from engine.models import ResolvedItem
from engine.plugins import _filter_by_selected_item_ids
from engine.shortlink_resolver import RecursiveShortlinkResolver


class ExploreMegaAndShortlinkFixesTests(unittest.TestCase):
    def test_shortlink_terminal_target_covers_extractor_index_and_keeps_shortlinks(self):
        resolver = RecursiveShortlinkResolver()
        for url in (
            "https://www.youtube.com/watch?v=0g3mRab6bLc",
            "https://youtu.be/0g3mRab6bLc",
            "https://music.youtube.com/watch?v=0g3mRab6bLc",
            "https://vimeo.com/123456789",
            "https://www.dailymotion.com/video/x8abcde",
            "https://odysee.com/@channel:1/video:2",
            "https://rumble.com/v12345-test.html",
            "https://www.bilibili.com/video/BV1xx411c7mD",
            "https://www.deviantart.com/user/art/123",
        ):
            self.assertTrue(resolver._is_terminal_target(url), f"expected terminal: {url}")

        for short_url in (
            "https://ouo.io/ZmmQINQ",
            "https://bit.ly/3abcde",
            "https://t.co/xyz123",
            "https://linkvertise.com/12345/test",
            "https://myblog.blogspot.com/2025/safelink.html",
            "https://www.youtube.com/redirect?q=https://example.com",
        ):
            self.assertFalse(resolver._is_terminal_target(short_url), f"expected non-terminal: {short_url}")

    def test_matrix_element_roundtrips_item_id(self):
        elem = MatrixElement(
            id="e1",
            tag="a",
            text="sample.part1.rar",
            target_url="https://mega.nz/folder/abc#key",
            host="mega.nz",
            score=95,
            category="high_utility",
            item_id="node1",
        )
        rebuilt = MatrixElement.from_dict(elem.to_dict())
        self.assertEqual(rebuilt.item_id, "node1")

    def test_tier0_plugin_explore_enumerates_folder_title_item_ids_and_sorts_parts(self):
        folder_url = "https://mega.nz/folder/ZJpEDRzI#j9_bpUomMRZmbF6Qs1MZ3Q"
        items = [
            ResolvedItem(
                provider="mega",
                source_url=folder_url,
                display_name="Cool Release",
                relative_path="Cool Release",
                size=None,
                direct_url=None,
                item_id="folder:root1",
                metadata={"handle": "ZJpEDRzI", "node": "root1", "parent_id": None, "type": "folder"},
            ),
            ResolvedItem(
                provider="mega",
                source_url=folder_url,
                display_name="GAME_R18.part4.rar",
                relative_path="Cool Release/GAME_R18.part4.rar",
                size=366_584_166,
                direct_url=None,
                item_id="n4",
                metadata={"handle": "ZJpEDRzI", "node": "n4", "parent_id": "root1", "type": "file"},
            ),
            ResolvedItem(
                provider="mega",
                source_url=folder_url,
                display_name="GAME_R18.part2.rar",
                relative_path="Cool Release/GAME_R18.part2.rar",
                size=3_221_225_472,
                direct_url=None,
                item_id="n2",
                metadata={"handle": "ZJpEDRzI", "node": "n2", "parent_id": "root1", "type": "file"},
            ),
            ResolvedItem(
                provider="mega",
                source_url=folder_url,
                display_name="GAME_R18.part3.rar",
                relative_path="Cool Release/GAME_R18.part3.rar",
                size=3_221_225_472,
                direct_url=None,
                item_id="n3",
                metadata={"handle": "ZJpEDRzI", "node": "n3", "parent_id": "root1", "type": "file"},
            ),
            ResolvedItem(
                provider="mega",
                source_url=folder_url,
                display_name="GAME_R18.part1.rar",
                relative_path="Cool Release/GAME_R18.part1.rar",
                size=3_221_225_472,
                direct_url=None,
                item_id="n1",
                metadata={"handle": "ZJpEDRzI", "node": "n1", "parent_id": "root1", "type": "file"},
            ),
        ]
        plugins = MagicMock()
        plugins.provider_for.return_value = "mega"
        plugins.has_operation.return_value = True
        plugins.enumerate.return_value = items

        res = orchestrate_explore(folder_url, plugins=plugins)
        plugins.enumerate.assert_called_once_with(folder_url)
        plugins.resolve.assert_not_called()

        self.assertEqual(res["title"], "Cool Release")
        elems = res["elements"]
        self.assertEqual(len(elems), 4)
        self.assertEqual([e["multipart_part"] for e in elems], [1, 2, 3, 4])
        self.assertEqual([e["item_id"] for e in elems], ["n1", "n2", "n3", "n4"])
        self.assertTrue(all(e["is_multipart"] is True for e in elems))
        self.assertTrue(all(e["multipart_total"] == 4 for e in elems))
        self.assertTrue(all(e["package_name"] for e in elems))
        self.assertTrue(all(e["target_url"] == folder_url for e in elems))
        self.assertTrue(all(e["source_url"] == folder_url for e in elems))
        self.assertTrue(all(e["group_path"] == [] for e in elems))
        self.assertFalse(any(e["is_best"] for e in elems))
        self.assertEqual(elems[0]["size_hint"], "3.0 GB")
        self.assertEqual(elems[3]["size_hint"], "349.6 MB")

    def test_tier0_requires_true_has_operation_and_propagates_enumerate_countdown(self):
        plugins = MagicMock()
        plugins.provider_for.return_value = "sharemods"
        plugins.resolve.side_effect = NeedsUser("wait", "browser_handoff", {"reason": "countdown_gate"})
        result = orchestrate_explore("https://sharemods.com/abc123", plugins=plugins)
        self.assertEqual(result["gate_type"], "countdown_gate")
        plugins.enumerate.assert_not_called()

        plugins2 = MagicMock()
        plugins2.provider_for.return_value = "sharemods"
        plugins2.has_operation.return_value = True
        plugins2.enumerate.side_effect = NeedsUser("wait", "browser_handoff", {"reason": "countdown_gate"})
        result2 = orchestrate_explore("https://sharemods.com/xyz789", plugins=plugins2)
        self.assertEqual(result2["gate_type"], "countdown_gate")
        plugins2.resolve.assert_not_called()

    def test_tier0_uses_direct_url_as_source_url_when_use_source_is_false(self):
        folder_url = "https://example.test/folder/abc"
        d1 = "https://cdn.example.test/a.bin"
        d2 = "https://cdn.example.test/b.bin"
        plugins = MagicMock()
        plugins.provider_for.return_value = "examplehost"
        plugins.has_operation.return_value = False
        plugins.resolve.return_value = [
            ResolvedItem(provider="examplehost", source_url=folder_url, display_name="a.bin", relative_path="a.bin", direct_url=d1),
            ResolvedItem(provider="examplehost", source_url=folder_url, display_name="b.bin", relative_path="b.bin", direct_url=d2),
        ]
        res = orchestrate_explore(folder_url, plugins=plugins)
        elems = res["elements"]
        self.assertEqual(len(elems), 2)
        self.assertEqual(elems[0]["target_url"], d1)
        self.assertEqual(elems[0]["source_url"], d1)
        self.assertEqual(elems[1]["target_url"], d2)
        self.assertEqual(elems[1]["source_url"], d2)

    def test_filter_by_selected_item_ids_matches_id_or_path_and_preserves_single_item(self):
        items = [
            ResolvedItem(provider="onedrive", source_url="https://1drv.ms/f/x", display_name="a.zip", relative_path="sub/a.zip", item_id="id-a"),
            ResolvedItem(provider="onedrive", source_url="https://1drv.ms/f/x", display_name="b.zip", relative_path="sub/b.zip", item_id="id-b"),
        ]
        self.assertEqual(
            [i.item_id for i in _filter_by_selected_item_ids(items, {"selected_item_ids": ["id-b"]})],
            ["id-b"],
        )
        self.assertEqual(
            [i.item_id for i in _filter_by_selected_item_ids(items, {"selected_item_ids": "sub/a.zip"})],
            ["id-a"],
        )
        single = [ResolvedItem(provider="direct", source_url="https://x.test/f.zip", display_name="f.zip", relative_path="f.zip", item_id=None)]
        self.assertEqual(
            _filter_by_selected_item_ids(single, {"selected_item_ids": ["other-id"]}),
            single,
        )


if __name__ == "__main__":
    unittest.main()
