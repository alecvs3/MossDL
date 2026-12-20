"""Keyless discovery & capture harvesters + MossDL trace/snapshot promoters.

Zero external API keys required:
  - `promote-snapshots`: imports `benchmark/explore_corpus/snapshots/*.explore.json`
  - `promote-trace <dir>`: promotes any `explore_trace.py` crawl or multi-hop follow trace
  - `urlscan-discover`: unauthenticated `urlscan.io/api/v1/search/` discovery cookbook
  - `cc-harvest`: keyless Common Crawl CDX + HTTP Range 206 WARC extraction
"""
from __future__ import annotations

import argparse
import gzip
import json
import re
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from . import DEFAULT_FACTORY_DIR, REPO_ROOT
from .store import DataFactoryStore, normalize_host

_UA = "MossDL-DataFactory/1.0 (+https://github.com/alecvs3/MossDL)"

URLSCAN_COOKBOOK: dict[str, tuple[str, str]] = {
    "turnstile": ('page.title:"Just a moment"', "waf_bot_block"),
    "hcaptcha": ('requests.url:"hcaptcha.com/1/api.js"', "captcha_challenge"),
    "recaptcha": ('requests.url:"google.com/recaptcha/api.js"', "captcha_challenge"),
    "arkose": ('requests.url:"arkoselabs.com"', "captcha_challenge"),
    "datadome": ('requests.url:"captcha-delivery.com"', "waf_bot_block"),
    "ddos_guard": ('page.title:"DDoS-Guard"', "waf_bot_block"),
    "cuty_family": ('page.domain:cuttty.com OR page.domain:cuty.io OR page.domain:cutynow.com', "monetized_ad_gate"),
    "filehost_refs": ('links.domain:pixeldrain.com OR links.domain:gofile.io OR links.domain:fuckingfast.co', "multi_mirror_hub"),
}

_ADLINKFLY_VARS_RE = re.compile(r"\bapp_vars\b[\s\S]{0,400}?(?:force_disable_adblock|counter_value|captcha_type)", re.I)
_ANTIADBLOCK_SIG_RE = re.compile(r"\b(?:fuckadblock|blockadblock|adsBlocked|ad_blocker_detector|force_disable_adblock)\b", re.I)
_CLICKJACK_STYLE_RE = re.compile(r'style\s*=\s*["\'][^"\']*cursor\s*:[^"\']*z-index\s*:\s*\d{3,}[^"\']*(?:user-select\s*:\s*none|transform\s*:)', re.I)
_EMBED_CAPTCHA_RE = re.compile(
    r"cf-turnstile-response|challenges\.cloudflare\.com|iconcaptcha-modal|hcaptcha\.com/1/api\.js|"
    r"g-recaptcha|arkoselabs\.com|geetest\.com|altcha-widget|friendlycaptcha|mtcaptcha",
    re.I,
)


def extract_structural_signals(url: str, html: str, *, ads_blocked: int = 0, popups_blocked: int = 0) -> dict[str, Any]:
    """Compute domain-agnostic structural signals (including 4 new 3-repo-discovered features)."""
    sample = (html or "")[:120_000]
    return {
        "has_adlinkfly_app_vars": bool(_ADLINKFLY_VARS_RE.search(sample)),
        "has_antiadblock_script_sig": bool(_ANTIADBLOCK_SIG_RE.search(sample)),
        "has_clickjack_overlay_style": bool(_CLICKJACK_STYLE_RE.search(sample)),
        "embedded_captcha_widget_count": len(set(m.group(0).lower() for m in _EMBED_CAPTCHA_RE.finditer(sample))),
        "ads_blocked": int(ads_blocked),
        "popups_blocked": int(popups_blocked),
        "domain": normalize_host(url),
    }


def apply_weak_oracle_label(
    store: DataFactoryStore,
    bundle_id: str,
    *,
    url: str,
    html: str,
    status: int = 200,
    headers: dict[str, str] | None = None,
    candidates: list[dict[str, Any]] | None = None,
    ads_blocked: int = 0,
    popups_blocked: int = 0,
    fallback_prior: str | None = None,
) -> dict[str, Any]:
    """Run MossDL's current detector + 3-repo structural signals to assign a Tier-1 weak label."""
    from engine.page_state_detector import classify_monetized_gate, detect_bot_and_waf, detect_waiting_page, login_required

    sigs = extract_structural_signals(url, html, ads_blocked=ads_blocked, popups_blocked=popups_blocked)
    mon = classify_monetized_gate(url, html, candidates=candidates, blocked_ads=ads_blocked, popups_blocked=popups_blocked)
    bot_sigs, waf_vendor = detect_bot_and_waf(status, headers or {}, html)
    wait_sigs, _wait_s = detect_waiting_page(html)
    is_login = login_required(html, url=url)

    state = fallback_prior or "direct_file_page"
    vendor = "none"
    method = "direct_get"
    conf = 0.55
    reasons: list[str] = []

    if status in (404, 410) or re.search(r"\b(?:file\s+(?:not\s+found|deleted|removed)|dmca\s+takedown)\b", html[:40_000], re.I):
        state, method, conf = "dead_or_non_download", "none_dead", 0.85
        reasons.append(f"http_{status}_or_deleted")
    elif mon["is_monetized_gate"] or sigs["has_adlinkfly_app_vars"]:
        state, method, conf = "monetized_ad_gate", "manual_ad_wall", 0.82
        reasons.append("monetized_gate" if mon["is_monetized_gate"] else "adlinkfly_app_vars")
    elif sigs["embedded_captcha_widget_count"] > 0 or "captcha_gate" in bot_sigs:
        state, method, conf = "captcha_challenge", "manual_captcha_waf", 0.80
        low = html[:120_000].lower()
        if "turnstile" in low or "challenges.cloudflare.com" in low:
            vendor = "cloudflare_turnstile"
        elif "hcaptcha" in low:
            vendor = "hcaptcha"
        elif "g-recaptcha" in low:
            vendor = "recaptcha"
        elif "arkoselabs" in low:
            vendor = "arkose_funcaptcha"
        elif "iconcaptcha" in low:
            vendor = "iconcaptcha"
        elif "altcha" in low:
            vendor = "altcha_pow"
        reasons.append(f"captcha_widgets={sigs['embedded_captcha_widget_count']}")
    elif bot_sigs:
        state, method, conf = "waf_bot_block", "manual_captcha_waf", 0.78
        reasons.append(f"waf={waf_vendor or bot_sigs[0]}")
    elif is_login:
        state, method, conf = "login_paywall_gate", "manual_login_paywall", 0.76
        reasons.append("login_form")
    elif wait_sigs:
        state, method, conf = "countdown_post_locker", "countdown_unlock", 0.72
        reasons.append(f"wait={wait_sigs[0]}")
    elif fallback_prior:
        state, conf = fallback_prior, 0.50
        reasons.append("seed_prior")

    store.upsert_label(
        bundle_id=bundle_id,
        label_source="weak_oracle",
        page_state=state,
        captcha_vendor=vendor,
        download_method=method,
        confidence=conf,
        reasoning="; ".join(reasons),
    )
    return {"page_state": state, "captcha_vendor": vendor, "confidence": conf, "signals": sigs}


def promote_corpus_snapshots(
    store: DataFactoryStore,
    snapshots_dir: Path | None = None,
) -> dict[str, int]:
    """Import MossDL's existing `benchmark/explore_corpus/snapshots/*.explore.json` into Bundle v2."""
    sdir = snapshots_dir or (REPO_ROOT / "benchmark" / "explore_corpus" / "snapshots")
    imported = 0
    if not sdir.is_dir():
        return {"imported": 0}
    outcome_map = {
        "direct_file": "direct_file_page",
        "provider_handoff": "filehoster_ready",
        "multipart_package": "multi_mirror_hub",
        "captcha_gate": "captcha_challenge",
        "login_gate": "login_paywall_gate",
    }
    for p in sorted(sdir.glob("*.explore.json")):
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        url = str(data.get("url") or "")
        if not url:
            continue
        elems = list(data.get("elements") or [])
        bid = store.save_bundle(
            source_engine="corpus_snapshot_import",
            url=url,
            final_url=url,
            candidates=elems[:200],
            network={"status": 200, "tier_used": data.get("tier_used"), "gated": bool(data.get("gated"))},
            extra_meta={"site_id": data.get("site_id"), "archetype": data.get("archetype"), "title": data.get("title")},
        )
        prior = outcome_map.get(str(data.get("expected_outcome") or ""), "direct_file_page")
        store.upsert_label(
            bundle_id=bid,
            label_source="corpus_manifest_prior",
            page_state=prior,
            confidence=0.65,
            reasoning=f"Imported from {p.name} (archetype={data.get('archetype')})",
        )
        imported += 1
    return {"imported": imported}


def promote_trace(store: DataFactoryStore, trace_dir: Path) -> dict[str, Any]:
    """Promote a MossDL `explore_trace.py` crawl or multi-hop follow trace into Bundle Lake v2."""
    manifest_path = trace_dir / "trace.json"
    if not manifest_path.is_file():
        raise FileNotFoundError(f"No trace.json found in {trace_dir}")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    steps = list(manifest.get("steps") or [])
    promoted_ids: list[str] = []
    trajectory: list[dict[str, Any]] = []
    outcome = str(manifest.get("outcome") or "")

    for step in steps:
        meta = dict(step.get("meta") or {})
        stage = str(step.get("stage") or "step")
        step_url = str(step.get("url") or manifest.get("final_url") or manifest.get("start_url") or "")
        html_file = step.get("html_file")
        html = (trace_dir / html_file).read_text(encoding="utf-8", errors="ignore") if html_file and (trace_dir / html_file).is_file() else ""
        cands: list[dict[str, Any]] = []
        for key in ("candidates_file", "elements_file"):
            cf = step.get(key)
            if cf and (trace_dir / cf).is_file():
                cands = json.loads((trace_dir / cf).read_text(encoding="utf-8"))
                break
        trajectory.append({
            "stage": stage,
            "url": step_url,
            "selected": meta.get("selected"),
            "ads_blocked": int(meta.get("ads_blocked", 0) or 0),
            "popups_blocked": int(meta.get("popups_blocked", 0) or 0),
        })
        if not html and not cands:
            continue
        bid = store.save_bundle(
            source_engine=f"explore_trace_{manifest.get('kind', 'unknown')}",
            url=str(manifest.get("start_url") or step_url),
            final_url=step_url,
            html=html,
            candidates=cands[:200],
            network={
                "status": int(meta.get("status", 200) or 200),
                "ads_blocked": int(meta.get("ads_blocked", 0) or 0),
                "popups_blocked": int(meta.get("popups_blocked", 0) or 0),
                "trace_outcome": outcome,
            },
            trajectory=trajectory,
            extra_meta={"trace_id": manifest.get("trace_id"), "stage": stage},
        )
        apply_weak_oracle_label(
            store,
            bid,
            url=step_url,
            html=html,
            candidates=cands,
            ads_blocked=int(meta.get("ads_blocked", 0) or 0),
            popups_blocked=int(meta.get("popups_blocked", 0) or 0),
        )
        promoted_ids.append(bid)
    return {"trace_id": manifest.get("trace_id"), "bundles_promoted": len(promoted_ids), "bundle_ids": promoted_ids}


def urlscan_discover(
    store: DataFactoryStore,
    query: str,
    *,
    prior_class: str = "unknown",
    limit: int = 50,
    fetch_screenshots: bool = False,
) -> dict[str, Any]:
    """Unauthenticated urlscan.io search discovery (zero API key; 500/day IP quota)."""
    q_expr = URLSCAN_COOKBOOK[query][0] if query in URLSCAN_COOKBOOK else query
    eff_prior = URLSCAN_COOKBOOK[query][1] if (query in URLSCAN_COOKBOOK and prior_class == "unknown") else prior_class
    size = max(1, min(int(limit), 100))
    api_url = f"https://urlscan.io/api/v1/search/?q={urllib.parse.quote(q_expr)}&size={size}"
    req = urllib.request.Request(api_url, headers={"User-Agent": _UA})
    with urllib.request.urlopen(req, timeout=20) as resp:
        payload = json.loads(resp.read().decode("utf-8"))
    results = list(payload.get("results") or [])
    added = 0
    screenshots_saved = 0
    for item in results:
        page = dict(item.get("page") or {})
        task = dict(item.get("task") or {})
        url = str(page.get("url") or task.get("url") or "").strip()
        if not url.startswith(("http://", "https://")):
            continue
        uuid = str(task.get("uuid") or "")
        ss_url = str(item.get("screenshot") or (f"https://urlscan.io/screenshots/{uuid}.png" if uuid else ""))
        store.upsert_seed(
            url=url,
            source="urlscan_unauth_search",
            prior_class=eff_prior,
            meta={
                "urlscan_uuid": uuid,
                "status": page.get("status"),
                "title": page.get("title"),
                "server": page.get("server"),
                "screenshot_url": ss_url,
            },
        )
        added += 1
        if fetch_screenshots and ss_url:
            try:
                sreq = urllib.request.Request(ss_url, headers={"User-Agent": _UA})
                with urllib.request.urlopen(sreq, timeout=15) as sresp:
                    ss_bytes = sresp.read()
                if ss_bytes:
                    store.save_bundle(
                        source_engine="urlscan_screenshot_seed",
                        url=str(task.get("url") or url),
                        final_url=url,
                        network={"status": int(page.get("status") or 0), "title": page.get("title"), "urlscan_uuid": uuid},
                        screenshot_bytes=ss_bytes,
                        screenshot_ext="png",
                    )
                    screenshots_saved += 1
                time.sleep(0.3)
            except Exception:
                pass
    return {"query": q_expr, "returned": len(results), "seeds_added": added, "screenshots_saved": screenshots_saved}


def _latest_cc_index() -> str:
    req = urllib.request.Request("https://index.commoncrawl.org/collinfo.json", headers={"User-Agent": _UA})
    with urllib.request.urlopen(req, timeout=15) as resp:
        colls = json.loads(resp.read().decode("utf-8"))
    return str(colls[0]["cdx-api"])


def commoncrawl_harvest(
    store: DataFactoryStore,
    url_pattern: str,
    *,
    limit: int = 5,
    prior_class: str | None = None,
    cdx_api: str | None = None,
) -> dict[str, Any]:
    """Keyless Common Crawl CDX lookup + HTTP Range 206 compressed WARC HTML extraction."""
    endpoint = cdx_api or _latest_cc_index()
    q = f"{endpoint}?url={urllib.parse.quote(url_pattern)}&output=json&limit={max(1, min(limit, 50))}&filter=status:200&filter=mime:text/html"
    req = urllib.request.Request(q, headers={"User-Agent": _UA})
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            lines = [ln for ln in resp.read().decode("utf-8", errors="ignore").splitlines() if ln.strip()]
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return {"pattern": url_pattern, "records": 0, "bundles_saved": 0}
        raise

    saved = 0
    bundle_ids: list[str] = []
    for ln in lines[:limit]:
        rec = json.loads(ln)
        fname, off, length = rec["filename"], int(rec["offset"]), int(rec["length"])
        wreq = urllib.request.Request(
            f"https://data.commoncrawl.org/{fname}",
            headers={"User-Agent": _UA, "Range": f"bytes={off}-{off + length - 1}"},
        )
        try:
            with urllib.request.urlopen(wreq, timeout=25) as wresp:
                raw = gzip.decompress(wresp.read())
        except Exception:
            continue
        # WARC response record contains WARC headers \r\n\r\n HTTP headers \r\n\r\n HTML body
        parts = raw.split(b"\r\n\r\n", 2)
        if len(parts) < 3:
            continue
        http_hdrs: dict[str, str] = {}
        for hline in parts[1].decode("iso-8859-1", errors="ignore").splitlines()[1:]:
            if ":" in hline:
                k, v = hline.split(":", 1)
                http_hdrs[k.strip().lower()] = v.strip()
        html = parts[2].decode("utf-8", errors="replace")
        url = str(rec.get("url") or "")
        bid = store.save_bundle(
            source_engine="commoncrawl_cdx",
            url=url,
            final_url=url,
            html=html,
            network={"status": int(rec.get("status") or 200), "headers": http_hdrs, "cc_timestamp": rec.get("timestamp")},
        )
        apply_weak_oracle_label(store, bid, url=url, html=html, status=int(rec.get("status") or 200), headers=http_hdrs, fallback_prior=prior_class)
        saved += 1
        bundle_ids.append(bid)
    return {"pattern": url_pattern, "records": len(lines), "bundles_saved": saved, "bundle_ids": bundle_ids}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Keyless Data Factory harvesters & trace promoters.")
    parser.add_argument("--factory-dir", type=Path, default=DEFAULT_FACTORY_DIR)
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("promote-snapshots")
    pt = sub.add_parser("promote-trace")
    pt.add_argument("trace_dir", type=Path)
    us = sub.add_parser("urlscan-discover")
    us.add_argument("query", help=f"Cookbook key ({', '.join(URLSCAN_COOKBOOK)}) or raw Lucene query")
    us.add_argument("--limit", type=int, default=30)
    us.add_argument("--screenshots", action="store_true")
    cc = sub.add_parser("cc-harvest")
    cc.add_argument("pattern", help="Domain/URL pattern, e.g. cuttty.com/*")
    cc.add_argument("--limit", type=int, default=5)
    cc.add_argument("--prior", default=None)
    args = parser.parse_args(argv)

    st = DataFactoryStore(args.factory_dir)
    if args.cmd == "promote-snapshots":
        res = promote_corpus_snapshots(st)
    elif args.cmd == "promote-trace":
        res = promote_trace(st, args.trace_dir)
    elif args.cmd == "urlscan-discover":
        res = urlscan_discover(st, args.query, limit=args.limit, fetch_screenshots=args.screenshots)
    else:
        res = commoncrawl_harvest(st, args.pattern, limit=args.limit, prior_class=args.prior)
    print(json.dumps(res, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
