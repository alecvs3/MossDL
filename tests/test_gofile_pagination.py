from __future__ import annotations

import json
import unittest
import urllib.parse
from unittest.mock import patch

from engine.errors import NeedsUser, ProviderUnavailable
from engine.providers.gofile import GofileProvider


def _make_files(start: int, count: int) -> dict[str, dict]:
    return {
        f"file-{i}": {
            "id": f"file-{i}",
            "type": "file",
            "name": f"file_{i:03d}.bin",
            "size": 100 + i,
            "link": f"https://store1.gofile.io/download/web/file-{i}/file_{i:03d}.bin",
        }
        for i in range(start, start + count)
    }


class _FakeResponse:
    def __init__(self, payload: dict) -> None:
        self._body = json.dumps(payload).encode("utf-8")

    def read(self) -> bytes:
        return self._body

    def __enter__(self) -> _FakeResponse:
        return self

    def __exit__(self, *args) -> bool:
        return False


class GofilePaginationTests(unittest.TestCase):
    def test_resolve_and_enumerate_fetch_all_pages_via_has_next_page(self) -> None:
        all_files = _make_files(1, 235)
        requested_pages: list[str] = []

        def fake_urlopen(req, timeout=30):
            parsed = urllib.parse.urlsplit(req.full_url)
            params = urllib.parse.parse_qs(parsed.query)
            page = int(params["page"][0])
            page_size = int(params["pageSize"][0])
            requested_pages.append(str(page))
            start = (page - 1) * page_size + 1
            chunk = {k: v for k, v in list(all_files.items())[start - 1:start - 1 + page_size]}
            return _FakeResponse({
                "status": "ok",
                "data": {
                    "id": "folder-1",
                    "type": "folder",
                    "name": "BigFolder",
                    "childrenCount": len(all_files),
                    "children": chunk,
                },
                "metadata": {
                    "page": page,
                    "pageSize": page_size,
                    "totalCount": len(all_files),
                    "totalPages": 3,
                    "hasNextPage": page < 3,
                },
            })

        with patch("engine.providers.gofile.route_http.urlopen", side_effect=fake_urlopen):
            items = GofileProvider.resolve("https://gofile.io/d/folder-1", {"token": "tok"})
            self.assertEqual(len(items), 235)
            self.assertEqual(requested_pages, ["1", "2", "3"])

            requested_pages.clear()
            tree = GofileProvider.enumerate("https://gofile.io/d/folder-1", {"token": "tok"})
            self.assertEqual(len(tree), 236)  # 1 root folder + 235 files
            self.assertEqual(requested_pages, ["1", "2", "3"])

    def test_falls_back_to_children_count_when_metadata_missing(self) -> None:
        all_files = _make_files(1, 150)

        def fake_urlopen(req, timeout=30):
            params = urllib.parse.parse_qs(urllib.parse.urlsplit(req.full_url).query)
            page = int(params["page"][0])
            page_size = int(params["pageSize"][0])
            start = (page - 1) * page_size
            chunk = dict(list(all_files.items())[start:start + page_size])
            return _FakeResponse({
                "status": "ok",
                "data": {
                    "id": "folder-2",
                    "type": "folder",
                    "name": "NoMeta",
                    "childrenCount": len(all_files),
                    "children": chunk,
                },
            })

        with patch("engine.providers.gofile.route_http.urlopen", side_effect=fake_urlopen):
            items = GofileProvider.resolve("https://gofile.io/d/folder-2", {"token": "tok"})
            self.assertEqual(len(items), 150)

    def test_stops_if_api_repeats_same_page(self) -> None:
        page1 = _make_files(1, 100)
        calls = 0

        def fake_urlopen(req, timeout=30):
            nonlocal calls
            calls += 1
            return _FakeResponse({
                "status": "ok",
                "data": {
                    "id": "folder-3",
                    "type": "folder",
                    "name": "Stuck",
                    "childrenCount": 250,
                    "children": page1,
                },
                "metadata": {"hasNextPage": True},
            })

        with patch("engine.providers.gofile.route_http.urlopen", side_effect=fake_urlopen):
            items = GofileProvider.resolve("https://gofile.io/d/folder-3", {"token": "tok"})
            self.assertEqual(len(items), 100)
            self.assertEqual(calls, 2)

    def test_uses_total_pages_when_has_next_page_absent(self) -> None:
        all_files = _make_files(1, 205)

        def fake_urlopen(req, timeout=30):
            params = urllib.parse.parse_qs(urllib.parse.urlsplit(req.full_url).query)
            page = int(params["page"][0])
            page_size = int(params["pageSize"][0])
            start = (page - 1) * page_size
            chunk = dict(list(all_files.items())[start:start + page_size])
            return _FakeResponse({
                "status": "ok",
                "data": {
                    "id": "folder-4",
                    "type": "folder",
                    "name": "TotalPages",
                    "children": chunk,
                },
                "metadata": {"page": page, "pageSize": page_size, "totalPages": 3},
            })

        with patch("engine.providers.gofile.route_http.urlopen", side_effect=fake_urlopen):
            items = GofileProvider.resolve("https://gofile.io/d/folder-4", {"token": "tok"})
            self.assertEqual(len(items), 205)


class GofileAccessGateTests(unittest.TestCase):
    def test_allows_access_when_can_access_true_even_if_password_flag_present(self) -> None:
        payload = {
            "status": "ok",
            "data": {
                "canAccess": True,
                "isOwner": True,
                "password": True,
                "id": "folder-owner",
                "type": "folder",
                "name": "OwnerFolder",
                "children": _make_files(1, 1),
            },
        }
        with patch("engine.providers.gofile.route_http.urlopen", return_value=_FakeResponse(payload)):
            items = GofileProvider.resolve("https://gofile.io/d/folder-owner", {"token": "owner-tok"})
            self.assertEqual(len(items), 1)

    def test_ignores_non_boolean_password_string_when_can_access_absent(self) -> None:
        payload = {
            "status": "ok",
            "data": {
                "password": "false",
                "id": "folder-str",
                "type": "folder",
                "name": "StrFolder",
                "children": _make_files(1, 1),
            },
        }
        with patch("engine.providers.gofile.route_http.urlopen", return_value=_FakeResponse(payload)):
            items = GofileProvider.resolve("https://gofile.io/d/folder-str", {"token": "tok"})
            self.assertEqual(len(items), 1)

    def test_requires_password_when_can_access_false_and_password_true(self) -> None:
        payload = {
            "status": "ok",
            "data": {
                "canAccess": False,
                "password": True,
                "passwordStatus": "passwordRequired",
                "id": "folder-locked",
                "type": "folder",
                "name": "Locked",
            },
        }
        with patch("engine.providers.gofile.route_http.urlopen", return_value=_FakeResponse(payload)):
            with self.assertRaises(NeedsUser) as ctx:
                GofileProvider.resolve("https://gofile.io/d/folder-locked", {"token": "tok"})
            self.assertEqual(ctx.exception.action, "password")
            self.assertIn("requires a password", str(ctx.exception))

    def test_reports_wrong_password_distinctly(self) -> None:
        payload = {
            "status": "ok",
            "data": {
                "canAccess": False,
                "password": True,
                "passwordStatus": "passwordWrong",
                "id": "folder-wrong",
                "type": "folder",
                "name": "Locked",
            },
        }
        with patch("engine.providers.gofile.route_http.urlopen", return_value=_FakeResponse(payload)):
            with self.assertRaises(NeedsUser) as ctx:
                GofileProvider.resolve("https://gofile.io/d/folder-wrong", {"token": "tok", "password": "bad"})
            self.assertEqual(ctx.exception.action, "password")
            self.assertIn("Incorrect Gofile password", str(ctx.exception))

    def test_reports_not_public_and_expired_gates(self) -> None:
        not_public = {
            "status": "ok",
            "data": {"canAccess": False, "public": False, "id": "f1", "type": "folder", "name": "Priv"},
        }
        with patch("engine.providers.gofile.route_http.urlopen", return_value=_FakeResponse(not_public)):
            with self.assertRaises(ProviderUnavailable) as ctx:
                GofileProvider.resolve("https://gofile.io/d/f1", {"token": "tok"})
            self.assertIn("not public", str(ctx.exception))

        expired = {
            "status": "ok",
            "data": {"canAccess": False, "expire": 1700000000, "id": "f2", "type": "folder", "name": "Old"},
        }
        with patch("engine.providers.gofile.route_http.urlopen", return_value=_FakeResponse(expired)):
            with self.assertRaises(ProviderUnavailable) as ctx:
                GofileProvider.resolve("https://gofile.io/d/f2", {"token": "tok"})
            self.assertIn("expired", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
