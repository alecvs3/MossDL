"""Dialogs in the way of a download: which one is on top, whether it is still working, and closing unrelated ones."""

from __future__ import annotations

import asyncio
import re
import time
from typing import Any

from .telemetry import telemetry_bus

MAX_WAIT = 20.0
POLL = 0.3

# The open dialog that covers the page, or null. A cookie bar that calls itself modal but leaves the page usable is not one.
TOP_MODAL_JS = r"""() => {
  const collectModals = (root, acc) => {
    if (!root || !root.querySelectorAll) return;
    for (const el of root.querySelectorAll('[aria-modal=true], dialog[open]')) {
      const r = el.getBoundingClientRect(), s = getComputedStyle(el);
      if (r.width > 2 && r.height > 2 && s.visibility !== 'hidden' && s.display !== 'none' && parseFloat(s.opacity || '1') > 0.1) {
        acc.push(el);
      }
    }
    for (const node of root.querySelectorAll('*')) {
      if (node.shadowRoot) collectModals(node.shadowRoot, acc);
    }
  };
  const open = [];
  collectModals(document, open);
  const ownsHit = (dialog, hit) => {
    if (dialog.contains(hit)) return true;
    const rn = dialog.getRootNode ? dialog.getRootNode() : null;
    if (rn && rn.host && (rn.host === hit || hit.contains(rn.host))) return true;
    return false;
  };
  const W = innerWidth, H = innerHeight;
  const points = [[0.5, 0.5], [0.12, 0.12], [0.88, 0.12], [0.12, 0.88], [0.88, 0.88]];
  // Many sites draw dialogs without saying so: a fixed layer over the whole page, holding a control and little of the text.
  const unlabelled = () => {
    const empty = (el) => !el.children.length && !(el.textContent || '').trim() && parseInt(getComputedStyle(el).zIndex) >= 1000000;
    const under = points.map(([x, y]) => document.elementsFromPoint(W * x, H * y).find((el) => !empty(el)));
    let layer = null;
    for (let e = under[0]; e && e !== document.body && e !== document.documentElement; e = e.parentElement) {
      const r = e.getBoundingClientRect();
      if (getComputedStyle(e).position === 'fixed' && r.width >= W * 0.9 && r.height >= H * 0.9) layer = e;
    }
    if (!layer || !under.every((el) => el && layer.contains(el))) return null;
    const said = (layer.innerText || '').trim().length;
    const control = [...layer.querySelectorAll('a[href], button, input, [role=button], [onclick]')].some((el) => el.getClientRects().length);
    return said && control && said * 2 < (document.body.innerText || '').trim().length ? layer : null;
  };
  if (!open.length) return unlabelled();
  const covers = (el) => {
    for (let e = el; e && e !== document.body && e !== document.documentElement; e = e.parentElement) {
      const r = e.getBoundingClientRect();
      if (getComputedStyle(e).position === 'fixed' && r.width >= W * 0.9 && r.height >= H * 0.9) return true;
    }
    if (el && el.shadowRoot) {
      for (const d of open) {
        if (el.shadowRoot.contains(d)) {
          const r = d.getBoundingClientRect();
          if (getComputedStyle(d).position === 'fixed' && r.width >= W * 0.9 && r.height >= H * 0.9) return true;
        }
      }
    }
    return false;
  };
  const top = open.filter((el) => {
    const r = el.getBoundingClientRect();
    const x = Math.min(Math.max(r.x + r.width / 2, 1), W - 1), y = Math.min(Math.max(r.y + r.height / 2, 1), H - 1);
    // Adverts lay invisible boxes over everything, so take the first dialog under this point.
    for (const hit of document.elementsFromPoint(x, y)) {
      const owner = open.filter((d) => ownsHit(d, hit)).pop();
      if (owner) return owner === el;
    }
    return false;
  }).pop();
  if (!top) return unlabelled();
  if (top.matches('dialog') && top.matches(':modal')) return top;
  const covered = points.filter(([x, y]) => document.elementsFromPoint(W * x, H * y).some((el) => ownsHit(top, el) || covers(el)));
  return covered.length >= 4 ? top : unlabelled();
}"""

# Only an open dialog or alert is read. The same words in a description or comment mean nothing.
_LOOK = r"""() => {
  const topModal = """ + TOP_MODAL_JS + r""";
  const shown = (el) => {
    const r = el.getBoundingClientRect(), s = getComputedStyle(el);
    return r.width > 2 && r.height > 2 && s.visibility !== 'hidden' && s.display !== 'none' && parseFloat(s.opacity || '1') > 0.1;
  };
  const top = topModal();
  const open = top ? [top] : [...document.querySelectorAll('dialog[open], [role=dialog], [role=alertdialog], [aria-modal=true], [role=alert]')].filter(shown);
  const site = location.hostname.replace(/^www\./, '');
  const leaves = (a) => /^https?:$/.test(a.protocol) && !a.hostname.endsWith(site) && !a.hostname.endsWith('altcha.org');
  return {
    dialog_text: open.map((el) => (el.innerText || '').trim()).filter(Boolean).join('\n').slice(0, 1500),
    has_link: open.some((el) => [...el.querySelectorAll('a[href]')].some((a) => shown(a) && (leaves(a) || a.hasAttribute('download')))),
  };
}"""

_BUSY = re.compile(
    r"\b(?:preparing|generating|verifying|verification in progress|please wait|one moment|"
    r"getting your|creating your|fetching|loading|checking (?:this|your) browser)\b", re.I)
_REFUSED = re.compile(
    r"temporarily (?:paused|unavailable|disabled|blocked)|too many (?:requests|downloads|attempts)|"
    r"rate.?limit(?:ed)?\b|(?:please )?(?:try|come) (?:again|back) (?:later|in \d)|retry (?:available )?in \d|"
    r"(?:download|daily|hourly) limit (?:has been )?(?:reached|exceeded)", re.I)
_RETRY_IN = re.compile(
    r"\bin\s+(?:about\s+)?(\d{1,5})\s*(s|secs?|seconds?|m|mins?|minutes?|h|hrs?|hours?)\b", re.I)


def refusal(text: str) -> tuple[str, int | None] | None:
    """The site's own sentence and the seconds it asks for, when a dialog says to come back later."""
    lines = [" ".join(line.split()) for line in text.splitlines()]
    said = [line for line in lines if _REFUSED.search(line)]
    if not said:
        return None
    match = _RETRY_IN.search(" ".join(lines))
    seconds = int(match[1]) * {"s": 1, "m": 60, "h": 3600}[match[2][0].lower()] if match else None
    return said[0][:200], seconds


def refusal_message(sentence: str, seconds: int | None) -> str:
    message = f"The site says: “{sentence}”"
    if seconds is None:
        return message
    if seconds < 90:
        return f"{message} Try again in {seconds} seconds."
    if seconds < 5400:
        return f"{message} Try again in about {-(-seconds // 60)} minutes."
    return f"{message} Try again in about {round(seconds / 3600)} hours."


async def wait_for_dialog(
    page: Any, *, found_event: asyncio.Event | None = None, max_wait: float = MAX_WAIT, poll: float = POLL,
) -> tuple[str, int | None] | None:
    """Wait while an open dialog is preparing a link. Returns the refusal if the site turns the request down."""
    started = time.monotonic()
    outcome = "ready"
    while True:
        try:
            state = await page.evaluate(_LOOK)
        except Exception as exc:  # the page is moving on; the caller reads whatever it becomes
            _log("page_changed", page, started, error=type(exc).__name__)
            return None
        text = state.get("dialog_text") if isinstance(state, dict) else None
        if not isinstance(text, str) or not text:
            return None
        if state.get("has_link") or (found_event is not None and found_event.is_set()):
            break
        turned_down = refusal(text)
        if turned_down:
            _log("refused", page, started, sentence=turned_down[0], retry_seconds=turned_down[1])
            return turned_down
        if not _BUSY.search(text):
            outcome = "idle"
            break
        if time.monotonic() - started >= max_wait:
            outcome = "gave_up"
            break
        await asyncio.sleep(poll)
    _log(outcome, page, started)
    return None


# Declining comes first: a notice is put away, never agreed to when it can be refused.
_CLOSE = r"""(press) => {
  const topModal = """ + TOP_MODAL_JS + r""";
  const top = topModal();
  if (!top) return null;
  const kinds = [/^(?:dismiss|close(?: (?:this )?(?:dialog|modal|popup|window))?|no,? thanks|not now|maybe later|later|skip|decline|reject(?: all)?|[x\u00d7\u2715\u2716])$/i,
                 /^(?:got it|ok(?:ay)?|understood)$/i];
  const name = (el) => (el.innerText || el.value || el.getAttribute('aria-label') || el.title || '').trim();
  const controls = [...top.querySelectorAll('button, [role=button], input[type=button]')].filter((el) => !el.disabled && el.getClientRects().length);
  const control = kinds.map((kind) => controls.find((el) => kind.test(name(el)))).find(Boolean);
  if (press && control) control.click();
  return {text: (top.innerText || '').trim().slice(0, 1500), control: control ? name(control) || 'close' : ''};
}"""
_ABOUT_THE_DOWNLOAD = re.compile(r"\b(?:downloads?|mirrors?|captcha|verif\w+|your (?:file|link))\b", re.I)


async def dismiss_interruption(page: Any, *, unasked: bool, poll: float = 0.1, max_wait: float = 1.5) -> bool:
    """Close an announcement lying over the controls. `unasked`: nothing was pressed yet, so no dialog can be ours."""
    started = time.monotonic()
    try:
        state = await page.evaluate(_CLOSE, False)
        if not isinstance(state, dict):
            return False
        text = str(state.get("text") or "")
        details = {"text": text[:80], "control": state.get("control")}
        if not unasked and (_BUSY.search(text) or _ABOUT_THE_DOWNLOAD.search(text)):
            _log("kept: it is about the download", page, started, **details)
            return False
        if not state.get("control"):
            _log("kept: no way to close it", page, started, **details)
            return False
        await page.evaluate(_CLOSE, True)
        while time.monotonic() - started < max_wait:
            await asyncio.sleep(poll)
            now = await page.evaluate(_CLOSE, False)
            if not isinstance(now, dict) or now.get("text") != text:
                _log("dismissed", page, started, **details)
                return True
        _log("would not close", page, started, **details)
    except Exception as exc:  # the page is moving on; the caller reads whatever it becomes
        _log("page_changed", page, started, error=type(exc).__name__)
    return False


# Advert networks lay an empty box exactly over a download control, or a card drawn in a closed shadow root over the page.
# The press then opens an advert, not the download.
_ADVERT_BOX = r"""(el, disable) => {
  let found = '';
  const r = el.getBoundingClientRect(), hidden = r.top < 0 || r.bottom > innerHeight;
  if (hidden) el.scrollIntoView({block: 'center', behavior: 'instant'});
  for (const hit of hidden ? [] : document.elementsFromPoint(r.x + r.width / 2, r.y + r.height / 2)) {
    if (hit === el || el.contains(hit) || hit.contains(el)) break;
    const s = getComputedStyle(hit);
    if (hit.children.length || (hit.textContent || '').trim() || /^(?:html|body|iframe|img|canvas|video|button|input|label|svg)$/i.test(hit.tagName)) continue;
    const box = hit.getBoundingClientRect(), x = r.x + r.width / 2, y = r.y + r.height / 2;
    const unreadable = x < box.left || x > box.right || y < box.top || y > box.bottom;  // drawn by its closed shadow root
    if (unreadable || (/fixed|absolute/.test(s.position) && parseInt(s.zIndex) >= 1000000)) {
      found = found || hit.outerHTML.slice(0, 160);
      if (disable) hit.style.setProperty('display', 'none', 'important');
    }
  }
  return hidden ? null : found;
}"""


_CHECK_SCRIPT = re.compile(r"^https://challenges\.cloudflare\.com/turnstile/[^?]*api\.js")
_TURNSTILE = r"""() => {
  if (document.querySelector('.g-recaptcha, .h-captcha, iframe[src*="recaptcha"], iframe[src*="hcaptcha"]')) return '';
  const answers = [...document.querySelectorAll('input[name="cf-turnstile-response"]')];
  return !answers.length ? '' : answers.some((el) => el.value) ? 'filled' : 'empty';
}"""


async def advert_over(page: Any, control: Any, *, disable: bool = False) -> bool:
    """Whether the next press on this control goes to an advert laid over it. `disable` switches such boxes off."""
    started = time.monotonic()
    try:
        box = await control.evaluate(_ADVERT_BOX, disable)
        if box is None:  # it was out of view; such boxes follow it a moment later
            await asyncio.sleep(0.3)
            box = await control.evaluate(_ADVERT_BOX, disable)
    except Exception as exc:  # the press itself reports a control that is gone
        _log("control_unreadable", page, started, error=type(exc).__name__)
        return False
    if not isinstance(box, str) or not box:
        return False
    _log("advert box disabled" if disable else "advert box over the control", page, started, box=box)
    return True


async def check_state(page: Any) -> str:
    """The page's Turnstile: "empty" (not answered), "filled", or "" when there is none that we can read."""
    try:
        return await page.evaluate(_TURNSTILE)
    except Exception as exc:  # the page is moving on; the caller reads whatever it becomes
        _log("page_changed", page, time.monotonic(), error=type(exc).__name__)
        return ""


async def reload_listening(page: Any) -> bool:
    """Load the page again so that its own scripts run before the check's: where the check came first, the page never
    heard that it was answered, and a plain reload loses the same race."""
    started, listening = time.monotonic(), asyncio.Event()

    async def after_the_page(route: Any) -> None:
        await listening.wait()
        await route.fallback()

    try:
        await page.route(_CHECK_SCRIPT, after_the_page)
        await page.reload(wait_until="domcontentloaded", timeout=10_000)
        listening.set()
        await page.unroute(_CHECK_SCRIPT, after_the_page)
        _log("answer missed, page loaded again", page, started)
        return True
    except Exception as exc:
        _log("page_changed", page, started, error=type(exc).__name__)
        return False
    finally:
        listening.set()


async def check_passes_itself(page: Any, *, max_wait: float = 10.0, poll: float = 0.5) -> str:
    """"filled" when the page's Turnstile fills in its own answer, as it does for most visitors, "gone" when the page
    put the check away again because it had its answer, and "" when it needs a person or cannot be read."""
    started, waiting = time.monotonic(), False
    while True:
        try:
            seen = await page.evaluate(_TURNSTILE)
        except Exception as exc:  # the page is moving on; the caller reads whatever it becomes
            _log("page_changed", page, started, error=type(exc).__name__)
            return "gone" if waiting else ""
        if seen not in ("empty", "filled"):
            if waiting:
                _log("its check was put away", page, started)
            return "gone" if waiting else ""
        if seen == "filled":
            _log("its check passed by itself", page, started)
            return "filled"
        waiting = True
        if time.monotonic() - started >= max_wait:
            _log("its check needs a person", page, started)
            return ""
        await asyncio.sleep(poll)


def _log(outcome: str, page: Any, started: float, **extra: Any) -> None:
    telemetry_bus.record(
        level="INFO", subsystem="engine:button_follower", tier="engine", message=f"[FOLLOW_DIALOG] {outcome}",
        context={"page": str(getattr(page, "url", "")), "waited_seconds": round(time.monotonic() - started, 2), **extra})
