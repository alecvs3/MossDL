#!/usr/bin/env python3
"""Extracts the complete MossDL UI component inventory, exact CSS design tokens,
and live Playwright reference screenshots + computed CSS geometry of the current
Tauri/React app so the 0.6.0 GPUI redesign matches the real app's exact layout,
density, colors, typography, and component completeness.
"""

from __future__ import annotations

import json
import re
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = REPO_ROOT / "src"
OUT_REF_DIR = REPO_ROOT / "scratch" / "tauri_reference"
MIGRATION_DIR = REPO_ROOT / "rust_migration"

sys.path.insert(0, str(REPO_ROOT))


def extract_css_themes() -> dict[str, Any]:
    index_css = (SRC_DIR / "figma" / "index.css").read_text(encoding="utf-8")
    themes: dict[str, dict[str, str]] = {}

    # Extract :root and [data-theme="..."] blocks
    block_re = re.compile(
        r"(?P<sel>(?::root(?:\[data-theme=\"[^\"]+\"\])?|\[data-theme=\"[^\"]+\"\])(?:,\s*[^\n{]+)*)\s*\{(?P<body>[^}]*)\}",
        re.MULTILINE,
    )
    var_re = re.compile(r"(--[a-zA-Z0-9_-]+)\s*:\s*([^;]+);")
    for m in block_re.finditer(index_css):
        sel = m.group("sel").strip()
        body = m.group("body")
        vars_found = {k.strip(): v.strip() for k, v in var_re.findall(body)}
        if not vars_found:
            continue
        if sel == ":root":
            key = "midnight"
        else:
            tm = re.search(r'data-theme="([^"]+)"', sel)
            key = tm.group(1) if tm else sel
        themes.setdefault(key, {}).update(vars_found)

    return themes


def scan_components() -> list[dict[str, Any]]:
    files: list[dict[str, Any]] = []
    export_re = re.compile(
        r"export\s+(?:default\s+)?(?:function|const|class|interface|type)\s+([A-Za-z0-9_]+)"
    )
    for p in sorted(SRC_DIR.rglob("*")):
        if not p.is_file() or p.suffix not in {".tsx", ".ts"}:
            continue
        rel = p.relative_to(REPO_ROOT).as_posix()
        text = p.read_text(encoding="utf-8", errors="ignore")
        loc = len(text.splitlines())
        exports = export_re.findall(text)[:8]
        parts = p.relative_to(SRC_DIR).parts
        group = "/".join(parts[:-1]) if len(parts) > 1 else "(root)"
        files.append(
            {
                "path": rel,
                "name": p.name,
                "group": group,
                "ext": p.suffix,
                "loc": loc,
                "exports": exports,
            }
        )
    return files


def capture_live_tauri_reference() -> dict[str, Any]:
    from rust_migration.parity.drivers.tauri_web_driver import TauriWebDriver
    from rust_migration.parity.engine_harness import EngineHarness

    OUT_REF_DIR.mkdir(parents=True, exist_ok=True)
    harness = EngineHarness()
    # Seed realistic downloads across all states
    harness.seed_task(
        name="MossDL-0.6.0-preview-x64.iso",
        url="https://cdn.example.test/releases/MossDL-0.6.0-preview-x64.iso",
        state="downloading",
        size=1_250_000_000,
        completed_bytes=540_000_000,
        speed_bps=48_500_000,
    )
    harness.seed_task(
        name="Design-System-Assets.7z",
        url="https://files.example.test/Design-System-Assets.7z",
        state="paused",
        size=420_000_000,
        completed_bytes=168_000_000,
    )
    harness.seed_task(
        name="Mirror-Unavailable-Sample.bin",
        url="https://mirror.example.test/Mirror-Unavailable-Sample.bin",
        state="failed",
        size=80_000_000,
        completed_bytes=12_000_000,
        error="HTTP 503 Service Unavailable",
    )
    harness.seed_task(
        name="Release-Notes-v0.6.0.pdf",
        url="https://docs.example.test/Release-Notes-v0.6.0.pdf",
        state="completed",
        size=4_500_000,
        completed_bytes=4_500_000,
    )

    driver = TauriWebDriver(harness)
    shots: dict[str, str] = {}
    computed_metrics: dict[str, Any] = {}
    try:
        driver.start(fresh_profile=False)
        page = driver.page
        page.wait_for_timeout(600)

        # Measure real computed CSS geometry of shell chrome landmarks
        computed_metrics["shell_geometry"] = page.evaluate(
            """() => {
              const probe = (sel) => {
                const el = document.querySelector(sel);
                if (!el) return null;
                const r = el.getBoundingClientRect();
                const cs = getComputedStyle(el);
                return {
                  selector: sel,
                  x: Math.round(r.x), y: Math.round(r.y),
                  w: Math.round(r.width), h: Math.round(r.height),
                  bg: cs.backgroundColor, color: cs.color,
                  borderBottom: cs.borderBottomColor,
                  borderRight: cs.borderRightColor,
                  fontSize: cs.fontSize, fontFamily: cs.fontFamily,
                  fontWeight: cs.fontWeight, borderRadius: cs.borderRadius,
                  padding: cs.padding, gap: cs.gap,
                };
              };
              const rootCs = getComputedStyle(document.documentElement);
              return {
                theme: document.documentElement.getAttribute('data-theme') || 'midnight',
                appBg: rootCs.getPropertyValue('--app-bg').trim(),
                accent: rootCs.getPropertyValue('--accent').trim(),
                fontUi: rootCs.getPropertyValue('--font-ui').trim(),
                titlebar: probe('.titlebar, .figma-titlebar, [data-testid="titlebar"], header'),
                menubar: probe('.menubar, .figma-menubar, [role="menubar"]'),
                toolbar: probe('.global-toolbar, .figma-toolbar, [role="toolbar"]'),
                sidebar: probe('.sidebar, .figma-sidebar, nav, aside'),
                statusbar: probe('.status-bar, .figma-statusbar, footer'),
                firstRow: probe('[data-task-id], .dl-row, .task-row, tbody tr'),
                navButton: probe('nav button, aside button'),
                toolbarButton: probe('[role="toolbar"] button, .global-toolbar button'),
              };
            }"""
        )

        def snap(name: str) -> None:
            p = OUT_REF_DIR / f"{name}.png"
            page.screenshot(path=str(p))
            shots[name] = str(p)

        snap("01_current_downloads_midnight")

        # Click Add URL modal
        try:
            driver.click_toolbar("add-url")
            page.wait_for_timeout(300)
            snap("02_current_add_url_modal")
            page.keyboard.press("Escape")
            page.wait_for_timeout(200)
        except Exception as exc:
            computed_metrics["add_url_err"] = str(exc)

        # Navigate across major pages
        for page_id, shot_name in [
            ("explore", "03_current_explore"),
            ("captchas", "04_current_captchas"),
            ("routes", "05_current_connections"),
            ("history", "06_current_history"),
            ("settings", "07_current_settings_general"),
        ]:
            try:
                driver.navigate(page_id)
                page.wait_for_timeout(350)
                snap(shot_name)
            except Exception as exc:
                computed_metrics[f"nav_{page_id}_err"] = str(exc)

        # Switch to Daylight theme on Downloads for light reference
        try:
            page.evaluate("""() => document.documentElement.setAttribute('data-theme', 'daylight')""")
            driver.navigate("downloads")
            page.wait_for_timeout(350)
            snap("08_current_downloads_daylight")
        except Exception as exc:
            computed_metrics["daylight_err"] = str(exc)
    finally:
        driver.stop()
        try:
            harness.close()
        except Exception:
            pass

    return {"screenshots": shots, "computed_metrics": computed_metrics}


def write_component_checklist(components: list[dict[str, Any]]) -> Path:
    def assign_slice(path: str, group: str) -> tuple[str, str]:
        p = path.lower()
        if (
            group in ("(root)", "types", "lib", "state", "i18n")
            or "settingsschema" in p
            or "themes.ts" in p
            or "commands.ts" in p
            or "model" in p
        ):
            return ("Slice 0 — Shared State, Contracts, Theme Tokens & Utilities", "mossdl-ui-model / mossdl-ui/src/theme.rs")
        if any(
            k in p
            for k in (
                "titlebar",
                "menubar",
                "toolbar",
                "sidebar",
                "statusbar",
                "activetransfer",
                "layout",
                "shell",
                "figma/app",
                "figma/ui",
            )
        ):
            return ("Slice 1 — Core Desktop Shell Chrome & Primitives", "mossdl-ui/src/{shell_view,theme}.rs")
        if "downloads" in group or ("download" in p and "modal" not in p and "history" not in p):
            return ("Slice 2 — Downloads Queue, Bucket Cards, Packages & Details Sheet", "mossdl-ui/src/downloads_view.rs")
        if any(
            k in p
            for k in (
                "modal",
                "dialog",
                "wizard",
                "tour",
                "toast",
                "shortcut",
                "about",
                "contextmenu",
                "addurl",
                "adddownload",
                "archive",
            )
        ):
            return ("Slice 3 — Modals, Dialogs, Context Menus, Setup Wizard & Tour", "mossdl-ui/src/modals_view.rs")
        if "settings" in group or "settings" in p:
            return ("Slice 4 — Settings (All 10 Sections + Search + Accounts + Plugins)", "mossdl-ui/src/settings_view.rs")
        if "routes" in group or "connections" in p or "proxy" in p or "vpn" in p:
            return ("Slice 5A — Connections, VPN Providers (15+), Proxies & Route Settings", "mossdl-ui/src/pages_view.rs -> routes/")
        if "history" in group or "history" in p:
            return ("Slice 5B — Download History & Expandable Activity Log", "mossdl-ui/src/pages_view.rs -> history/")
        if "captchas" in group or "captcha" in p:
            return ("Slice 5C — Captchas Queue, History, Shortlinks & Solvers", "mossdl-ui/src/pages_view.rs -> captchas/")
        if "explore" in group or "explore" in p or "linkgrabber" in p:
            return ("Slice 6 — Explore, LinkGrabber Tree, Filters Rail & Page Window", "mossdl-ui/src/explore_view.rs")
        return ("Slice 7 — Miscellaneous / Support Modules", "mossdl-ui / mossdl-platform-shell")

    def status_box(path: str) -> str:
        p = path.lower()
        if any(k in p for k in ("rangeselection.ts", "settingsschema.ts", "engineevents.ts", "commands.ts", "filekinds.ts")):
            return "[x]"
        if any(k in p for k in ("themes.ts", "globaltoolbar", "sidebar", "menubar", "downloads", "settings", "history", "connections", "captchas")):
            return "[~]"
        return "[ ]"

    buckets: dict[str, list[tuple[dict[str, Any], str]]] = defaultdict(list)
    for c in components:
        sl, target = assign_slice(c["path"], c["group"])
        buckets[sl].append((c, target))

    total_loc = sum(c["loc"] for c in components)
    lines = [
        "# MossDL 0.6.0 — Exhaustive UI Component & Feature Serialization Checklist",
        "",
        f"> **Auto-generated from `src/` (`{len(components)}` `.ts`/`.tsx` files, `{total_loc:,}` LOC)** via `python scripts/extract_ui_spec.py`.",
        "> Legend: `[x]` Ported with verified parity · `[~]` Functional GPUI version exists, needs visual/feature parity with `DESIGN_SYSTEM_SPEC.md` · `[ ]` Not yet ported.",
        "",
        "## Summary by Work-Serialization Slice",
        "",
        "| Slice | Source Files | Total LOC | Target Rust Location |",
        "|---|---:|---:|---|",
    ]
    for sl in sorted(buckets.keys()):
        items = buckets[sl]
        sl_loc = sum(c["loc"] for c, _ in items)
        target = items[0][1]
        lines.append(f"| **{sl}** | {len(items)} | {sl_loc:,} | `{target}` |")

    lines.append("")
    for sl in sorted(buckets.keys()):
        items = buckets[sl]
        lines.append(f"## {sl}")
        lines.append("")
        lines.append("| Status | React / TS Source | LOC | Key Exports | Target |")
        lines.append("|---|---|---:|---|---|")
        for c, target in sorted(items, key=lambda x: x[0]["path"]):
            box = status_box(c["path"])
            ex = ", ".join(c["exports"][:4]) if c["exports"] else "—"
            lines.append(f"| `{box}` | `{c['path']}` | {c['loc']} | `{ex}` | `{target}` |")
        lines.append("")

    out_path = MIGRATION_DIR / "UI_COMPONENT_CHECKLIST.md"
    out_path.write_text("\n".join(lines), encoding="utf-8")
    return out_path


def main() -> int:
    themes = extract_css_themes()
    components = scan_components()
    checklist_path = write_component_checklist(components)

    if "--checklist-only" in sys.argv:
        print(f"Wrote {checklist_path} ({len(components)} files, {sum(c['loc'] for c in components):,} LOC)")
        return 0

    ref_data = capture_live_tauri_reference()

    # Save machine-readable design_tokens.json
    tokens_payload = {
        "source_files": ["src/figma/index.css", "src/figma/themes.ts"],
        "themes": themes,
        "computed_geometry": ref_data["computed_metrics"],
    }
    (MIGRATION_DIR / "design_tokens.json").write_text(
        json.dumps(tokens_payload, indent=2), encoding="utf-8"
    )

    # Save component inventory summary JSON for inspection
    summary = {
        "total_ts_tsx_files": len(components),
        "total_loc": sum(c["loc"] for c in components),
        "themes_extracted": sorted(themes.keys()),
        "checklist": str(checklist_path),
        "screenshots": ref_data["screenshots"],
        "shell_geometry": ref_data["computed_metrics"].get("shell_geometry"),
    }
    (OUT_REF_DIR / "extract_summary.json").write_text(
        json.dumps({"summary": summary, "components": components}, indent=2),
        encoding="utf-8",
    )
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
