import asyncio
import unittest
from unittest.mock import AsyncMock, patch

from engine.providers.gofile import GofileProvider
from engine.shortlink_resolver import RecursiveShortlinkResolver


class HostControlTests(unittest.TestCase):
    processing = "https://www.ryuugames.com/processing/"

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
            with patch("engine.providers.gofile._get_response", return_value=(payload, {})):
                item, = GofileProvider.resolve("https://gofile.io/d/demo", {"token": "guest"})
            self.assertEqual(item.cookies, expected)
