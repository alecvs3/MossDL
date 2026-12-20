"""Supplemental realistic demo generators for stars, deep attribution, and GSC."""

from __future__ import annotations

import random
from typing import Any


def build_demo_stars_and_releases(day_list: list[str]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Build deterministic stars_history (1 -> 89 stars) with release-day spikes."""
    n = len(day_list)
    idx_020 = max(1, int(round(n * 0.14)))
    idx_030 = max(idx_020 + 2, int(round(n * 0.50)))
    idx_032 = max(idx_030 + 2, int(round(n * 0.72)))
    idx_033 = max(idx_032 + 2, min(n - 2, int(round(n * 0.86))))

    # Base daily star gains across 30 days totaling 89 stars with clear release spikes
    spike_map = {idx_020: 9, idx_030: 14, idx_032: 6, idx_033: 12}
    rng = random.Random(101)
    gains: list[int] = []
    for i in range(n):
        if i == 0:
            gains.append(1)
        elif i in spike_map:
            gains.append(spike_map[i])
        else:
            gains.append(rng.choice([0, 1, 1, 2, 2, 3]))

    # Normalize total to exactly 89 stars
    target_total = 89
    diff = target_total - sum(gains)
    step_idx = n - 1
    while diff != 0:
        if diff > 0:
            gains[step_idx] += 1
            diff -= 1
        elif gains[step_idx] > (1 if step_idx == 0 else 0):
            gains[step_idx] -= 1
            diff += 1
        step_idx = (step_idx - 1) % n

    stars_history: list[dict[str, Any]] = []
    running = 0
    for day, new_s in zip(day_list, gains):
        running += new_s
        stars_history.append({"day": day, "new_stars": new_s, "total_stars": running})

    releases = [
        {"tag": "v0.3.3", "published_at": day_list[idx_033], "windows_exe": 318, "windows_msi": 94, "windows": 412,
         "macos": 68, "linux": 54, "installer_downloads": 534, "extensions": 82},
        {"tag": "v0.3.2", "published_at": day_list[idx_032], "windows_exe": 192, "windows_msi": 56, "windows": 248,
         "macos": 41, "linux": 33, "installer_downloads": 322, "extensions": 48},
        {"tag": "v0.3.0", "published_at": day_list[idx_030], "windows_exe": 144, "windows_msi": 40, "windows": 184,
         "macos": 29, "linux": 22, "installer_downloads": 235, "extensions": 36},
        {"tag": "v0.2.0", "published_at": day_list[idx_020], "windows_exe": 96, "windows_msi": 24, "windows": 120,
         "macos": 18, "linux": 14, "installer_downloads": 152, "extensions": 24},
    ]
    return stars_history, releases


def build_demo_attribution(
    day_list: list[str], rng: random.Random
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Generate realistic referrer_details_daily and conversion_attribution_daily rows."""
    origins = [
        ("compare", "idm-alternative", "social", "reddit.com", "r/software", "", "", 11),
        ("compare", "jdownloader-alternative", "social", "reddit.com", "r/rust", "", "", 7),
        ("home", "home", "social", "reddit.com", "r/Windows11", "", "", 6),
        ("home", "home", "directory", "github.com", "alecvs3/MossDL", "", "", 12),
        ("compare", "idm-alternative", "directory", "alternativeto.net", "software/internet-download-manager", "", "", 9),
        ("compare", "fdm-alternative", "directory", "alternativeto.net", "software/free-download-manager", "", "", 5),
        ("host_guide", "gofile", "referral", "fmhy.net", "downloading", "", "", 6),
        ("compare", "idm-alternative", "organic_search", "google.com", "", "free idm alternative", "", 14),
        ("host_guide", "google-drive", "organic_search", "google.com", "", "google drive download manager", "", 11),
        ("host_guide", "datanodes", "organic_search", "google.com", "", "datanodes download manager", "", 8),
        ("compare", "jdownloader-alternative", "organic_search", "duckduckgo.com", "", "jdownloader alternative rust", "", 6),
        ("compare", "idm-alternative", "ai_search", "perplexity.ai", "", "open source idm replacement windows", "", 7),
        ("host_guide", "gofile", "organic_search", "bing.com", "", "gofile bulk downloader", "msclkid", 5),
        ("compare", "idm-alternative", "organic_search", "google.com", "", "mossdl download manager", "gclid", 6),
        ("home", "home", "social", "reddit.com", "r/software", "", "rdt_cid", 4),
        ("host_guide", "mediafire", "social", "facebook.com", "", "", "fbclid", 3),
    ]
    browsers = [("Chrome", 0.54), ("Edge", 0.20), ("Firefox", 0.14), ("Brave", 0.08), ("Safari", 0.04)]
    langs = [("en-US", 0.48), ("de-DE", 0.12), ("en-GB", 0.11), ("pt-BR", 0.08), ("fr-FR", 0.07), ("pl-PL", 0.05), ("ja-JP", 0.05), ("es-ES", 0.04)]
    browser_names, browser_weights = zip(*browsers)
    lang_names, lang_weights = zip(*langs)

    ref_details: list[dict[str, Any]] = []
    conv_attr: list[dict[str, Any]] = []

    for idx, day in enumerate(day_list):
        growth = 0.72 + 0.58 * (idx / max(len(day_list) - 1, 1))
        for grp, slug, ch, host, ctx, kw, cid, base in origins:
            visits = max(1, int(round(rng.gauss(base * growth, max(1.0, base * 0.22)))))
            browser = rng.choices(browser_names, weights=browser_weights, k=1)[0]
            lang = rng.choices(lang_names, weights=lang_weights, k=1)[0]
            ref_details.append({
                "day": day,
                "page_group": grp,
                "slug": slug,
                "channel": ch,
                "referrer_host": host,
                "referrer_context": ctx,
                "keyword": kw,
                "click_id_source": cid,
                "browser": browser,
                "lang": lang,
                "visits": visits,
            })

            label = kw or ctx or host or ch
            cta = max(0, int(round(visits * rng.uniform(0.10, 0.26))))
            inst = max(0, int(round(cta * rng.uniform(0.35, 0.65))))
            if cta:
                conv_attr.append({
                    "day": day,
                    "source_group": grp,
                    "source_slug": slug,
                    "channel": ch,
                    "referrer_or_kw": label,
                    "event_type": "cta_download_page",
                    "target": "/download/",
                    "count": cta,
                })
            if inst:
                conv_attr.append({
                    "day": day,
                    "source_group": grp,
                    "source_slug": slug,
                    "channel": ch,
                    "referrer_or_kw": label,
                    "event_type": "installer_download",
                    "target": "MossDL_0.3.3_x64-setup.exe",
                    "count": inst,
                })
            if rng.random() < 0.25 and inst:
                conv_attr.append({
                    "day": day,
                    "source_group": grp,
                    "source_slug": slug,
                    "channel": ch,
                    "referrer_or_kw": label,
                    "event_type": "ext_chrome",
                    "target": "ext_chrome",
                    "count": max(1, inst // 3),
                })
            engaged = max(0, int(round(visits * rng.uniform(0.32, 0.58))))
            if engaged:
                conv_attr.append({
                    "day": day,
                    "source_group": grp,
                    "source_slug": slug,
                    "channel": ch,
                    "referrer_or_kw": label,
                    "event_type": "engaged_read",
                    "target": "engaged_read",
                    "count": engaged,
                })

    return ref_details, conv_attr


def build_demo_gsc() -> dict[str, Any]:
    """Sample Google Search Console queries & pages for demo preview."""
    return {
        "queries": [
            {"query": "idm alternative free", "clicks": 312, "impressions": 4820, "ctr": 6.47, "position": 4.2},
            {"query": "mossdl", "clicks": 264, "impressions": 540, "ctr": 48.89, "position": 1.1},
            {"query": "google drive download manager", "clicks": 198, "impressions": 5410, "ctr": 3.66, "position": 6.8},
            {"query": "jdownloader alternative windows", "clicks": 174, "impressions": 3120, "ctr": 5.58, "position": 5.1},
            {"query": "datanodes download manager", "clicks": 146, "impressions": 1640, "ctr": 8.90, "position": 2.9},
            {"query": "gofile bulk downloader", "clicks": 132, "impressions": 2180, "ctr": 6.06, "position": 4.5},
            {"query": "pixeldrain batch download", "clicks": 94, "impressions": 1790, "ctr": 5.25, "position": 5.9},
            {"query": "mediafire download manager", "clicks": 88, "impressions": 3640, "ctr": 2.42, "position": 8.7},
        ],
        "pages": [
            {"page": "https://mossdownloader.com/idm-alternative/", "clicks": 418, "impressions": 7120, "ctr": 5.87, "position": 4.6},
            {"page": "https://mossdownloader.com/guides/google-drive/", "clicks": 284, "impressions": 6980, "ctr": 4.07, "position": 6.2},
            {"page": "https://mossdownloader.com/", "clicks": 266, "impressions": 1940, "ctr": 13.71, "position": 2.4},
            {"page": "https://mossdownloader.com/guides/datanodes/", "clicks": 192, "impressions": 2380, "ctr": 8.07, "position": 3.1},
            {"page": "https://mossdownloader.com/guides/gofile/", "clicks": 168, "impressions": 2890, "ctr": 5.81, "position": 4.8},
        ],
        "files_loaded": ["demo/Queries.csv", "demo/Pages.csv"],
    }


def build_demo_fleet_and_snapshots(
    day_list: list[str],
    stars_history: list[dict[str, Any]],
    releases: list[dict[str, Any]],
    rng: random.Random,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Generate realistic fleet_active_daily, github_daily_snapshots, and github_referrers_daily."""
    fleet_rows: list[dict[str, Any]] = []
    snap_rows: list[dict[str, Any]] = []
    gh_ref_rows: list[dict[str, Any]] = []

    n = max(len(day_list), 1)
    tot_win = sum(r["windows"] for r in releases)
    tot_mac = sum(r["macos"] for r in releases)
    tot_lin = sum(r["linux"] for r in releases)
    tot_ext = sum(r["extensions"] for r in releases)

    win_cur, mac_cur, lin_cur, ext_cur = int(tot_win * 0.45), int(tot_mac * 0.45), int(tot_lin * 0.45), int(tot_ext * 0.45)
    win_step = max(1, (tot_win - win_cur) // max(n - 1, 1))
    mac_step = max(1, (tot_mac - mac_cur) // max(n - 1, 1))
    lin_step = max(1, (tot_lin - lin_cur) // max(n - 1, 1))
    ext_step = max(1, (tot_ext - ext_cur) // max(n - 1, 1))

    gh_refs_pool = [
        ("mossdownloader.com", 42, 22),
        ("Google", 28, 16),
        ("reddit.com", 24, 13),
        ("alternativeto.net", 11, 7),
        ("news.ycombinator.com", 8, 5),
    ]

    for idx, day in enumerate(day_list):
        prog = idx / max(n - 1, 1)
        win_v033 = int(round(120 + 190 * prog + rng.randint(-6, 6)))
        win_v032 = max(12, int(round(140 * (1.0 - 0.65 * prog) + rng.randint(-4, 4))))
        mac_v033 = int(round(22 + 30 * prog + rng.randint(-2, 2)))
        lin_v033 = int(round(18 + 24 * prog + rng.randint(-2, 2)))
        fleet_rows.extend([
            {"day": day, "app_version": "0.3.3", "os": "windows", "arch": "x86_64", "unique_clients": win_v033, "check_count": int(win_v033 * 1.4)},
            {"day": day, "app_version": "0.3.2", "os": "windows", "arch": "x86_64", "unique_clients": win_v032, "check_count": int(win_v032 * 1.3)},
            {"day": day, "app_version": "0.3.3", "os": "macos", "arch": "aarch64", "unique_clients": mac_v033, "check_count": int(mac_v033 * 1.2)},
            {"day": day, "app_version": "0.3.3", "os": "linux", "arch": "x86_64", "unique_clients": lin_v033, "check_count": int(lin_v033 * 1.2)},
        ])

        if idx == n - 1:
            win_cur, mac_cur, lin_cur, ext_cur = tot_win, tot_mac, tot_lin, tot_ext
        elif idx > 0:
            win_cur = min(tot_win, win_cur + max(2, int(win_step * rng.uniform(0.7, 1.4))))
            mac_cur = min(tot_mac, mac_cur + max(1, int(mac_step * rng.uniform(0.6, 1.5))))
            lin_cur = min(tot_lin, lin_cur + max(0, int(lin_step * rng.uniform(0.6, 1.5))))
            ext_cur = min(tot_ext, ext_cur + max(0, int(ext_step * rng.uniform(0.6, 1.5))))

        stars_val = stars_history[idx]["total_stars"] if idx < len(stars_history) else 89
        views_14d = int(round(920 + 920 * prog + rng.randint(-35, 35)))
        snap_rows.append({
            "day": day,
            "stars": stars_val,
            "forks": 6 + int(round(8 * prog)),
            "views_14d": views_14d,
            "unique_views_14d": int(round(views_14d * 0.39)),
            "clones_14d": int(round(62 + 50 * prog)),
            "unique_clones_14d": int(round(36 + 32 * prog)),
            "win_installers": win_cur,
            "mac_installers": mac_cur,
            "linux_installers": lin_cur,
            "ext_zips": ext_cur,
            "amo_daily_users": int(round(84 + 58 * prog)),
            "amo_weekly_dls": int(round(38 + 26 * prog)),
        })

        for ref_name, base_v, base_u in gh_refs_pool:
            gh_ref_rows.append({
                "day": day,
                "referrer": ref_name,
                "views": max(1, int(round(base_v * (0.7 + 0.6 * prog) + rng.randint(-3, 4)))),
                "uniques": max(1, int(round(base_u * (0.7 + 0.6 * prog) + rng.randint(-2, 3)))),
            })

    return fleet_rows, snap_rows, gh_ref_rows


def build_demo_extensions() -> dict[str, Any]:
    """Sample Firefox AMO and Chrome Web Store stats for demo preview."""
    return {
        "firefox_amo": {
            "available": True,
            "average_daily_users": 142,
            "weekly_downloads": 64,
            "average_rating": 4.9,
            "rating_count": 14,
            "current_version": "0.3.3",
            "url": "https://addons.mozilla.org/firefox/addon/mossdl-capture/",
        },
        "chrome_cws": {
            "available": True,
            "source": "web",
            "users": 486,
            "installs": 134,
            "rating": 4.8,
            "rating_count": 23,
            "files_loaded": [],
            "error": "",
            "url": "https://chromewebstore.google.com/detail/mossdl-capture/dknlgnaknfaoflbmobdknjfjdagieccm",
        },
    }


def build_demo_bing() -> dict[str, Any]:
    """Sample Bing Webmaster Tools queries & pages for demo preview."""
    return {
        "source": "csv",
        "queries": [
            {"query": "idm alternative windows 11", "clicks": 86, "impressions": 1420, "ctr": 6.06, "position": 3.4},
            {"query": "mossdl download manager", "clicks": 64, "impressions": 180, "ctr": 35.56, "position": 1.2},
            {"query": "free download manager open source", "clicks": 52, "impressions": 1680, "ctr": 3.10, "position": 5.8},
            {"query": "gofile downloader windows", "clicks": 44, "impressions": 890, "ctr": 4.94, "position": 3.9},
            {"query": "jdownloader alternative lightweight", "clicks": 38, "impressions": 740, "ctr": 5.14, "position": 4.3},
        ],
        "pages": [
            {"page": "https://mossdownloader.com/idm-alternative/", "clicks": 112, "impressions": 2140, "ctr": 5.23, "position": 3.8},
            {"page": "https://mossdownloader.com/guides/gofile/", "clicks": 68, "impressions": 1290, "ctr": 5.27, "position": 4.1},
            {"page": "https://mossdownloader.com/", "clicks": 64, "impressions": 520, "ctr": 12.31, "position": 2.1},
        ],
        "files_loaded": ["demo/bing_queries.csv"],
    }
