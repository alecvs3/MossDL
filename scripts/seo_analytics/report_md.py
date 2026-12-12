"""Render a concise Markdown summary alongside the interactive HTML dashboard."""

from __future__ import annotations

from typing import Any


def render_markdown_report(data: dict[str, Any], audit: dict[str, Any]) -> str:
    """Render a concise, scannable Markdown summary alongside the HTML dashboard."""
    meta = data.get("meta", {})
    gh = data.get("github", {})
    s = audit.get("summary", {})
    lines = [
        "# MossDL SEO & Traffic Intelligence Report",
        "",
        f"- **Mode:** `{meta.get('mode', 'live')}` · **Window:** last {meta.get('days', 90)} days · **Updated:** {meta.get('collected_at', '')}",
        f"- **Unique Visitors:** {s.get('total_unique_visitors', 0):,} · **Page Views:** {s.get('total_views', 0):,} · "
        f"**Download CTA Clicks:** {s.get('total_cta_clicks', 0):,} · **Attributed Installers:** {s.get('total_installer_downloads', 0):,}",
        f"- **Bot Crawls:** {s.get('total_bot_crawls', 0):,} · **Stale Host Guides:** {s.get('stale_host_guides', 0)} · **Uncrawled SEO Pages:** {s.get('uncrawled_pages', 0)}",
    ]
    if gh.get("available"):
        dos = gh.get("downloads_by_os") or {}
        win_dl = int(dos.get("windows", gh.get("windows_installers", 0)) or 0)
        mac_dl = int(dos.get("macos", 0) or 0)
        lin_dl = int(dos.get("linux", 0) or 0)
        tot_dl = int(dos.get("total_installers", win_dl + mac_dl + lin_dl) or 0)
        ext_dl = int(dos.get("extensions", 0) or 0)
        lines.append(
            f"- **GitHub:** {gh.get('stars', 0):,} stars · {gh.get('forks', 0):,} forks · "
            f"{tot_dl:,} installers (Win {win_dl:,} · macOS {mac_dl:,} · Linux {lin_dl:,} · Ext {ext_dl:,}) "
            f"({gh.get('latest_tag', '')})"
        )

    ss = audit.get("smartscreen_survival") or {}
    if ss.get("total_fleet_dau", 0) > 0:
        lines.append(
            f"- **Desktop Fleet DAU:** {ss.get('total_fleet_dau', 0):,} active clients · "
            f"**SmartScreen Survival (v{ss.get('version', '')}):** {ss.get('survival_pct', 0.0):.1f}% "
            f"({ss.get('windows_active_clients', 0):,} active / {ss.get('windows_downloads', 0):,} Win downloads)"
        )
    ext = data.get("extensions") or {}
    amo = ext.get("firefox_amo") or {}
    cws = ext.get("chrome_cws") or {}
    if amo.get("available") or cws.get("available"):
        amo_str = f"AMO {amo.get('average_daily_users', 0):,} DAU ({amo.get('weekly_downloads', 0):,}/wk)" if amo.get("available") else "AMO n/a"
        cws_str = f"CWS {cws.get('users', 0):,} users" if cws.get("available") else "CWS n/a"
        lines.append(f"- **Browser Extensions:** {amo_str} · {cws_str}")
    mc = audit.get("micro_conversions") or {}
    if any(mc.values()):
        lines.append(
            f"- **Micro-Conversions:** {mc.get('engaged_read', 0):,} engaged reads · "
            f"{mc.get('copy_pkg_cmd', 0):,} pkg copies · {mc.get('copy_checksum', 0):,} checksum copies · "
            f"{mc.get('faq_expand', 0):,} FAQ expands"
        )

    by_cat = audit.get("by_category") or {}
    if by_cat:
        lines += [
            "",
            "## Category Conversion Summary",
            "",
            "| Category | Views | Uniques | CTA Clicks | Installers | Ext Clicks | Conv % |",
            "| --- | ---: | ---: | ---: | ---: | ---: | ---: |",
        ]
        for cat_key, row in by_cat.items():
            label = row.get("label", cat_key)
            lines.append(
                f"| {label} | {row.get('views', 0):,} | {row.get('uniques', 0):,} | "
                f"{row.get('cta_clicks', 0):,} | {row.get('installers', 0):,} | "
                f"{row.get('ext_clicks', 0):,} | {row.get('conv_rate_pct', 0.0):.1f}% |"
            )

    if gh.get("available") and (gh.get("releases") or gh.get("downloads_by_os")):
        dos = gh.get("downloads_by_os") or {}
        lines += [
            "",
            "## Downloads by OS & Release (GitHub Releases)",
            "",
            "| Release | Date | Windows | macOS | Linux | Total Installers | Ext Zips |",
            "| --- | --- | ---: | ---: | ---: | ---: | ---: |",
        ]
        for rel in gh.get("releases", []):
            win = int(rel.get("windows", rel.get("installer_downloads", 0)) or 0)
            mac = int(rel.get("macos", 0) or 0)
            lin = int(rel.get("linux", 0) or 0)
            tot = int(rel.get("installer_downloads", win + mac + lin) or 0)
            ext = int(rel.get("extensions", 0) or 0)
            lines.append(
                f"| {rel.get('tag', '')} | {rel.get('published_at', '') or '—'} | "
                f"{win:,} | {mac:,} | {lin:,} | {tot:,} | {ext:,} |"
            )
        win_all = int(dos.get("windows", gh.get("windows_installers", 0)) or 0)
        mac_all = int(dos.get("macos", 0) or 0)
        lin_all = int(dos.get("linux", 0) or 0)
        tot_all = int(dos.get("total_installers", win_all + mac_all + lin_all) or 0)
        ext_all = int(dos.get("extensions", 0) or 0)
        lines.append(
            f"| **All-Time Total** | — | **{win_all:,}** | **{mac_all:,}** | "
            f"**{lin_all:,}** | **{tot_all:,}** | **{ext_all:,}** |"
        )

    lines += ["", "## Prioritized SEO & Conversion Actions", ""]
    for opp in audit.get("opportunities", []):
        lines.append(f"- **[{opp['severity'].upper()}] {opp['title']}** (`{opp['page']}`) — {opp['action']}")
    if not audit.get("opportunities"):
        lines.append("- No action items detected.")

    lines += [
        "",
        "## Comparisons (`vs Download Managers`)",
        "",
        "| Page | Views | Uniques | Organic | AI | CTA Clicks | CTR % | Engaged % | Installers | Bots | Top Referrer |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |",
    ]
    for r in sorted(audit.get("comparisons", []), key=lambda x: x["views"], reverse=True):
        lines.append(
            f"| {r['short_name']} (`{r['path']}`) | {r['views']:,} | {r.get('unique_visitors', 0):,} | "
            f"{r['organic_search']:,} | {r['ai_search']:,} | {r['cta_clicks']:,} | {r['cta_ctr_pct']:.1f}% | "
            f"{r.get('engaged_rate_pct', 0.0):.1f}% | {r['installer_downloads']:,} | {r['bot_crawls']:,} | {r['top_referrer']} |"
        )

    lines += [
        "",
        "## Host Guides (`Per-Host SEO`)",
        "",
        "| Host | Group | Views | Uniques | Organic | AI | CTA Clicks | CTR % | Engaged % | Installers | Checked Ver | Bots |",
        "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- | ---: |",
    ]
    for r in sorted(audit.get("hosts", []), key=lambda x: x["views"], reverse=True):
        ver = r["checked_version"] or "—"
        if r["is_stale"]:
            ver = f"{ver} (stale)"
        lines.append(
            f"| {r['name']} (`{r['path']}`) | {r['group']} | {r['views']:,} | {r.get('unique_visitors', 0):,} | "
            f"{r['organic_search']:,} | {r['ai_search']:,} | {r['cta_clicks']:,} | {r['cta_ctr_pct']:.1f}% | "
            f"{r.get('engaged_rate_pct', 0.0):.1f}% | {r['installer_downloads']:,} | {ver} | {r['bot_crawls']:,} |"
        )

    return "\n".join(lines) + "\n"
