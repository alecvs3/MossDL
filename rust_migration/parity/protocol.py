"""Toolkit-agnostic UI Driver protocol, canonical state models, and diff helpers.

Every scenario in `scenarios/` talks strictly to `UiDriver` using semantic user
intent (never raw CSS selectors or React internals). Implementing `UiDriver`
for a future GPUI / egui / Blitz binary lets the entire parity suite verify
1-to-1 behavioral parity without changing a single test scenario.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass
class RpcCallRecord:
    """One normalized IPC/RPC call emitted by the UI."""
    seq: int
    cmd: str
    method: str
    params: dict[str, Any]
    ok: bool
    error: str | None = None
    elapsed_ms: float = 0.0

    def signature(self) -> dict[str, Any]:
        return {"cmd": self.cmd, "method": self.method, "ok": self.ok}


@dataclass
class CanonicalTaskRow:
    """Toolkit-independent representation of a visible row in Downloads."""
    name: str
    status: str = ""
    selected: bool = False
    is_package: bool = False
    expanded: bool = False
    progress_text: str = ""


@dataclass
class CanonicalAppState:
    """Toolkit-agnostic projection of visible UI state for differential parity."""
    active_page: str
    theme: str
    open_modals: list[str] = field(default_factory=list)
    toolbar_buttons: dict[str, bool] = field(default_factory=dict)  # variant -> enabled
    sidebar_badges: dict[str, int] = field(default_factory=dict)  # page_id -> badge count
    visible_rows: list[CanonicalTaskRow] = field(default_factory=list)
    selected_row_count: int = 0
    history_row_count: int = 0
    search_focused: bool = False
    active_element_role: str = ""
    zoom_percent: int = 100
    wizard_visible: bool = False
    tour_visible: bool = False
    details_sheet_open: bool = False
    context_menu_open: bool = False
    toasts: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class GuardrailViolation:
    code: str
    severity: str  # "error" | "warning"
    message: str
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class ScenarioResult:
    scenario_id: str
    title: str
    passed: bool
    duration_ms: float
    steps: list[str] = field(default_factory=list)
    violations: list[GuardrailViolation] = field(default_factory=list)
    rpc_count: int = 0
    error: str | None = None
    golden_diffs: list[str] = field(default_factory=list)
    artifact_dir: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "scenario_id": self.scenario_id,
            "title": self.title,
            "passed": self.passed,
            "duration_ms": round(self.duration_ms, 1),
            "steps": self.steps,
            "violations": [v.to_dict() for v in self.violations],
            "rpc_count": self.rpc_count,
            "error": self.error,
            "golden_diffs": self.golden_diffs,
            "artifact_dir": self.artifact_dir,
        }


def _normalize_for_diff(state: dict[str, Any]) -> dict[str, Any]:
    """Strip DOM-specific implementation details so Tauri/React and Rust UIs compare purely on semantics."""
    out = dict(state)
    # Compare modal stack depth (DOM class names vs Rust semantic modal names differ)
    if isinstance(out.get("open_modals"), list):
        out["open_modals"] = [f"modal[{i}]" for i in range(len(out["open_modals"]))]
    # Compare history row count only when actively viewing the History page
    if out.get("active_page") != "history":
        out["history_row_count"] = 0
    # Strip volatile progress_text inside visible_rows
    if isinstance(out.get("visible_rows"), list):
        out["visible_rows"] = [
            {k: v for k, v in r.items() if k != "progress_text"} if isinstance(r, dict) else r
            for r in out["visible_rows"]
        ]
    return out


def diff_canonical_states(expected: dict[str, Any], actual: dict[str, Any], prefix: str = "") -> list[str]:
    """Structural diff between two canonical UI state snapshots (ignores timing/DOM jitter)."""
    if not prefix:
        expected = _normalize_for_diff(expected)
        actual = _normalize_for_diff(actual)
    diffs: list[str] = []
    ignore_keys = {"toasts", "progress_text", "active_element_role"}
    all_keys = sorted(set(expected.keys()) | set(actual.keys()))
    for k in all_keys:
        if k in ignore_keys:
            continue
        path = f"{prefix}.{k}" if prefix else k
        if k not in expected:
            diffs.append(f"+ unexpected key {path}={actual[k]!r}")
            continue
        if k not in actual:
            diffs.append(f"- missing key {path} (expected {expected[k]!r})")
            continue
        ev, av = expected[k], actual[k]
        if isinstance(ev, dict) and isinstance(av, dict):
            diffs.extend(diff_canonical_states(ev, av, path))
        elif ev != av:
            diffs.append(f"~ {path}: expected {ev!r}, got {av!r}")
    return diffs


def diff_rpc_contracts(expected: list[dict[str, Any]], actual: list[dict[str, Any]]) -> list[str]:
    """Compare high-level RPC wire contracts (ignoring background poll/timer frequency)."""
    poll_methods = {
        "ui_snapshot",
        "list_events",
        "ack_event",
        "log_event",
        "logs_query",
        "capture_review_list",
        "list_collection_plans",
        "update_check",
        "favicons_get",
        "set_taskbar_progress",
        "set_keep_awake",
        "tray_set_labels",
    }
    exp_sig = [r for r in expected if r.get("method") not in poll_methods]
    act_sig = [r for r in actual if r.get("method") not in poll_methods]
    diffs: list[str] = []
    if len(exp_sig) != len(act_sig):
        diffs.append(
            f"RPC mutating/query call count mismatch: expected {len(exp_sig)}, got {len(act_sig)} "
            f"(expected={[r['method'] for r in exp_sig]}, actual={[r['method'] for r in act_sig]})"
        )
        return diffs
    for i, (e, a) in enumerate(zip(exp_sig, act_sig)):
        if e.get("method") != a.get("method") or e.get("ok") != a.get("ok"):
            diffs.append(f"RPC[{i}] mismatch: expected {e}, got {a}")
    return diffs


class UiDriver(ABC):
    """Abstract semantic UI driver implemented for Tauri/Web and future Rust UI."""

    name: str = "abstract"

    @abstractmethod
    def start(self, *, fresh_profile: bool = True) -> None: ...

    @abstractmethod
    def stop(self) -> None: ...

    @abstractmethod
    def wait_ms(self, ms: int) -> None: ...

    @abstractmethod
    def force_refresh(self) -> None: ...

    @abstractmethod
    def project_state(self) -> CanonicalAppState: ...

    @abstractmethod
    def navigate(self, page_id: str) -> None: ...

    @abstractmethod
    def click_toolbar(self, variant: str) -> None: ...

    @abstractmethod
    def open_menu(self, menu_label: str) -> None: ...

    @abstractmethod
    def click_menu_item(self, item_label_regex: str) -> None: ...

    @abstractmethod
    def press_key(self, key: str) -> None: ...

    @abstractmethod
    def set_viewport(self, width: int, height: int) -> None: ...

    @abstractmethod
    def click_button_text(self, text_regex: str, *, within_modal: bool = False) -> None: ...

    @abstractmethod
    def fill_search(self, text: str) -> None: ...

    @abstractmethod
    def click_download_row(self, name_substr: str, *, ctrl: bool = False, shift: bool = False, right_click: bool = False) -> None: ...

    @abstractmethod
    def toggle_package_row(self, name_substr: str) -> None: ...

    @abstractmethod
    def is_package_expanded(self, name_substr: str) -> bool: ...

    @abstractmethod
    def click_sort_column(self, col_label_regex: str) -> None: ...

    @abstractmethod
    def open_settings_tab(self, tab_label_regex: str) -> None: ...

    @abstractmethod
    def open_subtab(self, tab_label_regex: str) -> None: ...

    @abstractmethod
    def submit_add_url(self, url: str) -> None: ...

    @abstractmethod
    def check_layout_and_accessibility(self) -> list[GuardrailViolation]: ...

    @abstractmethod
    def measure_contrast(self, surface_selector: str, text_selector: str) -> tuple[float, dict[str, Any]]: ...

    @abstractmethod
    def collect_runtime_errors(self) -> list[GuardrailViolation]: ...

    @abstractmethod
    def save_screenshot(self, path: str) -> None: ...
