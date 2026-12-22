"""Some pages say "please wait" and add the download a few seconds later. Wait for that, and only for that."""

from __future__ import annotations

import asyncio
from typing import Any

from .telemetry import telemetry_bus

MAX_WAIT = 10.0
POLL = 0.25

# Visible text only, and only when no download control is there yet: "loading" on a finished page costs nothing.
_LOOK = r"""() => {
  const text = (document.body && document.body.innerText || '').slice(0, 20000);
  const waiting = /please wait|just a moment|one moment|preparing|generating|getting your|loading|(?:download|link|file)[^.\n]{0,40}\b(?:will|continues?|starts?|begins?|appears?|ready in)\b/i.test(text);
  const shown = (el) => { const r = el.getBoundingClientRect(); return r.width > 2 && r.height > 2; };
  const controls = [...document.querySelectorAll('a[href], button, input[type=submit], input[type=button], [role=button]')].filter(shown);
  const file = /\.(?:zip|exe|msi|7z|rar|dmg|pkg|deb|rpm|appimage|apk|iso|jar|tar|gz|xz|pdf|epub|mp4|mkv|mp3)(?:$|[?#])/i;
  const ready = controls.some((el) => !el.disabled && (/download|get file|continue to/i.test(el.innerText || el.value || el.getAttribute('aria-label') || '') || file.test(el.href || '')));
  return {waiting, ready};
}"""


async def wait_for_late_content(page: Any, *, max_wait: float = MAX_WAIT, poll: float = POLL) -> float:
    """Seconds spent waiting for a download control on a page that says one is coming."""
    waited = 0.0
    while True:
        try:
            state = await page.evaluate(_LOOK)
        except Exception as exc:  # the page may be moving on by itself; read whatever it becomes
            _log("look_failed", page, waited, error=type(exc).__name__)
            state = {"waiting": True, "ready": False} if waited else {}
        if not isinstance(state, dict) or state.get("ready") or not state.get("waiting"):
            if waited:
                _log("ready" if isinstance(state, dict) and state.get("ready") else "no_longer_waiting", page, waited)
            return waited
        if waited >= max_wait:
            _log("gave_up", page, waited)
            return waited
        await asyncio.sleep(poll)
        waited += poll


def _log(outcome: str, page: Any, waited: float, **extra: Any) -> None:
    telemetry_bus.record(level="INFO", subsystem="engine:explore", tier="engine", message=f"[LATE_CONTENT] {outcome}",
                         context={"page": str(getattr(page, "url", "")), "waited_seconds": round(waited, 2), **extra})
