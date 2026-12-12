"""Classification & catalog invariants across plugins, media extractors, and shortlinks.

Prevents regressions where a shortlink catalog import hijacks a dedicated file-host
plugin or major yt-dlp streaming site.
"""

from __future__ import annotations

import json
import unittest
from pathlib import Path

from engine import intake_analysis as ia
from engine.media_extractor import MediaExtractor
from engine.shortlinks import catalog_hosts, is_catalogued, load_catalog

_ROOT = Path(__file__).resolve().parents[1]

_MAJOR_MEDIA_HOSTS = {
    "youtube.com",
    "youtu.be",
    "vimeo.com",
    "soundcloud.com",
    "reddit.com",
    "ted.com",
    "twitch.tv",
    "dailymotion.com",
    "bilibili.com",
    "steamcommunity.com",
    "filemoon.sx",
    "noodlemagazine.com",
}


class ClassificationInvariantTests(unittest.TestCase):
    def test_shortlink_catalog_has_no_whitespace_padded_hosts(self) -> None:
        cat = load_catalog()
        bad = [e["host"] for e in cat.get("entries", []) if e.get("host") and str(e["host"]) != str(e["host"]).strip()]
        self.assertEqual(bad, [], f"Whitespace-padded hosts found in catalog.json: {bad}")

    def test_no_overlap_between_dedicated_plugins_and_shortlink_catalog(self) -> None:
        index_path = _ROOT / "plugins" / "plugins_index.json"
        self.assertTrue(index_path.is_file())
        index = json.loads(index_path.read_text(encoding="utf-8"))
        plugin_hosts: dict[str, str] = {}
        for entry in index.get("plugins", []):
            manifest = entry.get("manifest") or {}
            pid = str(manifest.get("id") or "").lower()
            if pid in {"generic", "page", "media", "shortlink"}:
                continue
            for host in manifest.get("hosts") or []:
                norm = str(host).strip().lower().removeprefix("www.")
                if norm and norm != "*":
                    plugin_hosts[norm] = pid
        sl_hosts = catalog_hosts(load_catalog())
        collisions = sorted((h, plugin_hosts[h]) for h in sl_hosts if h in plugin_hosts)
        self.assertEqual(collisions, [], f"Dedicated plugin hosts collided with shortlink catalog: {collisions}")

    def test_no_overlap_between_major_media_hosts_and_shortlink_catalog(self) -> None:
        sl_hosts = catalog_hosts(load_catalog())
        collisions = sorted(h for h in _MAJOR_MEDIA_HOSTS if h in sl_hosts)
        self.assertEqual(collisions, [], f"Major media hosts collided with shortlink catalog: {collisions}")

    def test_path_scoped_redirects_stay_shortlinks_and_not_media(self) -> None:
        cat = load_catalog()
        me = MediaExtractor()
        for url in (
            "https://www.youtube.com/redirect?q=https%3A%2F%2Fexample.com",
            "https://steamcommunity.com/linkfilter/?u=https%3A%2F%2Fexample.com",
        ):
            self.assertTrue(is_catalogued(url, cat), f"Expected shortlink for {url}")
            if me.available:
                self.assertFalse(me.can_handle(url), f"MediaExtractor must not claim redirect {url}")

    def test_priority_order_plugin_then_media_then_shortlink(self) -> None:
        # 1. Dedicated plugin wins over both media and shortlink
        r1 = ia.analyze_link(
            "https://example.host/file",
            inspect=lambda _u: {"provider_id": "mediafire", "display_name": "MediaFire"},
            is_shortlink=lambda _u: True,
            unwrap_shortlink=lambda _u: (_ for _ in ()).throw(AssertionError("should not unwrap")),
            probe=lambda _u: (_ for _ in ()).throw(AssertionError("should not probe")),
            media_can_handle=lambda _u: True,
        )
        self.assertEqual((r1["kind"], r1["provider_id"]), ("hoster", "mediafire"))

        # 2. Media extractor wins over shortlink when no dedicated plugin matched
        r2 = ia.analyze_link(
            "https://www.youtube.com/watch?v=IpYrvF6NSqM",
            inspect=lambda _u: {"provider_id": "generic", "display_name": "generic"},
            is_shortlink=lambda _u: True,
            unwrap_shortlink=lambda _u: (_ for _ in ()).throw(AssertionError("should not unwrap")),
            probe=lambda _u: (_ for _ in ()).throw(AssertionError("should not probe")),
            media_can_handle=lambda _u: True,
        )
        self.assertEqual((r2["kind"], r2["provider_id"]), ("hoster", "media"))

    def test_static_host_index_fast_and_demotes_bandcamp(self) -> None:
        import time
        from engine.extractor_index import DEMOTED_TO_MEDIA_PLUGINS, lookup_url
        from engine.plugins import PluginRegistry

        # Static index classifies both Bandcamp and unrelated URLs in <15ms
        t0 = time.perf_counter()
        bc = lookup_url("https://c418.bandcamp.com/album/minecraft-volume-alpha")
        other = lookup_url("https://example.org/some/file.zip")
        dt_ms = (time.perf_counter() - t0) * 1000.0
        self.assertTrue(bc["ytdlp"])
        self.assertTrue(bc["audio_only"])
        self.assertFalse(other["ytdlp"])
        self.assertFalse(other["audio_only"])
        self.assertLess(dt_ms, 50.0)

        track_res = ia.analyze_link(
            "https://activemirror.bandcamp.com/track/akkadian-love",
            inspect=lambda _u: {"provider_id": "generic", "display_name": "generic"},
            is_shortlink=lambda _u: False,
            unwrap_shortlink=lambda u: (u, []),
            probe=lambda _u: (_ for _ in ()).throw(AssertionError("should not probe Bandcamp")),
            media_can_handle=lambda _u: True,
        )
        self.assertEqual(track_res["provider_id"], "media")
        self.assertEqual(track_res["provider_name"], "Audio")
        self.assertEqual(track_res["media_kind"], "audio")

        hearthis = lookup_url("https://hearthis.at/artist/track/")
        self.assertTrue(hearthis["ytdlp"])
        self.assertTrue(hearthis["audio_only"])
        self.assertFalse(lookup_url("https://www.youtube.com/watch?v=abc")["audio_only"])

        # Bandcamp is demoted from shadowing yt-dlp in PluginRegistry
        self.assertIn("bandcamp", DEMOTED_TO_MEDIA_PLUGINS)
        mgr = PluginRegistry([_ROOT / "plugins"])
        self.assertEqual(mgr.provider_for("https://c418.bandcamp.com/album/minecraft-volume-alpha"), "generic")
        # First-party cloud/file-host plugins remain unaffected at Tier 1
        self.assertEqual(mgr.provider_for("https://mega.nz/file/abc#key"), "mega")

    def test_all_gallery_preference_hosts_classify_as_folder_never_webpage(self) -> None:
        from engine.extractor_index import load_extractor_index

        idx = load_extractor_index()
        gallery_pref_hosts = [h for h, pref in idx["route_preference"].items() if pref == "gallerydl"]
        self.assertGreaterEqual(len(gallery_pref_hosts), 10)
        for host in gallery_pref_hosts:
            url = f"https://{host}/sample/12345"
            res = ia.analyze_link(
                url,
                inspect=lambda _u: {"provider_id": "generic", "display_name": "generic"},
                is_shortlink=lambda _u: False,
                unwrap_shortlink=lambda u: (u, []),
                probe=lambda u: (_ for _ in ()).throw(AssertionError(f"Gallery-first host fell through to probe: {u}")),
                media_can_handle=lambda _u: False,
            )
            self.assertEqual(
                (res["kind"], res["provider_id"]),
                ("folder", "gallery"),
                f"{host} failed to route to folder/gallery: {res}",
            )


if __name__ == "__main__":
    unittest.main()
