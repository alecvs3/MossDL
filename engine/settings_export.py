"""Canonical Settings Export / Import / Diff engine driven by `engine/settings_schema.json`.

Guarantees:
- Never duplicates setting keys or defaults (reads `engine/settings_schema.json` directly)
- Strips every secret/credential/token/password/cookie field on export and import
- Marks executable/program-path settings (`customFfmpeg`, `sevenZipPath`, etc.) with
  `default_checked=False` and `warning="executable_path"` so imports from untrusted
  files never redirect binaries unless the user explicitly checks them
- Preserves unknown future keys in an opaque passthrough bucket for downgrade safety
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from .settings_schema import load_settings_schema

EXPORT_FORMAT = "mossdl-settings"
EXPORT_VERSION = 1

_SECRET_SUBSTRINGS = ("password", "secret", "token", "apikey", "api_key", "cookie", "credential", "privatekey", "private_key")
_EXECUTABLE_SUBSTRINGS = ("ffmpegpath", "customffmpeg", "mediaffmpeg", "sevenzip", "7zip", "browserpath", "execpath", "binarypath")


@dataclass(frozen=True)
class SettingDiffEntry:
    section: str
    key: str
    current_value: Any
    incoming_value: Any
    default_checked: bool
    warning: str | None = None


def _is_secret_key(key: str) -> bool:
    low = key.lower()
    return any(tok in low for tok in _SECRET_SUBSTRINGS)


def _is_executable_key(key: str) -> bool:
    low = key.lower()
    return any(tok in low for tok in _EXECUTABLE_SUBSTRINGS)


def _known_sections() -> set[str]:
    return set(load_settings_schema().keys())


def _sanitize_section(values: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in values.items():
        if _is_secret_key(k):
            continue
        if isinstance(v, dict):
            out[k] = _sanitize_section(v)
        elif isinstance(v, list):
            out[k] = [
                _sanitize_section(item) if isinstance(item, dict) else item
                for item in v
            ]
        else:
            out[k] = v
    return out


def export_settings(settings: dict[str, Any]) -> dict[str, Any]:
    """Serialize non-secret settings into a portable export envelope."""
    known = _known_sections()
    payload: dict[str, Any] = {}
    for section, values in (settings or {}).items():
        if section not in known or not isinstance(values, dict):
            continue
        payload[section] = _sanitize_section(values)
    return {
        "format": EXPORT_FORMAT,
        "version": EXPORT_VERSION,
        "settings": payload,
    }


def export_settings_text(settings: dict[str, Any]) -> str:
    return json.dumps(export_settings(settings), indent=2, sort_keys=True)


def parse_import_bundle(raw: str | dict[str, Any]) -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
    """Validate an imported settings bundle.

    Returns ``(known_section_values, unknown_future_values)``.
    Raises ``ValueError`` if the bundle is not a valid MossDL settings export.
    """
    data = json.loads(raw) if isinstance(raw, str) else raw
    if not isinstance(data, dict) or data.get("format") != EXPORT_FORMAT:
        raise ValueError("not a valid MossDL settings export")
    body = data.get("settings")
    if not isinstance(body, dict):
        raise ValueError("settings export is missing the 'settings' object")
    schema = load_settings_schema()
    accepted: dict[str, dict[str, Any]] = {}
    unknown: dict[str, Any] = {}
    for section, values in body.items():
        if not isinstance(values, dict):
            continue
        cleaned = _sanitize_section(values)
        sec_spec = schema.get(section)
        if not isinstance(sec_spec, dict):
            unknown[section] = cleaned
            continue
        if section == "general":
            # Who schedules is this app's own state and on no page; an old export would turn it back.
            cleaned.pop("orchestratorMode", None)
        known_vals = {k: v for k, v in cleaned.items() if k in sec_spec}
        unknown_vals = {k: v for k, v in cleaned.items() if k not in sec_spec}
        if known_vals:
            accepted[section] = known_vals
        if unknown_vals:
            unknown[section] = unknown_vals
    return accepted, unknown


def compute_settings_diff(
    current: dict[str, Any],
    incoming: dict[str, dict[str, Any]],
) -> list[SettingDiffEntry]:
    """Return every changed setting, flagging executable paths unchecked by default."""
    diffs: list[SettingDiffEntry] = []
    for section, values in sorted(incoming.items()):
        cur_sec = current.get(section) if isinstance(current.get(section), dict) else {}
        for key, new_val in sorted(values.items()):
            if _is_secret_key(key):
                continue
            old_val = cur_sec.get(key)
            if old_val == new_val:
                continue
            is_exec = _is_executable_key(key)
            diffs.append(SettingDiffEntry(
                section=section,
                key=key,
                current_value=old_val,
                incoming_value=new_val,
                default_checked=not is_exec,
                warning=("executable_path" if is_exec else None),
            ))
    return diffs


def apply_selected_diff(
    current: dict[str, Any],
    diffs: list[SettingDiffEntry],
    selected: set[tuple[str, str]],
) -> dict[str, Any]:
    """Apply only explicitly selected ``(section, key)`` changes onto a copy of ``current``."""
    updated: dict[str, Any] = {
        k: (dict(v) if isinstance(v, dict) else v)
        for k, v in (current or {}).items()
    }
    for entry in diffs:
        if (entry.section, entry.key) not in selected:
            continue
        sec = dict(updated.get(entry.section) or {})
        sec[entry.key] = entry.incoming_value
        updated[entry.section] = sec
    return updated
