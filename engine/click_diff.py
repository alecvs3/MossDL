"""Causal post-click diffing, composed shadow/iframe click guard, and safelink helpers.

Implements license-clean patterns from Playwright (Apache-2.0), browser-use (MIT),
and AdsBypasser (BSD-3-Clause) in one small module outside `button_follower.py`:
  - H2/H3/H5: Composed-tree cross-shadow & cross-iframe hit testing, instant-center
    scroll fallback, and spec-exact disabled/inert/fieldset checks for the raw-JS
    click fallback (main-page clicks continue using Patchright's native `click()`).
  - H6: Multi-frame no-op-filtered MutationObserver probe (200ms per-element style
    debounce) and deterministic causal `ClickEffect` classifier.
  - H10: Strict raw-attribute `is_real_http_href` guard and URL-safe padded base64
    + HTML-entity URL decoding for safelink/countdown resolution.
"""
from __future__ import annotations

import base64
import html
import re
from dataclasses import dataclass
from typing import Any, Callable

from .follow_guards import detect_disabled_blocker, detect_revealed_collection

# H6 (browser-use MIT): Multi-frame no-op-filtered MutationObserver probe.
# Ignores identical attribute rewrites (oldValue === currentValue) and debounces
# per-element `style` ticks via a 200ms WeakMap so real menus register while CSS
# animations stay quiet.
CLICK_PROBE_INSTALL_JS = """() => {
  const now = () => performance.now();
  const rootWin = window;
  if (!rootWin.__mossProbe) {
    const state = { doc: Math.random(), n: 0, lastAt: now(), styled: new WeakMap(), hooked: new WeakSet() };
    const bump = () => { state.n++; state.lastAt = now(); };
    const hookDoc = (doc, isNewFrame) => {
      if (!doc || state.hooked.has(doc)) return;
      state.hooked.add(doc);
      if (isNewFrame) bump();
      try {
        const mo = new MutationObserver((records) => {
          const t = now();
          for (const r of records) {
            if (r.type === 'attributes') {
              const cur = r.target.getAttributeNS(r.attributeNamespace, r.attributeName);
              if (r.oldValue === cur) continue;
              if (r.attributeName === 'style') {
                const prev = state.styled.get(r.target) || 0;
                state.styled.set(r.target, t);
                if (t - prev < 200) continue;
              }
            }
            bump();
            break;
          }
        });
        if (doc.documentElement) {
          mo.observe(doc.documentElement, { subtree: true, childList: true, attributes: true, attributeOldValue: true, characterData: true });
        }
        doc.addEventListener('input', bump, true);
        doc.addEventListener('change', bump, true);
      } catch (_) {}
      try {
        const win = doc.defaultView;
        if (win && win.frames) {
          for (let i = 0; i < win.frames.length; i++) {
            try { hookDoc(win.frames[i].document, true); } catch (_) {}
          }
        }
      } catch (_) {}
    };
    hookDoc(document, false);
    rootWin.__mossProbe = { state, hookDoc };
  } else {
    rootWin.__mossProbe.hookDoc(document, false);
  }
  const s = rootWin.__mossProbe.state;
  return { doc: s.doc, url: location.href, n: s.n, idle_ms: Math.max(0, Math.round(now() - s.lastAt)) };
}"""


# H2/H3/H5 (Playwright Apache-2.0 + browser-use MIT): Hardened raw-JS click fallback
# for elements inside shadow DOM or same-origin iframes where Patchright's main-frame
# locator click isn't used.
COMPOSED_CLICK_JS = """(idx, liveElement) => {
  const target = String(idx);
  const findEl = (root) => {
    if (!root) return null;
    const hit = root.querySelector('[data-tm-candidate="' + target + '"]');
    if (hit) return hit;
    for (const node of root.querySelectorAll('*')) {
      if (node.shadowRoot) {
        const s = findEl(node.shadowRoot);
        if (s) return s;
      }
      if (node.tagName === 'IFRAME') {
        try {
          const doc = node.contentDocument;
          if (doc) {
            const f = findEl(doc);
            if (f) return f;
          }
        } catch (_) {}
      }
    }
    return null;
  };
  const parentOrHost = (n) => {
    if (!n) return null;
    if (n.parentElement) return n.parentElement;
    const root = n.getRootNode ? n.getRootNode() : null;
    return root && root.host ? root.host : null;
  };
  const isDisabledOrInert = (el) => {
    if (el.disabled) return true;
    const fs = el.closest ? el.closest('fieldset[disabled]') : null;
    if (fs) {
      const legend = fs.querySelector(':scope > legend');
      if (!legend || !legend.contains(el)) return true;
    }
    for (let cur = el; cur; cur = parentOrHost(cur)) {
      if (cur.hasAttribute && cur.hasAttribute('inert')) return true;
      const aria = cur.getAttribute ? cur.getAttribute('aria-disabled') : null;
      if (aria === 'true') return true;
      if (aria === 'false') break;
    }
    return false;
  };
  const composedContains = (ancestor, node) => {
    for (let cur = node; cur; cur = cur.assignedSlot || parentOrHost(cur)) {
      if (cur === ancestor) return true;
    }
    return false;
  };
  const hitOk = (el, win) => {
    const r = el.getBoundingClientRect();
    if (r.width <= 0 || r.height <= 0) return { ok: false, blocker: 'zero_box' };
    const cx = r.left + r.width / 2;
    const cy = r.top + r.height / 2;
    const roots = [];
    for (let cur = el; cur; ) {
      const root = cur.getRootNode ? cur.getRootNode() : document;
      roots.push(root);
      cur = root && root.host ? root.host : null;
    }
    roots.reverse();
    let hit = null;
    for (let i = 0; i < roots.length; i++) {
      const root = roots[i];
      if (!root || !root.elementsFromPoint) continue;
      const stack = root.elementsFromPoint(cx, cy) || [];
      const single = root.elementFromPoint ? root.elementFromPoint(cx, cy) : null;
      if (single && stack[0] !== single) {
        try {
          if (win.getComputedStyle(single).display === 'contents') stack.unshift(single);
        } catch (_) {}
      }
      hit = stack[0] || single;
      if (!hit) return { ok: false, blocker: 'offscreen' };
      if (i + 1 < roots.length && roots[i + 1].host && !composedContains(roots[i + 1].host, hit)) {
        return { ok: false, blocker: (hit.tagName || '') + '.' + (hit.className || '').toString().slice(0, 40) };
      }
    }
    if (hit && (composedContains(el, hit) || (hit.tagName === 'LABEL' && hit.contains(el)))) {
      return { ok: true, blocker: '' };
    }
    return { ok: false, blocker: hit ? (hit.tagName || '') + '#' + (hit.id || '') : 'unknown' };
  };

  const el = liveElement || findEl(document);
  if (!el) return { clicked: false, reason: 'missing' };
  if (typeof el.tagName === 'string' && el.tagName.toLowerCase() === 'input' && (el.type || '').toLowerCase() === 'file') {
    return { clicked: false, reason: 'file_input_blocked' };
  }
  if (isDisabledOrInert(el)) return { clicked: false, reason: 'disabled' };

  const doc = el.ownerDocument || document;
  const win = doc.defaultView || window;
  // Scroll parent iframes into view first so Chromium does not throttle layout/rAF
  try {
    let w = win;
    while (w && w.frameElement) {
      w.frameElement.scrollIntoView({ block: 'center', inline: 'center', behavior: 'instant' });
      w = w.parent;
    }
    el.scrollIntoView({ block: 'center', inline: 'center', behavior: 'instant' });
  } catch (_) {}

  const h = hitOk(el, win);
  if (!h.ok && h.blocker !== 'offscreen') {
    try { el.scrollIntoView({ block: 'end', inline: 'end', behavior: 'instant' }); } catch (_) {}
  }

  if (typeof el.tagName === 'string' && el.tagName.toLowerCase() === 'a' && el.href && el.target === '_blank') {
    el.target = '_self';
  }
  if (typeof el.click === 'function') el.click();
  else el.dispatchEvent(new MouseEvent('click', { bubbles: true, cancelable: true, composed: true, view: win }));
  return { clicked: true, reason: h.ok ? 'ok' : ('fallback:' + h.blocker) };
}"""


@dataclass(frozen=True)
class ClickEffect:
    kind: str  # DOWNLOAD_STARTED | NAVIGATED | REVEALED_COLLECTION | REVEALED_NEXT_CONTROL | WAIT_STATE | AD_HIJACK | GATE_OR_DEAD | NO_EFFECT
    detail: str = ""
    items: tuple[dict[str, Any], ...] = ()


def classify_click_effect(
    *,
    before_probe: dict[str, Any] | None,
    after_probe: dict[str, Any] | None,
    before_candidates: list[dict[str, Any]],
    after_candidates: list[dict[str, Any]],
    key_fn: Callable[[dict[str, Any]], str],
    download_captured: bool = False,
    popup_blocked_only: bool = False,
    gate_reason: str = "",
) -> ClickEffect:
    """Classify the exact causal effect of a browser click from pre/post diffs."""
    if download_captured:
        return ClickEffect("DOWNLOAD_STARTED")
    if gate_reason:
        return ClickEffect("GATE_OR_DEAD", detail=gate_reason)

    blocker = detect_disabled_blocker(after_candidates)
    if blocker:
        return ClickEffect("GATE_OR_DEAD", detail=blocker)

    b_doc = (before_probe or {}).get("doc")
    a_doc = (after_probe or {}).get("doc")
    b_url = str((before_probe or {}).get("url") or "")
    a_url = str((after_probe or {}).get("url") or "")
    if (b_doc is not None and a_doc is not None and b_doc != a_doc) or (b_url and a_url and b_url != a_url):
        return ClickEffect("NAVIGATED", detail=a_url)

    before_keys = {key_fn(c) for c in before_candidates}
    collection = detect_revealed_collection(after_candidates, before_keys, key_fn=key_fn)
    if collection:
        return ClickEffect("REVEALED_COLLECTION", detail=f"{len(collection)} items", items=tuple(collection))

    newly_enabled = [
        c for c in after_candidates
        if c.get("visible") and not c.get("disabled") and key_fn(c) not in before_keys
    ]
    if newly_enabled:
        return ClickEffect("REVEALED_NEXT_CONTROL", detail=f"{len(newly_enabled)} new", items=tuple(newly_enabled[:10]))

    if popup_blocked_only:
        return ClickEffect("AD_HIJACK", detail="popunder_blocked")

    b_n = int((before_probe or {}).get("n") or 0)
    a_n = int((after_probe or {}).get("n") or 0)
    if a_n > b_n:
        if any(c.get("visible") and c.get("disabled") for c in after_candidates):
            return ClickEffect("WAIT_STATE", detail="dom_mutated_disabled")
        return ClickEffect("REVEALED_NEXT_CONTROL", detail="dom_mutated")

    return ClickEffect("NO_EFFECT")


_PLACEHOLDER_HREF_RE = re.compile(r"^(?:#|javascript:|void\s*\(|about:blank)", re.I)


def is_real_http_href(raw_attr: str, resolved_href: str) -> bool:
    """H10 (AdsBypasser BSD-3-Clause): verify an anchor's raw `href` is not a `#` or `javascript:` placeholder."""
    raw = (raw_attr or "").strip()
    resolved = (resolved_href or "").strip()
    if raw and _PLACEHOLDER_HREF_RE.match(raw):
        return False
    return bool(re.match(r"^https?://", resolved, re.I))


def decode_safelink_url(raw: str) -> str:
    """H10 (AdsBypasser BSD-3-Clause): decode HTML entities and optional URL-safe unpadded base64."""
    s = html.unescape((raw or "").strip())
    if not s:
        return ""
    if re.match(r"^https?://", s, re.I):
        return s
    # Attempt URL-safe padded base64 decode if the payload looks like base64
    if re.fullmatch(r"[A-Za-z0-9+/=_-]{12,4096}", s):
        norm = s.replace("-", "+").replace("_", "/")
        pad = (-len(norm)) % 4
        try:
            decoded = html.unescape(base64.b64decode(norm + ("=" * pad), validate=False).decode("utf-8", errors="ignore").strip())
            if re.match(r"^https?://", decoded, re.I):
                return decoded
        except Exception:
            pass
    return ""
