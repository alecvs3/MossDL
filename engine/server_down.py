"""A check was passed, but the server behind it is down: that is no CAPTCHA matter.

The browser solver reports it, and the download takes the usual path of a host
that does not answer: retries, another mirror, then a failure with the reason.
"""
from __future__ import annotations

import re
from typing import Any

from . import rust_handover, task_stops
from .errors import ProviderMappedError
from .telemetry import telemetry_bus

# Cloudflare's own title for its error pages: "host.tld | 521: Web server is down".
_CLOUDFLARE_TITLE = re.compile(r"^[^\s|]+\.[^\s|]+ \| (52[0-7]): [^|]+$")


def message(status: int) -> str:
    return f"The site's file server is not answering (error {status}). Try again later."


class SiteNotAnswering(ProviderMappedError):
    def __init__(self, status: int) -> None:
        super().__init__(message(status), "provider_unavailable", status)


class MainDocument:
    """The status of the page a browser is on, as the server answered it."""

    def __init__(self, page: Any) -> None:
        self.page, self.status, self.mitigated = page, None, ""
        page.on("response", self._on_response)

    def _on_response(self, response: Any) -> None:
        try:
            if response.request.is_navigation_request() and response.frame == self.page.main_frame:
                if not 300 <= response.status < 400:
                    self.status = response.status
                    self.mitigated = str(response.headers.get("cf-mitigated") or "").lower()
        except Exception:
            pass  # a response of a page that is already gone says nothing

    def server_error(self, title: str) -> int | None:
        """The 5xx status of an error page. The title decides only when no status was seen."""
        if self.mitigated == "challenge":
            return None
        if self.status is not None:
            return self.status if 500 <= self.status <= 599 else None
        match = _CLOUDFLARE_TITLE.match((title or "").strip())
        return int(match[1]) if match else None


def raise_if_down(result: dict[str, Any]) -> None:
    """For callers of the browser solver."""
    if result.get("server_status"):
        raise SiteNotAnswering(int(result["server_status"]))


def hand_over(service: Any, task_id: str | None, status: int, secrets: dict[str, Any] | None = None) -> None:
    """Take a download off its CAPTCHA and let its next attempt fail as an unreachable host."""
    task = service.store.get(task_id) if task_id else None
    if task is None or task.state != "needs_user" or task_stops.drop_answer(service, task_id):
        return
    if rust_handover.belongs_to_rust(service, task):
        telemetry_bus.record(
            level="WARN",
            subsystem="engine:coexistence",
            tier="engine",
            message="[CAPTCHA_SITE_DOWN_RUST_GUARD] Skipping Python hand_over for Rust-owned task",
            context={"task_id": task_id, "lease_id": task.lease_id, "status": status},
        )
        return
    telemetry_bus.record(level="WARN", subsystem="engine:captcha", tier="engine",
                         message=f"[CAPTCHA_SITE_DOWN] {message(status)}",
                         context={"task_id": task_id, "status": status})
    service.captcha.cancel_challenges_for_task(task_id)
    service._provider_continuations.pop(task_id, None)
    service.__dict__.setdefault("_servers_down", {})[task_id] = status
    task.user_action, task.user_challenge = None, None
    service.store.save(task)
    service.dispatch("resume_task", {"id": task_id, "secrets": secrets or {}})


def raise_handed_over(service: Any, task_id: str) -> None:
    """At the start of the attempt that follows `hand_over`."""
    status = getattr(service, "_servers_down", {}).pop(task_id, None)
    if status:
        raise SiteNotAnswering(status)
