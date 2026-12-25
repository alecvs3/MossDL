"""Exploratory V5 signals. Sidecar evidence only: nothing here enters policy inputs or records.

before(): look of every visible control, a page screenshot and a crop of the chosen one.
after():  tabs opened, where the click landed, the redirect chain and the file's first bytes.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

from engine.button_follower import is_ad_domain

from .v5_hop_recorder import redact_url

log = logging.getLogger(__name__)
_MAGIC = ((b"PK\x03\x04", "zip"), (b"MZ", "exe"), (b"Rar!", "rar"), (b"7z\xbc\xaf", "7z"), (b"%PDF", "pdf"),
          (b"\x1f\x8b", "gzip"), (b"\xfd7zXZ", "xz"), (b"BZh", "bzip2"), (b"\xd0\xcf\x11\xe0", "msi/ole"),
          (b"\x89PNG", "png"), (b"\xff\xd8\xff", "jpeg"), (b"d8:announce", "torrent"), (b"\x7fELF", "elf"),
          (b"BPS1", "bps"), (b"PATCH", "ips"))

# GitHub lazy-loads release files only once scrolled into view, so an opened list stays empty.
LOAD_GITHUB_ASSETS = """async () => {
  const lazy = [...document.querySelectorAll('include-fragment[src*="/expanded_assets/"]')].slice(0, 5);
  for (const f of lazy) { const d = f.closest('details'); if (d) d.open = true; f.setAttribute('loading', 'eager'); }
  for (let i = 0; i < 25 && lazy.some(f => f.isConnected); i++) await new Promise(r => setTimeout(r, 200));
  return [lazy.length, lazy.filter(f => f.isConnected).length];
}"""

_LOOK = """(wanted) => {
  const AD = /(^|[-_ ])(ads?|advert\\w*|adsense|sponsor\\w*|banner|promo\\w*|dfp|taboola|outbrain)([-_ ]|$)/i;
  const rgb = s => (s.match(/[\\d.]+/g) || []).map(Number);
  const bg = el => { for (let e = el; e; e = e.parentElement) { const c = rgb(getComputedStyle(e).backgroundColor);
    if (c.length === 3 || c[3] > 0.1) return c.slice(0, 3); } return [255, 255, 255]; };
  const lum = c => { const v = c.slice(0,3).map(x => (x /= 255) <= .03928 ? x / 12.92 : ((x + .055) / 1.055) ** 2.4);
    return .2126 * v[0] + .7152 * v[1] + .0722 * v[2]; };
  const count = {}; const nodes = [...document.querySelectorAll('[data-tm-candidate]')];
  for (const el of nodes) if (el.href) count[el.href] = (count[el.href] || 0) + 1;
  const out = {};
  for (const el of nodes) {
    const r = el.getBoundingClientRect(), i = +el.getAttribute('data-tm-candidate');
    if (r.width < 3 || r.height < 3 || !wanted.includes(i)) continue;
    const st = getComputedStyle(el), b = bg(el), f = rgb(st.color).slice(0, 3), l1 = lum(b), l2 = lum(f);
    const x = r.left + r.width / 2, y = r.top + r.height / 2, inView = x >= 0 && y >= 0 && x < innerWidth && y < innerHeight;
    const top = inView ? document.elementFromPoint(x, y) : null;
    let ad = 0, hit = ''; for (let e = el, n = 0; e && n < 6; e = e.parentElement, n++) { const m = (e.id + ' ' + (e.getAttribute('class') || '')).match(AD); if (m) { ad = n + 1; hit = m[2]; break; } }
    const img = el.querySelector('img');
    out[i] = { covered: inView ? +!(top && (el.contains(top) || top.contains(el))) : -1, font_px: parseFloat(st.fontSize), bold: +(+st.fontWeight >= 600),
      own_fill: +!/rgba\\(\\d+, \\d+, \\d+, 0\\)/.test(st.backgroundColor), fill: b.map(Math.round),
      contrast: +((Math.max(l1, l2) + .05) / (Math.min(l1, l2) + .05)).toFixed(2),
      saturation: Math.max(...b) ? +((Math.max(...b) - Math.min(...b)) / Math.max(...b)).toFixed(2) : 0,
      image_only: +(!el.innerText?.trim() && !!el.querySelector('img,svg')), ad_ancestor: ad, ad_word: hit, img_alt: (img?.alt || '').slice(0, 80), img_file: (img?.currentSrc || '').startsWith('http') ? new URL(img.currentSrc).pathname.split('/').pop().slice(0, 80) : '', new_tab: +(el.target === '_blank'),
      rel_sponsored: +/sponsored/.test(el.rel || ''), rel_nofollow: +/nofollow/.test(el.rel || ''), download_attr: +el.hasAttribute('download'),
      inline_js: +(el.hasAttribute('onclick') || /^javascript:/i.test(el.getAttribute('href') || '')), same_url_count: count[el.href] || 0,
      width: Math.round(r.width), height: Math.round(r.height), x: Math.round(r.left), y: Math.round(r.top + scrollY) };
  }
  const frames = [...document.querySelectorAll('iframe')].map(f => { const r = f.getBoundingClientRect(); return [f.src, Math.round(r.width), Math.round(r.height)]; }).filter(f => f[1] > 50 && f[2] > 30);
  return [out, frames, document.documentElement.scrollHeight];
}"""


_TIMER = re.compile(r"please wait|wait \d+|\d+\s*(?:s|secs?|seconds?)\b|countdown|(?:generating|preparing|zipping|creating)\b.{0,30}(?:\.\.\.|\u2026|link|download|file)|"
                    r"download (?:will|should) (?:start|begin)|will (?:start|begin) (?:in|shortly|automatically|soon)|starting (?:your )?download", re.I)


async def wait_for_timer(page, done, limit=30.0):
    """After a click, keep listening while the page says a file is on its way.

    Ends on a file, when the wording goes away, or at the limit. Returns None if there was no timer.
    """
    start, phrase = time.monotonic(), None
    while not done.is_set() and time.monotonic() - start < limit:
        try:
            hit = _TIMER.search(await page.evaluate("() => (document.body?.innerText || '').slice(0, 20000)"))
        except Exception as exc:  # the page is navigating, look again
            log.info("V5 timer check retried: %s", type(exc).__name__)
        else:
            if hit is None:
                break
            phrase = phrase or hit.group(0)[:60]
        try:
            await asyncio.wait_for(done.wait(), 0.5)
        except asyncio.TimeoutError:
            continue
    return phrase and dict(phrase=phrase, seconds=round(time.monotonic() - start, 1), file_arrived=done.is_set())


def _place(url):
    host = (urlsplit(url).hostname or "").lower()
    return dict(url=redact_url(url)[0], host=host, ad_domain=bool(host and is_ad_domain(url)))


_FRAME_CONTROLS = """() => [...document.querySelectorAll('a[href],button,[role=button],[onclick]')].map(el => {
  const r = el.getBoundingClientRect(), t = (el.innerText || el.getAttribute('aria-label') || el.querySelector('img')?.alt || '').trim();
  return [t.replace(/\\s+/g, ' ').slice(0, 80), Math.round(r.left), Math.round(r.top), Math.round(r.width), Math.round(r.height)];
}).filter(c => c[3] > 20 && c[4] > 10).slice(0, 12)"""


async def frame_ads(page, limit=12):
    """Controls inside other-site frames, placed on the page. Read only: these are never clicked."""
    out, own = [], (urlsplit(page.url).hostname or "").removeprefix("www.")
    for frame in page.frames[1:]:
        place = _place(frame.url)
        if len(out) >= limit or not place["host"] or place["host"].endswith(own):
            continue
        try:
            async with asyncio.timeout(2):
                box = await (await frame.frame_element()).bounding_box()
                found = await frame.evaluate(_FRAME_CONTROLS) if box and box["width"] > 50 and box["height"] > 30 else []
        except Exception as exc:  # ad frames reload constantly
            out.append(dict(host=place["host"], error=type(exc).__name__))
            continue
        if found:
            out.append(dict(host=place["host"], ad_domain=place["ad_domain"], box=[round(box[k]) for k in ("x", "y", "width", "height")],
                            controls=[dict(text=t, x=x, y=y, width=w, height=h) for t, x, y, w, h in found]))
    return out


def main_redirect(req):
    """True for a redirected page load, ignoring redirects inside embedded (mostly ad) frames."""
    if not req.is_navigation_request() or req.redirected_from is None:
        return False
    try:
        return req.frame.parent_frame is None
    except Exception:  # Playwright has no frame yet while a new tab is loading
        return True


def sniff(url, cookies, referer, user_agent):
    """Read at most 512 bytes, then hang up. The body is never saved or opened."""
    if urlsplit(url).scheme not in ("http", "https"):
        return dict(error="not_http")
    headers = {"Range": "bytes=0-511", "User-Agent": user_agent, "Referer": referer,
               "Cookie": "; ".join(f"{c['name']}={c['value']}" for c in cookies)}
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=12) as res:
            head = res.read(512)
            total = (res.headers.get("Content-Range") or "").rpartition("/")[2] or res.headers.get("Content-Length")
            kind = next((k for m, k in _MAGIC if head.startswith(m)), "html" if b"<html" in head.lower() or b"<!doctype" in head.lower() else "unknown")
            return dict(status=res.status, magic=kind, first_bytes=head[:16].hex(), content_type=res.headers.get("Content-Type"),
                        size_bytes=int(total) if total and total.isdigit() else None)
    except Exception as exc:  # recorded, never hidden
        return dict(error=type(exc).__name__, status=getattr(exc, "code", None))


class SignalRecorder:
    def __init__(self, folder: Path):
        self.folder = folder
        self.steps: dict[int, dict] = {}
        self.agent = "Mozilla/5.0"

    def _save(self):
        (self.folder / "signals.json").write_text(json.dumps(self.steps, ensure_ascii=False, indent=1), encoding="utf8")

    async def look(self, step, page, raw):
        """Before the agent chooses. A failure is stored so gaps stay visible."""
        row = self.steps[step] = dict(page=redact_url(page.url)[0])
        try:
            self.agent = await page.evaluate("navigator.userAgent")
            look, frames, height = await page.evaluate(_LOOK, [c["index"] for c in raw if c["visible"]])
            row.update(look=look, page_height=height, frames=[dict(_place(u), width=w, height=h) for u, w, h in frames[:30]])
            row["frame_ads"] = await frame_ads(page)
            await page.screenshot(path=str(self.folder / f"{step}.png"), timeout=8000)
        except Exception as exc:
            row["look_error"] = type(exc).__name__
            log.warning("V5 look signals failed at step %s: %s", step, exc)
        self._save()

    async def before_click(self, step, page, index):
        node = page.locator(f'[data-tm-candidate="{index}"]').first
        try:
            await node.scroll_into_view_if_needed(timeout=3000)
            chosen = await page.evaluate(_LOOK, [index])
            self.steps[step]["chosen_look"] = chosen[0].get(str(index))
            await node.screenshot(path=str(self.folder / f"{step}.crop.png"), timeout=4000)
        except Exception as exc:
            self.steps[step]["crop_error"] = type(exc).__name__
            log.warning("V5 crop failed at step %s: %s", step, exc)

    async def after_click(self, step, context, page, before_url, claimed, opened, file, chain):
        row = self.steps[step]
        tabs = []
        for tab in opened:
            try:
                await tab.wait_for_load_state("domcontentloaded", timeout=5000)
            except Exception as exc:
                log.info("V5 tab still loading at step %s: %s", step, type(exc).__name__)
            tabs.append(_place(tab.url))
        row.update(claimed_host=(urlsplit(claimed or "").hostname or "").lower(), landed=_place(page.url),
                   page_changed=page.url != before_url, tabs=tabs, redirects=[_place(u) for u in chain[:15]])
        if file.get("url"):
            cookies = await context.cookies(file["url"])
            row["file"] = dict(_place(file["url"]), filename=file.get("filename"), size_header=file.get("size_bytes"),
                               sniff=await asyncio.to_thread(sniff, file["url"], cookies, before_url, self.agent))
        self._save()
