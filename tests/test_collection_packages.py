"""Tests for unified collection packages (keys, series detection, archive/multipart isolation)."""
from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from engine.collection_packages import (
    is_collection_package,
    make_collection_key,
    parse_collection_key,
)
from engine.element_scorer import MatrixElement
from engine.explore_collections import apply_collection_grouping, detect_series_item
from engine.models import DownloadTask, ResolvedItem
from engine.multipart_service import task_multipart_info


def test_make_collection_key_collision_safety_and_determinism():
    k1 = make_collection_key("Greatest Hits", subtype="album", artist="Queen", origin="https://bandcamp.com/queen")
    k2 = make_collection_key("Greatest Hits", subtype="album", artist="Queen", origin="https://bandcamp.com/queen")
    k3 = make_collection_key("Greatest Hits", subtype="album", artist="Bon Jovi", origin="https://bandcamp.com/bonjovi")
    k4 = make_collection_key("Season 1", subtype="series", origin="https://site-a.example/show")
    k5 = make_collection_key("Season 1", subtype="series", origin="https://site-b.example/show")

    assert k1 == k2
    assert k1.startswith("collection:album:")
    assert k1 != k3
    assert k4 != k5
    assert is_collection_package(k1)
    assert parse_collection_key(k1) == ("album", "greatest hits")
    assert parse_collection_key("collection:daft punk::discovery") == ("album", "daft punk — discovery")


def test_task_multipart_info_excludes_all_collections():
    key = make_collection_key("My Show", subtype="series", origin="https://example.com/show")
    t1 = DownloadTask(
        "https://example.com/Show.S01E01.mkv",
        "/tmp",
        display_name="Show.S01E01.mkv",
        package_key=key,
        browser_context={"package_kind": "collection", "package_name": "My Show", "collection_subtype": "series"},
    )
    assert task_multipart_info(t1) == (False, "", 1)

    # Even if a collection contains a .part1.rar filename, the collection key itself
    # does not trigger multipart leader holds.
    t2 = DownloadTask(
        "https://example.com/Bonus.part1.rar",
        "/tmp",
        display_name="Bonus.part1.rar",
        package_key=key,
        browser_context={"package_kind": "collection"},
    )
    assert task_multipart_info(t2) == (False, "", 1)

    # Public serialization keeps collection metadata for UI/Rust parity.
    pub = t1.to_dict()
    assert pub["browser_context"]["package_kind"] == "collection"
    assert pub["browser_context"]["package_name"] == "My Show"
    assert pub["browser_context"]["collection_subtype"] == "series"


def test_detect_series_item_and_multipart_non_collision():
    assert detect_series_item("Show.Name.S01E02.1080p.mkv") == ("Show Name — Season 1", 1002.0, "series")
    assert detect_series_item("[HorribleSubs] Show Name S01E02-E03.mkv") == ("Show Name — Season 1", 1002.0, "series")
    assert detect_series_item("My Anime - Episode 12.mp4") == ("My Anime", 12.0, "series")
    assert detect_series_item("Berserk Chapter 12.5.cbz") == ("Berserk", 12.5, "series")
    assert detect_series_item("Berserk v01 c003.cbz") == ("Berserk", 10003.0, "series")
    assert detect_series_item("One Piece v02.cbz") == ("One Piece", 2.0, "series")
    assert detect_series_item("Batman #001.cbz") == ("Batman", 1.0, "series")
    assert detect_series_item("Course - Lecture 3.mp4") == ("Course", 3.0, "series")
    # Anime fansub absolute episode numbering
    assert detect_series_item("[SubsPlease] Frieren - 12 (1080p) [ABCD1234].mkv") == ("Frieren", 12.0, "series")
    assert detect_series_item("[Group] Dungeon Meshi - 04v2 [720p].mkv") == ("Dungeon Meshi", 4.0, "series")
    # Date-based shows & podcasts
    assert detect_series_item("Daily.Show.2026.04.12.mkv") == ("Daily Show", 20260412.0, "series")
    assert detect_series_item("Tech Podcast - 2026-04-12 - Guest.mp3") == ("Tech Podcast", 20260412.0, "series")
    # False-positive guards: OS duplicate suffixes, release years, software versions, multipart archives
    assert detect_series_item("hi.py") is None
    assert detect_series_item("hi (1).py") is None
    assert detect_series_item("Movie - 2024 [1080p].mkv") is None
    assert detect_series_item("MyApp v2.0.exe") is None
    assert detect_series_item("Game.part01.rar") is None
    assert detect_series_item("Game.001") is None
    assert detect_series_item("Game.r00") is None


def test_apply_collection_grouping_groups_series_and_skips_multipart_and_singletons():
    def _el(idx: int, name: str, *, host: str = "cdn.example", file_kind: str = "videos", is_mp: bool = False) -> MatrixElement:
        return MatrixElement(
            id=f"e{idx}",
            tag="a",
            text=name,
            target_url=f"https://{host}/{name}",
            host=host,
            score=85,
            category="high_utility",
            filename_hint=name,
            file_kind=file_kind,
            is_multipart=is_mp,
        )

    elems = [
        _el(1, "Awesome.Show.S01E02.mkv"),
        _el(2, "Awesome.Show.S01E01.mkv"),
        _el(3, "Awesome.Show.S01E03.mkv"),
        # Singleton episode on another show should NOT be wrapped into a folder
        _el(4, "Lone.Show.S01E01.mkv"),
        # Multipart archive must remain untouched
        _el(5, "BigGame.part1.rar", file_kind="archives", is_mp=True),
        _el(6, "BigGame.part2.rar", file_kind="archives", is_mp=True),
    ]
    apply_collection_grouping(elems)

    show_els = [e for e in elems if e.filename_hint.startswith("Awesome.Show")]
    assert all(e.group_path == ["Awesome Show — Season 1"] for e in show_els)
    assert all(e.collection_subtype == "series" for e in show_els)
    assert all(e.multipart_total == 3 for e in show_els)
    # Track numbers reflect episode order (E01 -> 1, E02 -> 2, E03 -> 3)
    by_name = {e.filename_hint: e.track_number for e in show_els}
    assert by_name == {
        "Awesome.Show.S01E01.mkv": 1,
        "Awesome.Show.S01E02.mkv": 2,
        "Awesome.Show.S01E03.mkv": 3,
    }

    lone = next(e for e in elems if e.filename_hint.startswith("Lone.Show"))
    assert lone.group_path == []
    mp_els = [e for e in elems if e.is_multipart]
    assert all(e.group_path == [] for e in mp_els)


def test_archive_service_reconcile_skips_collection_packages(tmp_path: Path):
    from engine.archive_service import on_download_completed, reconcile_stranded_archives

    col_key = make_collection_key("Modpack", subtype="folder", origin="https://example.com/mods")
    f1 = tmp_path / "ModA.zip"
    f1.write_bytes(b"PK\x03\x04dummy")

    t1 = DownloadTask(
        "https://example.com/ModA.zip",
        str(tmp_path),
        display_name="ModA.zip",
        state="completed",
        integrity_state="size_verified",
        package_key=col_key,
        package_part_number=1,
        package_part_count=3,
        browser_context={"package_kind": "collection", "package_name": "Modpack"},
        resolved=[ResolvedItem(provider="generic", source_url="https://example.com/ModA.zip", display_name="ModA.zip", relative_path="ModA.zip")],
    )
    t2 = DownloadTask(
        "https://example.com/ModB.zip",
        str(tmp_path),
        display_name="ModB.zip",
        state="downloading",
        integrity_state="unverified",
        package_key=col_key,
        package_part_number=2,
        package_part_count=3,
        browser_context={"package_kind": "collection", "package_name": "Modpack"},
    )

    enqueued_jobs: list[object] = []

    class _FakeStore:
        def list(self):
            return [t1, t2]

        def list_archive_jobs(self):
            return []

        def save_archive_job(self, job):
            enqueued_jobs.append(job)
            return job

        def insert_or_get_archive_job(self, job):
            enqueued_jobs.append(job)
            return job, True

        def get_archive_job_by_package(self, _k):
            return None

    fake_svc = SimpleNamespace(
        store=_FakeStore(),
        resources=SimpleNamespace(policy=SimpleNamespace(to_dict=lambda: {})),
        events=SimpleNamespace(emit=lambda *a, **k: None),
        _is_tutorial_demo_task=lambda _t: False,
        _log_task=lambda *a, **k: None,
        _package_subfolder_enabled=lambda _tasks: False,
        _extract_root_path=lambda _tasks: None,
        _already_in_package_folder=lambda *a, **k: False,
        _package_folder_name=lambda n: n,
        _archive_package_key=lambda t, p, i: f"archive:{i.base_name}",
        _auto_extract_enabled=lambda _t: True,
        _enqueue_archive_job=lambda job: enqueued_jobs.append(job),
        _archive_event=lambda *a, **k: None,
        _schedule_archive_job=lambda _job_id: None,
        archive_backend=SimpleNamespace(available=lambda: True),
        _retry_archives_after_par2=lambda _t: None,
    )

    # Reconcile must completely ignore collection packages (even with 2+ completed items).
    t2.state = "completed"
    t2.integrity_state = "size_verified"
    asyncio.run(reconcile_stranded_archives(fake_svc))
    assert enqueued_jobs == []

    # Standalone .zip inside an incomplete collection (t2 still downloading, 2 of 3 present)
    # must NOT be deferred waiting for sibling collection items!
    t2.state = "downloading"
    t2.integrity_state = "unverified"
    asyncio.run(on_download_completed(fake_svc, t1))
    assert len(enqueued_jobs) == 1
    assert enqueued_jobs[0].package_key.startswith("single:")


class CollectionPackagesTests(unittest.TestCase):
    def test_make_collection_key_collision_safety_and_determinism(self) -> None:
        test_make_collection_key_collision_safety_and_determinism()

    def test_task_multipart_info_excludes_all_collections(self) -> None:
        test_task_multipart_info_excludes_all_collections()

    def test_detect_series_item_and_multipart_non_collision(self) -> None:
        test_detect_series_item_and_multipart_non_collision()

    def test_apply_collection_grouping_groups_series_and_skips_multipart_and_singletons(self) -> None:
        test_apply_collection_grouping_groups_series_and_skips_multipart_and_singletons()

    def test_archive_service_reconcile_skips_collection_packages(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            test_archive_service_reconcile_skips_collection_packages(Path(tmp))


if __name__ == "__main__":
    unittest.main()
