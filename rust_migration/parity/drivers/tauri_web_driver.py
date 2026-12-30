"""Playwright-based semantic UI driver for the current Tauri/React frontend.

Serves `dist/` over loopback and bridges `window.__TAURI_INTERNALS__.invoke`
directly to a live `EngineHarness` (real SQLite v8 `EngineService`).
"""
from __future__ import annotations

import http.server
import re
import socketserver
import threading
from pathlib import Path
from typing import Any

from rust_migration.parity.engine_harness import EngineHarness
from rust_migration.parity.guardrails import contrast_ratio
from rust_migration.parity.protocol import (
    CanonicalAppState,
    CanonicalTaskRow,
    GuardrailViolation,
    UiDriver,
)

ROOT = Path(__file__).resolve().parents[3]


def _start_static_server(dist_dir: Path) -> tuple[socketserver.TCPServer, int]:
    class QuietHandler(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, directory=str(dist_dir), **kwargs)

        def log_message(self, format: str, *args: Any) -> None:
            return

    server = socketserver.TCPServer(("127.0.0.1", 0), QuietHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, port


class TauriWebDriver(UiDriver):
    name = "tauri-web"

    def __init__(self, harness: EngineHarness, *, dist_dir: Path | None = None) -> None:
        self.harness = harness
        self.dist_dir = dist_dir or (ROOT / "dist")
        self._server: socketserver.TCPServer | None = None
        self._port: int = 0
        self._pw: Any = None
        self._browser: Any = None
        self._context: Any = None
        self.page: Any = None
        self.console_errors: list[str] = []
        self.page_errors: list[str] = []

    def start(self, *, fresh_profile: bool = True) -> None:
        if not (self.dist_dir / "index.html").is_file():
            raise RuntimeError(f"dist/index.html missing at {self.dist_dir}; run `npm run build` first.")
        if not fresh_profile:
            self.harness.complete_onboarding()

        from playwright.sync_api import sync_playwright

        self._server, self._port = _start_static_server(self.dist_dir)
        self._pw = sync_playwright().start()
        self._browser = self._pw.chromium.launch(headless=True)
        self._context = self._browser.new_context(viewport={"width": 1280, "height": 820})
        self.page = self._context.new_page()
        self.page.set_default_timeout(5000)
        self.page.on("console", lambda msg: self.console_errors.append(msg.text) if msg.type == "error" else None)
        self.page.on("pageerror", lambda exc: self.page_errors.append(str(exc)))
        self.page.expose_function("__mossdl_bridge_invoke", self.harness.handle_tauri_invoke)
        self.page.add_init_script(
            """
            window.__TAURI_INTERNALS__ = {
              invoke: async (cmd, args) => {
                if (cmd.startsWith('plugin:event|') || cmd.startsWith('plugin:window|')) {
                  return cmd.endsWith('is_maximized') ? false : 0;
                }
                const res = await window.__mossdl_bridge_invoke(cmd, args || {});
                if (!res || !res.ok) throw new Error((res && res.error) || 'IPC error');
                return res.result;
              },
              transformCallback: () => 0,
              unregisterCallback: () => {},
              convertFileSrc: (p) => p,
              metadata: {
                currentWindow: { label: 'main' },
                currentWebview: { label: 'main', windowLabel: 'main' }
              }
            };
            window.__TAURI_EVENT_PLUGIN_INTERNALS__ = { unregisterListener: () => {} };
            """
        )
        self.page.goto(f"http://127.0.0.1:{self._port}/", wait_until="networkidle")
        self.page.wait_for_timeout(350)

    def stop(self) -> None:
        try:
            if self._browser:
                self._browser.close()
        finally:
            if self._pw:
                self._pw.stop()
            if self._server:
                self._server.shutdown()
                self._server.server_close()

    def wait_ms(self, ms: int) -> None:
        self.page.wait_for_timeout(ms)

    def force_refresh(self) -> None:
        # Trigger focus refresh and wait cleanly for the next ui_snapshot poll to settle
        self.page.evaluate("() => window.dispatchEvent(new Event('focus'))")
        if self.harness.db_tasks():
            try:
                self.page.locator(".dl-row:visible, .dl-row-small:visible, .pkg-row:visible").first.wait_for(
                    state="visible", timeout=3500
                )
            except Exception:
                pass
        self.page.wait_for_timeout(450)

    def project_state(self) -> CanonicalAppState:
        raw = self.page.evaluate(
            """() => {
              const activeNav = document.querySelector('aside.app-sidebar button.nav-item.active');
              const activePage = activeNav?.getAttribute('data-tour')?.replace(/^nav-/, '') || 'downloads';
              const theme = document.documentElement.dataset.theme || 'dark';
              const modals = Array.from(document.querySelectorAll('[aria-modal="true"], dialog[open]'))
                .filter(el => el.offsetParent !== null || getComputedStyle(el).display !== 'none')
                .map(el => el.getAttribute('aria-label') || el.className || el.tagName.toLowerCase());
              const toolbar = {};
              for (const btn of document.querySelectorAll('.dl-toolbar button.dl-toolbar-btn')) {
                const cls = Array.from(btn.classList).find(c => c.startsWith('btn-')) || 'unknown';
                toolbar[cls.replace(/^btn-/, '')] = !btn.disabled;
              }
              const badges = {};
              for (const nav of document.querySelectorAll('aside.app-sidebar button.nav-item')) {
                const id = nav.getAttribute('data-tour')?.replace(/^nav-/, '') || '';
                const b = nav.querySelector('span.rounded-full');
                if (id && b && b.textContent) badges[id] = parseInt(b.textContent.trim(), 10) || 0;
              }
              const rows = [];
              for (const row of document.querySelectorAll('.dl-row, .dl-row-small, .pkg-row')) {
                if (row.closest('.hist-card') || row.offsetParent === null) continue;
                const text = (row.textContent || '').trim().replace(/\\s+/g, ' ');
                if (!text) continue;
                const selected = row.getAttribute('aria-selected') === 'true' || row.classList.contains('selected');
                const expanded = row.getAttribute('aria-expanded') === 'true' || !!row.querySelector('[aria-expanded="true"]');
                const isPkg = row.classList.contains('pkg-row') || !!row.querySelector('.pkg-chevron, [aria-expanded]');
                const titleEl = row.querySelector('p[title]') || row.querySelector('span.truncate[title]');
                const name = (titleEl?.getAttribute('title') || text.slice(0, 80)).trim();
                rows.push({ name, status: '', selected, is_package: isPkg, expanded, progress_text: '' });
              }
              const historyCount = document.querySelectorAll('.hist-card').length;
              const activeEl = document.activeElement;
              const searchFocused = activeEl?.getAttribute('data-search-input') === 'true'
                || (activeEl?.tagName === 'INPUT' && (activeEl.getAttribute('type') === 'search' || (activeEl.getAttribute('placeholder') || '').toLowerCase().includes('search') || (activeEl.getAttribute('placeholder') || '').toLowerCase().includes('filter')));
              const zoomRaw = document.documentElement.style.zoom || getComputedStyle(document.documentElement).zoom || '1';
              const zoomPct = Math.round((parseFloat(zoomRaw) || 1) * 100);
              const toasts = Array.from(document.querySelectorAll('[role="status"], .toast-item')).map(e => (e.textContent || '').trim()).filter(Boolean);
              return {
                active_page: activePage,
                theme,
                open_modals: modals,
                toolbar_buttons: toolbar,
                sidebar_badges: badges,
                visible_rows: rows,
                selected_row_count: rows.filter(r => r.selected).length,
                history_row_count: historyCount,
                search_focused: Boolean(searchFocused),
                active_element_role: activeEl?.getAttribute('role') || activeEl?.tagName?.toLowerCase() || '',
                zoom_percent: zoomPct,
                wizard_visible: !!document.querySelector('dialog.setup-wizard[open], dialog.setup-wizard'),
                tour_visible: !!document.querySelector('.tour-card'),
                details_sheet_open: !!document.querySelector('.dl-sheet.dl-sheet-open'),
                context_menu_open: !!document.querySelector('[role="menu"].action-menu, .action-menu, .ctx-menu'),
                toasts,
              };
            }"""
        )
        rows = [CanonicalTaskRow(**r) for r in raw.pop("visible_rows", [])]
        return CanonicalAppState(visible_rows=rows, **raw)

    def navigate(self, page_id: str) -> None:
        btn = self.page.locator(f"aside.app-sidebar button[data-tour='nav-{page_id}']")
        btn.wait_for(state="visible", timeout=5000)
        btn.click()
        self.page.wait_for_timeout(300)

    def click_toolbar(self, variant: str) -> None:
        btn = self.page.locator(f".dl-toolbar button.btn-{variant}")
        btn.wait_for(state="visible", timeout=5000)
        btn.click()
        self.page.wait_for_timeout(200)

    def open_menu(self, menu_label: str) -> None:
        btn = self.page.locator("div[role='menubar'] button.menu-trigger").filter(
            has_text=re.compile(f"^{re.escape(menu_label)}$", re.I)
        )
        btn.first.click()
        self.page.wait_for_timeout(120)

    def click_menu_item(self, item_label_regex: str) -> None:
        item = self.page.locator("div[role='menu'] button[role='menuitem']").filter(
            has_text=re.compile(item_label_regex, re.I)
        )
        item.first.click()
        self.page.wait_for_timeout(150)

    def press_key(self, key: str) -> None:
        self.page.keyboard.press(key)
        self.page.wait_for_timeout(150)

    def set_viewport(self, width: int, height: int) -> None:
        self.page.set_viewport_size({"width": width, "height": height})
        self.page.wait_for_timeout(200)

    def click_button_text(self, text_regex: str, *, within_modal: bool = False) -> None:
        scope = self.page.locator("[aria-modal='true']:visible, dialog[open]:visible") if within_modal else self.page
        btn = scope.locator("button:visible").filter(has_text=re.compile(text_regex, re.I))
        btn.first.click()
        self.page.wait_for_timeout(180)

    def fill_search(self, text: str) -> None:
        inp = self.page.locator(
            "input[data-search-input='true']:visible, input[type='search']:visible, input[placeholder*='Filter' i]:visible, input[placeholder*='Search' i]:visible"
        ).first
        inp.wait_for(state="visible", timeout=5000)
        inp.fill(text)
        self.page.wait_for_timeout(180)

    def _row_locator(self, name_substr: str) -> Any:
        return self.page.locator(".dl-row:visible, .dl-row-small:visible, .pkg-row:visible, [role='row']:visible").filter(has_text=name_substr).first

    def click_download_row(
        self,
        name_substr: str,
        *,
        ctrl: bool = False,
        shift: bool = False,
        right_click: bool = False,
    ) -> None:
        row = self._row_locator(name_substr)
        row.wait_for(state="visible", timeout=5000)
        mods = []
        if ctrl:
            mods.append("Control")
        if shift:
            mods.append("Shift")
        if right_click:
            row.click(button="right", modifiers=mods)
        else:
            row.click(modifiers=mods)
        self.page.wait_for_timeout(150)

    def toggle_package_row(self, name_substr: str) -> None:
        row = self._row_locator(name_substr)
        row.wait_for(state="visible", timeout=5000)
        toggle_btn = row.locator("button[aria-expanded]").first
        if toggle_btn.count() > 0:
            toggle_btn.click()
        else:
            row.click()
        self.page.wait_for_timeout(180)

    def is_package_expanded(self, name_substr: str) -> bool:
        row = self._row_locator(name_substr)
        if row.count() == 0:
            return False
        if row.get_attribute("aria-expanded") == "true":
            return True
        btn = row.locator("button[aria-expanded]").first
        return btn.count() > 0 and btn.get_attribute("aria-expanded") == "true"

    def click_sort_column(self, col_label_regex: str) -> None:
        hdr = self.page.locator("[role='columnheader']:visible, .col-header button:visible, .col-hdr-cell:visible").filter(
            has_text=re.compile(col_label_regex, re.I)
        )
        if hdr.count() > 0:
            hdr.first.click()
            self.page.wait_for_timeout(150)

    def open_settings_tab(self, tab_label_regex: str) -> None:
        # Scope strictly inside main content so sidebar nav buttons are never clicked!
        btn = self.page.locator("main button:visible").filter(has_text=re.compile(tab_label_regex, re.I))
        btn.first.click()
        self.page.wait_for_timeout(180)

    def open_subtab(self, tab_label_regex: str) -> None:
        btn = self.page.locator("[role='tab']:visible, .page-tabs button:visible").filter(
            has_text=re.compile(tab_label_regex, re.I)
        )
        btn.first.click()
        self.page.wait_for_timeout(180)

    def submit_add_url(self, url: str) -> None:
        modal = self.page.locator("[aria-modal='true']:visible").first
        modal.wait_for(state="visible", timeout=5000)
        textarea = modal.locator("textarea:visible, input[type='text']:visible, input[type='url']:visible").first
        textarea.fill(url)
        self.page.wait_for_timeout(450)
        add_btn = modal.locator("button:visible").filter(has_text=re.compile(r"^(Add|Download|Start|Save)", re.I)).last
        add_btn.click()
        self.page.wait_for_timeout(350)

    def check_layout_and_accessibility(self) -> list[GuardrailViolation]:
        info = self.page.evaluate(
            """() => {
              const docOverflow = document.documentElement.scrollWidth - document.documentElement.clientWidth;
              const zeroButtons = [];
              for (const b of document.querySelectorAll('button')) {
                const st = getComputedStyle(b);
                if (st.display === 'none' || st.visibility === 'hidden' || b.closest('[hidden]')) continue;
                const r = b.getBoundingClientRect();
                if (r.width === 0 && r.height === 0 && b.offsetParent !== null) {
                  zeroButtons.push((b.textContent || b.getAttribute('aria-label') || b.title || b.className).trim().slice(0, 40));
                }
              }
              const badModals = [];
              for (const d of document.querySelectorAll('dialog[open]')) {
                if (d.getAttribute('aria-modal') !== 'true') badModals.push(d.className || 'dialog');
              }
              return { docOverflow, zeroButtons: zeroButtons.slice(0, 10), badModals };
            }"""
        )
        violations: list[GuardrailViolation] = []
        if info["docOverflow"] > 2:
            violations.append(
                GuardrailViolation(
                    code="HORIZONTAL_OVERFLOW",
                    severity="error",
                    message=f"Horizontal document overflow detected: {info['docOverflow']}px",
                    details=info,
                )
            )
        if info["zeroButtons"]:
            violations.append(
                GuardrailViolation(
                    code="ZERO_SIZE_INTERACTIVE_BUTTON",
                    severity="warning",
                    message=f"Visible button(s) rendered with 0x0 hit target: {info['zeroButtons']}",
                    details=info,
                )
            )
        if info["badModals"]:
            violations.append(
                GuardrailViolation(
                    code="MODAL_MISSING_ARIA_MODAL",
                    severity="error",
                    message=f"Open <dialog> missing aria-modal='true': {info['badModals']}",
                    details=info,
                )
            )
        return violations

    def measure_contrast(self, surface_selector: str, text_selector: str) -> tuple[float, dict[str, Any]]:
        colors = self.page.evaluate(
            """([surfSel, txtSel]) => {
              const surf = document.querySelector(surfSel);
              if (!surf) return { found: false };
              const txt = surf.querySelector(txtSel) || surf;
              return {
                found: true,
                bg: getComputedStyle(surf).backgroundColor,
                fg: getComputedStyle(txt).color,
                theme: document.documentElement.dataset.theme || 'unknown',
              };
            }""",
            [surface_selector, text_selector],
        )
        if not colors.get("found"):
            return 0.0, colors
        return contrast_ratio(colors["fg"], colors["bg"]), colors

    def collect_runtime_errors(self) -> list[GuardrailViolation]:
        out: list[GuardrailViolation] = []
        expected = self.harness._expected_error_substrings
        for e in self.console_errors:
            if expected and any(sub in e for sub in expected):
                continue
            if expected and (e.strip().startswith("Params:") or e.strip().startswith("Stack:")):
                continue
            out.append(GuardrailViolation(code="CONSOLE_ERROR", severity="error", message=e))
        for e in self.page_errors:
            if expected and any(sub in e for sub in expected):
                continue
            out.append(GuardrailViolation(code="PAGE_ERROR", severity="error", message=e))
        for e in self.harness.unexpected_rpc_errors:
            out.append(GuardrailViolation(code="UNEXPECTED_RPC_ERROR", severity="error", message=e))
        return out

    def save_screenshot(self, path: str) -> None:
        if self.page:
            self.page.screenshot(path=path, full_page=False)
