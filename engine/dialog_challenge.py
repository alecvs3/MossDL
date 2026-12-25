"""Recognise a check that a site draws itself: a picture in the dialog our press opened, to be clicked in the right place.

Turnstile, reCAPTCHA, hCaptcha and typed codes are recognised elsewhere and never reported here. One sign is never enough:
pages mention CAPTCHAs without showing one, and dialogs hold clickable pictures that are only pictures.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from .page_dialog import TOP_MODAL_JS
from .telemetry import telemetry_bus

_SIGNS = r"""() => {
  const top = (""" + TOP_MODAL_JS + r""")();
  if (!top) return null;
  const shown = (el) => {
    const r = el.getBoundingClientRect(), s = getComputedStyle(el);
    return r.width > 2 && r.height > 2 && s.visibility !== 'hidden' && s.display !== 'none' && parseFloat(s.opacity || '1') > 0.1;
  };
  const names = (el) => [el.id, el.getAttribute('class'), el.getAttribute('name'), el.getAttribute('alt'), el.getAttribute('src')].join(' ').slice(0, 400);
  const pictures = [...top.querySelectorAll('img, canvas, input[type=image]')].filter((el) => {
    const r = el.getBoundingClientRect();
    return shown(el) && r.width >= 80 && r.height >= 40 && !el.closest('a[href]')
      && (el.matches('input') || getComputedStyle(el).cursor === 'pointer' || !!el.closest('[onclick]') || el.matches('canvas'));
  });
  const own = /captcha|human[-_ ]?(?:check|verif)|bot[-_ ]?check/i, service = /re-?captcha|hcaptcha|turnstile|funcaptcha|geetest/i;
  const named = (el) => {
    for (let e = el, n = 0; e && n < 4 && e !== top.parentElement; e = e.parentElement, n++) if (own.test(names(e).replace(service, ''))) return true;
    return false;
  };
  const picture = pictures.find(named) || pictures[0] || null;
  const asks = /\b(?:click|tap|press|touch|point)\s+(?:once\s+)?(?:inside|within|in|on)\s+(?:the|a|an|every|each|all)\b/i;
  const about = /\b(?:button|link|below to|enlarge|zoom|full.?size|download|close|here|for (?:details|more)|install)\b/i;
  const lines = (top.innerText || '').split('\n').map((line) => line.trim()).filter(Boolean);
  const instruction = lines.find((line) => line.length <= 160 && asks.test(line) && !about.test(line)) || '';
  const site = location.hostname.replace(/^www\./, '');
  const link = [...top.querySelectorAll('a[href]')].some((a) => shown(a) && /^https?:$/.test(a.protocol)
    && (!a.hostname.endsWith(site) || a.hasAttribute('download') || /download/i.test(a.innerText)));
  // The smallest box with both the instruction and the picture, as a path that still fits after the site redraws it.
  let area = picture;
  while (area && area !== top && instruction && !(area.innerText || '').includes(instruction)) area = area.parentElement;
  const path = [];
  for (let e = area; e; e = e.parentElement) {
    if (e.id && document.querySelectorAll('#' + CSS.escape(e.id)).length === 1) { path.unshift('#' + CSS.escape(e.id)); break; }
    path.unshift(e.parentElement ? `${e.localName}:nth-of-type(${[...e.parentElement.children].filter((c) => c.localName === e.localName).indexOf(e) + 1})` : e.localName);
  }
  return {
    picture: !!picture, named: !!picture && named(picture), instruction,
    link, typed: [...top.querySelectorAll('input:not([type]), input[type=text], input[type=tel], input[type=number]')].some(shown),
    service: !!top.querySelector('.cf-turnstile, .h-captcha, .g-recaptcha, [data-sitekey], iframe[src*=captcha], iframe[src*="challenges.cloudflare.com"]'),
    area: path.join(' > '),
  };
}"""


@dataclass
class PictureChallenge:
    area: str  # a CSS path to the smallest box with the instruction and the picture
    instruction: str


async def find_picture_challenge(page: Any, *, asked: bool, quiet: bool = False) -> PictureChallenge | None:
    """The site's own picture check in the open dialog. `asked`: the dialog came after our press. `quiet`: a repeated look."""
    try:
        seen = await page.evaluate(_SIGNS)
    except Exception as exc:  # the page is moving on; the caller reads whatever it becomes
        _log("unreadable", page, error=type(exc).__name__)
        return None
    if not isinstance(seen, dict):
        return None
    signs = {
        "opened by our press": asked,
        "a picture that can be clicked": bool(seen.get("picture")),
        "asks for a click in it, or is named a check": bool(seen.get("instruction") or seen.get("named")),
        "no link yet": not seen.get("link"),
        "no code to type": not seen.get("typed"),
        "not a known service": not seen.get("service"),
    }
    missing = [name for name, found in signs.items() if not found]
    if not missing:
        instruction = re.sub(r"\s+", " ", str(seen.get("instruction") or "")).strip()
        if not quiet:
            _log("found", page, signs=list(signs), instruction=instruction, area=seen.get("area"))
        return PictureChallenge(str(seen.get("area") or ""), instruction)
    if not quiet and (seen.get("named") or (seen.get("picture") and len(missing) == 1)):
        _log("not one", page, signs=[name for name in signs if name not in missing], missing=missing,
             instruction=str(seen.get("instruction") or "")[:160])
    return None


async def answer(page: Any, challenge: PictureChallenge) -> str:
    """Ask the person in the app. Returns "answered", or why nobody answered."""
    from .live_challenge import answer_on_page, can_ask
    if not can_ask():
        outcome = "unavailable"
    else:
        async def cleared() -> bool:
            return await find_picture_challenge(page, asked=True, quiet=True) is None

        outcome = await answer_on_page(page, page.locator(challenge.area).first, cleared=cleared)
    _log(outcome, page, instruction=challenge.instruction)
    return outcome


def _log(outcome: str, page: Any, **extra: Any) -> None:
    telemetry_bus.record(level="INFO", subsystem="engine:button_follower", tier="engine", message=f"[FOLLOW_PICTURE_CHECK] {outcome}",
                         context={"page": str(getattr(page, "url", "")), **extra})
