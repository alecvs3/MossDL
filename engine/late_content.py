"""Some pages say "please wait" and add the download, or move on, a few seconds later. Wait for that, and only for that."""

from __future__ import annotations

import asyncio
import json
import re
from typing import Any

from .telemetry import telemetry_bus

MAX_WAIT = 10.0
POLL = 0.25
STABILITY_MAX_WAIT = 3.0
POST_GATE_STABILITY_MAX_WAIT = 6.0
STABILITY_QUIET_S = 0.35
STABILITY_POLL = 0.12

_SCRIPT_TAG_RE = re.compile(r"<script\b(?P<attrs>[^>]*)>(?P<body>.*?)</script>", re.I | re.S)
_JSON_SCRIPT_TYPE_RE = re.compile(r'\btype\s*=\s*["\']?application/json["\'\s>]', re.I)
_APP_SCRIPT_RE = re.compile(
    r"""<script\b[^>]*(?:type\s*=\s*["']?(?:module|[0-9a-f]{12,}-(?:module|text/javascript))["'\s>]|data-page\s*=|src\s*=\s*["'][^"']+)""",
    re.I,
)
_NON_APP_SCRIPT_SRC_RE = re.compile(
    r"(?:beacon|analytics|gtag|googletagmanager|adsbygoogle|cloudflareinsights|doubleclick|googlesyndication)",
    re.I,
)
_BODY_RE = re.compile(r"<body\b[^>]*>(?P<body>.*)</body>", re.I | re.S)
_INVISIBLE_BLOCK_RE = re.compile(
    r"<!--.*?-->|<(?:script|style|noscript|template)\b[^>]*>.*?</(?:script|style|noscript|template)>",
    re.I | re.S,
)
_TAG_RE = re.compile(r"<[^>]+>")

_STABILITY_SIG = r"""() => {
  const ready = document.readyState || 'loading';
  const links = document.querySelectorAll('a[href]').length;
  const controls = document.querySelectorAll('button, input[type=submit], input[type=button], [role=button], form').length;
  const textLen = (document.body && document.body.innerText || '').trim().length;
  const hasAppScripts = [...document.scripts].some((s) => {
    const t = (s.getAttribute('type') || '').toLowerCase().trim();
    const src = (s.getAttribute('src') || '').trim();
    return t === 'module' || /-module$/.test(t) || /-text\/javascript$/.test(t) || s.hasAttribute('data-page')
      || Boolean(src && !/beacon|analytics|gtag|googletagmanager|adsbygoogle|cloudflareinsights/i.test(src));
  });
  const emptyWithScripts = links === 0 && controls === 0 && textLen < 40 && hasAppScripts;
  return {ready, url: location.href, sig: `${links}:${controls}:${Math.floor(textLen / 64)}`, emptyWithScripts};
}"""


async def wait_for_link_stability(
    page: Any,
    *,
    max_wait: float = STABILITY_MAX_WAIT,
    quiet_seconds: float = STABILITY_QUIET_S,
    poll: float = STABILITY_POLL,
) -> float:
    """Wait until interactive links/controls stop changing instead of blocking 4s on networkidle.

    Ad beacons, analytics, and persistent sockets keep Playwright's `networkidle`
    waiting until timeout on real pages. Sampling DOM link/control stability lets
    already-rendered pages finish in ~0.35s while still giving SPAs up to `max_wait`
    seconds to hydrate.
    """
    waited = 0.0
    last_sig: str | None = None
    last_url: str | None = None
    stable_for = 0.0
    while waited < max_wait:
        try:
            state = await page.evaluate(_STABILITY_SIG)
        except Exception:
            # Page may be mid-navigation; treat as unstable and re-check.
            last_sig = None
            last_url = None
            stable_for = 0.0
            await asyncio.sleep(poll)
            waited += poll
            continue
        if isinstance(state, dict):
            sig = str(state.get("sig") or "")
            ready = str(state.get("ready") or "loading")
            cur_url = str(state.get("url") or "")
            empty_with_scripts = bool(state.get("emptyWithScripts"))
            if cur_url and last_url is not None and cur_url != last_url:
                # Document navigated (e.g. post-PoW redirect): restart stability window.
                last_sig = None
                stable_for = 0.0
            last_url = cur_url or last_url
            if ready != "loading" and not empty_with_scripts and last_sig is not None and sig == last_sig:
                stable_for += poll
                if stable_for >= quiet_seconds:
                    return waited
            else:
                last_sig = sig if not empty_with_scripts else None
                stable_for = 0.0
        await asyncio.sleep(poll)
        waited += poll
    return waited

# Visible text only, and only when no main-content download control is there yet:
# ignore chrome/nav "Downloads" links and wait out AJAX "Wait..." / "Loading..." containers.
_LOOK = r"""() => {
  const chromeSel = 'nav, header, footer, aside, [role="navigation"], [role="banner"], [role="contentinfo"]';
  const inChrome = (el) => Boolean(el && el.closest && el.closest(chromeSel));
  const shown = (el) => { const r = el.getBoundingClientRect(); return r.width > 2 && r.height > 2; };
  const readyState = document.readyState || 'loading';
  const text = (document.body && document.body.innerText || '').slice(0, 20000);
  const waitRe = /please wait|\bwait(?:\.{2,3}|…)|just a moment|one moment|preparing|generating|getting your|loading(?:\s+available\s+downloads|\.{2,3}|…)?|(?:download|link|file)[^.\n]{0,40}\b(?:will|continues?|starts?|begins?|appears?|ready in)\b/i;
  const waiting = waitRe.test(text);
  // Check specifically if a main-content download container still shows a loading/wait placeholder.
  const dlBoxes = [...document.querySelectorAll('[id*="download" i], [class*="download" i], [id*="avail" i]')].filter((el) => shown(el) && !inChrome(el));
  const dlBoxWaiting = dlBoxes.some((el) => {
    const t = (el.innerText || '').trim();
    return t.length > 0 && t.length < 220 && /\b(?:wait(?:\.{2,3}|…)?|loading)\b/i.test(t) && !el.querySelector('a[href^="http"], a[href*="/download"], a[href*="/get"]');
  });
  const allControls = [...document.querySelectorAll('a[href], button, input[type=submit], input[type=button], [role=button]')].filter(shown);
  const contentControls = allControls.filter((el) => !inChrome(el));
  const controls = contentControls.length ? contentControls : allControls;
  const file = /\.(?:zip|exe|msi|7z|rar|dmg|pkg|deb|rpm|appimage|apk|iso|jar|tar|gz|xz|pdf|epub|mp4|mkv|mp3)(?:$|[?#])/i;
  const isAnchorJump = (el) => {
    const raw = (el.getAttribute && el.getAttribute('href') || '').trim();
    return raw.startsWith('#') || raw.toLowerCase().startsWith('javascript:');
  };
  const ready = !dlBoxWaiting && controls.some((el) => !el.disabled && !isAnchorJump(el) && (/download|get file|continue to/i.test(el.innerText || el.value || el.getAttribute('aria-label') || '') || file.test(el.href || '')));
  // A page with nothing on it but a scripted redirect is on its way somewhere else.
  const script = [...document.scripts].map((el) => el.src ? '' : el.textContent).join('\n').slice(0, 60000);
  const leaving = !allControls.length && text.trim().length < 300 && /setTimeout\s*\([\s\S]{0,350}?location(?:\.href|\.replace|\.assign)?\s*[=(]/.test(script);
  // A page that is still parsing HTML or showing an empty SPA shell with app scripts
  // (e.g. immediately after a PoW redirect or behind Cloudflare Rocket Loader) must not
  // exit early as "no_longer_waiting".
  const hasAppScripts = [...document.scripts].some((s) => {
    const t = (s.getAttribute('type') || '').toLowerCase().trim();
    const src = (s.getAttribute('src') || '').trim();
    return t === 'module' || /-module$/.test(t) || /-text\/javascript$/.test(t) || s.hasAttribute('data-page')
      || Boolean(src && !/beacon|analytics|gtag|googletagmanager|adsbygoogle|cloudflareinsights/i.test(src));
  });
  const hydrating = readyState === 'loading' || (!allControls.length && text.trim().length < 40 && hasAppScripts);
  return {waiting: dlBoxWaiting || waiting || leaving || hydrating, ready: ready && !hydrating};
}"""


def is_incomplete_spa_shell(html: str, elements: list[Any]) -> str:
    """Return a reason tag if `html` looks like an unhydrated/truncated SPA shell, else `""`.

    Ignores metadata-only synthetic entries (`structured-media`) so an empty body
    with only an `og:image`/JSON-LD cover image is still recognized as incomplete.
    """
    if not html:
        return "empty_html"
    has_real_dom_element = any(
        "structured-media" not in (getattr(el, "element_classes", None) or ())
        for el in (elements or ())
    )
    if has_real_dom_element:
        return ""

    for m in _SCRIPT_TAG_RE.finditer(html[:500_000]):
        attrs = m.group("attrs") or ""
        if not _JSON_SCRIPT_TYPE_RE.search(attrs + " "):
            continue
        body = (m.group("body") or "").strip()
        if body.startswith(("{", "[")):
            try:
                json.loads(body)
            except ValueError:
                return "truncated_json_script"

    has_app_script = any(
        not _NON_APP_SCRIPT_SRC_RE.search(m.group(0))
        for m in _APP_SCRIPT_RE.finditer(html[:250_000])
    )
    if not has_app_script:
        return ""

    body_match = _BODY_RE.search(html)
    body_html = body_match.group("body") if body_match else html
    visible = _INVISIBLE_BLOCK_RE.sub(" ", body_html)
    visible = _TAG_RE.sub(" ", visible)
    if len(" ".join(visible.split())) < 40:
        return "unhydrated_empty_body"
    return ""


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
