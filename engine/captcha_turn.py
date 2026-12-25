"""Whose turn a CAPTCHA is: the app's, while a solver runs or is about to, or the user's.

The task's `user_challenge.solver_active` and the challenge's `coordinator_state`
carry the answer from the moment the task starts to wait, so the UI shows
"Solving CAPTCHA" or asks the user, and never one after the other by accident.
"""
from __future__ import annotations

from typing import Any

from . import challenge_lifecycle as lifecycle

PENDING, MANUAL = "clearcote_pending", "manual_required"
_OPEN = frozenset({lifecycle.DETECTED, lifecycle.PARKED, lifecycle.ROUTING, lifecycle.SOLVING, lifecycle.MANUAL})


def second_try(service: Any, challenge: Any) -> str | None:
    """Why the app will not press "Solve CAPTCHA" itself for this challenge, or None when it will."""
    if not service._captcha_auto_solve_enabled():
        return "auto_solve_off"
    if challenge.id in getattr(service, "_captcha_auto_solve_attempted", ()):
        return "already_tried"
    if (challenge.params or {}).get("image_data"):
        return "image_code"  # the browser cannot type a picture's text
    return None if service.captcha.browser_ready() else "no_browser"


def app_solves(service: Any, challenge: Any) -> bool:
    """Will the app work on this new challenge without the user?"""
    if service.captcha.host_skipped(challenge.provider_id):
        return False
    return second_try(service, challenge) is None or bool(service.captcha.plan(challenge, log=False).automated)


def follow(task: Any, coordinator_state: str, params: dict[str, Any]) -> bool:
    """Keep the waiting task's flag equal to the coordinator's; True when it just became the user's turn."""
    state = (params.get("lifecycle") or {}).get("state", lifecycle.DETECTED)
    if task.state != "needs_user" or state not in _OPEN:
        return False  # answered or closed: the task's next outcome speaks for itself
    before = task.user_challenge if isinstance(task.user_challenge, dict) else {}
    if before.get("id", params.get("challenge_id")) != params.get("challenge_id", before.get("id")):
        return False
    solving = coordinator_state != MANUAL
    task.user_challenge = {**before, "solver_active": solving}
    return bool(before.get("solver_active")) and not solving


def give_up(service: Any, task: Any, challenge: Any, reason: str) -> None:
    """The solver did not manage it: the challenge and its task now wait for the user."""
    if challenge is not None:
        service.captcha.require_manual(challenge, reason)
    if task is None:
        return
    current = service.store.get(task.id) or task
    current.user_challenge = {**(current.user_challenge or {}), "solver_active": False, "solver_error": reason}
    service.store.save(current)
    service.events.emit("TaskUpdated", current.id, {"user_challenge": current.user_challenge})
