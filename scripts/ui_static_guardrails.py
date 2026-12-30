"""Fast static UI & configuration guardrails preventing first-run regressions.

Catches classes of bugs that TypeScript and pure unit tests miss:
1. Undefined CSS custom properties in src/**/*.css (e.g., --surface-raised breaking Daylight Tour cards).
2. Corrupted Tauri capability schema keys.
3. Known broken/retired URLs (e.g., dead 404 docs links).
4. Backdrop blur that the Linux reset does not reach (#23).
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"

CSS_DEF_RE = re.compile(r"(--[a-zA-Z0-9_-]+)\s*:")
CSS_VAR_RE = re.compile(r"var\(\s*(--[a-zA-Z0-9_-]+)\s*(?:,|\))")
TS_SET_PROP_RE = re.compile(r"""["'](--[a-zA-Z0-9_-]+)["']""")

FORBIDDEN_STRINGS = [
    ("https://mossdownloader.com/docs/extension/", "Dead 404 extension setup guide URL"),
]


def check_css_tokens() -> list[str]:
    defined: set[str] = set()
    for css_file in SRC.rglob("*.css"):
        text = css_file.read_text(encoding="utf-8", errors="replace")
        defined.update(CSS_DEF_RE.findall(text))
    for ts_file in list(SRC.rglob("*.ts")) + list(SRC.rglob("*.tsx")):
        text = ts_file.read_text(encoding="utf-8", errors="replace")
        defined.update(TS_SET_PROP_RE.findall(text))

    errors: list[str] = []
    for css_file in sorted(SRC.rglob("*.css")):
        rel = css_file.relative_to(ROOT).as_posix()
        for lineno, line in enumerate(css_file.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            for match in CSS_VAR_RE.finditer(line):
                token = match.group(1)
                if token not in defined:
                    errors.append(f"{rel}:{lineno}: undefined CSS variable '{token}'")
    return errors


def check_linux_blur_reset(css: str | None = None) -> list[str]:
    """`*` does not match pseudo-elements, so the Linux reset must name each one."""
    if css is None:
        css = "\n".join(path.read_text(encoding="utf-8") for path in sorted(SRC.rglob("*.css")))
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.DOTALL)
    covered: dict[str, set[str]] = {"backdrop-filter": set(), "-webkit-backdrop-filter": set()}
    errors: list[str] = []
    for selectors, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css):
        names = {" ".join(name.split()) for name in selectors.split(",")}
        declared = re.findall(r"(?<![\w-])((?:-webkit-)?backdrop-filter)\s*:\s*([^;]+)", body)
        if "html.platform-linux *" in names and [prop for prop, _ in declared][-1:] != ["backdrop-filter"]:
            errors.append("html.platform-linux *: put 'backdrop-filter' last, or the build drops it")
        for prop, value in declared:
            if "!important" not in value:
                continue
            if value.split("!")[0].strip() == "none":
                covered[prop] |= names
            else:
                errors.append(f"{selectors.strip()}: '{prop}: {value.strip()}' can override the Linux blur reset")
    for prop, names in covered.items():
        for target in ("*", "*::before", "*::after", "*::backdrop"):
            if f"html.platform-linux {target}" not in names:
                errors.append(f"html.platform-linux {target}: missing '{prop}: none !important'")
    return errors


def check_capabilities() -> list[str]:
    cap_path = ROOT / "src-tauri" / "capabilities" / "default.json"
    data = json.loads(cap_path.read_text(encoding="utf-8"))
    errors: list[str] = []
    if "" in data:
        errors.append("src-tauri/capabilities/default.json: contains corrupted empty key '' (expected '$schema')")
    if "$schema" not in data:
        errors.append("src-tauri/capabilities/default.json: missing '$schema' key")
    return errors


def check_forbidden_urls() -> list[str]:
    errors: list[str] = []
    for path in list(SRC.rglob("*.ts")) + list(SRC.rglob("*.tsx")):
        text = path.read_text(encoding="utf-8", errors="replace")
        for needle, reason in FORBIDDEN_STRINGS:
            if needle in text:
                rel = path.relative_to(ROOT).as_posix()
                errors.append(f"{rel}: forbidden string '{needle}' ({reason})")
    return errors


def main() -> int:
    errors = []
    errors.extend(check_css_tokens())
    errors.extend(check_linux_blur_reset())
    errors.extend(check_capabilities())
    errors.extend(check_forbidden_urls())
    if errors:
        print(f"[UI_GUARDRAILS] FAILED with {len(errors)} violation(s):")
        for err in errors:
            print(f"  - {err}")
        return 1
    print("[UI_GUARDRAILS] Passed: all CSS custom properties defined, capabilities valid, zero dead links.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
