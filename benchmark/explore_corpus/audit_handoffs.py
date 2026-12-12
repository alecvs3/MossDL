"""Exercise unverified Explore provider handoffs without using saved credentials.

Only anonymous provider output is used. Store no URLs, cookies, keys or raw errors.
One range probe per handoff checks transport, not completeness or file identity.
"""
from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path
from urllib.parse import urlsplit

from engine import http_client
from engine.errors import NeedsCaptcha, NeedsUser, ProviderMappedError
from engine.explore_session import match_dedicated_plugin
from engine.plugins import PluginRegistry
from engine.reliability import has_html_prefix
from engine.shortlink_resolver import is_safe_external_url


def probe_item(item) -> dict:
    url = item.direct_url or ""
    if not is_safe_external_url(url):
        return {"status": "no_public_file_url"}
    headers = {**(item.headers or {}), "Range": "bytes=0-511"}
    with http_client.request("GET", url, headers=headers, cookies=item.cookies or {},
                             stream=True, timeout=15, use_clearance=False, allow_redirects=False) as response:
        code = response.status
        meta = {k.lower(): str(v) for k, v in response.headers.items()}
        mime = meta.get("content-type", "").split(";", 1)[0].lower()
        prefix = response.read(512)
    result = {"http": code, "mime": mime[:80], "postprocess": bool(item.postprocess)}
    if code in (401, 403):
        status = "access_denied"
    elif 300 <= code < 400:
        status = "redirect_unchecked"
    elif code not in (200, 206) or not prefix:
        status = "probe_failed"
    elif has_html_prefix(prefix) or mime.startswith(("text/", "image/")) or "json" in mime:
        status = "non_file_response"
    elif item.postprocess:
        status = "encoded_bytes"
    else:
        signatures = {b"PK\x03\x04": "zip", b"Rar!": "rar", b"7z\xbc\xaf": "7z", b"DBPF": "DBPF"}
        result["signature"] = next((v for k, v in signatures.items() if prefix.startswith(k)), "unknown")
        status = "file_bytes" if result["signature"] != "unknown" else "binary_unconfirmed"
    return dict(result, status=status)


def audit_one(row: dict, plugins) -> dict:
    url = row["resolved_url"]
    provider = match_dedicated_plugin(plugins, url)
    if not provider or provider != row["matched_plugin"]:
        return {"status": "provider_mismatch"}
    try:
        items = plugins.resolve(url, {}, timeout=45)
        if not items:
            return {"status": "empty_provider_result"}
        return {"item_count": len(items), **probe_item(items[0])}
    except NeedsCaptcha:
        return {"status": "captcha"}
    except NeedsUser as exc:
        return {"status": "browser_required" if exc.action == "browser_handoff" else "user_action"}
    except ProviderMappedError as exc:
        return {"status": "provider_rejected", "http": exc.status_code}
    except Exception as exc:
        return {"status": "provider_or_probe_error", "error_type": type(exc).__name__}


def audit(report: dict) -> dict:
    plugins = PluginRegistry()
    outcomes = []
    if any(x["split"] not in ("train", "val") for x in report["outcomes"]):
        raise ValueError("Handoff audits use only train and validation reports")
    for row in report["outcomes"]:
        if row["status"] == "pass_plugin" and not row["plugin_succeeded"]:
            result = audit_one(row, plugins)
            outcomes.append({"id": row["id"], "split": row["split"], "provider": row["matched_plugin"],
                             "target_host": urlsplit(row["resolved_url"]).hostname, **result})
    return {"total": len(outcomes), "counts": dict(Counter(x["status"] for x in outcomes)), "outcomes": outcomes}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    result = audit(json.loads(args.report.read_text(encoding="utf-8")))
    output = json.dumps(result, indent=2)
    if args.out:
        args.out.write_text(output + "\n", encoding="utf-8")
    print(output)
