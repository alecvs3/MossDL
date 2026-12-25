"""RPC handlers for the platform_workers domain (extracted from EngineService._dispatch_internal)."""
from __future__ import annotations

from typing import Any
from ..collection import redact
from ..errors import classify_provider_failure
from ..platform import API_VERSION
from ..platform import api_description
from ..platform import worker_hello
from ..provider_sdk import generate_fixture_bundle
from ..provider_sdk import run_contract_suite
from ..provider_sdk import sign_catalog
from ..provider_sdk import verify_catalog
from ..service_common import _API_SCOPES
from ..service_common import _redact_diagnostic
from ..workflows import make_job
from ..workflows import transition as workflow_transition
from uuid import uuid4
import hashlib
import secrets as std_secrets

METHODS: tuple[str, ...] = (
    "api_info",
    "backend_canary_status",
    "transfer_canary_status",
    "backend_canary_update",
    "transfer_canary_update",
    "backend_canary_reset",
    "transfer_canary_reset",
    "client_register",
    "client_list",
    "client_revoke",
    "worker_hello",
    "worker_list",
    "worker_heartbeat",
    "worker_lease",
    "worker_release",
    "workflow_create",
    "workflow_get",
    "workflow_list",
    "workflow_transition",
    "backend_capabilities",
    "list_plugins",
    "list_plugin_health",
    "set_plugin_state",
    "adaptive_transfer_status",
    "migration_status",
    "provider_failure",
    "provider_admission",
    "provider_health_snapshot",
    "provider_record_outcome",
    "provider_canary_status",
    "provider_contract_test",
    "provider_fixture_generate",
    "provider_canary_run",
    "provider_catalog_sign",
    "provider_catalog_verify",
    "list_provider_attempts",
    "record_provider_attempt",
    "select_alternate_source",
)


def handle(self: Any, method: str, params: dict[str, Any]) -> Any:
    if method == "api_info":
        return api_description()
    if method in {"backend_canary_status", "transfer_canary_status"}:
        return self._canary_status()
    if method in {"backend_canary_update", "transfer_canary_update"}:
        return self._update_canary_policy(params.get("policy", params))
    if method in {"backend_canary_reset", "transfer_canary_reset"}:
        return self._reset_canary_policy()
    if method == "client_register":
        token = str(params.get("token") or std_secrets.token_urlsafe(32))
        client_id = str(params.get("id") or uuid4())
        scopes = [str(scope) for scope in params.get("scopes", ["read", "enqueue"])]
        unknown = sorted(set(scopes) - _API_SCOPES)
        if unknown:
            raise ValueError(f"unknown client scopes: {', '.join(unknown)}")
        client = self.store.save_api_client({"id": client_id,
            "token_hash": hashlib.sha256(token.encode("utf-8")).hexdigest(),
            "label": params.get("label", client_id), "scopes": scopes})
        return {"client": client, "token": token}
    if method == "client_list":
        return self.store.list_api_clients()
    if method == "client_revoke":
        if not self.store.revoke_api_client(params["id"]):
            raise KeyError("client not found")
        return {"revoked": params["id"]}
    if method == "worker_hello":
        hello = worker_hello(params.get("worker_id", ""), params.get("capabilities", []), params.get("protocol_version", API_VERSION))
        saved = self.store.save_worker({"id": hello["worker_id"], "protocol_version": hello["protocol_version"],
                                        "capabilities": hello["capabilities"], "metadata": params.get("metadata", {})})
        return {**saved, "worker_id": hello["worker_id"]}
    if method == "worker_list":
        return self.store.list_workers()
    if method == "worker_heartbeat":
        return {"updated": self.store.heartbeat_worker(params["worker_id"], params.get("lease_id"))}
    if method == "worker_lease":
        result = self.store.lease_worker(params["worker_id"], params.get("lease_id", str(uuid4())))
        if not result:
            raise ValueError("worker is not registered or already leased")
        return result
    if method == "worker_release":
        return {"released": self.store.release_worker(params["worker_id"], params.get("lease_id"), params.get("state", "active"))}
    if method == "workflow_create":
        job = make_job(params.get("kind", "generic"), params.get("steps"), params.get("id"))
        return self.store.save_workflow(job)
    if method == "workflow_get":
        result = self.store.get_workflow(params["id"])
        if not result:
            raise KeyError("workflow not found")
        return result
    if method == "workflow_list":
        return self.store.list_workflows(params.get("state"))
    if method == "workflow_transition":
        raw = self.store.get_workflow(params["id"])
        if not raw:
            raise KeyError("workflow not found")
        from ..platform import WorkflowJob
        job = WorkflowJob(**raw)
        workflow_transition(job, params["state"], error=params.get("error"))
        return self.store.save_workflow(job)
    if method == "backend_capabilities":
        return self._backend_capability_snapshot()
    if method == "list_plugins":
        return self.plugins.manifests_with_health()
    if method == "list_plugin_health":
        return self.plugins.list_health()
    if method == "set_plugin_state":
        return self.plugins.set_state(params["plugin_id"], params.get("enabled"), params.get("quarantined"))
    if method == "adaptive_transfer_status":
        return {"global_in_flight": self.resources.adaptive._global_in_flight,
                "controllers": self.resources.adaptive.snapshot()}
    if method == "migration_status":
        return self.store.migration_status()
    if method == "provider_failure":
        """Persist a provider outcome without allowing it to reactivate a terminal task."""
        policy = classify_provider_failure(params.get("category") or params.get("message", ""),
                                           status_code=params.get("status_code"),
                                           retry_after=params.get("retry_after"))
        secret_values: dict[str, str] = {}
        for key, value in (params.get("challenge") or {}).items():
            if any(marker in str(key).lower() for marker in ("token", "cookie", "secret", "password", "authorization", "signature")):
                if isinstance(value, (str, int, float)) and value:
                    secret_values[str(key)] = str(value)
        safe_message = str(redact(params.get("message", policy.category), secret_values))[:500]
        safe_challenge = _redact_diagnostic(redact(params.get("challenge") or {}, secret_values))
        task_id = params.get("task_id")
        task = self.store.get(task_id) if task_id else None
        if task:
            if task.state not in {"completed", "failed", "canceled"}:
                if task.state == "needs_user" and not policy.user_action:
                    # Preserve an outstanding user-action gate. A later
                    # provider observation must not silently turn it into
                    # a terminal failure or reactivate the task.
                    pass
                elif policy.user_action:
                    task.user_action = policy.user_action
                    task.user_challenge = safe_challenge
                    self._transition(task, "needs_user", "ProviderActionRequired", safe_message)
                else:
                    self._transition(task, "failed", "ProviderFailed", safe_message)
            result = {"task_id": task.id, "state": task.state, "category": policy.category,
                      "retryable": policy.retryable, "retry_after": policy.retry_after,
                      "user_action": policy.user_action}
        else:
            result = {"task_id": task_id, "state": None, "category": policy.category,
                      "retryable": policy.retryable, "retry_after": policy.retry_after,
                      "user_action": policy.user_action}
        collection_id, node_id = params.get("collection_id"), params.get("node_id")
        if collection_id and node_id:
            status = policy.category
            if status == "expired_source":
                status = "refresh_required"
            raw = self.store.get_collection_plan(collection_id)
            if raw is not None and any(item.get("stable_id") == node_id for item in raw.get("items", [])):
                self.dispatch("collection_item_status", {"id": collection_id, "item_id": node_id,
                                                           "status": status, "error": safe_message})
                self.events.emit("ProviderOutcome", collection_id,
                                 {"collection_id": collection_id, "node_id": node_id,
                                  "category": policy.category, "state": status,
                                  "message": safe_message, "user_action": policy.user_action},
                                 f"provider:{collection_id}:{node_id}:{policy.category}")
                result.update({"collection_id": collection_id, "node_id": node_id, "state": status})
        return result
    if method == "provider_admission":
        provider_id = params.get("provider_id")
        account_id = params.get("account_id") or params.get("account_ref")
        account = next((item for item in self.store.list_accounts(provider_id) if item["id"] == account_id), None) if account_id else None
        if account_id and account is None:
            return {"admitted": False, "category": "admission_rejected", "reason": "account not found"}
        if account and (not account.get("enabled", True) or account.get("state") in {"disabled", "quarantined"}):
            return {"admitted": False, "category": "admission_rejected", "reason": "account is not admitted"}
        health = next((item for item in self.health_monitor.snapshots() if item.get("provider_id") == provider_id), None)
        if health and health.get("quarantined"):
            return {"admitted": False, "category": "admission_rejected", "reason": "provider is quarantined"}
        return {"admitted": True, "provider_id": provider_id, "account_id": account_id}
    if method == "provider_health_snapshot":
        return self.health_monitor.snapshots()
    if method == "provider_record_outcome":
        return self.health_monitor.record(params["provider_id"], params.get("outcome", "failed"),
                                          params.get("category"), params.get("version"), params.get("error")).to_dict()
    if method == "provider_canary_status":
        return {"snapshots": self.health_monitor.snapshots(), "plugins": self.plugins.list_health()}
    if method == "provider_contract_test":
        from ..plugin_contracts import validate_plugin_contract
        return run_contract_suite(params["provider_dir"], checker=validate_plugin_contract)
    if method == "provider_fixture_generate":
        return generate_fixture_bundle(params.get("exchanges", []), params.get("provider_id"))
    if method == "provider_canary_run":
        if not params.get("opt_in", False):
            return {"ran": False, "reason": "live canaries require explicit opt_in"}
        results = []
        for provider_id in self.plugins.order:
            try:
                result = self.plugins._call(provider_id, "health", {})
                results.append({"provider_id": provider_id, "healthy": bool((result or {}).get("healthy", True))})
            except Exception as exc:
                results.append({"provider_id": provider_id, "healthy": False, "error": str(exc)[:500]})
        return {"ran": True, "results": results, "snapshots": self.health_monitor.snapshots()}
    if method == "provider_catalog_sign":
        return sign_catalog(params.get("catalog", {}), params["secret"])
    if method == "provider_catalog_verify":
        return verify_catalog(params["signed"], params["secret"])
    if method == "list_provider_attempts":
        return self.store.list_provider_attempts(params["task_id"], params.get("source_fingerprint"))
    if method == "record_provider_attempt":
        self.fallback.record(params["task_id"], params["url"], params.get("provider_id", "generic"),
                             params.get("route_profile_id", "direct"), params["outcome"],
                             params.get("status_code"), params.get("retry_after"), params.get("error"))
        return {"recorded": True}
    if method == "select_alternate_source":
        task = self.store.get(params["task_id"])
        alternatives = params.get("alternatives") if "alternatives" in params else (task.alternate_urls if task else [])
        return self.fallback.candidates(params["task_id"], alternatives or [], params.get("route_profile_id", "direct"))
    raise KeyError(f"unknown engine method: {method}")
