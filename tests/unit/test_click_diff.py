"""Unit tests for engine/click_diff.py (H2/H6/H10) and engine/follow_guards.py."""
from __future__ import annotations

import base64
import unittest

from engine.click_diff import (
    CLICK_PROBE_INSTALL_JS,
    COMPOSED_CLICK_JS,
    classify_click_effect,
    decode_safelink_url,
    is_real_http_href,
)
from engine.follow_guards import detect_disabled_blocker, detect_revealed_collection


def _key(c: dict) -> str:
    return f"{c.get('tag')}|{c.get('text')}|{c.get('href')}|{c.get('data_host', '')}"


class ClickDiffTests(unittest.TestCase):
    def test_js_helpers_include_composed_shadow_and_noop_style_debounce(self) -> None:
        self.assertIn("assignedSlot", COMPOSED_CLICK_JS)
        self.assertIn("display === 'contents'", COMPOSED_CLICK_JS)
        self.assertIn("fieldset[disabled]", COMPOSED_CLICK_JS)
        self.assertIn("WeakMap", CLICK_PROBE_INSTALL_JS)
        self.assertIn("r.oldValue === cur", CLICK_PROBE_INSTALL_JS)

    def test_classify_click_effect_variants(self) -> None:
        base_cands = [{"tag": "button", "text": "Download", "href": "", "visible": True, "disabled": False, "dom_region": "main"}]
        b_probe = {"doc": 0.1, "url": "https://site.test/p", "n": 1}

        # 1. Download started
        self.assertEqual(
            classify_click_effect(before_probe=b_probe, after_probe=b_probe, before_candidates=base_cands, after_candidates=base_cands, key_fn=_key, download_captured=True).kind,
            "DOWNLOAD_STARTED",
        )
        # 2. Navigated (URL or doc token changed)
        self.assertEqual(
            classify_click_effect(before_probe=b_probe, after_probe={"doc": 0.9, "url": "https://site.test/p", "n": 1}, before_candidates=base_cands, after_candidates=base_cands, key_fn=_key).kind,
            "NAVIGATED",
        )
        # 3. Adblock lock detected in title/aria-label -> GATE_OR_DEAD
        locked = base_cands + [{"tag": "button", "text": "Download", "title": "Disable your ad blocker to unlock downloads", "href": "", "visible": True, "disabled": True}]
        eff_lock = classify_click_effect(before_probe=b_probe, after_probe={"doc": 0.1, "url": "https://site.test/p", "n": 5}, before_candidates=base_cands, after_candidates=locked, key_fn=_key)
        self.assertEqual((eff_lock.kind, eff_lock.detail), ("GATE_OR_DEAD", "adblock_locked"))
        # 4. Revealed language-neutral collection (German)
        de_eps = base_cands + [{"tag": "button", "text": f"Folge {i}", "href": "", "visible": True, "disabled": False, "dom_region": "main"} for i in range(1, 5)]
        eff_col = classify_click_effect(before_probe=b_probe, after_probe={"doc": 0.1, "url": "https://site.test/p", "n": 8}, before_candidates=base_cands, after_candidates=de_eps, key_fn=_key)
        self.assertEqual(eff_col.kind, "REVEALED_COLLECTION")
        # 5. Single next control
        nxt = base_cands + [{"tag": "button", "text": "Get Link", "href": "", "visible": True, "disabled": False, "dom_region": "main"}]
        self.assertEqual(
            classify_click_effect(before_probe=b_probe, after_probe={"doc": 0.1, "url": "https://site.test/p", "n": 4}, before_candidates=base_cands, after_candidates=nxt, key_fn=_key).kind,
            "REVEALED_NEXT_CONTROL",
        )
        # 6. Popunder blocked only -> AD_HIJACK
        self.assertEqual(
            classify_click_effect(before_probe=b_probe, after_probe=b_probe, before_candidates=base_cands, after_candidates=base_cands, key_fn=_key, popup_blocked_only=True).kind,
            "AD_HIJACK",
        )
        # 7. No effect
        self.assertEqual(
            classify_click_effect(before_probe=b_probe, after_probe=b_probe, before_candidates=base_cands, after_candidates=base_cands, key_fn=_key).kind,
            "NO_EFFECT",
        )

    def test_is_real_http_href_and_decode_safelink_url(self) -> None:
        # Raw `#` resolved to https://site.test/# must NOT pass!
        self.assertFalse(is_real_http_href("#", "https://site.test/#"))
        self.assertFalse(is_real_http_href("javascript:void(0)", "javascript:void(0)"))
        self.assertTrue(is_real_http_href("/dl/file.zip", "https://site.test/dl/file.zip"))
        self.assertTrue(is_real_http_href("https://cdn.test/a.mkv", "https://cdn.test/a.mkv"))

        # HTML entities & unpadded URL-safe base64
        self.assertEqual(decode_safelink_url("https://cdn.test/dl?a=1&amp;b=2"), "https://cdn.test/dl?a=1&b=2")
        raw_url = "https://cdn.test/file?x=1&amp;y=2"
        unpadded = base64.urlsafe_b64encode(raw_url.encode()).decode().rstrip("=")
        self.assertEqual(decode_safelink_url(unpadded), "https://cdn.test/file?x=1&y=2")
        self.assertEqual(decode_safelink_url("not-a-url"), "")

    def test_deep_param_decoder_uses_urlsafe_base64_and_html_entities(self) -> None:
        from engine.shortlink_rules import DeepParamDecoder

        target = "https://cdn.test/dl?a=1&b=2~3"
        # Pick a payload that contains URL-safe characters (- or _) when urlsafe_b64encoded
        b64 = base64.urlsafe_b64encode(b"https://cdn.test/dl?k=???&amp;m=1").decode().rstrip("=")
        self.assertTrue("-" in b64 or "_" in b64 or b64.isalnum())
        out = DeepParamDecoder.decode(f"https://short.test/go?u={b64}")
        self.assertEqual(out, "https://cdn.test/dl?k=???&m=1")
        out_ent = DeepParamDecoder.decode("https://short.test/go?url=https%3A%2F%2Fcdn.test%2Fdl%3Fa%3D1%26amp%3Bb%3D2")
        self.assertEqual(out_ent, "https://cdn.test/dl?a=1&b=2")


if __name__ == "__main__":
    unittest.main()
