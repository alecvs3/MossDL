"""What a download is called from being added to being saved, through the real engine service and a local host."""
import http.server
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from engine.models import ResolvedItem
from engine.service import EngineService

RELEASE = "Star_Kart_NSW-GRP"
RANDOM_ID = "0f1e2d3c-4b5a-4678-9abc-def012345678"


class Host(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", "4")
        self.end_headers()
        self.wfile.write(b"Rar!")

    def log_message(self, *_args): pass


class TaskNames(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Host)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.server.server_port}/f/Ab12cdEfGhI="

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def names(self, reported, **params):
        """The name as added, the name at the end, and the files saved. `reported` None: the host refuses."""
        def resolve(source, *_args, **_kwargs):
            if reported is None:
                raise ValueError("refused")
            return [ResolvedItem("generic", source, reported, reported, size=4, direct_url=source)]

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            service = EngineService(folder)
            service.plugins.resolve_chain = resolve
            try:
                with patch("engine.shortlink_resolver.is_safe_external_url", return_value=True):
                    task = service.dispatch("add_task", {"url": self.url, "destination": folder, "folder_path": folder, **params})
                    service.dispatch("resume_engine")
                    deadline = time.monotonic() + 20
                    while (done := service.store.get(task["id"])).state not in {"completed", "failed", "needs_user"} and time.monotonic() < deadline:
                        time.sleep(0.05)
            finally:
                service.close()
            self.assertEqual(done.state, "failed" if reported is None else "completed", done.error)
            saved = sorted(p.relative_to(folder).as_posix() for p in Path(folder).rglob("*") if p.is_file() and p.read_bytes() == b"Rar!")
            return task["display_name"], done.display_name, saved

    def test_a_button_named_after_the_host_shows_the_release_until_the_host_names_the_file(self):
        link = {"display_name": "buzzheavier", "name_source": "link", "release_name": RELEASE}
        with patch("engine.plugins.PluginRegistry.known_hosts", return_value=["buzzheavier.com"]):
            self.assertEqual(self.names(None, **link)[:2], (RELEASE, RELEASE))
            self.assertEqual(self.names("Real.Name.rar", **link), (RELEASE, "Real.Name.rar", ["Real.Name.rar"]))

    def test_a_host_that_only_gives_an_id_keeps_the_release_name(self):
        added, name, saved = self.names(f"{RANDOM_ID}.rar", display_name="Download", name_source="link", release_name=RELEASE)
        self.assertEqual((added, name, saved), (RELEASE, f"{RELEASE}.rar", [f"{RELEASE}.rar"]))

    def test_one_part_with_an_id_keeps_the_hosts_name_so_the_set_still_unpacks(self):
        name = self.names(f"{RANDOM_ID}.part1.rar", display_name="Download", name_source="link", release_name=RELEASE)[1]
        self.assertEqual(name, f"{RANDOM_ID}.part1.rar")

    def test_link_text_that_says_something_is_shown_until_the_real_name_arrives(self):
        self.assertEqual(self.names("Star-Kart.rar", display_name="Star Kart full", name_source="link", release_name=RELEASE)[:2],
                         ("Star Kart full", "Star-Kart.rar"))

    def test_a_typed_name_always_wins(self):
        self.assertEqual(self.names("Real.Name.rar", display_name="buzzheavier", release_name=RELEASE)[:2],
                         ("buzzheavier", "buzzheavier.rar"))


if __name__ == "__main__":
    unittest.main()
