from __future__ import annotations

import io
import tempfile
import unittest
from pathlib import Path

from PIL import Image
from mutagen.flac import FLAC
from mutagen.id3 import ID3
from mutagen.mp4 import MP4
from mutagen.oggopus import OggOpus

from engine.media_classifier import classify_media
from engine.media_tagger import fetch_and_cache_cover, normalize_cover_art, tag_media_file
from engine.media_tools import find_ffmpeg
from engine.platform import run_subprocess


def _make_rect_png(width: int = 1600, height: int = 900) -> bytes:
    img = Image.new("RGBA", (width, height), (40, 120, 220, 255))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


class TestMediaClassifier(unittest.TestCase):
    def test_six_classes_deterministic(self) -> None:
        # 1. image_gallery
        g = classify_media({"title": "Illustration 01", "uploader": "ArtistX", "album": "Sketchbook"}, source_kind="gallery")
        self.assertEqual(g.content_class, "image_gallery")
        self.assertIn("ArtistX", g.subfolder)

        # 2. podcast_episode
        p = classify_media(
            {"title": "Episode 42: Rust Engines", "uploader": "Systems FM", "album": "Systems Podcast", "genre": "Podcast", "duration": 2400},
            has_video=False,
        )
        self.assertEqual(p.content_class, "podcast_episode")

        # 3. music_album
        a = classify_media(
            {
                "title": "ALL SPEAKERS GO TO HEAVEN",
                "uploader": "lucybedroque",
                "extractor": "Soundcloud",
                "release_year": 2026,
            },
            track_metadata={"album": "C", "album_artist": "lucybedroque", "track_number": 1, "track_total": 16},
            has_video=False,
            source_url="https://soundcloud.com/lucybedroque/all-speakers-go-to-heaven-1",
        )
        self.assertEqual(a.content_class, "music_album")
        self.assertEqual(a.subfolder, "lucybedroque/2026 - C")
        self.assertEqual(a.filename_stem, "01 - ALL SPEAKERS GO TO HEAVEN")

        # 4. music_track (strips redundant artist prefix + [Official Audio])
        t = classify_media(
            {"title": "C418 - Sweden (Official Audio)", "uploader": "C418", "extractor": "Bandcamp"},
            has_video=False,
        )
        self.assertEqual(t.content_class, "music_track")
        self.assertEqual(t.title, "Sweden")
        self.assertEqual(t.artist, "C418")

        # 5. video_series
        vs = classify_media(
            {"title": "Part 2: Memory Layout", "uploader": "Jon", "series": "Rust Deep Dive", "album": "Rust Deep Dive", "playlist_index": 2},
            has_video=True,
        )
        self.assertEqual(vs.content_class, "video_series")
        self.assertEqual(vs.filename_stem, "02 - Part 2 Memory Layout")

        # 6. video_single
        v = classify_media(
            {"title": "Why Rust Is Fast", "uploader": "TechChannel", "extractor": "Youtube"},
            has_video=True,
        )
        self.assertEqual(v.content_class, "video_single")
        self.assertEqual(v.subfolder, "")


class TestMediaTagger(unittest.TestCase):
    def test_cover_art_square_crop_and_baseline_jpeg(self) -> None:
        raw = _make_rect_png(1600, 900)
        sq = normalize_cover_art(raw, square_crop=True, max_dim=1200)
        self.assertIsNotNone(sq)
        with Image.open(io.BytesIO(sq)) as img:
            self.assertEqual(img.format, "JPEG")
            self.assertEqual(img.mode, "RGB")
            self.assertEqual(img.size, (900, 900))
            self.assertFalse(img.info.get("progressive", False))

        wide = normalize_cover_art(raw, square_crop=False, max_dim=1200)
        self.assertIsNotNone(wide)
        with Image.open(io.BytesIO(wide)) as img:
            self.assertEqual(img.size, (1200, 675))

    def test_sidecar_cover_cache_hits_once_per_album(self) -> None:
        calls = 0

        def _fake_get(_url: str) -> bytes:
            nonlocal calls
            calls += 1
            return _make_rect_png(600, 600)

        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp)
            c1 = fetch_and_cache_cover("https://example.test/art.png", dest, content_class="music_album", http_get=_fake_get)
            c2 = fetch_and_cache_cover("https://example.test/art.png", dest, content_class="music_album", http_get=_fake_get)
            self.assertIsNotNone(c1)
            self.assertEqual(c1, c2)
            self.assertEqual(calls, 1)
            self.assertTrue((dest / "cover.jpg").is_file())

    def test_real_container_tagging_mp3_m4a_flac_opus(self) -> None:
        ff = find_ffmpeg()
        if not ff:
            self.skipTest("FFmpeg not available")

        cover = normalize_cover_art(_make_rect_png(500, 500), square_crop=True)
        tags = classify_media(
            {"title": "Key", "artist": "C418", "album": "Minecraft - Volume Alpha", "release_year": 2011, "genre": "Electronic"},
            track_metadata={"album_artist": "C418", "track_number": 1, "track_total": 24},
            has_video=False,
            source_url="https://c418.bandcamp.com/track/key",
        )

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Generate 0.5s silent audio files in MP3, M4A, FLAC, Opus
            specs = [
                ("track.mp3", ["-c:a", "libmp3lame", "-b:a", "128k"]),
                ("track.m4a", ["-c:a", "aac", "-b:a", "128k"]),
                ("track.flac", ["-c:a", "flac"]),
                ("track.opus", ["-c:a", "libopus", "-b:a", "96k"]),
            ]
            for name, codec_args in specs:
                out = root / name
                proc = run_subprocess(
                    [ff, "-nostdin", "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo", "-t", "0.5", *codec_args, str(out)],
                    capture_output=True, text=True, timeout=30,
                )
                self.assertEqual(proc.returncode, 0, f"ffmpeg failed for {name}: {proc.stderr}")
                self.assertTrue(tag_media_file(out, tags, cover_bytes=cover))

            # Verify MP3: ID3v2.3 + UTF-16 + TPE2 + TRCK + TYER + APIC(type=3)
            mp3 = ID3(str(root / "track.mp3"))
            self.assertEqual(mp3.version, (2, 3, 0))
            self.assertEqual(mp3["TIT2"].encoding, 1)
            self.assertEqual(str(mp3["TIT2"]), "Key")
            self.assertEqual(str(mp3["TPE1"]), "C418")
            self.assertEqual(str(mp3["TPE2"]), "C418")
            self.assertEqual(str(mp3["TALB"]), "Minecraft - Volume Alpha")
            self.assertEqual(str(mp3["TRCK"]), "1/24")
            self.assertEqual(str(mp3["TDRC"]), "2011")
            # Also confirm raw ID3v2.3 TYER frame exists on disk
            self.assertIn(b"TYER", (root / "track.mp3").read_bytes()[:2048])
            apics = mp3.getall("APIC")
            self.assertEqual(len(apics), 1)
            self.assertEqual(apics[0].type, 3)
            self.assertEqual(apics[0].mime, "image/jpeg")

            # Verify M4A: atoms + stik=1 + covr
            m4a = MP4(str(root / "track.m4a"))
            self.assertEqual(m4a["\xa9nam"], ["Key"])
            self.assertEqual(m4a["aART"], ["C418"])
            self.assertEqual(m4a["trkn"], [(1, 24)])
            self.assertEqual(m4a["stik"], [1])
            self.assertEqual(len(m4a["covr"]), 1)

            # Verify FLAC: Vorbis comments + Picture block
            flac = FLAC(str(root / "track.flac"))
            self.assertEqual(flac["TITLE"], ["Key"])
            self.assertEqual(flac["ALBUMARTIST"], ["C418"])
            self.assertEqual(flac["TRACKNUMBER"], ["1"])
            self.assertEqual(flac["TRACKTOTAL"], ["24"])
            self.assertEqual(len(flac.pictures), 1)
            self.assertEqual(flac.pictures[0].type, 3)

            # Verify Opus: Vorbis comments + METADATA_BLOCK_PICTURE
            opus = OggOpus(str(root / "track.opus"))
            self.assertEqual(opus["TITLE"], ["Key"])
            self.assertIn("METADATA_BLOCK_PICTURE", opus)


if __name__ == "__main__":
    unittest.main()
