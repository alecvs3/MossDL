"""Canonical UI settings schema loader shared by Python, Rust, and TypeScript."""
from __future__ import annotations

import json
import sys
from functools import lru_cache
from pathlib import Path
from typing import Any


def _schema_path() -> Path:
    candidates = [
        Path(__file__).resolve().with_name("settings_schema.json"),
    ]
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(Path(meipass) / "engine" / "settings_schema.json")
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    raise FileNotFoundError("engine/settings_schema.json not found")


@lru_cache(maxsize=1)
def load_settings_schema() -> dict[str, dict[str, dict[str, Any]]]:
    raw = json.loads(_schema_path().read_text(encoding="utf-8"))
    sections = raw.get("sections")
    if not isinstance(sections, dict):
        raise ValueError("settings_schema.json missing 'sections' object")
    return sections


def ui_setting_defaults() -> dict[str, dict[str, Any]]:
    return {
        section: {key: spec["default"] for key, spec in keys.items()}
        for section, keys in load_settings_schema().items()
    }


def validate_ui_setting(section: str, key: str, value: Any) -> None:
    sections = load_settings_schema()
    sec_spec = sections.get(section)
    if not isinstance(sec_spec, dict):
        raise ValueError(f"unknown UI settings section: {section}")
    spec = sec_spec.get(key)
    if not isinstance(spec, dict):
        raise ValueError(f"unknown UI setting: {section}.{key}")
    kind = spec.get("type")
    if kind == "boolean":
        if not isinstance(value, bool):
            raise ValueError(f"{section}.{key} must be boolean")
    elif kind == "number":
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(f"{section}.{key} must be numeric")
        minimum = spec.get("min")
        maximum = spec.get("max")
        if minimum is not None and maximum is not None and not (minimum <= value <= maximum):
            raise ValueError(f"{section}.{key} must be between {minimum} and {maximum}")
    elif kind == "string":
        if not isinstance(value, str):
            raise ValueError(f"{section}.{key} must be string")
        allowed = spec.get("enum")
        if isinstance(allowed, list) and value not in allowed:
            raise ValueError(f"{section}.{key} must be one of {', '.join(allowed)}")
