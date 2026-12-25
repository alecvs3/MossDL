"""Let the user answer a check on the live page that no solver knows ("tap inside the yellow circle").

The page stays open in the app's browser. The app shows a picture of only the
check; the user's click is pressed at the same place on the page. A click is not
pressed when the check has changed since the picture was taken: the user gets the
new picture instead. The answer is always the user's own.
"""
from __future__ import annotations

import asyncio
import base64
import concurrent.futures
import re
import threading
import time
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, NamedTuple
from urllib.parse import urlsplit

from . import challenge_lifecycle as lifecycle
from .captcha import CaptchaChallenge, CaptchaStatus, CaptchaType
from .explore_captcha import progress_sink
from .telemetry import telemetry_bus

ANSWERED, CANCELLED, TIMED_OUT, UNAVAILABLE = "answered", "cancelled", "timed_out", "unavailable"
# The app gives the whole request 180 seconds; the rest is for the steps before and after.
ASK_UNTIL, MIN_SECONDS = 145.0, 15.0
MAX_PICTURES, MAX_MOVES = 8, 3
MAX_WIDTH, MAX_HEIGHT = 1280, 900
REACT_SECONDS, POLL = 8.0, 0.35

_waiting = threading.Lock()  # one check at a time, for the whole app


class Person:
    """The user behind one request, and how long the request has been waiting for them."""

    def __init__(self, manager: Any, seconds: float = ASK_UNTIL) -> None:
        self.manager = manager
        self.until = time.monotonic() + seconds
        self.gave_up: str | None = None  # skipped or ran out of time: do not ask again for this request
        self._total = 0.0
        self._since: float | None = None

    def waited(self) -> float:
        since = self._since
        return self._total + (time.monotonic() - since if since is not None else 0.0)

    @contextmanager
    def thinking(self):
        self._since = time.monotonic()
        try:
            yield
        finally:
            self._total, self._since = self.waited(), None


# run_coroutine_threadsafe carries this binding to the browser's loop.
_person: ContextVar[Person | None] = ContextVar("live_challenge_person", default=None)


@contextmanager
def person_present(manager: Any, seconds: float = ASK_UNTIL):
    """Requests made inside may ask the user; searches in the background never bind this."""
    person = Person(manager, seconds)
    token = _person.set(person)
    try:
        yield person
    finally:
        _person.reset(token)


def can_ask() -> bool:
    person = _person.get()
    return person is not None and not person.gave_up and not _waiting.locked() and person.until - time.monotonic() >= MIN_SECONDS


def waited_seconds() -> float:
    person = _person.get()
    return person.waited() if person else 0.0


def result_within(future: concurrent.futures.Future, seconds: float) -> Any:
    """`future.result(timeout=seconds)`, where the time the user takes to answer does not count."""
    started = time.monotonic() - waited_seconds()  # time waited before this call is not extra time now

    def remaining() -> float:
        return seconds + waited_seconds() - (time.monotonic() - started)

    while True:
        try:
            return future.result(timeout=max(0.0, remaining()))
        except concurrent.futures.TimeoutError:
            if future.done() or remaining() <= 0:
                raise


class Shot(NamedTuple):
    png: bytes
    x: float
    y: float
    width: float
    height: float
    text: str


@dataclass(frozen=True)
class Click:
    """Where the user clicked, as a share of the picture, so its size on screen does not matter."""

    x: float
    y: float

    @classmethod
    def parse(cls, answer: Any) -> "Click | None":
        try:
            x, y = float(answer["click"]["x"]), float(answer["click"]["y"])
        except (KeyError, TypeError, ValueError):
            return None
        return cls(x, y) if 0 <= x <= 1 and 0 <= y <= 1 else None

    def on(self, shot: Shot) -> tuple[float, float]:
        """The same place on the page, kept inside the check."""
        return (shot.x + min(max(self.x * shot.width, 1), shot.width - 1),
                shot.y + min(max(self.y * shot.height, 1), shot.height - 1))


# Both pictures come from us, so a canvas of the page's own can compare them. A changed countdown
# somewhere is fine; a changed picture, or anything different where the user clicked, is not.
_CHANGED = r"""async ([before, after, click]) => {
  const read = async (b64) => {
    const bytes = Uint8Array.from(atob(b64), (c) => c.charCodeAt(0));
    return createImageBitmap(new Blob([bytes], {type: 'image/png'}));
  };
  const [a, b] = [await read(before), await read(after)];
  if (a.width !== b.width || a.height !== b.height) return true;
  const pixels = (bitmap) => {
    const canvas = document.createElement('canvas');
    canvas.width = bitmap.width; canvas.height = bitmap.height;
    const ctx = canvas.getContext('2d', {willReadFrequently: true});
    ctx.drawImage(bitmap, 0, 0);
    return ctx.getImageData(0, 0, bitmap.width, bitmap.height).data;
  };
  const [p, q] = [pixels(a), pixels(b)];
  const cx = click ? click[0] * a.width : -1, cy = click ? click[1] * a.height : -1, reach = 40;
  let all = 0, near = 0, nearTotal = 0;
  for (let y = 0; y < a.height; y++) for (let x = 0; x < a.width; x++) {
    const i = (y * a.width + x) * 4;
    const differs = Math.max(Math.abs(p[i] - q[i]), Math.abs(p[i + 1] - q[i + 1]), Math.abs(p[i + 2] - q[i + 2])) > 40;
    const close = click && Math.abs(x - cx) <= reach && Math.abs(y - cy) <= reach;
    if (close) nearTotal++;
    if (differs) { all++; if (close) near++; }
  }
  return all / (a.width * a.height) > 0.03 || (nearTotal > 0 && near / nearTotal > 0.03);
}"""


def _log(outcome: str, page: Any, **context: Any) -> None:
    telemetry_bus.record(level="INFO", subsystem="engine:captcha", tier="engine", message=f"[LIVE_CHALLENGE] {outcome}",
                         context={"host": urlsplit(str(getattr(page, "url", ""))).hostname, **context})


async def _shoot(area: Any) -> Shot | None:
    """The check as it looks now, or None when it is not on the page any more."""
    try:
        if not await area.is_visible():
            return None
        png = await area.screenshot(type="png", scale="css", timeout=5000)
        box = await area.bounding_box(timeout=2000)
        text = await area.inner_text(timeout=2000)
    except Exception as exc:  # redrawn or navigated between the calls; the caller looks again
        telemetry_bus.record(level="INFO", subsystem="engine:captcha", tier="engine",
                             message="[LIVE_CHALLENGE] no_picture", context={"error": type(exc).__name__})
        return None
    if not box or box["width"] < 2 or box["height"] < 2:
        return None
    return Shot(png, box["x"], box["y"], box["width"], box["height"], " ".join(text.split()))


async def _changed(page: Any, before: Shot, after: Shot, click: Click | None = None) -> bool:
    if (round(before.width), round(before.height)) != (round(after.width), round(after.height)):
        return True
    if re.sub(r"\d+", "", before.text) != re.sub(r"\d+", "", after.text):  # a countdown may run
        return True
    if before.png == after.png:
        return False
    try:
        return bool(await page.evaluate(_CHANGED, [base64.b64encode(before.png).decode(), base64.b64encode(after.png).decode(),
                                                   [click.x, click.y] if click else None]))
    except Exception as exc:
        _log("not_comparable", page, error=type(exc).__name__)
        return True  # never press on a guess


async def _settled(page: Any, area: Any, seconds: float = 4.0) -> Shot | None:
    """A picture taken once the check has finished drawing."""
    until, last = time.monotonic() + seconds, await _shoot(area)
    while time.monotonic() < until:
        await asyncio.sleep(POLL)
        now = await _shoot(area)
        if last and now and not await _changed(page, last, now):
            return now
        last = now
    return last


async def _ask(person: Person, page: Any, shot: Shot, notice: str | None) -> tuple[CaptchaChallenge, Click | str]:
    """Show the picture in the app and wait for the user's click, or say why there is none."""
    url, seconds = str(page.url), person.until - time.monotonic()
    challenge = CaptchaChallenge(
        provider_id=urlsplit(url).hostname or "", captcha_type=CaptchaType.POSITIONAL_CLICK, timeout_seconds=seconds,
        params={"page_url": url, "image_data": "data:image/png;base64," + base64.b64encode(shot.png).decode(),
                "instruction": shot.text[:300], "notice": notice, "person_only": True, "answer_seconds": seconds})
    try:
        with person.thinking():
            answer = await asyncio.to_thread(person.manager.request_solution_sync, challenge)
    except asyncio.CancelledError:
        person.manager.skip_challenge(challenge.id)  # the request ended: take the picture off the screen
        raise
    except Exception as exc:
        if lifecycle.state_of(challenge) == lifecycle.SKIPPED:
            return challenge, CANCELLED
        if challenge.status != CaptchaStatus.EXPIRED:
            person.manager.skip_challenge(challenge.id)
        _log("not_answered", page, error=str(exc))
        return challenge, TIMED_OUT
    return challenge, Click.parse(answer) or CANCELLED


def _drop(person: Person, challenge: CaptchaChallenge, reason: str) -> None:
    """The click was never pressed, so the site gave no verdict on it."""
    lifecycle.advance(challenge, lifecycle.CANCELLED, reason)
    challenge.status, challenge.error = CaptchaStatus.SKIPPED, reason
    person.manager._persist_challenge(challenge)


async def answer_on_page(page: Any, area: Any, cleared: Callable[[], Awaitable[bool]] | None = None) -> str:
    """Ask the user to click in `area` (a Locator) until the check is gone; see the outcomes above.

    `cleared()` says the site accepted the answer; without it the check counts as
    cleared once `area` is off the page.
    """
    person = _person.get()
    if person is None or not _waiting.acquire(blocking=False):
        _log(UNAVAILABLE, page, reason="nobody to ask" if person is None else "another check is waiting")
        return UNAVAILABLE
    started = time.monotonic()
    try:
        if person.gave_up:
            return person.gave_up
        outcome, detail = await _until_cleared(person, page, area, cleared)
        if outcome in {CANCELLED, TIMED_OUT}:
            person.gave_up = outcome
    finally:
        _waiting.release()
    _log(outcome, page, reason=detail, seconds=round(time.monotonic() - started, 1), thinking=round(person.waited(), 1))
    return outcome


async def _until_cleared(person: Person, page: Any, area: Any,
                         cleared: Callable[[], Awaitable[bool]] | None) -> tuple[str, str]:
    async def is_cleared() -> bool:
        try:
            return await cleared() if cleared else not await area.is_visible()
        except Exception as exc:  # the page is moving on; ask again on the next look
            _log("not_readable", page, error=type(exc).__name__)
            return False

    if person.manager.host_skipped(urlsplit(str(page.url)).hostname or ""):
        return CANCELLED, "the user skips this site"
    report = progress_sink.get() or (lambda _step, _data: None)
    notice, moves = None, 0
    for _picture in range(MAX_PICTURES):
        shot = await _settled(page, area)
        if shot is None:
            return (ANSWERED, "the check went away") if await is_cleared() else (UNAVAILABLE, "no picture of the check")
        if shot.width > MAX_WIDTH or shot.height > MAX_HEIGHT:
            return UNAVAILABLE, "the check is too large to show"
        if person.until - time.monotonic() < MIN_SECONDS:
            return TIMED_OUT, "no time left to ask"
        report("solver_queued", {})
        report("click_needed", {})
        challenge, click = await _ask(person, page, shot, notice)
        if isinstance(click, str):
            return click, "no click"
        report("answer_checking", {})
        now = await _shoot(area)
        if now is None or await _changed(page, shot, now, click):
            _drop(person, challenge, "The check changed before the click")
            notice, moves = "changed", moves + 1
            if moves >= MAX_MOVES:
                return UNAVAILABLE, "the check keeps changing"
            continue
        await page.mouse.click(*click.on(now))
        accepted = await _reaction(page, area, now, is_cleared)
        verifier = person.manager.verifier
        (verifier.accept if accepted else verifier.reject)(
            challenge.id, "the check cleared" if accepted else "the site asked again")
        if accepted:
            return ANSWERED, "the check cleared"
        notice = "again"
    return UNAVAILABLE, "the site kept asking"


async def _reaction(page: Any, area: Any, pressed: Shot, is_cleared: Callable[[], Awaitable[bool]]) -> bool:
    """Wait for what the site does with the click: True when the check cleared, False when it asks again."""
    until = time.monotonic() + REACT_SECONDS
    while time.monotonic() < until:
        await asyncio.sleep(POLL)
        if await is_cleared():
            return True
        now = await _shoot(area)
        if now is not None and await _changed(page, pressed, now):
            # Something new: a mark where the user clicked, a dimmed picture, or the next question.
            await _settled(page, area)
            return await is_cleared()
    return await is_cleared()
