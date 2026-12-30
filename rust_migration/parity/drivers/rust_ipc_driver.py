"""JSON-RPC `UiTestBridge` driver for the future Native Rust UI (GPUI / egui / Blitz).

When building the new Rust UI binary, expose a `--test-bridge` mode that speaks
newline-delimited JSON-RPC 2.0 over stdin/stdout (backed by `TestAppContext` in
GPUI or `egui_kittest` + AccessKit in egui). Once wired, the ENTIRE parity suite
(`s01`–`s08` + `--compare-golden`) runs verbatim against the Rust UI!

Required 14 JSON-RPC methods on the Rust UI `--test-bridge`:
  1. `project_state`      -> CanonicalAppState JSON
  2. `navigate`           -> { page_id }
  3. `click_toolbar`      -> { variant }
  4. `open_menu`          -> { menu_label }
  5. `click_menu_item`    -> { item_label_regex }
  6. `press_key`          -> { key }
  7. `set_viewport`       -> { width, height }
  8. `click_button_text`  -> { text_regex, within_modal }
  9. `fill_search`        -> { text }
 10. `click_download_row` -> { name_substr, ctrl, shift, right_click }
 11. `toggle_package_row` -> { name_substr }
 12. `submit_add_url`     -> { url }
 13. `check_layout`       -> list[GuardrailViolation]
 14. `save_screenshot`    -> { path }
"""
from __future__ import annotations

import json
import shlex
import subprocess
import time
from typing import Any

from rust_migration.parity.engine_harness import EngineHarness
from rust_migration.parity.protocol import (
    CanonicalAppState,
    CanonicalTaskRow,
    GuardrailViolation,
    UiDriver,
)


class RustIpcDriver(UiDriver):
    name = "rust-ipc"

    def __init__(self, harness: EngineHarness, *, rust_cmd: str) -> None:
        self.harness = harness
        self.rust_cmd = rust_cmd
        self._proc: subprocess.Popen[str] | None = None
        self._req_id = 0
        self._runtime_errors: list[str] = []

    def start(self, *, fresh_profile: bool = True) -> None:
        if not fresh_profile:
            self.harness.complete_onboarding()
        argv = shlex.split(self.rust_cmd) + ["--data-dir", str(self.harness.tmpdir)]
        self._proc = subprocess.Popen(
            argv,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            bufsize=1,
        )

    def stop(self) -> None:
        if self._proc:
            try:
                self._call("shutdown", {})
            except Exception:
                pass
            self._proc.terminate()
            self._proc.wait(timeout=5)
            self._proc = None

    def _call(self, method: str, params: dict[str, Any]) -> Any:
        if not self._proc or not self._proc.stdin or not self._proc.stdout:
            raise RuntimeError("RustIpcDriver not started")
        self._req_id += 1
        req = {"jsonrpc": "2.0", "id": self._req_id, "method": method, "params": params}
        self._proc.stdin.write(json.dumps(req) + "\n")
        self._proc.stdin.flush()
        line = self._proc.stdout.readline()
        if not line:
            stderr = self._proc.stderr.read() if self._proc.stderr else ""
            raise RuntimeError(f"Rust UI bridge exited unexpectedly on {method}: {stderr}")
        resp = json.loads(line)
        if "error" in resp and resp["error"]:
            msg = str(resp["error"])
            self._runtime_errors.append(f"rust_bridge({method}): {msg}")
            raise RuntimeError(msg)
        return resp.get("result")

    def wait_ms(self, ms: int) -> None:
        time.sleep(ms / 1000.0)

    def force_refresh(self) -> None:
        self._call("force_refresh", {})

    def project_state(self) -> CanonicalAppState:
        raw = self._call("project_state", {})
        rows = [CanonicalTaskRow(**r) for r in raw.pop("visible_rows", [])]
        return CanonicalAppState(visible_rows=rows, **raw)

    def navigate(self, page_id: str) -> None:
        self._call("navigate", {"page_id": page_id})

    def click_toolbar(self, variant: str) -> None:
        self._call("click_toolbar", {"variant": variant})

    def open_menu(self, menu_label: str) -> None:
        self._call("open_menu", {"menu_label": menu_label})

    def click_menu_item(self, item_label_regex: str) -> None:
        self._call("click_menu_item", {"item_label_regex": item_label_regex})

    def press_key(self, key: str) -> None:
        self._call("press_key", {"key": key})

    def set_viewport(self, width: int, height: int) -> None:
        self._call("set_viewport", {"width": width, "height": height})

    def click_button_text(self, text_regex: str, *, within_modal: bool = False) -> None:
        self._call("click_button_text", {"text_regex": text_regex, "within_modal": within_modal})

    def fill_search(self, text: str) -> None:
        self._call("fill_search", {"text": text})

    def click_download_row(
        self,
        name_substr: str,
        *,
        ctrl: bool = False,
        shift: bool = False,
        right_click: bool = False,
    ) -> None:
        self._call(
            "click_download_row",
            {"name_substr": name_substr, "ctrl": ctrl, "shift": shift, "right_click": right_click},
        )

    def toggle_package_row(self, name_substr: str) -> None:
        self._call("toggle_package_row", {"name_substr": name_substr})

    def is_package_expanded(self, name_substr: str) -> bool:
        return bool(self._call("is_package_expanded", {"name_substr": name_substr}))

    def click_sort_column(self, col_label_regex: str) -> None:
        self._call("click_sort_column", {"col_label_regex": col_label_regex})

    def open_settings_tab(self, tab_label_regex: str) -> None:
        self._call("open_settings_tab", {"tab_label_regex": tab_label_regex})

    def open_subtab(self, tab_label_regex: str) -> None:
        self._call("open_subtab", {"tab_label_regex": tab_label_regex})

    def submit_add_url(self, url: str) -> None:
        self._call("submit_add_url", {"url": url})

    def check_layout_and_accessibility(self) -> list[GuardrailViolation]:
        raw = self._call("check_layout", {}) or []
        return [GuardrailViolation(**item) for item in raw]

    def measure_contrast(self, surface_selector: str, text_selector: str) -> tuple[float, dict[str, Any]]:
        res = self._call("measure_contrast", {"surface": surface_selector, "text": text_selector})
        return float(res.get("ratio", 0.0)), res

    def collect_runtime_errors(self) -> list[GuardrailViolation]:
        out = [GuardrailViolation(code="RUST_BRIDGE_ERROR", severity="error", message=e) for e in self._runtime_errors]
        for e in self.harness.unexpected_rpc_errors:
            out.append(GuardrailViolation(code="UNEXPECTED_RPC_ERROR", severity="error", message=e))
        return out

    def save_screenshot(self, path: str) -> None:
        self._call("save_screenshot", {"path": path})
