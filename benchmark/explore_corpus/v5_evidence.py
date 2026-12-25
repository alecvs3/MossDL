"""Opt-in V5 capture. Only pre-action features may enter the ranker."""
from __future__ import annotations

import asyncio
import json
from collections.abc import Mapping
from typing import Any
from urllib.parse import unquote, urlsplit
from weakref import WeakSet

from engine.button_follower import _FILE_EXT_RE, is_ad_domain, is_file_response, is_verification_resource
from engine.capture import _filename

CONTEXT_KEYS = (
    "depth", "peers", "position", "in_list", "in_table", "in_dialog",
    "download", "mirror", "size", "version", "platform", "advert", "premium",
)

# Called inside the existing candidate traversal, including frames and open shadows.
# Sample nearby text nodes without serializing HTML, form values or arbitrary strings.
_CONTEXT_JS = r"""(el, selector) => {
  const parent = el.parentElement;
  let box = parent, depth = 1;
  while (box && depth < 4 && box.childElementCount <= 1 &&
         box.parentElement && !box.parentElement.matches('body,html')) {
    box = box.parentElement;
    depth++;
  }
  const text = [];
  let peers = 0, position = 0;
  if (box && !box.matches('body,html')) {
    const walker = el.ownerDocument.createTreeWalker(box, 5, {
      acceptNode(node) {
        if (node === el || (node.nodeType === 1 &&
          node.matches('script,style,noscript,template,input,textarea,select,[hidden],[aria-hidden=true]'))) return 2;
        return 1;
      }
    });
    for (let i=0, node; i<96 && (node=walker.nextNode()); i++) {
      if (node.nodeType === 3) text.push(node.data.slice(0,128));
      else if (node.matches(selector)) {
        peers++;
        if (node.compareDocumentPosition(el) & 4) position++;
      }
    }
  }
  // A group header often lives outside the repeated card or table row.
  for (let p=box, i=0; p && i<3; i++, p=p.parentElement) {
    const prev = p.previousElementSibling;
    if (prev?.matches('h1,h2,h3,h4,h5,h6,legend,[role=heading]'))
      text.push(prev.textContent.slice(0,160));
  }
  const s = text.join(' ').slice(0,2048);
  return {
    depth, peers, position,
    in_list: +!!el.closest('li,[role=listitem]'),
    in_table: +!!el.closest('tr,[role=row]'),
    in_dialog: +!!el.closest('dialog,[role=dialog]'),
    download: +/\b(downloads?|descargar|télécharger|herunterladen|baixar)\b|скачать|下载/i.test(s),
    mirror: +/\b(mirrors?|servers?|sources?|alternatives?)\b/i.test(s),
    size: +/\d[\d.,]*\s*[kmgt]i?b\b/i.test(s),
    version: +/\bv?\d+\.\d+(?:\.\d+)?\b/i.test(s),
    platform: +/\b(windows|macos|linux|android|x64|x86|arm64)\b/i.test(s),
    advert: +/\b(advertisement|sponsored|promoted|advertising)\b/i.test(s),
    premium: +/\b(premium|subscribe|trial|upgrade)\b/i.test(s)
  };
}"""


def observed_script(script: str, extra_selector: str = "") -> str:
    return f"(onCandidate) => ({script})({_CONTEXT_JS}, {json.dumps(extra_selector)}, onCandidate)"


def guarded_click_script(candidates: str, click: str) -> str:
    """Click the actual revalidated node in one JS turn, never a stale index marker.

    Late-loading content shifts indices, so an exact match elsewhere is used when it is the only one.
    """
    return f"""([idx, expected, expectedURL]) => {{
        if (location.href !== expectedURL) return false;
        const nodes = new Map();
        const rows = ({candidates})((i, el) => nodes.set(i, el));
        const same = i => nodes.has(i) && rows[i] && rows[i].visible && !rows[i].disabled &&
            Object.keys(expected).every(k => rows[i][k] === expected[k]);
        let at = idx;
        if (!same(at)) {{
            const found = [...nodes.keys()].filter(same);
            if (found.length !== 1) return false;
            at = found[0];
        }}
        const el = nodes.get(at);
        if (typeof el.click !== 'function') {{  // SVG icons have no click(); the event still bubbles
            const view = el.ownerDocument.defaultView;
            return el.dispatchEvent(new view.MouseEvent('click', {{bubbles: true, cancelable: true, composed: true, view}})), true;
        }}
        return ({click})(at, el);
    }}"""


def context_vector(context: Mapping | None) -> list[int]:
    """Presence mask distinguishes legacy samples from measured zeroes."""
    if context is None:
        return [0] * (1 + len(CONTEXT_KEYS))
    if not isinstance(context, Mapping) or set(context) != set(CONTEXT_KEYS):
        raise ValueError("invalid context_v1 keys")
    values = [context[k] for k in CONTEXT_KEYS]
    if any(type(v) is not int or not 0 <= v <= cap
           for v, cap in zip(values, (4, 96, 96) + (1,) * 10)):
        raise ValueError("invalid context_v1 value")
    return [1, *values]


class ClickEvidence:
    """Bounded summaries for requests initiated within one action window."""

    def __init__(self, context: Any):
        self.active = False
        self.done = asyncio.Event()
        self.file = {}
        self.events = []
        self.requests = WeakSet()
        self.cancellations = []
        context.on("request", self.request)
        context.on("response", self.response)

    def begin(self):
        self.active = True
        self.done.clear()
        self.file = {}
        self.events = []
        self.requests.clear()

    def finish(self):
        self.active = False
        events, self.events = self.events, []
        return events

    def request(self, req):
        if self.active and req.resource_type in {"document", "xhr", "fetch"}:
            if req.redirected_from is None or req.redirected_from in self.requests:
                self.requests.add(req)

    def probe(self, request, status, attachment):
        # The engine aborts this navigation after its own range probe.
        if self.active and request in self.requests:
            self.events[:] = self.events[:31] + [
                dict(resource="document", status=status, kind="probe_file",
                     redirected=request.redirected_from is not None, attachment=attachment)
            ]

    def response(self, res):
        req = res.request
        if not self.active or req not in self.requests:
            return
        headers = res.headers
        mime = headers.get("content-type", "").partition(";")[0].strip().lower()
        eligible = (
            200 <= res.status < 300
            and res.status != 204
            and not is_verification_resource(res.url)
            and not is_ad_domain(res.url)
        )
        # Ad requests can return JSON attachments or unnamed octet-stream scripts and video segments.
        # Keep their events without ending the click before the real file arrives.
        if req.resource_type in {"xhr", "fetch"} and (
            mime.endswith("json") or (
                not headers.get("content-disposition") and urlsplit(res.url).path.lower().endswith(
                    (".js", ".mjs", ".wasm", ".ts", ".m4s", ".aac", ".m3u8"))
            )
        ):
            eligible = False
        # Skip CMP consent scripts and known video-ad embeds that return binary bytes.
        resp_host = (urlsplit(res.url).hostname or "").lower()
        if any(resp_host == h or resp_host.endswith("." + h) for h in ("setupcmp.com", "minutemediaservices.com", "analyticssec.overwolf.com", "cdn.intergient.com")):
            eligible = False
        size_hdr = headers.get("content-length", "")
        if size_hdr == "0":
            eligible = False
        name = is_file_response(headers) if eligible else None
        kind = ("file" if name is not None else "redirect" if 300 <= res.status < 400
                else "json" if mime.endswith(("json", "+json")) else "html" if mime == "text/html" else "other")
        event = dict(resource=req.resource_type, status=res.status, kind=kind,
                     redirected=req.redirected_from is not None,
                     attachment="attachment" in headers.get("content-disposition", "").lower())
        if len(self.events) < 32:
            self.events.append(event)
        elif kind == "file":
            self.events[-1] = event
        if name is not None and not self.done.is_set():
            size = headers.get("content-length", "")
            # A CDN may serve a named binary without Content-Disposition.
            # Only use the final response path, never a query or link hint.
            if not name and req.resource_type == "document" and not urlsplit(res.url).path.endswith("/"):
                leaf = unquote(_filename(res.url) or "")
                if leaf.isprintable() and _FILE_EXT_RE.search(leaf) and not any(ch in leaf for ch in "/\\?#"):
                    name = leaf
            self.file = dict(url=res.url, filename=name or None, content_type=mime,
                             size_bytes=int(size) if size.isdecimal() and len(size) < 20 else None)
            self.done.set()

    def observe_download(self, download):
        if self.active and not is_verification_resource(download.url):
            self.events[:] = self.events[:31] + [dict(kind="download")]
            if not self.done.is_set():
                self.file = dict(url=download.url, filename=download.suggested_filename)
                self.done.set()

    def download(self, download):
        self.observe_download(download)
        self.cancellations.append(asyncio.create_task(download.cancel()))

    async def drain(self):
        """Finish browser cancellations while the owning context still exists."""
        while self.cancellations:
            await self.cancellations.pop(0)


def validate_network(events):
    if not isinstance(events, list) or len(events) > 32:
        raise ValueError("invalid network_v1 length")
    for event in events:
        if event == {"kind": "download"}:
            continue
        if (not isinstance(event, dict)
                or set(event) != {"resource", "status", "kind", "redirected", "attachment"}
                or event["resource"] not in ("document", "xhr", "fetch")
                or event["kind"] not in ("file", "probe_file", "redirect", "json", "html", "other")
                or type(event["status"]) is not int or not 100 <= event["status"] <= 599
                or type(event["redirected"]) is not bool or type(event["attachment"]) is not bool):
            raise ValueError("invalid network_v1 event")
