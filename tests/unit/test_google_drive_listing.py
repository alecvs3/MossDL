from __future__ import annotations

import unittest
import urllib.parse
from unittest.mock import patch

from engine.errors import NeedsUser, ProviderMappedError, ProviderUnavailable
from engine.providers import google_drive_listing as drive
from engine.providers.hosted import GoogleDriveProvider

ROOT = "https://drive.google.com/drive/folders/root"
KEY = {"api_key": "fixture"}


def blob(node_id: str, name: str | None = None) -> dict:
    return {"id": node_id, "name": name or f"{node_id}.bin", "mimeType": "application/octet-stream", "size": "7"}


def folder(node_id: str) -> dict:
    return {"id": node_id, "name": node_id.upper(), "mimeType": drive.FOLDER_MIME}


def native(node_id: str, kind: str) -> dict:
    return {"id": node_id, "name": node_id, "mimeType": f"application/vnd.google-apps.{kind}"}


def shortcut(node_id: str, target: str, mime: str) -> dict:
    return {"id": node_id, "name": node_id, "mimeType": drive.SHORTCUT_MIME,
            "shortcutDetails": {"targetId": target, "targetMimeType": mime} if target else {}}


class FakeDrive:
    """Serves ``tree`` through the v3 files endpoint, honouring paging parameters."""

    def __init__(self, tree: dict[str, list[dict]], page: int = 100, errors: dict[str, Exception] | None = None) -> None:
        self.tree, self.page, self.errors = tree, page, errors or {}
        self.requests: list[tuple[dict[str, str], dict]] = []

    def __call__(self, url: str, secrets: dict | None = None) -> dict:
        query = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
        self.requests.append((query, secrets or {}))
        parent = query["q"].split("'")[1]
        if parent in self.errors:
            raise self.errors[parent]
        start = int(query.get("pageToken", 0))
        nodes = self.tree.get(parent, [])
        result: dict = {"files": nodes[start:start + self.page]}
        if start + self.page < len(nodes):
            result["nextPageToken"] = str(start + self.page)
        return result


class GoogleDriveListingTests(unittest.TestCase):
    def setUp(self) -> None:
        recorder = patch.object(drive, "record")
        self.record = recorder.start()
        self.addCleanup(recorder.stop)

    def logged(self, tag: str) -> bool:
        return any(f"[{tag}]" in call.args[1] for call in self.record.call_args_list)

    def use(self, fake):
        patcher = patch("engine.providers.hosted._json", side_effect=fake)
        patcher.start()
        self.addCleanup(patcher.stop)
        return fake

    def test_api_key_listing_follows_every_page(self) -> None:
        fake = self.use(FakeDrive({"root": [blob(f"f{i}") for i in range(250)]}))
        items = GoogleDriveProvider.enumerate(ROOT, KEY)
        self.assertEqual([item.item_id for item in items], [f"f{i}" for i in range(250)])
        self.assertEqual([query.get("pageToken") for query, _ in fake.requests], [None, "100", "200"])
        self.assertTrue(all(query["pageSize"] == "1000" and query["key"] == "fixture" for query, _ in fake.requests))
        self.assertFalse(self.logged("DRIVE_LISTING_TRUNCATED"))

    def test_token_listing_follows_every_page_with_auth(self) -> None:
        fake = self.use(FakeDrive({"root": [blob(f"f{i}") for i in range(150)]}))
        items = GoogleDriveProvider.enumerate(ROOT, {"api_token": "fixture"})
        self.assertEqual(len(items), 150)
        self.assertTrue(all(item.headers["Authorization"] == "Bearer fixture" for item in items))
        self.assertTrue(all("key" not in query and secrets == {"api_token": "fixture"} for query, secrets in fake.requests))

    def test_token_failure_is_logged_before_public_fallback(self) -> None:
        tree = FakeDrive({"root": [blob("a")]})

        def fetch(url, secrets=None):
            if "key=" not in url:
                raise ProviderUnavailable("boom")
            return tree(url, secrets)

        self.use(fetch)
        self.assertEqual(len(GoogleDriveProvider.enumerate(ROOT, {"api_token": "fixture", **KEY})), 1)
        self.assertTrue(self.logged("DRIVE_ACCOUNT_LISTING_SKIPPED"))

    def test_subfolders_keep_hierarchy_and_resolve_their_files(self) -> None:
        self.use(FakeDrive({"root": [blob("a"), folder("d1")], "d1": [blob("b"), folder("d2")],
                            "d2": [blob(f"c{i}") for i in range(120)]}))
        items = {item.item_id: item for item in GoogleDriveProvider.enumerate(ROOT, KEY)}
        self.assertEqual(items["d1"].metadata["type"], "folder")
        self.assertIsNone(items["d1"].direct_url)
        self.assertEqual([items[key].metadata["parent_id"] for key in ("a", "d1", "b", "d2", "c0")],
                         ["root", "root", "d1", "d1", "d2"])
        self.assertEqual(items["c0"].relative_path, "D1/D2/c0.bin")
        self.assertEqual(items["c0"].display_name, "c0.bin")
        self.assertEqual(len(GoogleDriveProvider.resolve(ROOT, KEY)), 122)

    def test_resolve_honours_selection(self) -> None:
        self.use(FakeDrive({"root": [blob("a"), folder("d1")], "d1": [blob("b")]}))
        selected = GoogleDriveProvider.resolve(ROOT, {**KEY, "selected_item_ids": ["b", "gone"]})
        self.assertEqual([item.item_id for item in selected], ["b"])
        self.assertTrue(self.logged("DRIVE_SELECTION_MISSING"))
        with self.assertRaises(NeedsUser):
            GoogleDriveProvider.resolve(ROOT, {**KEY, "selected_item_ids": []})

    def test_native_documents_export_and_other_types_are_unsupported(self) -> None:
        self.use(FakeDrive({"root": [native("doc", "document"), native("sheet", "spreadsheet"),
                                     native("deck", "presentation"), native("form", "form"), blob("a")]}))
        items = {item.item_id: item for item in GoogleDriveProvider.enumerate(ROOT, KEY)}
        self.assertEqual(items["doc"].direct_url, "https://docs.google.com/document/d/doc/export?format=docx")
        self.assertEqual(items["sheet"].direct_url, "https://docs.google.com/spreadsheets/d/sheet/export?format=xlsx")
        self.assertEqual(items["deck"].direct_url, "https://docs.google.com/presentation/d/deck/export/pptx")
        self.assertEqual(items["doc"].display_name, "doc.docx")
        self.assertEqual(items["form"].metadata["type"], "unsupported")
        self.assertIn("form", items["form"].metadata["unsupported_reason"])
        self.assertIsNone(items["form"].direct_url)
        self.assertTrue(self.logged("DRIVE_ENTRY_UNSUPPORTED"))
        self.assertNotIn("form", [item.item_id for item in GoogleDriveProvider.resolve(ROOT, KEY)])
        token_items = GoogleDriveProvider.enumerate(ROOT, {"api_token": "fixture"})
        self.assertIn("/files/doc/export?mimeType=application%2F", token_items[0].direct_url)

    def test_only_unsupported_entries_is_an_error_not_an_empty_task(self) -> None:
        self.use(FakeDrive({"root": [native("form", "form")]}))
        with self.assertRaisesRegex(ProviderUnavailable, "unsupported"):
            GoogleDriveProvider.resolve(ROOT, KEY)

    def test_shortcuts_follow_targets_without_looping(self) -> None:
        self.use(FakeDrive({"root": [shortcut("s1", "t1", "application/pdf"), shortcut("loop", "root", drive.FOLDER_MIME),
                                     shortcut("s2", "d9", drive.FOLDER_MIME), shortcut("dead", "", "")],
                            "d9": [blob("z")]}))
        items = {item.item_id: item for item in GoogleDriveProvider.enumerate(ROOT, KEY)}
        self.assertIn("id=t1&", items["s1"].direct_url)
        self.assertEqual(items["z"].metadata["parent_id"], "s2")
        self.assertEqual(items["dead"].metadata["type"], "unsupported")
        self.assertTrue(self.logged("DRIVE_FOLDER_REPEATED"))

    def test_same_named_siblings_and_hostile_names_get_distinct_safe_paths(self) -> None:
        self.use(FakeDrive({"root": [blob("a", "x.bin"), blob("b", "X.bin"), blob("c", "../e/vil.bin")]}))
        items = GoogleDriveProvider.enumerate(ROOT, KEY)
        self.assertEqual(len({item.relative_path.casefold() for item in items}), 3)
        self.assertTrue(all("/" not in item.relative_path and item.relative_path == item.display_name for item in items))

    def test_each_cap_is_logged_and_visible(self) -> None:
        tree = {"root": [blob(f"f{i}") for i in range(30)] + [folder("d1")], "d1": [blob("deep")]}
        for name, value, limit in (("MAX_ENTRIES", 10, "entries"), ("MAX_FOLDERS", 1, "folders"),
                                   ("MAX_REPLY_BYTES", 3000, "reply_bytes"), ("MAX_SECONDS", -1.0, "seconds")):
            with self.subTest(limit), patch.object(drive, name, value), \
                    patch("engine.providers.hosted._json", side_effect=FakeDrive(tree)):
                self.record.reset_mock()
                last = GoogleDriveProvider.enumerate(ROOT, KEY)[-1]
                self.assertEqual((last.metadata["listing"], last.metadata["limit"]), ("truncated", limit))
                self.assertEqual(last.metadata["type"], "unsupported")
                self.assertTrue(self.logged("DRIVE_LISTING_TRUNCATED"))
                with self.assertRaisesRegex(ProviderUnavailable, "too large"):
                    GoogleDriveProvider.resolve(ROOT, KEY)

    def test_exactly_at_the_entry_cap_is_not_truncated(self) -> None:
        self.use(FakeDrive({"root": [blob(f"f{i}") for i in range(10)]}))
        with patch.object(drive, "MAX_ENTRIES", 10):
            self.assertEqual(len(GoogleDriveProvider.enumerate(ROOT, KEY)), 10)

    def test_unreadable_subfolder_is_visible_and_retryable_errors_propagate(self) -> None:
        tree = {"root": [blob("a"), folder("d1")]}
        with patch("engine.providers.hosted._json", side_effect=FakeDrive(
                tree, errors={"d1": ProviderMappedError("no", "not_found", 404)})):
            items = GoogleDriveProvider.enumerate(ROOT, KEY)
        self.assertEqual((items[-1].metadata["listing"], items[-1].metadata["parent_id"]), ("unreadable", "d1"))
        self.assertTrue(self.logged("DRIVE_FOLDER_UNREADABLE"))
        with patch("engine.providers.hosted._json", side_effect=FakeDrive(
                tree, errors={"d1": ProviderMappedError("slow", "retryable", 429)})):
            with self.assertRaises(ProviderMappedError):
                GoogleDriveProvider.enumerate(ROOT, KEY)

    def test_repeated_page_token_is_an_error_not_a_partial_listing(self) -> None:
        self.use(lambda url, secrets=None: {"files": [], "nextPageToken": "same"})
        with self.assertRaisesRegex(ProviderUnavailable, "repeated"):
            GoogleDriveProvider.enumerate(ROOT, KEY)

    def test_page_scrape_fallback_says_it_may_be_incomplete(self) -> None:
        doc_id = "1" + "A" * 43
        body = (f'<a href="https://docs.google.com/document/d/{doc_id}/edit">d</a>'
                '<a href="https://drive.google.com/file/d/blob1/view">f</a>').encode()
        with patch("engine.providers.hosted._fetch", return_value=(body, ROOT, {})):
            items = GoogleDriveProvider.enumerate(ROOT)
        self.assertTrue(items[0].direct_url.endswith("/export?format=docx"))
        self.assertIn("id=blob1&", items[1].direct_url)
        self.assertEqual(items[-1].metadata["listing"], "page-scrape")
        self.assertTrue(self.logged("DRIVE_PAGE_SCRAPE"))

    def test_single_native_link_exports_but_uploaded_office_file_does_not(self) -> None:
        doc = GoogleDriveProvider.resolve(f"https://docs.google.com/document/d/{'1' + 'A' * 43}/edit")[0]
        self.assertTrue(doc.direct_url.endswith("/export?format=docx"))
        self.assertTrue(doc.display_name.endswith(".docx"))
        office = GoogleDriveProvider.resolve(f"https://docs.google.com/spreadsheets/d/{'1' + 'A' * 32}/edit")[0]
        self.assertIn("drive.usercontent.google.com", office.direct_url)


class GoogleDriveTelemetryTests(unittest.TestCase):
    def test_cap_reaches_the_telemetry_bus_as_a_warning(self) -> None:
        from engine.telemetry import telemetry_bus

        events: list = []
        telemetry_bus.add_listener(events.append)
        self.addCleanup(telemetry_bus.remove_listener, events.append)
        with patch.object(drive, "MAX_ENTRIES", 1):
            drive.FolderLister(ROOT, "root", FakeDriveAdapter([blob("a"), blob("b")]), {}).run()
        hit = [event for event in events if "[DRIVE_LISTING_TRUNCATED]" in event.message]
        self.assertEqual(len(hit), 1)
        self.assertTrue(hit[0].level.startswith("WARN"), hit[0].level)


class FakeDriveAdapter:
    def __init__(self, nodes: list[dict]) -> None:
        self.nodes = nodes

    def __call__(self, folder_id: str, token: str | None) -> dict:
        return {"files": self.nodes}


if __name__ == "__main__":
    unittest.main()
