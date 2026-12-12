"""Compute per-page SEO/conversion metrics, category conversion summary, and prioritized actions."""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any

from .report_md import render_markdown_report

AI_BOTS = {"PerplexityBot", "OAI-SearchBot", "ClaudeBot", "GPTBot", "ChatGPT-User", "Claude-Web"}

CATEGORY_ORDER: tuple[tuple[str, str], ...] = (
    ("compare", "Comparisons"),
    ("host_guide", "Host Guides"),
    ("home", "Home"),
    ("guides_index", "Guides Index"),
    ("download", "Download"),
    ("other", "Other"),
)
CATEGORY_KEYS = {k for k, _ in CATEGORY_ORDER}


def _pct(num: float, den: float) -> float:
    return round((num / den) * 100.0, 1) if den > 0 else 0.0


def _cutoff_day(days: int | None) -> str | None:
    if days is None:
        return None
    today = datetime.now(timezone.utc).date()
    return (today - timedelta(days=max(1, int(days)) - 1)).isoformat()


def _filter_rows(rows: list[dict[str, Any]], cutoff: str | None) -> list[dict[str, Any]]:
    if not cutoff:
        return rows
    return [r for r in rows if str(r.get("day", "")) >= cutoff]


def _version_tuple(ver: str) -> tuple[int, ...]:
    parts = []
    for piece in ver.lstrip("v").split("."):
        try:
            parts.append(int(piece))
        except ValueError:
            parts.append(0)
    return tuple(parts)


def _is_stale_version(checked_ver: str, latest_ver: str) -> bool:
    if not checked_ver or not latest_ver:
        return False
    return _version_tuple(checked_ver) < _version_tuple(latest_ver)


def _norm_category(raw: Any) -> str:
    key = str(raw or "other").strip()
    return key if key in CATEGORY_KEYS else "other"


def compute_audit(data: dict[str, Any], *, days: int | None = None) -> dict[str, Any]:
    """Aggregate per-page metrics, category conversion summary, and SEO opportunities."""
    cutoff = _cutoff_day(days)
    d1 = data.get("d1", {})
    cat = data.get("catalog", {})
    latest_ver = str((cat.get("latest_release") or {}).get("version", "") or "")

    pv_rows = _filter_rows(d1.get("page_views_daily", []), cutoff)
    site_uniq_rows = _filter_rows(d1.get("site_daily_uniques", []), cutoff)
    src_rows = _filter_rows(d1.get("traffic_sources_daily", []), cutoff)
    conv_rows = _filter_rows(d1.get("conversion_events_daily", []), cutoff)
    bot_rows = _filter_rows(d1.get("crawler_hits_daily", []), cutoff)
    fleet_rows = _filter_rows(d1.get("fleet_active_daily", []), cutoff)

    views_map: dict[str, Counter] = defaultdict(Counter)
    cat_agg: dict[str, Counter] = {k: Counter() for k, _ in CATEGORY_ORDER}
    for r in pv_rows:
        slug = str(r.get("slug", "") or "")
        v = int(r.get("views", 0) or 0)
        u = int(r.get("unique_visitors", 0) or 0)
        views_map[slug]["views"] += v
        views_map[slug]["uniques"] += u
        views_map[slug]["desktop"] += int(r.get("desktop_views", 0) or 0)
        views_map[slug]["windows"] += int(r.get("windows_views", 0) or 0)
        cg = _norm_category(r.get("page_group"))
        cat_agg[cg]["views"] += v
        cat_agg[cg]["uniques"] += u

    channel_map: dict[str, Counter] = defaultdict(Counter)
    ref_map: dict[str, Counter] = defaultdict(Counter)
    for r in src_rows:
        slug = str(r.get("slug", "") or "")
        visits = int(r.get("visits", 0) or 0)
        ch = str(r.get("channel", "other") or "other")
        channel_map[slug][ch] += visits
        ref = str(r.get("referrer_host", "") or "").strip()
        if ref:
            ref_map[slug][ref] += visits

    conv_map: dict[str, Counter] = defaultdict(Counter)
    micro_totals: Counter[str] = Counter()
    for r in conv_rows:
        slug = str(r.get("source_slug", "") or "")
        ev = str(r.get("event_type", "") or "")
        cnt = int(r.get("count", 0) or 0)
        conv_map[slug][ev] += cnt
        if ev in ("engaged_read", "copy_pkg_cmd", "copy_checksum", "faq_expand"):
            micro_totals[ev] += cnt
        cg = _norm_category(r.get("source_group"))
        if ev == "cta_download_page":
            cat_agg[cg]["cta_clicks"] += cnt
        elif ev == "installer_download":
            cat_agg[cg]["installers"] += cnt
        elif ev in ("ext_chrome", "ext_firefox"):
            cat_agg[cg]["ext_clicks"] += cnt

    bot_map: dict[str, Counter] = defaultdict(Counter)
    for r in bot_rows:
        slug = str(r.get("slug", "") or "")
        bot = str(r.get("bot", "") or "")
        hits = int(r.get("hits", 0) or 0)
        bot_map[slug]["total"] += hits
        if bot.lower() == "googlebot":
            bot_map[slug]["googlebot"] += hits
        elif bot.lower() == "bingbot":
            bot_map[slug]["bingbot"] += hits
        elif bot in AI_BOTS or "bot" in bot.lower() and any(k in bot.lower() for k in ("perplexity", "oai", "claude", "gpt")):
            bot_map[slug]["ai_bots"] += hits

    def build_row(item: dict[str, Any], *, is_host: bool) -> dict[str, Any]:
        slug = item["slug"]
        v = views_map[slug]["views"]
        u = views_map[slug]["uniques"]
        dv = views_map[slug]["desktop"]
        wv = views_map[slug]["windows"]
        ch = channel_map[slug]
        cv = conv_map[slug]
        bt = bot_map[slug]
        cta = cv["cta_download_page"]
        inst = cv["installer_download"]
        ext = cv["ext_chrome"] + cv["ext_firefox"]
        engaged = cv["engaged_read"]
        top_ref = ref_map[slug].most_common(1)[0][0] if ref_map[slug] else "—"
        checked_ver = str(item.get("checked_version", "") or "") if is_host else ""
        return {
            "slug": slug,
            "name": item.get("name", slug),
            "short_name": item.get("short_name", item.get("name", slug)),
            "group": item.get("group", "Comparison"),
            "path": item.get("path", f"/{slug}/"),
            "page_group": item.get("page_group", "host_guide" if is_host else "compare"),
            "is_hub": bool(item.get("is_hub", False)),
            "views": v,
            "unique_visitors": u,
            "desktop_views": dv,
            "desktop_pct": _pct(dv, v),
            "windows_views": wv,
            "windows_pct": _pct(wv, v),
            "organic_search": ch["organic_search"],
            "ai_search": ch["ai_search"],
            "social": ch["social"],
            "directory": ch["directory"],
            "direct": ch["direct"],
            "referral": ch["referral"],
            "cta_clicks": cta,
            "cta_ctr_pct": _pct(cta, v),
            "engaged_reads": engaged,
            "engaged_rate_pct": _pct(engaged, u),
            "installer_downloads": inst,
            "ext_clicks": ext,
            "download_conv_pct": _pct(inst, v),
            "bot_crawls": bt["total"],
            "googlebot_crawls": bt["googlebot"],
            "bingbot_crawls": bt["bingbot"],
            "ai_bot_crawls": bt["ai_bots"],
            "top_referrer": top_ref,
            "checked_on": str(item.get("checked_on", "") or "") if is_host else "",
            "checked_version": checked_ver,
            "is_stale": _is_stale_version(checked_ver, latest_ver) if is_host and not item.get("is_hub") else False,
        }

    telemetry_days = len({str(r.get("day", "")) for r in (pv_rows + bot_rows) if r.get("day")})
    comparisons = [build_row(item, is_host=False) for item in cat.get("comparisons", [])]
    hosts = [build_row(item, is_host=True) for item in cat.get("hosts", [])]
    opportunities = _detect_opportunities(comparisons, hosts, cat, latest_ver, telemetry_days=telemetry_days)

    by_category: dict[str, dict[str, Any]] = {}
    for key, label in CATEGORY_ORDER:
        c = cat_agg[key]
        views_c = c["views"]
        inst_c = c["installers"]
        by_category[key] = {
            "category": key,
            "label": label,
            "views": views_c,
            "uniques": c["uniques"],
            "cta_clicks": c["cta_clicks"],
            "installers": inst_c,
            "ext_clicks": c["ext_clicks"],
            "conv_rate_pct": _pct(inst_c, views_c),
        }

    total_views = sum(int(r.get("views", 0) or 0) for r in pv_rows)
    site_uniques = sum(int(r.get("unique_visitors", 0) or 0) for r in site_uniq_rows)
    total_uniques = site_uniques if site_uniques > 0 else sum(int(r.get("unique_visitors", 0) or 0) for r in pv_rows)
    total_cta = sum(int(r.get("count", 0) or 0) for r in conv_rows if r.get("event_type") == "cta_download_page")
    total_inst = sum(int(r.get("count", 0) or 0) for r in conv_rows if r.get("event_type") == "installer_download")
    total_bots = sum(int(r.get("hits", 0) or 0) for r in bot_rows)

    smartscreen_survival = _compute_smartscreen_survival(fleet_rows, data.get("github") or {}, latest_ver)
    micro_conversions = {
        "engaged_read": micro_totals["engaged_read"],
        "copy_pkg_cmd": micro_totals["copy_pkg_cmd"],
        "copy_checksum": micro_totals["copy_checksum"],
        "faq_expand": micro_totals["faq_expand"],
    }

    return {
        "latest_version": latest_ver,
        "summary": {
            "total_views": total_views,
            "total_unique_visitors": total_uniques,
            "total_cta_clicks": total_cta,
            "total_installer_downloads": total_inst,
            "total_bot_crawls": total_bots,
            "stale_host_guides": sum(1 for h in hosts if h["is_stale"]),
            "uncrawled_pages": sum(
                1 for p in (comparisons + hosts)
                if not p["is_hub"] and (p["googlebot_crawls"] + p["bingbot_crawls"]) == 0
            ),
        },
        "micro_conversions": micro_conversions,
        "smartscreen_survival": smartscreen_survival,
        "by_category": by_category,
        "comparisons": comparisons,
        "hosts": hosts,
        "opportunities": opportunities,
    }


def _compute_smartscreen_survival(
    fleet_rows: list[dict[str, Any]],
    github: dict[str, Any],
    latest_ver: str,
) -> dict[str, Any]:
    """Compare active Windows clients on latest release vs GitHub Windows downloads."""
    target_ver = latest_ver.lstrip("v") or "0.3.3"
    latest_day = max((str(r.get("day", "")) for r in fleet_rows if r.get("day")), default="")
    latest_rows = [r for r in fleet_rows if str(r.get("day", "")) == latest_day] if latest_day else []

    by_os: Counter[str] = Counter()
    win_active_latest = 0
    for r in latest_rows:
        clients = int(r.get("unique_clients", 0) or 0)
        os_name = str(r.get("os", "other") or "other").lower()
        ver = str(r.get("app_version", "") or "").lstrip("v")
        by_os[os_name] += clients
        if os_name == "windows" and ver == target_ver:
            win_active_latest += clients

    win_dl_latest = 0
    for rel in github.get("releases") or []:
        tag_ver = str(rel.get("tag", "") or "").lstrip("v")
        if tag_ver == target_ver:
            win_dl_latest = int(rel.get("windows", 0) or 0)
            break

    return {
        "version": target_ver,
        "latest_day": latest_day,
        "windows_active_clients": win_active_latest,
        "windows_downloads": win_dl_latest,
        "survival_pct": _pct(win_active_latest, win_dl_latest),
        "total_fleet_dau": sum(by_os.values()),
        "by_os": dict(by_os),
    }


def _detect_opportunities(
    comparisons: list[dict[str, Any]],
    hosts: list[dict[str, Any]],
    catalog: dict[str, Any],
    latest_ver: str,
    *,
    telemetry_days: int = 3,
) -> list[dict[str, str]]:
    """Build prioritized SEO & conversion optimization recommendations."""
    opps: list[dict[str, str]] = []
    leaf_pages = [p for p in (comparisons + hosts) if not p["is_hub"]]

    stale_hosts = [h for h in hosts if h["is_stale"]]
    if stale_hosts:
        names = ", ".join(f"{h['name']} ({h['checked_version']})" for h in stale_hosts[:6])
        more = f" +{len(stale_hosts) - 6} more" if len(stale_hosts) > 6 else ""
        opps.append({
            "severity": "high", "category": "freshness", "page": "/guides/",
            "title": f"{len(stale_hosts)} host guides checked on older release (current: v{latest_ver})",
            "detail": f"Outdated checkedVersion badges weaken search trust and AI citations: {names}{more}.",
            "action": f"Re-verify provider behavior on v{latest_ver}, update CHECKED_VERSION/checkedVersion in website/src/data/hosts.ts, and redeploy.",
        })

    active_pages = [p for p in leaf_pages if p["views"] >= 20]
    if active_pages:
        avg_ctr = sum(p["cta_ctr_pct"] for p in active_pages) / len(active_pages)
        avg_views = sum(p["views"] for p in active_pages) / len(active_pages)
        low_ctr = [p for p in active_pages if p["views"] >= avg_views and p["cta_ctr_pct"] < max(avg_ctr * 0.72, 6.0)]
        for p in sorted(low_ctr, key=lambda x: x["views"], reverse=True)[:4]:
            opps.append({
                "severity": "high", "category": "conversion", "page": p["path"],
                "title": f"High traffic, low CTA CTR on {p['name']} ({p['cta_ctr_pct']}% vs {avg_ctr:.1f}% avg)",
                "detail": f"{p['views']} views generated only {p['cta_clicks']} Download CTA clicks ({p['installer_downloads']} attributed installers).",
                "action": "Move the primary Download CTA above the fold, tighten the opening answer box, and match CTA copy to the page's exact pain point.",
            })

        winners = [p for p in active_pages if p["cta_ctr_pct"] >= max(avg_ctr * 1.25, 14.0)]
        for p in sorted(winners, key=lambda x: (x["installer_downloads"], x["cta_ctr_pct"]), reverse=True)[:3]:
            opps.append({
                "severity": "info", "category": "compare" if p["page_group"] == "compare" else "host_guide", "page": p["path"],
                "title": f"Winner to replicate: {p['name']} ({p['cta_ctr_pct']}% CTA CTR)",
                "detail": f"{p['views']} views → {p['cta_clicks']} CTA clicks → {p['installer_downloads']} installers (top referrer: {p['top_referrer']}).",
                "action": "Reuse this page's above-the-fold framing, comparison proof points, and internal link placement across lower-converting peers.",
            })

    uncrawled = [p for p in leaf_pages if (p["googlebot_crawls"] + p["bingbot_crawls"]) == 0]
    if uncrawled:
        sample = ", ".join(p["path"] for p in uncrawled[:5])
        extra = f" (+{len(uncrawled) - 5} more)" if len(uncrawled) > 5 else ""
        is_cold_start = telemetry_days < 3
        opps.append({
            "severity": "info" if is_cold_start else "medium",
            "category": "indexing",
            "page": uncrawled[0]["path"],
            "title": (
                f"{len(uncrawled)} SEO pages have 0 Googlebot/Bingbot crawls yet ({telemetry_days}d telemetry)"
                if is_cold_start
                else f"{len(uncrawled)} SEO pages have 0 Googlebot/Bingbot crawls in window"
            ),
            "detail": (
                f"Edge crawler logging only has {telemetry_days} day(s) of data so far; no search engine bot hits recorded yet for: {sample}{extra}."
                if is_cold_start
                else f"No search engine bot hits recorded yet for: {sample}{extra}."
            ),
            "action": (
                "Allow 2–5 days for Googlebot/Bingbot to revisit, verify sitemap submission in Google Search Console, or run `node website/scripts/ping-indexnow.mjs`."
                if is_cold_start
                else "Run `node website/scripts/ping-indexnow.mjs`, verify sitemap inclusion, and inspect URLs in Google Search Console."
            ),
        })

    for item in (catalog.get("missing_hosters") or [])[:3]:
        opps.append({
            "severity": "medium" if item.get("priority") in ("P0", "P1") else "info",
            "category": "host_guide", "page": "/guides/",
            "title": f"Missing high-demand hoster: {item['name']} ({item['priority']}, demand score {item['score']})",
            "detail": f"Status: {item['status']}. Top queries: {item['terms']}.",
            "action": item["note"],
        })

    order = {"high": 0, "medium": 1, "info": 2}
    opps.sort(key=lambda o: order.get(o["severity"], 9))
    return opps


__all__ = ["compute_audit", "render_markdown_report"]
