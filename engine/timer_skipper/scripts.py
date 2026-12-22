"""Self-contained JS snippets for visibility keep-alive, virtual clock, and DOM wait.

Each builder produces idempotent, minimal JS with explicit teardown so pages
are never left in a mutated state after the countdown finishes.
"""

from __future__ import annotations


def build_keepalive_script() -> str:
    """L0: Keep background/unfocused tabs reporting visible and focused.

    Safe baseline — does not touch clocks or schedulers.
    """
    return """() => {
  if (window.__mossdlKeepAliveInstalled) return true;
  window.__mossdlKeepAliveInstalled = true;
  const def = (obj, prop, val) => {
    try {
      Object.defineProperty(obj, prop, { get: () => val, configurable: true });
    } catch (_) {}
  };
  def(document, 'hidden', false);
  def(document, 'webkitHidden', false);
  def(document, 'visibilityState', 'visible');
  def(document, 'webkitVisibilityState', 'visible');
  try {
    document.hasFocus = () => true;
  } catch (_) {}
  const stop = (ev) => {
    try { ev.stopImmediatePropagation(); } catch (_) {}
  };
  for (const name of ['visibilitychange', 'webkitvisibilitychange', 'blur', 'pagehide']) {
    window.addEventListener(name, stop, true);
    document.addEventListener(name, stop, true);
  }
  return true;
}"""


def build_fastforward_script(
    *,
    speed_factor: int = 20,
    max_wall_ms: int = 2000,
    floor_ms: int = 4,
) -> str:
    """L2: Temporarily accelerate schedulers and clocks in lockstep.

    Only inject after :meth:`TimerDetector.classify_page` confirms
    ``can_fast_forward=True``.  Exposes ``window.__mossdlTimerRestore()`` and
    auto-restores after ``max_wall_ms`` real milliseconds.
    """
    factor = max(2, min(100, int(speed_factor)))
    wall_cap = max(250, min(10_000, int(max_wall_ms)))
    min_delay = max(1, min(50, int(floor_ms)))
    return f"""() => {{
  if (window.__mossdlTimerRestore) return true;
  const FACTOR = {factor};
  const WALL_CAP = {wall_cap};
  const FLOOR_MS = {min_delay};

  const origSetTimeout = window.setTimeout.bind(window);
  const origSetInterval = window.setInterval.bind(window);
  const origDateNow = Date.now;
  const OrigDate = window.Date;
  const origPerfNow = performance.now.bind(performance);
  const origRAF = window.requestAnimationFrame ? window.requestAnimationFrame.bind(window) : null;

  const startRealDate = origDateNow();
  const startRealPerf = origPerfNow();
  let active = true;
  let capTimerId = null;

  const virtualDateNow = () => active
    ? Math.floor(startRealDate + (origDateNow() - startRealDate) * FACTOR)
    : origDateNow();
  const virtualPerfNow = () => active
    ? startRealPerf + (origPerfNow() - startRealPerf) * FACTOR
    : origPerfNow();
  const scaleDelay = (ms) => {{
    const n = Number(ms);
    if (!Number.isFinite(n) || n <= FLOOR_MS) return n;
    return Math.max(FLOOR_MS, Math.floor(n / FACTOR));
  }};

  window.setTimeout = function(fn, delay, ...args) {{
    return origSetTimeout(fn, active ? scaleDelay(delay) : delay, ...args);
  }};
  window.setInterval = function(fn, delay, ...args) {{
    return origSetInterval(fn, active ? scaleDelay(delay) : delay, ...args);
  }};
  Date.now = virtualDateNow;
  performance.now = virtualPerfNow;

  function PatchedDate(...args) {{
    if (!(this instanceof PatchedDate)) {{
      return new OrigDate(virtualDateNow()).toString();
    }}
    if (args.length === 0) return new OrigDate(virtualDateNow());
    return new OrigDate(...args);
  }}
  PatchedDate.now = virtualDateNow;
  PatchedDate.parse = OrigDate.parse.bind(OrigDate);
  PatchedDate.UTC = OrigDate.UTC.bind(OrigDate);
  PatchedDate.prototype = OrigDate.prototype;
  window.Date = PatchedDate;

  if (origRAF) {{
    window.requestAnimationFrame = function(cb) {{
      return origRAF(() => cb(virtualPerfNow()));
    }};
  }}

  const restore = () => {{
    if (!active) return;
    active = false;
    if (capTimerId !== null) {{
      try {{ clearTimeout(capTimerId); }} catch (_) {{}}
      capTimerId = null;
    }}
    window.setTimeout = origSetTimeout;
    window.setInterval = origSetInterval;
    Date.now = origDateNow;
    window.Date = OrigDate;
    performance.now = origPerfNow;
    if (origRAF) window.requestAnimationFrame = origRAF;
    delete window.__mossdlTimerRestore;
  }};
  window.__mossdlTimerRestore = restore;
  capTimerId = origSetTimeout(restore, WALL_CAP);
  return true;
}}"""


def build_mutation_wait_script(*, timeout_ms: int = 2500) -> str:
    """L3: Resolve as soon as a download/skip/continue control becomes active."""
    cap = max(200, min(15_000, int(timeout_ms)))
    return f"""() => new Promise((resolve) => {{
  const ACTION_RE = /\\b(download|get\\s+link|skip\\s+ad|continue|proceed|start\\s+download)\\b/i;
  const isReady = (el) => {{
    if (!el || el.disabled) return false;
    const style = window.getComputedStyle ? window.getComputedStyle(el) : null;
    if (style && (style.display === 'none' || style.visibility === 'hidden' || style.pointerEvents === 'none')) {{
      return false;
    }}
    const rect = el.getBoundingClientRect ? el.getBoundingClientRect() : null;
    if (rect && (rect.width < 2 || rect.height < 2)) return false;
    const txt = ((el.innerText || el.value || el.getAttribute('aria-label') || '') + '').trim();
    if (!ACTION_RE.test(txt)) return false;
    if (el.tagName === 'A') {{
      const href = (el.getAttribute('href') || '').trim();
      if (!href || href === '#' || href.toLowerCase().startsWith('javascript:')) return false;
    }}
    return true;
  }};
  const snapshotDisabled = () => {{
    const set = new Set();
    for (const el of document.querySelectorAll('a, button, input[type="submit"], input[type="button"]')) {{
      if (!isReady(el)) set.add(el);
    }}
    return set;
  }};
  const initiallyLocked = snapshotDisabled();
  const done = (unlocked, reason) => {{
    clearTimeout(timer);
    if (observer) observer.disconnect();
    resolve({{ unlocked, reason }});
  }};
  const check = () => {{
    for (const el of initiallyLocked) {{
      if (isReady(el)) {{
        return done(true, 'locked_control_enabled');
      }}
    }}
    for (const el of document.querySelectorAll('a, button, input[type="submit"], input[type="button"]')) {{
      if (!initiallyLocked.has(el) && isReady(el)) {{
        return done(true, 'new_control_appeared');
      }}
    }}
  }};
  const observer = new MutationObserver(check);
  observer.observe(document.documentElement || document.body, {{
    childList: true,
    subtree: true,
    attributes: true,
    attributeFilter: ['disabled', 'href', 'class', 'style', 'aria-disabled'],
  }});
  const timer = setTimeout(() => done(false, 'timeout'), {cap});
  check();
}})"""
