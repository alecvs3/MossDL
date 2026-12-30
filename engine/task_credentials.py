"""The secrets one attempt at a download works with: the caller's, plus the task's account.

Shared by the Python runner and the resolve-only call the Rust orchestrator makes, so both
sign in the same way. The result lives for that call only: never persist or log it.
"""
from __future__ import annotations

import json
from typing import Any
from urllib.parse import urlsplit

from .models import DownloadTask


def task_secrets(self: Any, task: DownloadTask, secrets: dict[str, Any]) -> dict[str, Any]:
    """`secrets` with the account's credential merged in; sets `task.account_ref` if one is chosen."""
    if task.selected_item_ids is not None:
        secrets = {**secrets, "selected_item_ids": task.selected_item_ids}
    # Resolve account credentials if attached to task or available for provider/host
    acc_ref = task.account_ref or (task.browser_context or {}).get("account_ref")
    if not acc_ref:
        host_lower = (urlsplit(task.source_url).hostname or "").lower()
        prov_cand = "google-drive" if any(h in host_lower for h in ("drive.google.com", "docs.google.com")) else (task.provider or "")
        if not prov_cand:
            try:
                matched_plugin = self.plugins.provider_for(task.source_url)
                if matched_plugin and matched_plugin not in ("generic", "page", "media", "shortlink"):
                    prov_cand = matched_plugin
            except Exception:
                pass
        if prov_cand:
            matched_acc = self.dispatch("select_account", {"provider_id": prov_cand})
            if matched_acc:
                acc_ref = matched_acc.get("credential_ref")
                task.account_ref = matched_acc.get("id")
    if acc_ref:
        try:
            resolved_cred = self.secrets.resolve_operation(acc_ref)
            if resolved_cred:
                if resolved_cred.startswith("{") and resolved_cred.endswith("}"):
                    try:
                        cred_dict = json.loads(resolved_cred)
                        if isinstance(cred_dict, dict):
                            merged = {**secrets, **cred_dict}
                            if secrets.get("password") and "password" in cred_dict and not secrets.get("file_password"):
                                merged["file_password"] = secrets["password"]
                            secrets = merged
                    except Exception:
                        secrets = {**secrets, "api_token": resolved_cred}
                elif "=" in resolved_cred and ";" in resolved_cred:
                    secrets = {**secrets, "cookie": resolved_cred}
                else:
                    secrets = {**secrets, "api_token": resolved_cred, "access_token": resolved_cred}
        except Exception as acc_err:
            self._log_task(task, "debug", "account", f"Account credential resolution notice: {acc_err}")
    return secrets
