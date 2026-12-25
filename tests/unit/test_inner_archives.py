import tempfile
import time
import unittest
import zipfile
from pathlib import Path

from engine.archive_backend import find_archive_worker
from engine.inner_archives import find_inner_archives
from engine.models import ArchiveJob, DownloadTask
from engine.service import EngineService


def pack(path: Path, names=("game/setup.exe", "game/readme.txt")) -> None:
    with zipfile.ZipFile(path, "w") as z:
        for name in names:
            z.writestr(name, b"x" * 5000)


def split(path: Path, size: int = 4000) -> list[Path]:
    data = path.read_bytes()
    parts = [path.with_name(f"{path.name}.{i + 1:03d}") for i in range((len(data) + size - 1) // size)]
    for i, part in enumerate(parts):
        part.write_bytes(data[i * size:(i + 1) * size])
    path.unlink()
    return parts


class FindTests(unittest.TestCase):
    def test_sets_are_one_row_and_deep_archives_are_left_alone(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "sub" / "deep").mkdir(parents=True)
            for name in ("a.7z.001", "a.7z.002", "a.7z.004", "b.zip", "movie.mkv.001", "notes.txt", "c.z01", "c.z02", "c.zip",
                         "sub/d.rar", "sub/deep/data.zip"):
                (root / name).write_bytes(b"12345")
            rows = {f["name"]: (f["parts"], f["missing"], f["size"]) for f in find_inner_archives(root)}
        self.assertEqual(rows, {"a.7z.001": (3, [3], 15), "b.zip": (1, [], 5), "c.z01": (3, [], 15), "d.rar": (1, [], 5)})


@unittest.skipUnless(find_archive_worker(), "archive-worker is not built")
class UnpackTests(unittest.TestCase):
    def run_case(self, delete: bool) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            service = EngineService(root / "data")
            try:
                service.dispatch("ui_settings_update", {"settings": {"general": {"deleteArchivesAfterExtract": delete}}})
                out = root / "got" / "Outer"
                out.mkdir(parents=True)
                pack(out / "Game.zip", [f"game/{i}.bin" for i in range(5)])
                parts = split(out / "Game.zip")
                (out / "keep.txt").write_text("keep")
                service.store.save(DownloadTask("https://x.test/o.rar", str(root / "got"), id="t", display_name="o.rar", state="completed"))
                outer = ArchiveJob("outer", "t", str(root / "got" / "o.rar"), str(out), "rar", None, {}, "completed", package_key="outer", operation="extract")
                service.store.insert_or_get_archive_job(outer)
                shown = service.dispatch("archive_inner_list", {"task_id": "t"})
                [row] = shown["archives"]
                self.assertEqual((row["name"], row["files"], row["parts"], shown["deletes_archives"]), ("Game.zip.001", 5, len(parts), delete))
                with self.assertRaises(ValueError):
                    service.dispatch("archive_inner_extract", {"task_id": "t", "path": str(root / "elsewhere.zip")})
                job = service.dispatch("archive_inner_extract", {"task_id": "t", "path": row["path"]})
                deadline = time.monotonic() + 20
                while service.store.get_archive_job(job["id"]).state not in {"completed", "failed", "needs_user"} and time.monotonic() < deadline:
                    time.sleep(0.05)
                done = service.store.get_archive_job(job["id"])
                self.assertEqual((done.state, done.error), ("completed", None))
                self.assertEqual(len(list((out / "Game" / "game").iterdir())), 5)
                self.assertEqual([p.exists() for p in parts], [not delete] * len(parts))
                self.assertTrue((out / "keep.txt").exists())
            finally:
                service.close()

    def test_unpacks_a_split_archive_and_cleans_up_as_the_setting_says(self):
        self.run_case(True)

    def test_keeps_the_archives_when_the_setting_is_off(self):
        self.run_case(False)


if __name__ == "__main__":
    unittest.main()
