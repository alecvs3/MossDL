"""Tab renderers for Traffic Sources, Deep Attribution, Funnel & Category Conversion, and Crawlers."""

DASHBOARD_TABS_JS = r"""
function renderFleetAndExtensions(v, gh, ext, survival) {
  const fleetEl = document.getElementById('card-fleet');
  if (fleetEl) {
    const fleetRows = v.fleet || [];
    if (!fleetRows.length) {
      fleetEl.innerHTML = '<div class="tip-note">No updater telemetry pings yet. Set <code>MOSSDL_UPDATE_URL=https://mossdownloader.com/api/update/latest.json</code> in the next desktop release to track daily active fleet clients by OS/version and SmartScreen survival %.</div>';
    } else {
      const latestDay = fleetRows.map(r => r.day).sort().slice(-1)[0];
      const dayRows = fleetRows.filter(r => r.day === latestDay);
      const totalDau = dayRows.reduce((s, r) => s + (+r.unique_clients || 0), 0);
      const osMap = {};
      const verMap = {};
      dayRows.forEach(r => {
        const c = +r.unique_clients || 0;
        const os = String(r.os || 'other').toLowerCase();
        const ver = String(r.app_version || 'unknown');
        osMap[os] = (osMap[os] || 0) + c;
        const vk = ver + ' · ' + os;
        verMap[vk] = (verMap[vk] || 0) + c;
      });
      const ssPct = survival && survival.windows_downloads > 0 ? fmtPct(survival.survival_pct) : '—';
      const ssSub = survival && survival.windows_downloads > 0
        ? `${fmtNum(survival.windows_active_clients)} active / ${fmtNum(survival.windows_downloads)} Win v${esc(survival.version)} DLs`
        : 'Waiting for release download baseline';
      const osBadges = Object.entries(osMap).sort((a, b) => b[1] - a[1])
        .map(([k, n]) => `<span class="badge b-info">${esc(k)}: ${fmtNum(n)}</span>`).join(' ');
      const verRows = Object.entries(verMap).sort((a, b) => b[1] - a[1]).slice(0, 6)
        .map(([k, n]) => `<tr><td class="mono">${esc(k)}</td><td class="num"><b>${fmtNum(n)}</b></td></tr>`).join('');
      fleetEl.innerHTML = `
        <div class="grid-2" style="margin-bottom:12px">
          <div class="kpi-card" style="padding:12px"><div class="kpi-label">Active Fleet DAU (${esc(latestDay)})</div><div class="kpi-value" style="font-size:22px">${fmtNum(totalDau)}</div><div class="kpi-sub">${osBadges}</div></div>
          <div class="kpi-card amber" style="padding:12px"><div class="kpi-label">SmartScreen Survival</div><div class="kpi-value" style="font-size:22px">${ssPct}</div><div class="kpi-sub">${ssSub}</div></div>
        </div>
        <table><thead><tr><th>Version · OS</th><th class="num">Active Clients</th></tr></thead><tbody>${verRows}</tbody></table>`;
    }
  }

  const extEl = document.getElementById('card-extensions');
  if (extEl) {
    const amo = (ext && ext.firefox_amo) || {};
    const cws = (ext && ext.chrome_cws) || {};
    const amoHtml = amo.available
      ? `<div class="kpi-value" style="font-size:22px">${fmtNum(amo.average_daily_users)} <span style="font-size:12px;color:#98aea1;font-weight:500">DAU</span></div>
         <div class="kpi-sub">${fmtNum(amo.weekly_downloads)} weekly DLs · ★ ${Number(amo.average_rating || 0).toFixed(1)} (${fmtNum(amo.rating_count)}) · v${esc(amo.current_version || '—')}</div>`
      : `<div class="kpi-value" style="font-size:20px;color:#6f8779">—</div><div class="kpi-sub">${esc(amo.error || 'AMO API unavailable')}</div>`;
    const cwsHtml = cws.available
      ? `<div class="kpi-value" style="font-size:22px">${fmtNum(cws.users)} <span style="font-size:12px;color:#98aea1;font-weight:500">users</span></div>
         <div class="kpi-sub">${cws.rating ? `★ ${Number(cws.rating).toFixed(1)} (${fmtNum(cws.rating_count)}) · ` : ''}${cws.installs ? `${fmtNum(cws.installs)} installs · ` : ''}source: ${esc(cws.source)}</div>`
      : `<div class="kpi-value" style="font-size:20px;color:#6f8779">—</div><div class="kpi-sub">Drop CWS CSVs in <code>scratch/seo-dashboard/cws/</code></div>`;
    extEl.innerHTML = `
      <div class="grid-2" style="margin-bottom:0">
        <div class="kpi-card sky" style="padding:14px"><div class="kpi-label">Firefox AMO (mossdl-capture)</div>${amoHtml}</div>
        <div class="kpi-card violet" style="padding:14px"><div class="kpi-label">Chrome Web Store</div>${cwsHtml}</div>
      </div>`;
  }
}

function renderCatalogTabs(v, renderTable) {
  renderHorizontalBars(document.getElementById('chart-comparisons'),
    [...v.comparisons].sort((a, b) => b.views - a.views).map(r => ({ label: r.short_name, v1: r.views, v2: r.installers })),
    { dual: true, l1: 'views', l2: 'installers', c1: COLORS.moss, c2: COLORS.amber });
  renderTable('tbl-comparisons', v.comparisons, [
    { k: 'short_name', label: 'Comparison Page', render: r => `<b>${esc(r.short_name)}</b><div class="mono">${esc(r.path)}</div>` },
    { k: 'views', label: 'Views', num: true, render: r => fmtNum(r.views) },
    { k: 'uniques', label: 'Uniques', num: true, render: r => fmtNum(r.uniques) },
    { k: 'organic', label: 'Organic', num: true, render: r => fmtNum(r.organic) },
    { k: 'ai', label: 'AI Search', num: true, render: r => fmtNum(r.ai) },
    { k: 'cta', label: 'CTA Clicks', num: true, render: r => fmtNum(r.cta) },
    { k: 'ctr', label: 'CTR %', num: true, render: r => fmtPct(r.ctr) },
    { k: 'engagedRate', label: 'Engaged %', num: true, render: r => fmtPct(r.engagedRate) },
    { k: 'installers', label: 'Installers', num: true, render: r => fmtNum(r.installers) },
    { k: 'bots', label: 'Bot Crawls', num: true, render: r => fmtNum(r.bots) },
    { k: 'topRef', label: 'Top Referrer', render: r => `<span class="mono">${esc(r.topRef)}</span>` },
  ], 'views');

  renderHorizontalBars(document.getElementById('chart-hosts'),
    [...v.hosts].filter(h => !h.is_hub).sort((a, b) => b.views - a.views).slice(0, 12).map(r => ({ label: r.name, v1: r.views, v2: r.installers })),
    { dual: true, l1: 'views', l2: 'installers', c1: COLORS.sky, c2: COLORS.moss });
  renderTable('tbl-hosts', v.hosts, [
    { k: 'name', label: 'Host Guide', render: r => `<b>${esc(r.name)}</b><div class="mono">${esc(r.path)}</div>` },
    { k: 'group', label: 'Group', render: r => `<span class="badge b-grp">${esc(r.group)}</span>` },
    { k: 'views', label: 'Views', num: true, render: r => fmtNum(r.views) },
    { k: 'uniques', label: 'Uniques', num: true, render: r => fmtNum(r.uniques) },
    { k: 'organic', label: 'Organic', num: true, render: r => fmtNum(r.organic) },
    { k: 'ai', label: 'AI Search', num: true, render: r => fmtNum(r.ai) },
    { k: 'cta', label: 'CTA Clicks', num: true, render: r => fmtNum(r.cta) },
    { k: 'ctr', label: 'CTR %', num: true, render: r => fmtPct(r.ctr) },
    { k: 'engagedRate', label: 'Engaged %', num: true, render: r => fmtPct(r.engagedRate) },
    { k: 'installers', label: 'Installers', num: true, render: r => fmtNum(r.installers) },
    { k: 'checked_version', label: 'Checked Ver', render: r => !r.checked_version ? '—' : `<span class="badge ${r.isStale ? 'b-warn' : 'b-ok'}">v${esc(r.checked_version)}${r.isStale ? ' stale' : ''}</span>` },
    { k: 'bots', label: 'Bot Crawls', num: true, render: r => fmtNum(r.bots) },
  ], 'views');
}

function renderSourcesTab(v, gh, gsc, bing, state, renderTable) {
  renderDonutChart(document.getElementById('chart-sources-mix'), Object.entries(CHANNEL_LABELS).map(([k, label]) => ({
    label, value: v.chTotals[k] || 0, color: CHANNEL_COLORS[k] || COLORS.slate
  })).filter(x => x.value > 0));

  const filteredRefs = {};
  v.referrers.forEach(r => {
    if (state.refGroup === 'compare' && r.group !== 'compare') return;
    if (state.refGroup === 'host_guide' && r.group !== 'host_guide' && r.group !== 'guides_index') return;
    const k = r.host + '|' + r.channel;
    (filteredRefs[k] ||= { host: r.host, channel: CHANNEL_LABELS[r.channel] || r.channel, visits: 0 }).visits += r.visits;
  });
  renderTable('tbl-referrers', Object.values(filteredRefs), [
    { k: 'host', label: 'Referrer Domain', render: r => `<b>${esc(r.host)}</b>` },
    { k: 'channel', label: 'Channel' },
    { k: 'visits', label: 'Visits', num: true, render: r => fmtNum(r.visits) },
  ], 'visits');

  renderTable('tbl-ref-details', v.originDetails, [
    { k: 'context', label: 'Origin Context / Path', render: r => r.context ? `<b class="mono" style="color:#edf4ef">${esc(r.context)}</b>` : '<span style="color:#6f8779">—</span>' },
    { k: 'host', label: 'Referrer Host', render: r => `<span class="mono">${esc(r.host || '—')}</span>` },
    { k: 'channel', label: 'Channel', render: r => esc(CHANNEL_LABELS[r.channel] || r.channel) },
    { k: 'clickId', label: 'Click-ID Source', render: r => r.clickId ? `<span class="badge b-info">${esc(r.clickId)}</span>` : '—' },
    { k: 'visits', label: 'Visits', num: true, render: r => fmtNum(r.visits) },
  ], 'visits');

  renderTable('tbl-keywords', v.keywords, [
    { k: 'keyword', label: 'Live Keyword / utm_term', render: r => `<b>${esc(r.keyword)}</b>` },
    { k: 'channel', label: 'Channel', render: r => esc(CHANNEL_LABELS[r.channel] || r.channel) },
    { k: 'host', label: 'Host', render: r => `<span class="mono">${esc(r.host || '—')}</span>` },
    { k: 'visits', label: 'Visits', num: true, render: r => fmtNum(r.visits) },
  ], 'visits');

  const gscQueries = (gsc && gsc.queries) || [];
  const gscEl = document.getElementById('tbl-gsc-queries');
  if (gscEl) {
    if (!gscQueries.length) {
      gscEl.innerHTML = '<div class="tip-note">No Search Console CSVs loaded yet — drop <code>Queries.csv</code> / <code>Pages.csv</code> from Google Search Console or Bing Webmaster Tools into <code>scratch/seo-dashboard/gsc/</code> and re-run.</div>';
    } else {
      renderTable('tbl-gsc-queries', gscQueries, [
        { k: 'query', label: 'GSC Search Query', render: r => `<b>${esc(r.query)}</b>` },
        { k: 'clicks', label: 'Clicks', num: true, render: r => fmtNum(r.clicks) },
        { k: 'impressions', label: 'Impressions', num: true, render: r => fmtNum(r.impressions) },
        { k: 'ctr', label: 'CTR', num: true, render: r => fmtPct(r.ctr) },
        { k: 'position', label: 'Avg Pos', num: true, render: r => Number(r.position || 0).toFixed(1) },
      ], 'clicks');
    }
  }

  renderHorizontalBars(document.getElementById('chart-browsers'),
    v.browsers.slice(0, 8).map(r => ({ label: r.browser, v1: r.visits })),
    { l1: 'visits', c1: COLORS.sky });
  renderHorizontalBars(document.getElementById('chart-langs'),
    v.langs.slice(0, 8).map(r => ({ label: r.lang, v1: r.visits })),
    { l1: 'visits', c1: COLORS.violet });

  renderTable('tbl-utms', v.utms, [
    { k: 'source', label: 'UTM Source' }, { k: 'campaign', label: 'UTM Campaign' },
    { k: 'visits', label: 'Visits', num: true, render: r => fmtNum(r.visits) },
  ], 'visits');
  renderTable('tbl-campaigns', v.campaigns, [
    { k: 'source', label: '/go/* Source', render: r => `<span class="mono">/go/${esc(r.source)}</span>` },
    { k: 'clicks', label: 'Clicks', num: true, render: r => fmtNum(r.clicks) },
  ], 'clicks');
  renderTable('tbl-gh-refs', gh.referrers || [], [
    { k: 'referrer', label: 'GitHub Referrer' },
    { k: 'count', label: 'Views (14d)', num: true, render: r => fmtNum(r.count) },
    { k: 'uniques', label: 'Uniques', num: true, render: r => fmtNum(r.uniques) },
  ], 'count');

  const bingQueries = (bing && bing.queries) || [];
  const bingEl = document.getElementById('tbl-bing-queries');
  if (bingEl) {
    if (!bingQueries.length) {
      bingEl.innerHTML = '<div class="tip-note">No Bing Webmaster data yet — set <code>BING_WEBMASTER_API_KEY</code> or drop Bing CSV exports into <code>scratch/seo-dashboard/bing/</code>.</div>';
    } else {
      renderTable('tbl-bing-queries', bingQueries, [
        { k: 'query', label: 'Bing / DDG Query', render: r => `<b>${esc(r.query)}</b>` },
        { k: 'clicks', label: 'Clicks', num: true, render: r => fmtNum(r.clicks) },
        { k: 'impressions', label: 'Impressions', num: true, render: r => fmtNum(r.impressions) },
        { k: 'ctr', label: 'CTR', num: true, render: r => fmtPct(r.ctr) },
        { k: 'position', label: 'Avg Pos', num: true, render: r => Number(r.position || 0).toFixed(1) },
      ], 'clicks');
    }
  }

  const ghDeltas = (v.ghDeltas || []).slice().reverse().slice(0, 14);
  const ghDeltaEl = document.getElementById('tbl-gh-deltas');
  if (ghDeltaEl) {
    if (!ghDeltas.length) {
      ghDeltaEl.innerHTML = '<div class="tip-note">No daily GitHub snapshots archived yet — run <code>python scripts/snapshot_github_daily.py</code> or enable <code>daily-metrics.yml</code>.</div>';
    } else {
      renderTable('tbl-gh-deltas', ghDeltas, [
        { k: 'day', label: 'Day', render: r => `<span class="mono">${esc(r.day)}</span>` },
        { k: 'new_stars', label: '+Stars', num: true, render: r => fmtNum(r.new_stars) },
        { k: 'new_win_dls', label: '+Win', num: true, render: r => fmtNum(r.new_win_dls) },
        { k: 'new_mac_dls', label: '+Mac', num: true, render: r => fmtNum(r.new_mac_dls) },
        { k: 'new_linux_dls', label: '+Linux', num: true, render: r => fmtNum(r.new_linux_dls) },
        { k: 'new_ext_zips', label: '+Ext', num: true, render: r => fmtNum(r.new_ext_zips) },
        { k: 'views_14d', label: 'Views 14d', num: true, render: r => fmtNum(r.views_14d) },
      ], 'day');
    }
  }
}

function renderFunnelTab(v, renderTable) {
  renderFunnelChart(document.getElementById('chart-funnel'), [
    { label: '1. Landing Page Views', sub: `${fmtNum(v.totalUniques)} unique visitors`, value: v.totalViews },
    { label: '2. Download CTA Clicks', sub: 'High-intent clicks to /download/', value: v.totalCta },
    { label: '3. /download/ Page Visits', sub: 'Reached installer page', value: v.downloadPageViews },
    { label: '4. Installer + Extension', sub: `${fmtNum(v.totalInstallers)} installers · ${fmtNum(v.totalExt)} extensions`, value: v.totalInstallers + v.totalExt },
  ]);

  const microEl = document.getElementById('card-micro');
  if (microEl) {
    const m = v.micro || {};
    const engPct = v.totalUniques ? (m.engaged_read / v.totalUniques) * 100 : 0;
    const cards = [
      { label: 'Engaged Reads', val: fmtNum(m.engaged_read || 0), sub: `${fmtPct(engPct)} of unique visitors`, cls: '' },
      { label: 'Scoop / winget Copies', val: fmtNum(m.copy_pkg_cmd || 0), sub: 'CLI package manager installs', cls: 'sky' },
      { label: 'SHA-256 Checksum Copies', val: fmtNum(m.copy_checksum || 0), sub: 'Security verification intent', cls: 'violet' },
      { label: 'SmartScreen / FAQ Expands', val: fmtNum(m.faq_expand || 0), sub: 'Friction & trust questions', cls: 'amber' },
    ];
    microEl.innerHTML = `<div class="kpi-grid" style="grid-template-columns:repeat(4,minmax(0,1fr));margin:0">${cards.map(c =>
      `<div class="kpi-card ${c.cls}" style="padding:13px"><div class="kpi-label">${c.label}</div><div class="kpi-value" style="font-size:22px">${c.val}</div><div class="kpi-sub">${c.sub}</div></div>`
    ).join('')}</div>`;
  }

  renderTable('tbl-cat-conv', v.byCategory, [
    { k: 'label', label: 'Page Category', render: r => `<b>${esc(r.label)}</b>` },
    { k: 'views', label: 'Views', num: true, render: r => fmtNum(r.views) },
    { k: 'uniques', label: 'Uniques', num: true, render: r => fmtNum(r.uniques) },
    { k: 'cta', label: 'CTA Clicks', num: true, render: r => fmtNum(r.cta) },
    { k: 'installers', label: 'Installers', num: true, render: r => fmtNum(r.installers) },
    { k: 'ext', label: 'Extensions', num: true, render: r => fmtNum(r.ext) },
    { k: 'convRate', label: 'Conv Rate %', num: true, render: r => `<b style="color:${r.convRate >= 8 ? '#4ade80' : '#edf4ef'}">${fmtPct(r.convRate)}</b>` },
  ], 'views');

  renderTable('tbl-attr-conv', v.attrConversions, [
    { k: 'channel', label: 'Channel', render: r => esc(CHANNEL_LABELS[r.channel] || r.channel) },
    { k: 'source', label: 'Referrer / Keyword', render: r => `<b class="mono" style="color:#edf4ef">${esc(r.source)}</b>` },
    { k: 'visits', label: 'Visits', num: true, render: r => r.visits ? fmtNum(r.visits) : '—' },
    { k: 'cta', label: 'CTA Clicks', num: true, render: r => fmtNum(r.cta) },
    { k: 'installers', label: 'Installers', num: true, render: r => fmtNum(r.installers) },
    { k: 'ext', label: 'Ext', num: true, render: r => fmtNum(r.ext) },
    { k: 'convRate', label: 'Conv %', num: true, render: r => r.visits ? fmtPct(r.convRate) : '—' },
  ], 'installers');

  renderHorizontalBars(document.getElementById('chart-os'),
    v.oses.map(r => ({ label: r.os.toUpperCase(), v1: r.visits })),
    { l1: 'visits', c1: COLORS.sky });
  renderTable('tbl-countries', v.countries.slice(0, 15), [
    { k: 'country', label: 'Country' },
    { k: 'visits', label: 'Visits', num: true, render: r => fmtNum(r.visits) },
  ], 'visits');
}

function renderCrawlersTab(v, opps, renderTable) {
  renderTable('tbl-bots', v.botMatrix, [
    { k: 'bot', label: 'Crawler Bot', render: r => `<b>${esc(r.bot)}</b>` },
    { k: 'compare', label: 'Comparisons', num: true, render: r => fmtNum(r.compare) },
    { k: 'host_guide', label: 'Host Guides', num: true, render: r => fmtNum(r.host_guide) },
    { k: 'home', label: 'Home / DL', num: true, render: r => fmtNum(r.home) },
    { k: 'total', label: 'Total Hits', num: true, render: r => fmtNum(r.total) },
  ], 'total');
  renderTable('tbl-bot-pages', v.botPages, [
    { k: 'slug', label: 'Top Crawled Page', render: r => `<span class="mono">${esc(r.slug)}</span>` },
    { k: 'hits', label: 'Bot Hits', num: true, render: r => fmtNum(r.hits) },
  ], 'hits');
  document.getElementById('opp-list').innerHTML = opps.length ? opps.map(o => `
    <div class="opp-card ${esc(o.severity)}">
      <div class="opp-head">
        <span class="badge ${o.severity === 'high' ? 'b-high' : o.severity === 'medium' ? 'b-warn' : 'b-info'}">${esc(o.severity)}</span>
        <span class="badge b-grp">${esc(o.category)}</span>
        <span class="mono">${esc(o.page)}</span>
      </div>
      <div class="opp-title">${esc(o.title)}</div>
      <div class="opp-detail">${esc(o.detail)}</div>
      <div class="opp-action">→ ${esc(o.action)}</div>
    </div>`).join('') : '<div class="chart-empty">No SEO recommendations flagged.</div>';
}
"""
