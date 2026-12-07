"""Render a 100% self-contained interactive HTML SEO & Traffic dashboard."""

from __future__ import annotations

import html
import json
from typing import Any

from .charts_js import CHARTS_JS
from .charts_stars_js import CHARTS_STARS_JS
from .dashboard_css import DASHBOARD_CSS
from .dashboard_js import DASHBOARD_JS
from .dashboard_tabs_js import DASHBOARD_TABS_JS


def _safe_json_for_script(payload: dict[str, Any]) -> str:
    """Serialize JSON safely for embedding inside an HTML <script> block."""
    raw = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
    return raw.replace("</", "<\\/").replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")


def render_dashboard_html(data: dict[str, Any], audit: dict[str, Any]) -> str:
    """Build the complete standalone HTML document for the SEO dashboard."""
    meta = data.get("meta", {})
    mode = str(meta.get("mode", "live"))
    is_demo = mode == "demo"
    badge_cls = "pill-demo" if is_demo else "pill-live"
    badge_text = "Demo Preview" if is_demo else "Live Telemetry"
    updated = html.escape(str(meta.get("collected_at", "")))
    site = html.escape(str(meta.get("site", "mossdownloader.com")))
    latest_tag = html.escape(str((data.get("catalog", {}).get("latest_release") or {}).get("tag", "")))

    embedded = {
        "meta": meta,
        "catalog": data.get("catalog", {}),
        "d1": data.get("d1", {}),
        "d1_status": data.get("d1_status", {}),
        "github": data.get("github", {}),
        "github_deltas": data.get("github_deltas", []),
        "extensions": data.get("extensions", {}),
        "gsc": data.get("gsc", {"queries": [], "pages": [], "files_loaded": []}),
        "bing": data.get("bing", {"source": "none", "queries": [], "pages": [], "files_loaded": []}),
        "audit": {
            "latest_version": audit.get("latest_version", ""),
            "summary": audit.get("summary", {}),
            "micro_conversions": audit.get("micro_conversions", {}),
            "smartscreen_survival": audit.get("smartscreen_survival", {}),
            "by_category": audit.get("by_category", {}),
            "opportunities": audit.get("opportunities", []),
        },
    }
    json_blob = _safe_json_for_script(embedded)

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>MossDL SEO &amp; Traffic Intelligence</title>
  <style>{DASHBOARD_CSS}</style>
</head>
<body>
  <div id="tooltip"></div>
  <div class="wrap">
    <header class="topbar">
      <div class="brand">
        <div class="brand-mark">M</div>
        <div>
          <h1>MossDL SEO &amp; Traffic Intelligence</h1>
          <div class="brand-sub">
            <span class="pill {badge_cls}">{badge_text}</span>
            <span>{site}</span>
            {f'<span>· Latest {latest_tag}</span>' if latest_tag else ''}
            <span>· Updated {updated}</span>
          </div>
        </div>
      </div>
      <div class="controls">
        <div class="range-group" role="group" aria-label="Timeframe">
          <button class="range-btn" data-days="7">7D</button>
          <button class="range-btn" data-days="14">14D</button>
          <button class="range-btn active" data-days="30">30D</button>
          <button class="range-btn" data-days="90">90D</button>
        </div>
      </div>
    </header>

    <div id="empty-banner" class="banner hidden">
      <div>
        <div class="banner-title">Live Cloudflare D1 telemetry is active and waiting for visits</div>
        <div class="banner-body">
          Zero page views have been recorded in the selected window yet. Live GitHub stats, <code>/go/*</code> campaign clicks,
          complete comparison/host guide inventory, and SEO freshness checks are shown below. Run <code>python scripts/seo_dashboard.py --demo</code>
          to preview charts with 30-day sample data.
        </div>
      </div>
    </div>

    <section id="kpi-strip" class="kpi-grid"></section>

    <nav class="tabs" role="tablist">
      <button class="tab-btn active" data-tab="overview">Overview</button>
      <button class="tab-btn" data-tab="comparisons">Comparisons (vs Download Managers)</button>
      <button class="tab-btn" data-tab="hosts">Host Guides (Per-Host SEO)</button>
      <button class="tab-btn" data-tab="sources">Traffic Sources &amp; Referrers</button>
      <button class="tab-btn" data-tab="funnel">Funnel &amp; Audience</button>
      <button class="tab-btn" data-tab="crawlers">Crawlers &amp; SEO Actions</button>
    </nav>

    <section id="panel-overview" class="panel active">
      <div class="grid-12">
        <div class="card">
          <div class="card-head">
            <h2 class="card-title">Daily Page Views, Unique Visitors &amp; Conversions</h2>
            <span class="card-note">Hover points for daily breakdown</span>
          </div>
          <div id="chart-trend" class="chart-box"></div>
        </div>
        <div class="card">
          <div class="card-head">
            <h2 class="card-title">Traffic Channels</h2>
            <span class="card-note">Organic, AI, Social, Directory, Direct</span>
          </div>
          <div id="chart-channels" class="chart-box"></div>
        </div>
      </div>
      <div class="card">
        <div class="card-head">
          <h2 class="card-title">GitHub Stars Over Time</h2>
          <span class="card-note">Cumulative star growth, daily new stars &amp; release markers (v0.2.0, v0.3.0, v0.3.3)</span>
        </div>
        <div id="chart-stars" class="chart-box"></div>
      </div>
      <div class="card">
        <div class="card-head">
          <h2 class="card-title">Total Downloads by OS &amp; Release (GitHub Releases)</h2>
          <span class="card-note" id="gh-dl-note">All-time GitHub Release downloads across Windows, macOS, Linux &amp; browser extensions</span>
        </div>
        <div class="grid-os">
          <div id="chart-gh-os" class="chart-box"></div>
          <div id="tbl-gh-releases" class="table-wrap"></div>
        </div>
      </div>
      <div class="grid-2">
        <div class="card">
          <div class="card-head"><h2 class="card-title">Desktop Fleet DAU &amp; SmartScreen Survival</h2><span class="card-note">Active updater clients by OS/version vs Windows downloads</span></div>
          <div id="card-fleet"></div>
        </div>
        <div class="card">
          <div class="card-head"><h2 class="card-title">Browser Extensions (Firefox AMO &amp; Chrome Web Store)</h2><span class="card-note">Live AMO API + Chrome Web Store stats</span></div>
          <div id="card-extensions"></div>
        </div>
      </div>
      <div class="grid-2">
        <div class="card">
          <div class="card-head"><h2 class="card-title">Page Group Performance</h2><span class="card-note">Comparisons vs Host Guides vs Home vs Download</span></div>
          <div id="chart-groups" class="chart-box"></div>
        </div>
        <div class="card">
          <div class="card-head"><h2 class="card-title">Top Performing SEO Pages</h2><span class="card-note">Click any header to sort</span></div>
          <div id="tbl-top-pages" class="table-wrap"></div>
        </div>
      </div>
    </section>

    <section id="panel-comparisons" class="panel">
      <div class="card">
        <div class="card-head">
          <h2 class="card-title">Comparison Pages — Views vs Attributed Installers</h2>
          <span class="card-note">/compare/ + all /*-alternative/ landing pages</span>
        </div>
        <div id="chart-comparisons" class="chart-box"></div>
      </div>
      <div class="card">
        <div class="card-head">
          <h2 class="card-title">Comparison Pages Breakdown</h2>
          <span class="card-note">Sortable by views, search traffic, CTR, installers, or crawls</span>
        </div>
        <div id="tbl-comparisons" class="table-wrap"></div>
      </div>
    </section>

    <section id="panel-hosts" class="panel">
      <div class="card">
        <div class="card-head">
          <h2 class="card-title">Per-Host SEO Guides — Views vs Attributed Installers</h2>
          <span class="card-note">Top host guides in selected window</span>
        </div>
        <div id="chart-hosts" class="chart-box"></div>
      </div>
      <div class="card">
        <div class="card-head">
          <h2 class="card-title">Host Guides Inventory &amp; Freshness</h2>
          <span class="card-note">Includes 0-view guides and checkedVersion freshness badges</span>
        </div>
        <div id="tbl-hosts" class="table-wrap"></div>
      </div>
    </section>

    <section id="panel-sources" class="panel">
      <div class="grid-2">
        <div class="card">
          <div class="card-head">
            <h2 class="card-title">Channel Mix</h2>
            <span class="card-note">All tracked visits in selected timeframe</span>
          </div>
          <div id="chart-sources-mix" class="chart-box"></div>
        </div>
        <div class="card">
          <div class="card-head">
            <h2 class="card-title">Top Referrer Domains</h2>
            <div class="filter-pills">
              <button class="filter-pill active" data-ref-group="all">All</button>
              <button class="filter-pill" data-ref-group="compare">Comparisons</button>
              <button class="filter-pill" data-ref-group="host_guide">Host Guides</button>
            </div>
          </div>
          <div id="tbl-referrers" class="table-wrap"></div>
        </div>
      </div>
      <div class="card">
        <div class="card-head">
          <h2 class="card-title">Exact Origin Context (Subreddits, Repos, Directories &amp; Click-IDs)</h2>
          <span class="card-note">Deep referrer path context &amp; click-ID recovery from referrer_details_daily</span>
        </div>
        <div id="tbl-ref-details" class="table-wrap"></div>
      </div>
      <div class="grid-2">
        <div class="card">
          <div class="card-head">
            <h2 class="card-title">Search Keywords &amp; UTM Terms</h2>
            <span class="card-note">Live keywords + Google Search Console / Bing Webmaster CSVs</span>
          </div>
          <div id="tbl-keywords" class="table-wrap" style="margin-bottom:14px"></div>
          <div id="tbl-gsc-queries" class="table-wrap"></div>
        </div>
        <div class="card">
          <div class="card-head">
            <h2 class="card-title">Browser &amp; Language Breakdown</h2>
            <span class="card-note">Observed client browsers and Accept-Language locales</span>
          </div>
          <div class="grid-2" style="margin-bottom:0">
            <div id="chart-browsers" class="chart-box" style="min-height:140px"></div>
            <div id="chart-langs" class="chart-box" style="min-height:140px"></div>
          </div>
        </div>
      </div>
      <div class="grid-2">
        <div class="card">
          <div class="card-head"><h2 class="card-title">UTM Campaigns &amp; /go/* Links</h2><span class="card-note">Tagged attribution links</span></div>
          <div id="tbl-utms" class="table-wrap" style="margin-bottom:14px"></div>
          <div id="tbl-campaigns" class="table-wrap"></div>
        </div>
        <div class="card">
          <div class="card-head"><h2 class="card-title">GitHub Repo Referrers (14d)</h2><span class="card-note">Live from GitHub Traffic API</span></div>
          <div id="tbl-gh-refs" class="table-wrap"></div>
        </div>
      </div>
      <div class="grid-2">
        <div class="card">
          <div class="card-head"><h2 class="card-title">Bing / DuckDuckGo Query Performance</h2><span class="card-note">Bing Webmaster API or CSV export</span></div>
          <div id="tbl-bing-queries" class="table-wrap"></div>
        </div>
        <div class="card">
          <div class="card-head"><h2 class="card-title">Daily GitHub Velocity &amp; Referrer Archive</h2><span class="card-note">Daily star &amp; installer deltas from github_daily_snapshots</span></div>
          <div id="tbl-gh-deltas" class="table-wrap"></div>
        </div>
      </div>
    </section>

    <section id="panel-funnel" class="panel">
      <div class="card">
        <div class="card-head"><h2 class="card-title">4-Stage Download Conversion Funnel</h2><span class="card-note">Landing Views → Download CTA → /download/ → Installer &amp; Extension</span></div>
        <div id="chart-funnel" class="chart-box"></div>
      </div>
      <div class="card">
        <div class="card-head"><h2 class="card-title">Engagement &amp; Invisible Micro-Conversions</h2><span class="card-note">Engaged Reads, Scoop/winget Copies, SHA-256 Checksum Copies &amp; SmartScreen/FAQ Expands</span></div>
        <div id="card-micro"></div>
      </div>
      <div class="card">
        <div class="card-head">
          <h2 class="card-title">Conversion Rate by Page Category</h2>
          <span class="card-note">Comparisons, Host Guides, Home, Guides Index &amp; Download</span>
        </div>
        <div id="tbl-cat-conv" class="table-wrap"></div>
      </div>
      <div class="card">
        <div class="card-head">
          <h2 class="card-title">Conversion Rate by Channel &amp; Keyword / Source</h2>
          <span class="card-note">Attributed CTA clicks, installers &amp; extensions from conversion_attribution_daily</span>
        </div>
        <div id="tbl-attr-conv" class="table-wrap"></div>
      </div>
      <div class="grid-2">
        <div class="card">
          <div class="card-head">
            <h2 class="card-title">Operating System Breakdown</h2>
            <span class="card-note">Windows desktop fit vs other OSes</span>
          </div>
          <div id="chart-os" class="chart-box"></div>
        </div>
        <div class="card">
          <div class="card-head">
            <h2 class="card-title">Top Countries</h2>
            <span class="card-note">Geo distribution across tracked visits</span>
          </div>
          <div id="tbl-countries" class="table-wrap"></div>
        </div>
      </div>
    </section>

    <section id="panel-crawlers" class="panel">
      <div class="grid-12">
        <div class="card">
          <div class="card-head">
            <h2 class="card-title">Search Engine &amp; AI Bot Crawl Matrix</h2>
            <span class="card-note">Googlebot, Bingbot, DuckDuckBot, PerplexityBot, OAI-SearchBot, ClaudeBot</span>
          </div>
          <div id="tbl-bots" class="table-wrap"></div>
        </div>
        <div class="card">
          <div class="card-head">
            <h2 class="card-title">Top Crawled Pages</h2>
            <span class="card-note">Most frequently crawled slugs in window</span>
          </div>
          <div id="tbl-bot-pages" class="table-wrap"></div>
        </div>
      </div>
      <div class="card">
        <div class="card-head">
          <h2 class="card-title">Prioritized SEO &amp; Conversion Optimization Actions</h2>
          <span class="card-note">Automatically generated from traffic, CTR, crawl coverage, and guide freshness</span>
        </div>
        <div id="opp-list" class="opp-list"></div>
      </div>
    </section>
  </div>

  <script>window.__SEO_DATA__ = {json_blob};</script>
  <script>{CHARTS_JS}</script>
  <script>{CHARTS_STARS_JS}</script>
  <script>{DASHBOARD_TABS_JS}</script>
  <script>{DASHBOARD_JS}</script>
</body>
</html>
"""
