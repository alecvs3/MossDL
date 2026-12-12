#!/usr/bin/env python3
"""Offline i18n integrity & glossary verifier for MossDL.

Validates:
1. 100% key parity across src/i18n/locales/*.json vs en.json
   (respecting CLDR plural suffixes _zero/_one/_two/_few/_many/_other).
2. Exact {{placeholder}} variable parity per key.
3. Non-empty string values and valid UTF-8 JSON.
4. Glossary enforcement against i18n/glossary.json (forbidden false friends + DNT tokens).
5. Browser extension _locales/*/messages.json parity (if present).
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
LOCALES_DIR = ROOT / "src" / "i18n" / "locales"
GLOSSARY_PATH = ROOT / "i18n" / "glossary.json"
EXT_LOCALES_DIR = ROOT / "browser_extension" / "_locales"

PLACEHOLDER_RE = re.compile(r"\{\{\s*([a-zA-Z0-9_.-]+)\s*\}\}")
PLURAL_SUFFIX_RE = re.compile(r"^(.*)_(zero|one|two|few|many|other)$")


def flatten(obj: Any, prefix: str = "") -> dict[str, str]:
    out: dict[str, str] = {}
    if isinstance(obj, dict):
        for key, value in obj.items():
            full = f"{prefix}.{key}" if prefix else key
            if isinstance(value, dict):
                out.update(flatten(value, full))
            elif isinstance(value, str):
                out[full] = value
            else:
                raise ValueError(f"Non-string leaf at '{full}': {type(value).__name__}")
    return out


def plural_base(key: str) -> tuple[str, str | None]:
    m = PLURAL_SUFFIX_RE.match(key)
    return (m.group(1), m.group(2)) if m else (key, None)


def extract_placeholders(text: str) -> set[str]:
    return set(PLACEHOLDER_RE.findall(text))


def verify_desktop_locales() -> list[str]:
    errors: list[str] = []
    en_path = LOCALES_DIR / "en.json"
    if not en_path.exists():
        return [f"Missing canonical English catalog: {en_path}"]

    en_flat = flatten(json.loads(en_path.read_text(encoding="utf-8")))
    en_bases: dict[str, set[str]] = {}
    en_non_plural: dict[str, str] = {}
    for k, v in en_flat.items():
        if not v.strip():
            errors.append(f"[en] Empty translation value for key '{k}'")
        base, suffix = plural_base(k)
        if suffix is not None:
            en_bases.setdefault(base, set()).add(suffix)
        else:
            en_non_plural[k] = v

    glossary = json.loads(GLOSSARY_PATH.read_text(encoding="utf-8")) if GLOSSARY_PATH.exists() else {}
    dnt_tokens: list[str] = glossary.get("dnt", [])
    glossary_terms: list[dict[str, Any]] = glossary.get("terms", [])

    locale_files = sorted(p for p in LOCALES_DIR.glob("*.json") if p.name != "en.json")
    for loc_path in locale_files:
        loc = loc_path.stem
        try:
            loc_flat = flatten(json.loads(loc_path.read_text(encoding="utf-8")))
        except Exception as exc:
            errors.append(f"[{loc}] Failed to parse JSON: {exc}")
            continue

        loc_bases: dict[str, set[str]] = {}
        loc_non_plural: dict[str, str] = {}
        for k, v in loc_flat.items():
            if not v.strip():
                errors.append(f"[{loc}] Empty value for '{k}'")
            base, suffix = plural_base(k)
            if suffix is not None:
                loc_bases.setdefault(base, set()).add(suffix)
            else:
                loc_non_plural[k] = v

        # Non-plural key parity
        missing = sorted(set(en_non_plural) - set(loc_non_plural))
        extra = sorted(set(loc_non_plural) - set(en_non_plural))
        if missing:
            errors.append(f"[{loc}] Missing {len(missing)} key(s): {', '.join(missing[:8])}")
        if extra:
            errors.append(f"[{loc}] Extra {len(extra)} orphan key(s): {', '.join(extra[:8])}")

        # Plural group parity (every English plural base must exist in target with at least _other)
        for base in sorted(en_bases):
            if base not in loc_bases:
                errors.append(f"[{loc}] Missing plural key group '{base}_*'")
            elif "other" not in loc_bases[base]:
                errors.append(f"[{loc}] Plural group '{base}' missing required '_other' form")
        for base in sorted(set(loc_bases) - set(en_bases)):
            errors.append(f"[{loc}] Extra orphan plural group '{base}_*'")

        # Placeholder parity + glossary checks
        for k, target_val in loc_flat.items():
            base, suffix = plural_base(k)
            en_val = en_flat.get(k) or en_flat.get(f"{base}_other") or en_flat.get(f"{base}_one")
            if en_val is None:
                continue

            en_ph = extract_placeholders(en_val)
            loc_ph = extract_placeholders(target_val)
            if en_ph != loc_ph:
                errors.append(
                    f"[{loc}] Placeholder mismatch on '{k}': expected {sorted(en_ph)}, got {sorted(loc_ph)}"
                )

            # DNT tokens present in English source must survive intact
            for token in dnt_tokens:
                if re.search(rf"\b{re.escape(token)}\b", en_val) and token not in target_val:
                    errors.append(f"[{loc}] Protected token '{token}' missing/altered in '{k}': {target_val!r}")

            # Forbidden false-friend checks from glossary
            for term in glossary_terms:
                en_term = term.get("en", "")
                if not en_term:
                    continue
                prefixes = term.get("keyPrefixScope")
                if prefixes and not any(k.startswith(p) for p in prefixes):
                    continue
                if not re.search(rf"\b{re.escape(en_term)}\b", en_val, re.IGNORECASE):
                    continue
                loc_rule = term.get("locales", {}).get(loc)
                if not loc_rule:
                    continue
                for forbidden in loc_rule.get("forbidden", []):
                    if re.search(forbidden, target_val, re.IGNORECASE):
                        errors.append(
                            f"[{loc}] Forbidden glossary term /{forbidden}/ in '{k}' (en={en_val!r}, got={target_val!r})"
                        )

    return errors


def verify_extension_locales() -> list[str]:
    errors: list[str] = []
    en_path = EXT_LOCALES_DIR / "en" / "messages.json"
    if not en_path.exists():
        return errors

    en_msgs = json.loads(en_path.read_text(encoding="utf-8"))
    for loc_dir in sorted(p for p in EXT_LOCALES_DIR.iterdir() if p.is_dir() and p.name != "en"):
        msg_path = loc_dir / "messages.json"
        if not msg_path.exists():
            errors.append(f"[ext:{loc_dir.name}] Missing messages.json")
            continue
        try:
            msgs = json.loads(msg_path.read_text(encoding="utf-8"))
        except Exception as exc:
            errors.append(f"[ext:{loc_dir.name}] Invalid JSON: {exc}")
            continue
        missing = sorted(set(en_msgs) - set(msgs))
        extra = sorted(set(msgs) - set(en_msgs))
        if missing:
            errors.append(f"[ext:{loc_dir.name}] Missing {len(missing)} key(s): {', '.join(missing[:8])}")
        if extra:
            errors.append(f"[ext:{loc_dir.name}] Extra {len(extra)} key(s): {', '.join(extra[:8])}")
        for k, entry in msgs.items():
            if not isinstance(entry, dict) or not str(entry.get("message", "")).strip():
                errors.append(f"[ext:{loc_dir.name}] Empty message for '{k}'")
    return errors


def main() -> int:
    errors = verify_desktop_locales() + verify_extension_locales()
    locale_count = len(list(LOCALES_DIR.glob("*.json"))) if LOCALES_DIR.exists() else 0
    if errors:
        print(f"i18n verification FAILED ({len(errors)} issue(s) across {locale_count} desktop locale(s)):")
        for err in errors[:50]:
            print(f"  - {err}")
        if len(errors) > 50:
            print(f"  ... and {len(errors) - 50} more")
        return 1
    print(f"i18n verification PASSED ({locale_count} desktop locale(s) checked, 0 errors).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
