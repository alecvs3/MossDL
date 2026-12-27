"""Stopping a download also stops the CAPTCHA work done for it.

A browser solve runs for up to a minute on its own thread. Once its download
is paused, canceled or deleted the solve is cancelled, and an answer that
still arrives is dropped: only Resume or Retry may start the download again.
"""
from __future__ import annotations

import sqlite3
import sys
from typing import Any

from . import challenge_lifecycle
from .telemetry import telemetry_bus

PAUSED_BY_USER = "Paused by user"
CAPTCHA_ACTIONS = frozenset({"captcha", "turnstile", "recaptcha", "recaptcha_v2", "recaptcha_v3", "hcaptcha", "cloudflare"})


def captcha_open(task: Any) -> bool:
    """The task waits for a CAPTCHA answer, whoever is working on it."""
    return task.state == "needs_user" and (
        task.user_action in CAPTCHA_ACTIONS or bool((task.user_challenge or {}).get("solver_active")))


def why_stopped(service: Any, task_id: str | None, challenge: Any = None, control: Any = None) -> str | None:
    """Why CAPTCHA work for this task must not go on, or None when it may."""
    if challenge is not None and getattr(challenge, "params", None) is not None \
            and challenge_lifecycle.state_of(challenge) == challenge_lifecycle.CANCELLED:
        return "challenge cancelled"
    if not task_id:
        return None
    if task_id in getattr(service, "_deleted_task_ids", ()):
        return "download deleted"
    for held in (control, getattr(service, "_controls", {}).get(task_id)):
        if held is not None and held.cancel.is_set():
            return "download canceled"
        if held is not None and held.pause.is_set():
            return "download paused"
    try:
        task = service.store.get(task_id)
    except sqlite3.ProgrammingError:
        return "engine closed"
    state = getattr(task, "state", None)
    return f"download {state}" if state in ("paused", "canceled") else None


def drop_answer(service: Any, task_id: str | None, challenge: Any = None, control: Any = None) -> bool:
    """True, with a log line, when an answer comes too late to be used."""
    why = why_stopped(service, task_id, challenge, control)
    if why is None:
        return False
    challenge_id = getattr(challenge, "id", None)
    telemetry_bus.record(level="INFO", subsystem="engine:captcha", tier="engine",
                         message=f"[CAPTCHA_ANSWER_DROPPED] {challenge_id or 'CAPTCHA work'} is not used: {why}",
                         context={"task_id": task_id, "challenge_id": challenge_id, "reason": why})
    return True


def stop_solving(service: Any, task_id: str, why: str) -> None:
    """Cancel the task's challenges and the browser work done for them."""
    if hasattr(service, "captcha"):
        service.captcha.cancel_challenges_for_task(task_id)
    module = sys.modules.get("engine.browser_solver")
    stopped = module.solver_daemon.cancel_task(task_id) if module is not None else 0
    if stopped:
        telemetry_bus.record(level="INFO", subsystem="engine:captcha", tier="engine",
                             message=f"[SOLVER_CANCELLED] Stopped {stopped} browser solve(s): {why}",
                             context={"task_id": task_id, "stopped": stopped, "reason": why})
