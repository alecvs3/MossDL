"""Generate a realistic 30-day demo dataset for previewing the SEO dashboard."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import random
from typing import Any

from .catalog import load_catalog
from .demo_extra import (
    build_demo_attribution,
    build_demo_bing,
    build_demo_extensions,
    build_demo_fleet_and_snapshots,
    build_demo_gsc,
    build_demo_stars_and_releases,
)
from .snapshots import compute_github_deltas


def _day_strings(days: int) -> list[str]:
    today = datetime.now(timezone.utc).date()
    return [(today - timedelta(days=days - 1 - i)).isoformat() for i in range(days)]


def build_demo_dataset(days: int = 30, catalog: dict[str, Any] | None = None) -> dict[str, Any]:
    """Generate deterministic realistic multi-channel SEO & traffic data."""
    rng = random.Random(42)
    cat = catalog if catalog is not None else load_catalog()
    day_list = _day_strings(days)

    comp_weights = {
        "compare": 28,
        "idm-alternative": 62,
        "jdownloader-alternative": 54,
        "fdm-alternative": 38,
        "mister-download-manager-alternative": 24,
        "ab-download-manager-alternative": 26,
        "xdm-alternative": 21,
        "motrix-alternative": 19,
    }
    host_weights = {
        "guides": 22,
        "google-drive": 58,
        "mediafire": 52,
        "gofile": 49,
        "mega": 44,
        "pixeldrain": 36,
        "internet-archive": 27,
        "dropbox": 24,
        "yandex-disk": 18,
        "datanodes": 34,
        "buzzheavier": 20,
        "krakenfiles": 15,
        "wetransfer": 17,
        "pcloud": 12,
    }
    # Deliberately vary CTRs so audit detects both winners and low-CTR targets
    ctr_bias = {
        "idm-alternative": 0.19,
        "jdownloader-alternative": 0.16,
        "gofile": 0.21,
        "datanodes": 0.23,
        "google-drive": 0.055,  # high traffic, low CTR -> optimization target
        "mediafire": 0.062,     # high traffic, low CTR -> optimization target
        "mega": 0.11,
        "pixeldrain": 0.15,
    }

    page_views_daily: list[dict[str, Any]] = []
    site_daily_uniques: list[dict[str, Any]] = []
    traffic_sources_daily: list[dict[str, Any]] = []
    geo_os_daily: list[dict[str, Any]] = []
    conversion_events_daily: list[dict[str, Any]] = []
    crawler_hits_daily: list[dict[str, Any]] = []
    campaign_clicks: list[dict[str, Any]] = []

    channels = [
        ("organic_search", 0.44, ["google.com", "bing.com", "duckduckgo.com", "search.brave.com"]),
        ("ai_search", 0.11, ["perplexity.ai", "chatgpt.com", "claude.ai"]),
        ("social", 0.16, ["reddit.com", "news.ycombinator.com", "x.com"]),
        ("directory", 0.10, ["alternativeto.net", "github.com", "softpedia.com"]),
        ("direct", 0.12, [""]),
        ("referral", 0.07, ["fmhy.net", "lemmy.world", "superuser.com"]),
    ]
    countries = [("US", 0.34), ("DE", 0.12), ("GB", 0.10), ("CA", 0.08), ("BR", 0.07),
                 ("FR", 0.06), ("IN", 0.06), ("NL", 0.05), ("AU", 0.05), ("PL", 0.04), ("JP", 0.03)]
    oses = [("windows", 0.74), ("macos", 0.09), ("linux", 0.08), ("android", 0.06), ("ios", 0.03)]
    bots = ["Googlebot", "Bingbot", "DuckDuckBot", "PerplexityBot", "OAI-SearchBot", "ClaudeBot"]
    campaigns = ["reddit-software", "github-readme", "alternativeto", "cws-listing", "amo-listing"]

    all_pages: list[tuple[str, str, str, int]] = [
        ("/", "home", "home", 85),
        ("/download/", "download", "download", 48),
    ]
    for item in cat["comparisons"]:
        all_pages.append((item["path"], "compare", item["slug"], comp_weights.get(item["slug"], 16)))
    for item in cat["hosts"]:
        all_pages.append((item["path"], item["page_group"], item["slug"], host_weights.get(item["slug"], 14)))

    for day_idx, day in enumerate(day_list):
        growth = 0.72 + 0.58 * (day_idx / max(days - 1, 1))
        weekday_bump = 1.12 if (day_idx % 7) in (1, 2, 3, 4) else 0.88

        for src in campaigns:
            clicks = max(0, int(rng.gauss(14 if "reddit" in src or "github" in src else 6, 3) * growth))
            if clicks:
                campaign_clicks.append({"day": day, "source": src, "clicks": clicks})

        day_views_total = 0
        for path, group, slug, base in all_pages:
            views = max(1, int(rng.gauss(base * growth * weekday_bump, max(2.0, base * 0.18))))
            uniques = max(1, min(views, int(round(views * rng.uniform(0.68, 0.78)))))
            day_views_total += views
            desktop = int(round(views * rng.uniform(0.84, 0.93)))
            windows = int(round(desktop * rng.uniform(0.76, 0.86)))
            page_views_daily.append(
                {
                    "day": day,
                    "path": path,
                    "page_group": group,
                    "slug": slug,
                    "views": views,
                    "unique_visitors": uniques,
                    "desktop_views": desktop,
                    "windows_views": windows,
                }
            )

            # Traffic sources split
            remaining = views
            for ch_idx, (ch_name, ch_share, hosts_pool) in enumerate(channels):
                if ch_idx == len(channels) - 1:
                    v_ch = max(0, remaining)
                else:
                    v_ch = max(0, min(remaining, int(round(views * ch_share * rng.uniform(0.8, 1.2)))))
                    remaining -= v_ch
                if v_ch <= 0:
                    continue
                ref = rng.choice(hosts_pool)
                utm_s = "reddit" if ref == "reddit.com" and rng.random() < 0.45 else ""
                utm_c = "launch_v033" if utm_s else ""
                traffic_sources_daily.append(
                    {
                        "day": day,
                        "page_group": group,
                        "slug": slug,
                        "channel": ch_name,
                        "referrer_host": ref,
                        "utm_source": utm_s,
                        "utm_campaign": utm_c,
                        "visits": v_ch,
                    }
                )

            # Conversions
            rate = ctr_bias.get(slug, 0.125)
            cta = max(0, int(round(views * rate * rng.uniform(0.8, 1.2))))
            if cta and group != "download":
                conversion_events_daily.append(
                    {"day": day, "source_group": group, "source_slug": slug,
                     "event_type": "cta_download_page", "target": "/download/", "count": cta}
                )
            inst = max(0, int(round((views * 0.55 if group == "download" else cta * 0.48) * rng.uniform(0.75, 1.25))))
            if inst:
                conversion_events_daily.append(
                    {"day": day, "source_group": group, "source_slug": slug,
                     "event_type": "installer_download", "target": "MossDL_0.3.3_x64-setup.exe", "count": inst}
                )
            if rng.random() < 0.38:
                ext_t = "ext_chrome" if rng.random() < 0.72 else "ext_firefox"
                conversion_events_daily.append(
                    {"day": day, "source_group": group, "source_slug": slug,
                     "event_type": ext_t, "target": ext_t, "count": rng.randint(1, max(1, views // 28))}
                )
            # Micro-conversions (engaged_read, copy_pkg_cmd, copy_checksum, faq_expand)
            eng_rate = 0.54 if rate >= 0.14 else (0.31 if rate <= 0.07 else 0.43)
            engaged = max(0, int(round(uniques * eng_rate * rng.uniform(0.85, 1.15))))
            if engaged:
                conversion_events_daily.append(
                    {"day": day, "source_group": group, "source_slug": slug,
                     "event_type": "engaged_read", "target": "engaged_read", "count": engaged}
                )
            if group in ("download", "home", "compare") and rng.random() < 0.55:
                conversion_events_daily.append(
                    {"day": day, "source_group": group, "source_slug": slug,
                     "event_type": "copy_pkg_cmd", "target": "winget", "count": rng.randint(1, max(1, views // 22))}
                )
            if group == "download" and rng.random() < 0.65:
                conversion_events_daily.append(
                    {"day": day, "source_group": group, "source_slug": slug,
                     "event_type": "copy_checksum", "target": "sha256", "count": rng.randint(1, max(1, views // 24))}
                )
            if rng.random() < 0.45:
                conversion_events_daily.append(
                    {"day": day, "source_group": group, "source_slug": slug,
                     "event_type": "faq_expand", "target": "smartscreen", "count": rng.randint(1, max(1, views // 18))}
                )

            # Crawlers (leave pcloud & krakenfiles with 0 Googlebot/Bingbot to showcase indexing audit)
            for bot in bots:
                if slug in ("pcloud", "krakenfiles") and bot in ("Googlebot", "Bingbot"):
                    continue
                if rng.random() < (0.45 if bot in ("Googlebot", "Bingbot") else 0.22):
                    crawler_hits_daily.append(
                        {"day": day, "bot": bot, "page_group": group, "slug": slug,
                         "hits": rng.randint(1, 4)}
                    )

        site_daily_uniques.append(
            {"day": day, "unique_visitors": max(1, int(round(day_views_total * rng.uniform(0.68, 0.76))))}
        )

        # Geo & OS aggregates per page group
        for grp, grp_vol in [("compare", 120), ("host_guide", 150), ("home", 60), ("download", 38)]:
            for country, c_share in countries:
                for os_name, o_share in oses:
                    v = int(round(grp_vol * growth * c_share * o_share * rng.uniform(0.7, 1.3)))
                    if v > 0:
                        geo_os_daily.append(
                            {"day": day, "page_group": grp, "country": country, "os": os_name, "visits": v}
                        )

    referrer_details_daily, conversion_attribution_daily = build_demo_attribution(day_list, rng)
    stars_history, demo_releases = build_demo_stars_and_releases(day_list)
    fleet_active_daily, github_daily_snapshots, github_referrers_daily = build_demo_fleet_and_snapshots(
        day_list, stars_history, demo_releases, rng
    )
    win_exe = sum(r["windows_exe"] for r in demo_releases)
    win_msi = sum(r["windows_msi"] for r in demo_releases)
    win_all = win_exe + win_msi
    mac_all = sum(r["macos"] for r in demo_releases)
    lin_all = sum(r["linux"] for r in demo_releases)
    inst_all = win_all + mac_all + lin_all
    ext_all = sum(r["extensions"] for r in demo_releases)
    other_all = 92

    return {
        "meta": {
            "collected_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "mode": "demo",
            "days": days,
            "site": "mossdownloader.com",
        },
        "catalog": cat,
        "d1": {
            "campaign_clicks": campaign_clicks,
            "page_views_daily": page_views_daily,
            "site_daily_uniques": site_daily_uniques,
            "traffic_sources_daily": traffic_sources_daily,
            "referrer_details_daily": referrer_details_daily,
            "geo_os_daily": geo_os_daily,
            "conversion_events_daily": conversion_events_daily,
            "conversion_attribution_daily": conversion_attribution_daily,
            "crawler_hits_daily": crawler_hits_daily,
            "fleet_active_daily": fleet_active_daily,
            "github_daily_snapshots": github_daily_snapshots,
            "github_referrers_daily": github_referrers_daily,
        },
        "d1_status": {
            "mode": "demo",
            "tables": {k: {"ok": True, "rows": 0, "note": "Demo data"} for k in (
                "campaign_clicks", "page_views_daily", "site_daily_uniques",
                "traffic_sources_daily", "referrer_details_daily", "geo_os_daily",
                "conversion_events_daily", "conversion_attribution_daily", "crawler_hits_daily",
                "fleet_active_daily", "github_daily_snapshots", "github_referrers_daily",
            )},
            "warnings": [],
        },
        "github": {
            "available": True,
            "stars": stars_history[-1]["total_stars"] if stars_history else 89,
            "forks": 14,
            "views_14d": {"count": 1842, "uniques": 714},
            "clones_14d": {"count": 112, "uniques": 68},
            "windows_installers": win_all,
            "all_assets": inst_all + ext_all + other_all,
            "downloads_by_os": {
                "windows_exe": win_exe,
                "windows_msi": win_msi,
                "windows": win_all,
                "macos": mac_all,
                "linux": lin_all,
                "total_installers": inst_all,
                "extensions": ext_all,
                "other": other_all,
            },
            "latest_tag": cat["latest_release"].get("tag") or "v0.3.3",
            "referrers": [
                {"referrer": "mossdownloader.com", "count": 612, "uniques": 284},
                {"referrer": "Google", "count": 418, "uniques": 210},
                {"referrer": "reddit.com", "count": 324, "uniques": 168},
                {"referrer": "alternativeto.net", "count": 142, "uniques": 89},
                {"referrer": "news.ycombinator.com", "count": 96, "uniques": 54},
            ],
            "paths": [
                {"path": "/alecvs3/MossDL", "count": 1104, "uniques": 512},
                {"path": "/alecvs3/MossDL/releases", "count": 488, "uniques": 264},
                {"path": "/alecvs3/MossDL/releases/tag/v0.3.3", "count": 215, "uniques": 140},
            ],
            "releases": demo_releases,
            "stars_history": stars_history,
        },
        "github_deltas": compute_github_deltas(github_daily_snapshots),
        "extensions": build_demo_extensions(),
        "gsc": build_demo_gsc(),
        "bing": build_demo_bing(),
    }
