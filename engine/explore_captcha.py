"""One automatic browser-session attempt before Explore's manual handoff."""
from __future__ import annotations

import asyncio
import base64
import time
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Callable
from urllib.parse import urlsplit

from .captcha import CaptchaChallenge, CaptchaType
from .challenge_routing import route
from .explore_auth import ExploreAuth
from .http_client import clearance_cache
from .telemetry import telemetry_bus


# asyncio.to_thread and run_coroutine_threadsafe carry this binding to the actor.
progress_sink: ContextVar[Callable[[str, dict[str, Any]], None] | None] = ContextVar(
    "explore_solver_progress", default=None)


@contextmanager
def report_verification(service: Any, request_id: str):
    from .activity_history import solver_label

    engine = None
    active = False

    def report(step: str, data: dict[str, Any]) -> None:
        nonlocal engine, active
        if step == "solver_queued":
            active, engine = True, None
        if not active:
            return  # Normal page rendering has no CAPTCHA status.
        if data.get("engine"):
            engine = solver_label(data["engine"])
        payload = {"request_id": request_id, "step": step, "engine": engine}
        service._loop.call_soon_threadsafe(service.events.emit, "ExploreSolverProgress", None, payload)
        if step == "solver_retry":
            active = False

    token = progress_sink.set(report)
    try:
        yield
    finally:
        progress_sink.reset(token)


def explore_auto_solve(service: Any) -> bool:
    prefs = service._ui_settings()["captcha"]
    return bool(prefs.get("captchaMaster") and prefs.get("captchaAutoSolve")
                and prefs.get("captchaAutoSolveExplore", True))


def may_pass_check(service: Any, url: str) -> bool:
    return explore_auto_solve(service) and not service.captcha.host_skipped(urlsplit(url).hostname or "")


def _log(reason: str, **context: Any) -> None:
    telemetry_bus.record(level="INFO", subsystem="engine:explore", tier="engine",
                         message=f"[EXPLORE_CAPTCHA] {reason}", context=context)


async def _solve(manager: Any, challenge: CaptchaChallenge) -> bool:
    # Explore owns the manual prompt. Never park a download challenge in the queue.
    plan = route(challenge, manager.solvers, automation_enabled=True, type_enabled=True)
    for solver in plan.automated:
        try:
            answer = await solver.solve(challenge)
            if answer and answer.get("cookies"):
                # The browser already cached its result with the browser's user agent.
                if solver.solver_id != "automated_browser":
                    clearance_cache.set_clearance(challenge.params["page_url"], answer["cookies"],
                                                  answer.get("user_agent") or "")
                _log("Retrying with session cookies", solver=solver.solver_id)
                return True
            _log(
                "No reusable browser session",
                solver=solver.solver_id,
                success=bool(answer.get("success")) if isinstance(answer, dict) else False,
                has_cookies=bool(answer.get("cookies")) if isinstance(answer, dict) else False,
                has_direct_url=bool(answer.get("direct_url")) if isinstance(answer, dict) else False,
                has_turnstile_token=bool(answer.get("turnstile_token")) if isinstance(answer, dict) else False,
            )
        except Exception as exc:
            _log("Solver failed", solver=solver.solver_id, error=type(exc).__name__)
    _log("Manual verification required", host=challenge.provider_id)
    return False


def run_with_verification(service: Any, url: str, auth: ExploreAuth,
                          action: Callable[[str], dict[str, Any]],
                          may_solve: Callable[[str], bool] = lambda _host: True) -> dict[str, Any]:
    """`may_solve(host)` is asked right before an attempt, so a search can limit how many it makes."""
    result = action("")
    if result.get("verification_tried"):
        return result
    if result.get("gate_type") not in {"captcha_gate", "verification_gate"} and not result.get("captcha"):
        return result
    if not explore_auto_solve(service):
        _log("Automatic verification disabled")
        return result
    target = result.get("verification_url") or result.get("final_url") or result.get("url") or url
    try:
        origin, dest = urlsplit(url), urlsplit(target)
        if dest.scheme not in {"http", "https"} or not dest.hostname or dest.username is not None:
            _log("Invalid verification URL")
            return result
        if service.captcha.host_skipped(dest.hostname):
            _log("Host skipped by user", host=dest.hostname)
            return result
        if not may_solve(dest.hostname):
            return result
        same_origin = (origin.scheme, origin.netloc) == (dest.scheme, dest.netloc)
        challenge = CaptchaChallenge(
            provider_id=dest.hostname, captcha_type=CaptchaType.BROWSER_SESSION, timeout_seconds=35,
            params={"page_url": target, "cookies": auth.merged_cookies(target) if same_origin else {}},
        )
        # Run on the synchronous RPC worker so solver health checks don't block the scheduler.
        if asyncio.run(_solve(service.captcha, challenge)):
            if sink := progress_sink.get():
                sink("solver_retry", {})
            return action(target)
    except Exception as exc:
        _log("Returning to manual verification", error=type(exc).__name__)
    return result


# The app gives a page crawl 180 seconds; the rest is for loading pages.
CODE_SECONDS = 140


def ask_for_code(service: Any, url: str, deadline: float, image: bytes, mime: str, check: Callable[[str], bool]) -> bool:
    """Show an image code on the Captchas page and hand the answer to `check`, which submits it to the site."""
    host = urlsplit(url).hostname or ""
    if not image or not mime.startswith("image/"):
        _log("Image code could not be loaded", host=host, mime=mime)
        return False
    seconds = deadline - time.monotonic()
    if seconds < 20 or service.captcha.host_skipped(host):
        _log("Image code not asked for", host=host, seconds_left=round(seconds))
        return False
    manager = service.captcha
    challenge = CaptchaChallenge(
        provider_id=host, captcha_type=CaptchaType.IMAGE_TEXT, timeout_seconds=seconds,
        params={"page_url": url, "image_data": f"data:{mime};base64,{base64.b64encode(image).decode('ascii')}",
                "person_only": not explore_auto_solve(service), "answer_seconds": seconds},
    )
    if sink := progress_sink.get():
        sink("solver_queued", {})
        sink("code_needed", {})
    try:
        answer = manager.request_solution_sync(challenge)
    except Exception as exc:
        _log("Image code not answered", host=host, error=str(exc))
        manager.skip_challenge(challenge.id)  # take an unanswered code off the page
        return False
    code = str(answer.get("text") or answer.get("token") or "").strip()
    accepted = bool(code) and check(code)
    verdict = manager.verifier.accept if accepted else manager.verifier.reject
    verdict(challenge.id, "the site showed the links" if accepted else "the site asked for another code")
    return accepted
