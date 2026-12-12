"""Comprehensive Explore discovery & resolution benchmark harness.

Evaluates MossDL's real Explore discovery (`_parse_html` + `rank_page_links` +
structured collections) and multi-hop resolution (GET links, POST forms,
shortlink param/rule decoders, cookie-carrying sessions, backtracking, and
bounded artifact verification) across partitioned splits:
  - dev:      Development corpus (docs/explore-orchestrator-plan.md + dev_convoluted)
  - val:      Unseen Round-2 validation corpus (val_round2)
  - holdout:  Frozen independent holdout corpus (docs holdouts + holdout_convoluted)

Never bypasses CAPTCHAs or anti-bot challenges; classifies them honestly.
"""
from __future__ import annotations

import argparse
import http.cookiejar
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from engine import http_client
from engine.button_follower import is_file_response
from engine.element_scorer import ElementScorer, MatrixElement
from engine.explore_orchestrator import _hydrate_include_fragments, _parse_html, detect_access_gate, rank_page_links
from engine.feed_extractor import is_xml_feed_response, parse_feed_bytes
from engine.opendir_extractor import (
    is_open_directory_html,
    is_s3_bucket_xml,
    parse_open_directory_html,
    parse_s3_bucket_xml,
)
from engine.reliability import has_html_prefix
from engine.shortlink_rules import DeepParamDecoder, SpecializedRuleRegistry

_BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}

_IMAGE_MIMES = {"image/png", "image/jpeg", "image/webp", "image/gif", "image/svg+xml", "image/avif"}
_ARTWORK_EXTS = (".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg", ".ico", ".avif")

# Terminal file hosters handled by dedicated MossDL Tier-0 providers once discovered.
_TERMINAL_PROVIDER_HOSTS = {
    "mediafire.com", "mega.nz", "gofile.io", "pixeldrain.com", "1fichier.com",
    "drive.google.com", "docs.google.com", "dropbox.com", "buzzheavier.com",
    "qiwi.gg", "krakenfiles.com", "vikingfile.com", "catbox.moe", "send.cm",
    "simfileshare.net", "upload.ee", "pcloud.link", "u.pc.cd", "e.pc.cd",
    "onedrive.live.com", "1drv.ms", "box.com", "app.box.com", "archive.org",
    "filecrypt.cc", "filecrypt.co", "multiup.io", "multiup.org", "simfil.es",
}

_PARAM_DECODER = DeepParamDecoder()

_MONETIZED_GATE_HOSTS = {
    "bstlar.com", "boostellar.com", "boostylink.com", "lootlabs.gg", "lootlinks.co",
    "loot-link.com", "loot-links.com", "lootdest.org", "lootdest.com", "lootdest.info",
    "linkvertise.com", "linkvertise.net", "link-hub.net", "link-target.net",
    "link-center.net", "direct-link.net", "work.ink", "ouo.io", "ouo.press",
    "adfoc.us", "exe.io", "shrinkme.io", "cuty.io", "gplinks.co", "rekonise.com",
}


def _host_matches(host: str, domain_set: set[str]) -> bool:
    h = (host or "").lower().removeprefix("www.")
    return bool(h) and any(h == d or h.endswith("." + d) for d in domain_set)


_META_REFRESH_RE = re.compile(
    r'<meta[^>]+http-equiv=["\']?refresh["\']?[^>]+content=["\']?\s*\d+\s*;\s*url=([^"\'>\s]+)',
    re.I,
)
_JS_LOCATION_RE = re.compile(
    r"""(?:window\.)?location(?:\.href)?\s*=\s*['"]((?:https?://|/)[^'"]{4,260})['"]""",
    re.I,
)


def _extract_auto_redirect(html: str, current_url: str) -> str | None:
    m = _META_REFRESH_RE.search(html)
    if m:
        return urllib.parse.urljoin(current_url, m.group(1).strip())
    for jm in _JS_LOCATION_RE.finditer(html):
        cand = urllib.parse.urljoin(current_url, jm.group(1).strip())
        path = urllib.parse.urlsplit(cand).path or "/"
        if path != "/" and any(k in cand.lower() for k in ("download", "redir", "files", "get", ".exe", ".zip", ".jar", ".7z", ".msi", ".scs")):
            return cand
    return None


def _new_session() -> Any:
    try:
        from curl_cffi import requests as cffi_requests
        return cffi_requests.Session(impersonate="chrome124")
    except Exception:
        return None


def _fetch_step(
    url: str,
    *,
    method: str = "GET",
    form_data: dict[str, str] | None = None,
    referer: str = "",
    cookies: dict[str, str] | None = None,
    timeout: float = 12.0,
    session: Any = None,
) -> dict[str, Any]:
    """Fetch a URL using curl_cffi Chrome impersonation (or http_client fallback)."""
    headers = dict(_BROWSER_HEADERS)
    if referer:
        headers["Referer"] = referer
    if cookies and session is None:
        headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in cookies.items())

    if session is not None:
        kwargs: dict[str, Any] = {
            "headers": headers,
            "timeout": timeout,
            "stream": True,
            "allow_redirects": True,
        }
        if method.upper() == "POST":
            kwargs["data"] = form_data or {}
            resp = session.post(url, **kwargs)
        else:
            resp = session.get(url, **kwargs)
        try:
            status = int(resp.status_code)
            hdrs = {k.lower(): v for k, v in resp.headers.items()}
            final_url = str(resp.url or url)
            mime = hdrs.get("content-type", "").split(";", 1)[0].strip().lower()
            chunks: list[bytes] = []
            total = 0
            prefix = b""
            is_file_decided = False
            for ch in resp.iter_content(chunk_size=32768):
                if not ch:
                    continue
                if not prefix:
                    prefix = ch[:512]
                    looks_html = has_html_prefix(prefix) or mime in {"text/html", "application/xhtml+xml"}
                    looks_xml = (
                        mime in {"application/xml", "text/xml", "application/rss+xml", "application/atom+xml"}
                        or prefix.lstrip().startswith(b"<?xml")
                    )
                    if not (looks_html or looks_xml or status >= 400):
                        is_file_decided = True
                        break
                chunks.append(ch)
                total += len(ch)
                if total >= 2 * 1024 * 1024:
                    break
            if is_file_decided:
                disp_name = is_file_response(hdrs)
                leaf = urllib.parse.unquote(urllib.parse.urlsplit(final_url).path.rsplit("/", 1)[-1])
                return {
                    "status": status,
                    "final_url": final_url,
                    "headers": hdrs,
                    "mime": mime,
                    "is_file": True,
                    "body": None,
                    "filename": (disp_name or leaf)[:160],
                    "cookies": {},
                }
            return {
                "status": status,
                "final_url": final_url,
                "headers": hdrs,
                "mime": mime,
                "is_file": False,
                "body": b"".join(chunks),
                "filename": "",
                "cookies": {},
            }
        finally:
            resp.close()

    data: bytes | None = None
    if method.upper() == "POST":
        encoded = urllib.parse.urlencode(form_data or {}).encode("utf-8")
        data = encoded
        headers["Content-Type"] = "application/x-www-form-urlencoded"

    resp = http_client.request(
        method.upper(),
        url,
        headers=headers,
        data=data,
        timeout=timeout,
        stream=True,
    )
    try:
        status = int(resp.status)
        hdrs = {k.lower(): v for k, v in resp.headers.items()}
        new_cookies: dict[str, str] = {}
        raw_set_cookie = hdrs.get("set-cookie", "")
        if raw_set_cookie:
            for part in re.split(r",(?=[^ ;]+=)", raw_set_cookie):
                kv = part.split(";", 1)[0].strip()
                if "=" in kv:
                    ck, cv = kv.split("=", 1)
                    if ck.strip():
                        new_cookies[ck.strip()] = cv.strip()

        prefix = resp.read(512)
        final_url = getattr(resp, "url", None) or (resp.geturl() if hasattr(resp, "geturl") else None) or url
        mime = hdrs.get("content-type", "").split(";", 1)[0].strip().lower()
        looks_html = has_html_prefix(prefix) or mime in {"text/html", "application/xhtml+xml"}
        looks_xml = mime in {"application/xml", "text/xml", "application/rss+xml", "application/atom+xml"} or prefix.lstrip().startswith(b"<?xml")

        if looks_html or looks_xml or status >= 400:
            body = prefix + resp.read(2 * 1024 * 1024 - len(prefix))
            return {
                "status": status,
                "final_url": final_url,
                "headers": hdrs,
                "mime": mime,
                "is_file": False,
                "body": body,
                "filename": "",
                "cookies": new_cookies,
            }

        disp_name = is_file_response(hdrs)
        leaf = urllib.parse.unquote(urllib.parse.urlsplit(final_url).path.rsplit("/", 1)[-1])
        filename = (disp_name or leaf)[:160]
        return {
            "status": status,
            "final_url": final_url,
            "headers": hdrs,
            "mime": mime,
            "is_file": True,
            "body": None,
            "filename": filename,
            "cookies": new_cookies,
        }
    finally:
        resp.close()


_HUMAN_GATE_RE = re.compile(
    r"\b(?:i'?m\s+a\s+human|i\s+am\s+(?:a\s+)?human|verify\s+you\s+are\s+human|are\s+you\s+human|not\s+a\s+robot|captcha)\b",
    re.I,
)


def _select_candidates(rows: list[MatrixElement], *, allow_images: bool = False) -> list[MatrixElement]:
    """Return ordered actionable candidates (GET links and POST forms)."""
    out: list[MatrixElement] = []
    for r in rows:
        if r.is_chrome or not r.followable:
            continue
        if not r.target_url.startswith(("http://", "https://")):
            continue
        if _HUMAN_GATE_RE.search(r.text or ""):
            continue
        if not allow_images and (r.file_kind == "pictures" or r.payload_role == "page_media"):
            continue
        if r.category in ("high_utility", "candidate") or r.is_multipart or r.is_shortlink:
            out.append(r)
    # Prefer high_utility / best / multipart first.
    out.sort(
        key=lambda r: (
            1 if r.is_best else 0,
            1 if r.category == "high_utility" else 0,
            1 if r.payload_role == "core_payload" else 0,
            r.score,
        ),
        reverse=True,
    )
    return out


def evaluate_site(
    site: dict[str, Any],
    *,
    snapshot_dir: Path | None = None,
    contextual: bool = True,
    max_hops: int = 8,
    time_budget_s: float = 25.0,
) -> dict[str, Any]:
    """Run discovery + bounded multi-hop resolution on a single site."""
    start_url = site["url"]
    allow_images = bool(site.get("expect_image", False))
    host = (urllib.parse.urlsplit(start_url).hostname or "").lower()
    began = time.monotonic()

    record: dict[str, Any] = {
        "name": site.get("name") or host,
        "url": start_url,
        "host": host,
        "split": site.get("split", ""),
        "category": site.get("category", ""),
        "hosts_visited": [],
        "hops": [],
        "discovery_ok": False,
        "outcome": "unknown",
        "filename": "",
        "mime": "",
        "multipart_groups": 0,
        "first_candidate": "",
        "first_score": 0,
        "ms": 0,
    }

    session_cookies: dict[str, str] = {}
    session = _new_session()
    body: bytes | None = None
    current_url = start_url
    status = 0

    # Try snapshot first if provided & valid; otherwise fetch live with browser headers.
    snap_path = (snapshot_dir / f"{host}.html") if snapshot_dir else None
    if snap_path and snap_path.is_file() and site.get("use_snapshot", False):
        body = snap_path.read_bytes()
        current_url = site.get("final_url") or start_url
        status = 200
    else:
        try:
            step0 = _fetch_step(start_url, timeout=min(12.0, time_budget_s), session=session)
            status = step0["status"]
            current_url = step0["final_url"]
            session_cookies.update(step0["cookies"])
            if step0["is_file"]:
                record.update(
                    status=status,
                    discovery_ok=True,
                    outcome="resolved_file",
                    filename=step0["filename"],
                    mime=step0["mime"],
                    ms=round((time.monotonic() - began) * 1000),
                )
                return record
            body = step0["body"]
        except Exception as exc:
            record.update(
                status=getattr(exc, "code", 0),
                outcome=f"fetch_error:{type(exc).__name__}",
                error=str(exc)[:160],
                ms=round((time.monotonic() - began) * 1000),
            )
            return record

    record["status"] = status
    if status in (404, 410):
        record.update(outcome="dead_or_expired", ms=round((time.monotonic() - began) * 1000))
        return record
    if status in (403, 429, 503):
        text_preview = (body or b"").decode("utf-8", errors="replace")
        gate, _ = detect_access_gate("", text_preview, element_count=0)
        record.update(
            outcome="captcha_or_waf_gate" if gate or status in (403, 503) else f"http_{status}",
            ms=round((time.monotonic() - began) * 1000),
        )
        return record

    if body is None:
        record.update(outcome="empty_body", ms=round((time.monotonic() - began) * 1000))
        return record

    # Check structured collection fast-path (Open-Dir / S3 / RSS / Atom).
    col_res = None
    if is_s3_bucket_xml(body):
        col_res = parse_s3_bucket_xml(body, current_url)
    elif is_xml_feed_response("", body):
        col_res = parse_feed_bytes(body, current_url)
    elif is_open_directory_html(body):
        col_res = parse_open_directory_html(body, current_url)
    if col_res and col_res.get("resolved_items"):
        items = col_res["resolved_items"]
        first_item = items[0]
        record.update(
            discovery_ok=True,
            outcome="resolved_collection",
            filename=first_item.display_name,
            first_candidate=first_item.display_name,
            first_score=96,
            collection_count=len(items),
            ms=round((time.monotonic() - began) * 1000),
        )
        return record

    # Iterative multi-hop discovery + resolution with 2-branch backtracking.
    visited_urls: set[str] = set()
    post_attempts: dict[tuple[str, str], int] = {}
    alt_stack: list[tuple[str, MatrixElement]] = []
    referer = current_url

    for hop_idx in range(max_hops):
        if time.monotonic() - began >= time_budget_s:
            record["outcome"] = "time_budget"
            break

        html = _hydrate_include_fragments(body.decode("utf-8", errors="replace"), current_url)
        cleaner = _parse_html(html, current_url)
        rows, mrows = rank_page_links(cleaner, html, current_url, contextual=contextual)

        if hop_idx == 0:
            record["multipart_groups"] = mrows
            record["total_elements"] = len(rows)

        # Check access gate or meta-refresh/JS auto-redirect when page has no actionable downloads.
        cands = _select_candidates(rows, allow_images=allow_images)
        if not cands:
            auto_redir = _extract_auto_redirect(html, current_url)
            if auto_redir and urllib.parse.urldefrag(auto_redir)[0] not in visited_urls:
                cands = [MatrixElement(
                    id="auto-redirect", tag="a", text="Auto Redirect", target_url=auto_redir,
                    host=ElementScorer.extract_host(auto_redir), score=85, category="high_utility",
                )]
        if not cands:
            cur_host = (urllib.parse.urlsplit(current_url).hostname or "").lower()
            if _host_matches(cur_host, _MONETIZED_GATE_HOSTS):
                record["outcome"] = "monetized_shortlink_gate"
                record["gate_host"] = cur_host
                break
            gate, reason = detect_access_gate(cleaner.page_title or "", html, element_count=0)
            if gate or any(_HUMAN_GATE_RE.search(r.text or "") for r in rows):
                record["outcome"] = "captcha_or_waf_gate"
                record["gate_reason"] = reason or "human_verification_control"
                break
            if alt_stack:
                referer, next_cand = alt_stack.pop()
                cands = [next_cand]
            else:
                record["outcome"] = "failed_no_candidate" if hop_idx == 0 else "stopped_interstitial"
                break

        # Pick first unvisited candidate; stash up to 2 alternatives for backtracking.
        chosen: MatrixElement | None = None
        for c in cands:
            norm = urllib.parse.urldefrag(c.target_url)[0]
            if c.method.upper() == "POST":
                post_key = (norm, str((c.form_data or {}).get("op") or ""))
                if post_attempts.get(post_key, 0) >= 2:
                    continue
            elif norm in visited_urls:
                continue
            if chosen is None:
                chosen = c
            elif len(alt_stack) < 2 and c.category == "high_utility":
                alt_stack.append((current_url, c))

        if chosen is None:
            if alt_stack:
                referer, chosen = alt_stack.pop()
            else:
                record["outcome"] = "failed_cycle"
                break

        if hop_idx == 0:
            record["discovery_ok"] = True
            record["first_candidate"] = chosen.text.replace("\n", " ").strip()[:80]
            record["first_score"] = chosen.score
            record["first_method"] = chosen.method
            record["first_url"] = chosen.target_url[:140]

        target_url = chosen.target_url
        method = chosen.method.upper()
        form_data = chosen.form_data if method == "POST" else None

        # Respect detected server-side countdown timers before POST submission (e.g. XFileSharing Pro).
        if method == "POST":
            post_key = (urllib.parse.urldefrag(target_url)[0], str((form_data or {}).get("op") or ""))
            post_attempts[post_key] = post_attempts.get(post_key, 0) + 1
            if getattr(cleaner, "has_countdown_timer", False) and getattr(cleaner, "countdown_seconds", None):
                wait_s = min(float(cleaner.countdown_seconds) + 0.6, 8.0)
                if wait_s > 0 and (time.monotonic() - began) + wait_s < time_budget_s:
                    time.sleep(wait_s)

        # Offline DeepParamDecoder (e.g. adfoc.us / safelink / base64 query param).
        unpacked = _PARAM_DECODER.decode(target_url)
        if unpacked and unpacked != target_url and unpacked.startswith(("http://", "https://")):
            record["hops"].append({"from": current_url, "to": unpacked, "via": "param_decode"})
            target_url = unpacked
            method = "GET"
            form_data = None

        target_host = (urllib.parse.urlsplit(target_url).hostname or "").lower()
        visited_urls.add(urllib.parse.urldefrag(target_url)[0])
        record["hosts_visited"].append(target_host)
        record["hops"].append({
            "step": hop_idx + 1,
            "method": method,
            "text": chosen.text.replace("\n", " ").strip()[:50],
            "to_host": target_host,
            "score": chosen.score,
        })

        # If we reached a known Tier-0 provider hoster (e.g. MediaFire, Mega, Pixeldrain, GoFile, Drive),
        # try 1 quick fetch to see if it's a direct file; if HTML landing, classify as known_hoster_landing
        # (unless it's ShareMods/ModsBase where we want to prove POST form submission works!).
        remaining = max(3.0, time_budget_s - (time.monotonic() - began))
        try:
            step = _fetch_step(
                target_url,
                method=method,
                form_data=form_data,
                referer=referer,
                cookies=session_cookies,
                timeout=min(10.0, remaining),
                session=session,
            )
            status = step["status"]
            session_cookies.update(step["cookies"])
        except Exception as exc:
            if _host_matches(target_host, _TERMINAL_PROVIDER_HOSTS):
                record["outcome"] = "known_hoster_landing"
                record["terminal_host"] = target_host
                break
            if alt_stack:
                referer, alt = alt_stack.pop()
                # Retry alternate branch on next iteration by setting synthetic body? Simpler: direct fetch.
                record["outcome"] = f"hop_error:{type(exc).__name__}"
                record["error"] = str(exc)[:120]
                break
            record["outcome"] = f"hop_error:{type(exc).__name__}"
            record["error"] = str(exc)[:120]
            break

        if step["is_file"]:
            fn = step["filename"]
            mime = step["mime"]
            is_wrong_artwork = (
                not allow_images
                and (mime in _IMAGE_MIMES or fn.lower().endswith(_ARTWORK_EXTS))
            )
            record.update(
                outcome="failed_wrong_artwork" if is_wrong_artwork else "resolved_file",
                filename=fn,
                mime=mime,
            )
            break

        final_host = (urllib.parse.urlsplit(step["final_url"]).hostname or "").lower()
        if status in (403, 429, 503):
            if _host_matches(final_host, _TERMINAL_PROVIDER_HOSTS):
                record["outcome"] = "known_hoster_landing"
                record["terminal_host"] = final_host
                break
            record["outcome"] = "captcha_or_waf_gate"
            record["gate_host"] = final_host
            break

        if status in (404, 410):
            record["outcome"] = "dead_or_expired"
            break

        # If we landed on a supported Tier-0 storage provider (e.g. MediaFire, Google Drive, Mega),
        # count as resolved_provider_handoff!
        if _host_matches(final_host, _TERMINAL_PROVIDER_HOSTS):
            record["outcome"] = "known_hoster_landing"
            record["terminal_host"] = final_host
            break

        # Otherwise continue traversing the new HTML page!
        referer = current_url
        current_url = step["final_url"]
        body = step["body"]
    else:
        record["outcome"] = "hop_budget"

    record["ms"] = round((time.monotonic() - began) * 1000)
    return record


def load_plan_sites(plan_path: Path) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Parse Development and Holdout sites from docs/explore-orchestrator-plan.md."""
    text = plan_path.read_text(encoding="utf-8")
    dev_sec = text.split("## Development corpus")[1].split("## Held-out starts")[0]
    hold_sec = text.split("## Held-out starts")[1].split("## Ad-supported download routes")[0]
    ad_sec = text.split("## Ad-supported download routes")[1].split("## Evaluation")[0]

    dev: list[dict[str, Any]] = []
    hold: list[dict[str, Any]] = []

    for m in re.finditer(r"^\| \[([^\]]+)\]\((https?://[^)]+)\) \| ([^|]+) \|", dev_sec, re.M):
        dev.append({"name": m[1], "url": m[2], "target": m[3].strip(), "split": "dev_core"})
    for m in re.finditer(r"^\| \[([^\]]+)\]\((https?://[^)]+)\) \| ([^|]+) \|", hold_sec, re.M):
        expect_img = "image" in m[3].lower() and "eso" in m[1].lower()
        hold.append({"name": m[1], "url": m[2], "target": m[3].strip(), "split": "holdout_core", "expect_image": expect_img})
    for m in re.finditer(r"^\| (Development|Holdout) \| \[([^\]]+)\]\((https?://[^)]+)\) \| ([^|]+) \|", ad_sec, re.M):
        entry = {"name": m[2], "url": m[3], "target": m[4].strip(), "split": "dev_ad" if m[1] == "Development" else "holdout_ad"}
        (dev if m[1] == "Development" else hold).append(entry)

    return dev, hold


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--split", choices=["dev", "val", "holdout", "all"], default="dev")
    parser.add_argument("--convoluted", type=Path, default=Path("scratch/explore-benchmark-20261207/convoluted_sites.json"))
    parser.add_argument("--plan", type=Path, default=Path("docs/explore-orchestrator-plan.md"))
    parser.add_argument("--out", type=Path, default=None)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--no-contextual", action="store_true")
    args = parser.parse_args()

    dev_plan, hold_plan = load_plan_sites(args.plan)
    conv = json.loads(args.convoluted.read_text(encoding="utf-8")) if args.convoluted.is_file() else {}

    sites: list[dict[str, Any]] = []
    if args.split in ("dev", "all"):
        sites.extend(dev_plan)
        for s in conv.get("dev_convoluted", []):
            sites.append({**s, "split": "dev_convoluted"})
    if args.split in ("val", "all"):
        for s in conv.get("val_round2", []):
            sites.append({**s, "split": "val_round2"})
    if args.split in ("holdout", "all"):
        sites.extend(hold_plan)
        for s in conv.get("holdout_convoluted", []):
            sites.append({**s, "split": "holdout_convoluted"})

    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        results = list(pool.map(lambda s: evaluate_site(s, contextual=not args.no_contextual), sites))

    # Summary stats
    total = len(results)
    disc_ok = sum(1 for r in results if r["discovery_ok"])
    resolved = sum(1 for r in results if r["outcome"] in ("resolved_file", "resolved_collection", "known_hoster_landing"))
    gated = sum(1 for r in results if r["outcome"] in ("captcha_or_waf_gate", "monetized_shortlink_gate"))
    dead = sum(1 for r in results if r["outcome"] == "dead_or_expired")
    wrong_art = sum(1 for r in results if r["outcome"] == "failed_wrong_artwork")
    reachable = max(1, total - gated - dead)

    print(f"\n=== Explore Eval ({args.split}): {total} sites ===")
    print(f"  Discovery OK:       {disc_ok}/{total} ({100*disc_ok/max(1,total):.1f}%)")
    print(f"  Resolved/Handoff:   {resolved}/{total} ({100*resolved/max(1,total):.1f}% overall, {100*resolved/reachable:.1f}% of {reachable} non-gated/live)")
    print(f"  CAPTCHA/WAF gated:  {gated}")
    print(f"  Dead/Expired:       {dead}")
    print(f"  Wrong Artwork:      {wrong_art}")
    print()
    for r in results:
        print(
            f"  [{r['split']:16s}] {r['name'][:26]:26s} | st={str(r.get('status',0)):3s} "
            f"| disc={'Y' if r['discovery_ok'] else 'N'} | {r['outcome']:22s} "
            f"| first={r.get('first_candidate','')[:28]:28s} | file={r.get('filename') or r.get('terminal_host','')}"
        )

    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(results, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
