from __future__ import annotations

import unittest

from scripts.ui_static_guardrails import SRC, check_linux_blur_reset


class LinuxBlurResetTests(unittest.TestCase):
    def test_app_css_turns_blur_off_everywhere_on_linux(self) -> None:
        self.assertEqual(check_linux_blur_reset(), [])

    def test_reset_without_dialog_backdrop_is_reported(self) -> None:
        css = (SRC / "figma" / "index.css").read_text(encoding="utf-8")
        errors = check_linux_blur_reset(css.replace("html.platform-linux *::backdrop", "html.other"))
        self.assertEqual(len(errors), 2, errors)
        self.assertTrue(all("*::backdrop" in error for error in errors))

    def test_prefixed_property_last_is_reported(self) -> None:
        # The CSS minifier then keeps only the prefixed one, so dialogs still blur.
        css = (SRC / "figma" / "index.css").read_text(encoding="utf-8")
        standard, prefixed = "  backdrop-filter: none !important;", "  -webkit-backdrop-filter: none !important;"
        swapped = css.replace(f"{prefixed}\n{standard}", f"{standard}\n{prefixed}")
        self.assertNotEqual(swapped, css)
        self.assertEqual(len(check_linux_blur_reset(swapped)), 1)

    def test_important_blur_is_reported(self) -> None:
        css = (SRC / "figma" / "index.css").read_text(encoding="utf-8")
        errors = check_linux_blur_reset(css + ".x::backdrop { backdrop-filter: blur(6px) !important; }")
        self.assertEqual(len(errors), 1, errors)


if __name__ == "__main__":
    unittest.main()
