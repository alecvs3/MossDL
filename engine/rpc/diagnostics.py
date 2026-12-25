"""RPC handlers for the diagnostics domain (extracted from EngineService._dispatch_internal)."""
from __future__ import annotations

from typing import Any
from .. import activity_history
from .. import critical_trace
from ..service_common import _redact_diagnostic
from pathlib import Path
import json

METHODS: tuple[str, ...] = (
    "logs_query",
    "logs_clear",
    "logs_export",
    "log_event",
    "critical_trace_start",
    "critical_trace_stop",
    "critical_trace_status",
    "health",
    "operational_report",
    "diagnose_task",
    "engine_info",
    "list_events",
    "events_since",
    "ack_event",
    "event_acknowledge",
    "captcha_history",
    "shortlink_history",
    "task_activity_counts",
    "task_timeline",
    "history_list",
    "history_clear",
    "engine_background_work",
)


def handle(self: Any, method: str, params: dict[str, Any]) -> Any:
    if method == "logs_query":
        return self._logs_query(params)
    if method == "logs_clear":
        return self._logs_clear(params)
    if method == "logs_export":
        return self._logs_export(params)
    if method == "log_event":
        return self._log_event(params)
    if method == "critical_trace_start":
        output_dir = params.get("output_dir") or (self.data_dir / "benchmarks" / "critical-traces")
        return critical_trace.start(
            output_dir,
            run_id=params.get("run_id"),
            queue_size=int(params.get("queue_size", 20_000)),
            attributes={
                "label": params.get("label"),
                "profile": params.get("profile"),
                "mode": params.get("mode"),
            },
        )
    if method == "critical_trace_stop":
        result = critical_trace.stop()
        trace_path = result.get("trace_path")
        if trace_path:
            from ..trace_analysis import analyze_trace
            report = analyze_trace(trace_path)
            report_path = Path(result["directory"]) / "analysis.json"
            report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
            result["analysis_path"] = str(report_path)
            result["analysis"] = report
        return result
    if method == "critical_trace_status":
        return {"active": critical_trace.active()}
    if method == "health":
        return {"ok": True, "engine_paused": self._engine_paused,
                "active_tasks": sum(1 for future in self._futures.values() if not future.done()),
                "plugins": self.plugins.list_health(),
                "provider_health": self.health_monitor.snapshots()}
    if method == "operational_report":
        from ..observability import OperationalAggregator
        aggregator = OperationalAggregator(self)
        report = aggregator.generate_report(
            task_id=params.get("task_id"),
            run_fixture_benchmark=bool(params.get("run_benchmark", False)),
        )
        return report.to_dict()
    if method == "diagnose_task":
        task = self.store.get(params["task_id"])
        if not task:
            raise KeyError("task not found")
        return {
            "task": _redact_diagnostic({
                "id": task.id, "source_url": task.source_url, "state": task.state,
                "provider": task.provider, "size": task.size, "completed_bytes": task.completed_bytes,
                "error": task.error, "retry_count": task.retry_count, "user_action": task.user_action,
                "user_challenge": task.user_challenge, "paused_reason": task.paused_reason,
                "category": task.category, "folder_path": task.folder_path,
                "speed_bytes_per_second": task.speed_bytes_per_second,
                "average_speed_bytes_per_second": task.average_speed_bytes_per_second,
                "eta_seconds": task.eta_seconds, "backend": task.backend,
                "attempt_count": task.attempt_count, "integrity_state": task.integrity_state,
            }),
            "shortlink_chain": self.store.list_shortlink_chain(task.id),
            "provider_attempts": self.store.list_provider_attempts(task.id),
            "route_attempts": self.store.list_route_attempts(task.id),
            "segments": self.store.list_segments(task.id),
            "hashes": self.store.list_hashes(task.id),
            "resolved_items": [_redact_diagnostic({
                "provider": item.provider, "source_url": item.source_url,
                "display_name": item.display_name, "relative_path": item.relative_path,
                "size": item.size, "direct_url": item.direct_url,
                "metadata": item.metadata,
            }) for item in task.resolved],
            "logs": self.store.list_diagnostics(task.id),
            "recommendations": self._diagnostic_recommendations(task),
        }
    if method == "engine_info":
        return {
            "custom_async": False,
            "rust_core": self.rust_backend.available(),
            "archive_worker": self.archive_backend.available(),
            "policy": {
                "max_active_tasks": self.resources.policy.max_active_tasks,
                "max_active_segments": self.resources.policy.max_active_segments,
                "per_host_transfers": self.resources.policy.per_host_transfers,
                "per_host_requests_per_second": self.resources.policy.per_host_requests_per_second,
                "per_provider_transfers": self.resources.policy.per_provider_transfers,
                "per_account_transfers": self.resources.policy.per_account_transfers,
                **self.resources.policy.to_dict(),
            },
        }
    if method in {"list_events", "events_since"}:
        after = params.get("after_id") if "after_id" in params else params.get("event_id", params.get("cursor"))
        if after is not None:
            events = self.store.events_since(int(after), int(params.get("limit", 100)))
        else:
            events = self.events.pending(int(params.get("limit", 100)))
        if params.get("task_id"):
            events = [event for event in events if event.get("task_id") == params["task_id"]]
        if params.get("event_type"):
            events = [event for event in events if event.get("event_type") == params["event_type"]]
        return self._public_events(events)
    if method in {"ack_event", "event_acknowledge"}:
        eid = params.get("id") if params.get("id") is not None else params.get("event_id")
        if eid is not None:
            event_id = int(eid)
            self.events.acknowledge(event_id)
            return {"acknowledged": event_id}
        if "event_ids" in params and isinstance(params["event_ids"], list):
            event_ids = [int(x) for x in params["event_ids"]]
            self.events.acknowledge_many(event_ids)
            return {"acknowledged": event_ids}
        raise ValueError("event id is required")
    if method == "captcha_history":
        return [activity_history.captcha_history_entry(row)
                for row in self.store.list_captcha_history(int(params.get("limit", 200)))]
    if method == "shortlink_history":
        return activity_history.shortlink_history(
            self.store.list_recent_shortlink_chains(int(params.get("limit", 30))))
    if method == "task_activity_counts":
        captchas, hops = self.store.task_activity_counts(list(params.get("ids") or []))
        return activity_history.activity_counts(captchas, hops)
    if method == "task_timeline":
        task = self.store.get(params["id"])
        if task is None:
            raise KeyError("task not found")
        return activity_history.build_task_timeline(
            task,
            transitions=self.store.list_transitions(task.id, 500),
            challenges=self.store.list_captcha_challenges(task_id=task.id),
            chain=self.store.list_shortlink_chain(task.id),
            attempts=self.store.list_provider_attempts(task.id),
            diagnostics=self.store.list_diagnostics(task.id, 500),
        )
    if method == "history_list":
        return self.store.list_history(int(params.get("limit", 2000)))
    if method == "history_clear":
        return {"removed": self.store.clear_history(params.get("task_ids"))}
    if method == "engine_background_work":
        # Asked by the desktop shell before it puts this engine to sleep.
        from .. import camoufox_manager, clearcote_manager
        running = {
            "clipboard": self._clipboard_watcher.enabled,
            "clearcote": clearcote_manager.install_job.snapshot()["running"],
            "camoufox": camoufox_manager.install_job.snapshot()["running"],
            "media": self.media_components.state["running"],
            "helpers": bool(self._helper_controls),
        }
        return {"work": [name for name, active in running.items() if active]}
    raise KeyError(f"unknown engine method: {method}")
