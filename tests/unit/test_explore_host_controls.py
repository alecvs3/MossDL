import asyncio
import unittest
from unittest.mock import AsyncMock, patch

from engine.errors import NeedsUser
from engine.http_client import HttpResponseAdapter
from engine.providers.generic import GenericProvider
from engine.providers.gofile import GofileProvider
from engine.shortlink_resolver import RecursiveShortlinkResolver


class HostControlTests(unittest.TestCase):
    landing = "https://megaup.net/" + "a" * 32 + "/Example.part2.rar"
    target = "https://download.megaup.net/?url=opaque+token"
    processing = "https://www.ryuugames.com/processing/"

    def resolve_megaup(self, payload, status, mime):
        page = f"""<script>show("<a href='{self.target}'>Download</a>")</script>"""
        responses = [
            HttpResponseAdapter(page.encode(), 200, self.landing, {"Content-Type": "text/html"}),
            HttpResponseAdapter(payload, status, self.target, {"Content-Type": mime}),
        ]
        with patch("engine.http_client.request", side_effect=responses) as request:
            item, = GenericProvider.resolve(self.landing, {"allow_direct_fast_path": True})
            self.assertEqual(request.call_args.args, ("GET", self.target))
        return item

    def test_archive_page_resolves_to_archive_bytes(self):
        item = self.resolve_megaup(b"Rar!\x1a\x07", 206, "application/octet-stream")
        self.assertEqual(item.display_name, "Example.part2.rar")
        self.assertEqual(item.direct_url, self.target)
        self.assertEqual(item.headers["Referer"], self.landing)
        self.assertNotIn("Range", item.headers)

    def test_archive_page_requires_handoff_on_challenge_or_disguised_html(self):
        for status, mime in [(403, "text/html"), (200, "application/octet-stream")]:
            with self.subTest(status=status), self.assertRaises(NeedsUser) as caught:
                self.resolve_megaup(b"<!DOCTYPE html><title>Verification</title>", status, mime)
            self.assertEqual(caught.exception.action, "browser_handoff")

    def test_post_redirect_uses_selected_form_once(self):
        resolver = RecursiveShortlinkResolver()
        target = "https://pixeldrain.com/u/fixture"
        fields = {"link_key": "2b_3"}
        for status, headers, destination in [(302, {"location": target}, target), (403, {}, self.processing)]:
            fetch = AsyncMock(return_value=(status, "text/html", headers, "", self.processing))
            with patch.object(resolver, "_fetch", fetch):
                url, hops = asyncio.run(resolver.resolve_chain(self.processing, method="POST", form_data=fields))
            self.assertEqual(url, destination)
            fetch.assert_awaited_once_with(self.processing, method="POST", post_data=fields)
            self.assertEqual(bool(hops[-1].error), status == 403)

    def test_gofile_guest_token_is_scoped_to_its_file_servers(self):
        for host, expected in [("store6.gofile.io", {"accountToken": "guest"}), ("other.test", {})]:
            payload = {"type": "file", "name": "part.rar", "link": f"https://{host}/part.rar"}
            with patch("engine.providers.gofile._get_json", return_value=payload):
                item, = GofileProvider.resolve("https://gofile.io/d/demo", {"token": "guest"})
            self.assertEqual(item.cookies, expected)
