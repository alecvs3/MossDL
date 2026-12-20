"""Interactive client-side state, timeframe filtering, aggregation, and Overview/SEO tabs."""

DASHBOARD_JS = r"""
(function () {
  const DATA = window.__SEO_DATA__;
  const state = { days: 30, tab: 'overview', refGroup: 'all', sort: {} };
  const CAT_DEFS = [
    ['compare', 'Comparisons'],
    ['host_guide', 'Host Guides'],
    ['home', 'Home'],
    ['guides_index', 'Guides Index'],
    ['download', 'Download'],
    ['other', 'Other'],
  ];
  const CAT_SET = new Set(CAT_DEFS.map(c => c[0]));

  function cutoffIso(days) {
    const allDays = [];
    Object.values(DATA.d1 || {}).forEach(rows => (rows || []).forEach(r => { if (r.day) allDays.push(r.day); }));
    const anchor = allDays.length ? allDays.sort()[allDays.length - 1] : new Date().toISOString().slice(0, 10);
    const d = new Date(anchor + 'T00:00:00Z');
    d.setUTCDate(d.getUTCDate() - (days - 1));
    return d.toISOString().slice(0, 10);
  }

  function filterWindow(rows, cutoff) {
    return (rows || []).filter(r => !r.day || r.day >= cutoff);
  }

  function versionTuple(v) {
    return String(v || '').replace(/^v/, '').split('.').map(x => parseInt(x, 10) || 0);
  }
  function isStale(checkedVer, latestVer) {
    if (!checkedVer || !latestVer) return false;
    const a = versionTuple(checkedVer), b = versionTuple(latestVer);
    for (let i = 0; i < Math.max(a.length, b.length); i++) {
      if ((a[i] || 0) !== (b[i] || 0)) return (a[i] || 0) < (b[i] || 0);
    }
    return false;
  }

  function computeView(days) {
    const cutoff = cutoffIso(days);
    const d1 = DATA.d1 || {};
    const pv = filterWindow(d1.page_views_daily, cutoff);
    const siteUniq = filterWindow(d1.site_daily_uniques, cutoff);
    const src = filterWindow(d1.traffic_sources_daily, cutoff);
    const refDet = filterWindow(d1.referrer_details_daily, cutoff);
    const geo = filterWindow(d1.geo_os_daily, cutoff);
    const conv = filterWindow(d1.conversion_events_daily, cutoff);
    const convAttr = filterWindow(d1.conversion_attribution_daily, cutoff);
    const bots = filterWindow(d1.crawler_hits_daily, cutoff);
    const camps = filterWindow(d1.campaign_clicks, cutoff);
    const fleet = filterWindow(d1.fleet_active_daily, cutoff);
    const ghDeltas = filterWindow(DATA.github_deltas || [], cutoff);

    const bySlug = {};
    const ensure = slug => (bySlug[slug] ||= {
      views: 0, uniques: 0, desktop: 0, windows: 0, organic: 0, ai: 0, social: 0, directory: 0, direct: 0, referral: 0,
      cta: 0, engaged: 0, installers: 0, ext: 0, bots: 0, gbot: 0, bbot: 0, aibot: 0, refs: {}
    });

    const catMap = {};
    CAT_DEFS.forEach(([k, label]) => {
      catMap[k] = { category: k, label, views: 0, uniques: 0, cta: 0, installers: 0, ext: 0, convRate: 0 };
    });
    const normCat = g => (CAT_SET.has(g) ? g : 'other');

    const dailyMap = {}, siteUniqByDay = {}, groupViews = {}, chTotals = {}, refRows = {}, utmRows = {}, campTotals = {};
    const osTotals = {}, countryTotals = {}, botMatrix = {}, botPages = {};
    const originMap = {}, kwMap = {}, browserTotals = {}, langTotals = {}, srcVisitsByKey = {};
    let totalViews = 0, totalPageUniques = 0, totalDesktop = 0, totalWindows = 0, downloadPageViews = 0;

    pv.forEach(r => {
      const v = +r.views || 0, u = +r.unique_visitors || 0, dv = +r.desktop_views || 0, wv = +r.windows_views || 0;
      totalViews += v; totalPageUniques += u; totalDesktop += dv; totalWindows += wv;
      const g = r.page_group || 'other';
      groupViews[g] = (groupViews[g] || 0) + v;
      if (g === 'download') downloadPageViews += v;
      const dm = (dailyMap[r.day] ||= { day: r.day, views: 0, uniques: 0, pageUniques: 0, cta: 0, installers: 0, conversions: 0 });
      dm.views += v; dm.pageUniques += u;
      const s = ensure(r.slug); s.views += v; s.uniques += u; s.desktop += dv; s.windows += wv;
      const cm = catMap[normCat(g)]; cm.views += v; cm.uniques += u;
    });

    let siteUniqTotal = 0;
    siteUniq.forEach(r => {
      const u = +r.unique_visitors || 0;
      siteUniqTotal += u;
      siteUniqByDay[r.day] = (siteUniqByDay[r.day] || 0) + u;
    });
    Object.values(dailyMap).forEach(d => {
      d.uniques = siteUniqByDay[d.day] || d.pageUniques || 0;
    });
    const totalUniques = siteUniqTotal > 0 ? siteUniqTotal : totalPageUniques;

    src.forEach(r => {
      const v = +r.visits || 0, ch = r.channel || 'referral', g = r.page_group || 'other';
      chTotals[ch] = (chTotals[ch] || 0) + v;
      const s = ensure(r.slug);
      if (ch === 'organic_search') s.organic += v;
      else if (ch === 'ai_search') s.ai += v;
      else if (ch === 'social') s.social += v;
      else if (ch === 'directory') s.directory += v;
      else if (ch === 'direct') s.direct += v;
      else s.referral += v;
      const host = (r.referrer_host || '').trim();
      if (host) {
        s.refs[host] = (s.refs[host] || 0) + v;
        const rk = host + '|' + ch + '|' + g;
        (refRows[rk] ||= { host, channel: ch, group: g, visits: 0 }).visits += v;
        srcVisitsByKey[ch + '|' + host] = (srcVisitsByKey[ch + '|' + host] || 0) + v;
      }
      if (r.utm_source || r.utm_campaign) {
        const uk = (r.utm_source || '—') + '|' + (r.utm_campaign || '—');
        (utmRows[uk] ||= { source: r.utm_source || '—', campaign: r.utm_campaign || '—', visits: 0 }).visits += v;
      }
    });

    refDet.forEach(r => {
      const v = +r.visits || 0;
      const ch = r.channel || 'referral';
      const host = (r.referrer_host || '').trim();
      const ctx = (r.referrer_context || '').trim();
      const kw = (r.keyword || '').trim();
      const cid = (r.click_id_source || '').trim();
      if (ctx || cid) {
        const ok = ctx + '|' + host + '|' + ch + '|' + cid;
        (originMap[ok] ||= { context: ctx, host, channel: ch, clickId: cid, visits: 0 }).visits += v;
      }
      if (kw) {
        const kk = kw + '|' + ch + '|' + host;
        (kwMap[kk] ||= { keyword: kw, channel: ch, host, visits: 0 }).visits += v;
        srcVisitsByKey[ch + '|' + kw] = (srcVisitsByKey[ch + '|' + kw] || 0) + v;
      }
      if (ctx) srcVisitsByKey[ch + '|' + ctx] = (srcVisitsByKey[ch + '|' + ctx] || 0) + v;
      if (host) srcVisitsByKey[ch + '|' + host] = (srcVisitsByKey[ch + '|' + host] || 0) + v;
      if (r.browser) browserTotals[r.browser] = (browserTotals[r.browser] || 0) + v;
      if (r.lang) langTotals[r.lang] = (langTotals[r.lang] || 0) + v;
    });

    let totalCta = 0, totalInstallers = 0, totalExt = 0;
    const micro = { engaged_read: 0, copy_pkg_cmd: 0, copy_checksum: 0, faq_expand: 0 };
    conv.forEach(r => {
      const c = +r.count || 0, ev = r.event_type || '';
      const s = ensure(r.source_slug);
      const d = (dailyMap[r.day] ||= { day: r.day, views: 0, uniques: 0, pageUniques: 0, cta: 0, installers: 0, conversions: 0 });
      const cm = catMap[normCat(r.source_group)];
      if (ev === 'cta_download_page') { s.cta += c; totalCta += c; d.cta += c; d.conversions += c; cm.cta += c; }
      else if (ev === 'installer_download') { s.installers += c; totalInstallers += c; d.installers += c; d.conversions += c; cm.installers += c; }
      else if (ev === 'ext_chrome' || ev === 'ext_firefox') { s.ext += c; totalExt += c; cm.ext += c; }
      else if (ev === 'engaged_read') { s.engaged += c; micro.engaged_read += c; }
      else if (ev in micro) { micro[ev] += c; }
    });

    const attrMap = {};
    convAttr.forEach(r => {
      const c = +r.count || 0, ev = r.event_type || '';
      const ch = r.channel || 'direct';
      const srcLabel = (r.referrer_or_kw || '').trim() || ch;
      const ak = ch + '|' + srcLabel;
      const row = (attrMap[ak] ||= { channel: ch, source: srcLabel, visits: 0, cta: 0, installers: 0, ext: 0, convRate: 0 });
      if (ev === 'cta_download_page') row.cta += c;
      else if (ev === 'installer_download') row.installers += c;
      else if (ev === 'ext_chrome' || ev === 'ext_firefox') row.ext += c;
    });
    const attrConversions = Object.values(attrMap).map(r => {
      const visits = srcVisitsByKey[r.channel + '|' + r.source] || 0;
      return { ...r, visits, convRate: visits > 0 ? (r.installers / visits) * 100 : 0 };
    }).sort((a, b) => b.installers - a.installers || b.cta - a.cta);

    let totalBots = 0, gbotTotal = 0, bbotTotal = 0, aibotTotal = 0;
    bots.forEach(r => {
      const h = +r.hits || 0, b = r.bot || 'Other', g = r.page_group || 'other';
      totalBots += h;
      const bl = b.toLowerCase();
      const s = ensure(r.slug); s.bots += h;
      if (bl === 'googlebot') { s.gbot += h; gbotTotal += h; }
      else if (bl === 'bingbot') { s.bbot += h; bbotTotal += h; }
      else if (/perplexity|oai|claude|gpt/.test(bl)) { s.aibot += h; aibotTotal += h; }
      const bm = (botMatrix[b] ||= { bot: b, compare: 0, host_guide: 0, home: 0, other: 0, total: 0 });
      if (g === 'compare') bm.compare += h;
      else if (g === 'host_guide' || g === 'guides_index') bm.host_guide += h;
      else if (g === 'home' || g === 'download') bm.home += h;
      else bm.other += h;
      bm.total += h;
      botPages[r.slug] = (botPages[r.slug] || 0) + h;
    });

    geo.forEach(r => {
      const v = +r.visits || 0;
      osTotals[r.os || 'other'] = (osTotals[r.os || 'other'] || 0) + v;
      countryTotals[r.country || 'Unknown'] = (countryTotals[r.country || 'Unknown'] || 0) + v;
    });
    camps.forEach(r => { campTotals[r.source] = (campTotals[r.source] || 0) + (+r.clicks || 0); });

    const byCategory = CAT_DEFS.map(([k]) => {
      const c = catMap[k];
      c.convRate = c.views > 0 ? (c.installers / c.views) * 100 : 0;
      return c;
    }).filter(c => c.category !== 'other' || c.views > 0 || c.installers > 0);

    const latestVer = (DATA.catalog.latest_release || {}).version || '';
    const mapCatalog = (items, isHost) => items.map(item => {
      const s = bySlug[item.slug] || ensure(item.slug);
      const topRef = Object.entries(s.refs).sort((a, b) => b[1] - a[1])[0]?.[0] || '—';
      return {
        ...item, views: s.views, uniques: s.uniques, organic: s.organic, ai: s.ai, cta: s.cta,
        ctr: s.views ? (s.cta / s.views) * 100 : 0, engaged: s.engaged,
        engagedRate: s.uniques ? (s.engaged / s.uniques) * 100 : 0, installers: s.installers, ext: s.ext,
        conv: s.views ? (s.installers / s.views) * 100 : 0, bots: s.bots, gbot: s.gbot, bbot: s.bbot,
        topRef, isStale: isHost && !item.is_hub && isStale(item.checked_version, latestVer),
      };
    });

    return {
      totalViews, totalUniques, totalDesktop, totalWindows, downloadPageViews,
      totalCta, totalInstallers, totalExt, totalBots, gbotTotal, bbotTotal, aibotTotal,
      micro, fleet, ghDeltas,
      daily: Object.values(dailyMap).sort((a, b) => a.day.localeCompare(b.day)),
      groupViews, chTotals, byCategory, attrConversions,
      comparisons: mapCatalog(DATA.catalog.comparisons || [], false),
      hosts: mapCatalog(DATA.catalog.hosts || [], true),
      referrers: Object.values(refRows),
      originDetails: Object.values(originMap).sort((a, b) => b.visits - a.visits),
      keywords: Object.values(kwMap).sort((a, b) => b.visits - a.visits),
      browsers: Object.entries(browserTotals).map(([browser, visits]) => ({ browser, visits })).sort((a, b) => b.visits - a.visits),
      langs: Object.entries(langTotals).map(([lang, visits]) => ({ lang, visits })).sort((a, b) => b.visits - a.visits),
      utms: Object.values(utmRows).sort((a, b) => b.visits - a.visits),
      campaigns: Object.entries(campTotals).map(([source, clicks]) => ({ source, clicks })).sort((a, b) => b.clicks - a.clicks),
      oses: Object.entries(osTotals).map(([os, visits]) => ({ os, visits })).sort((a, b) => b.visits - a.visits),
      countries: Object.entries(countryTotals).map(([country, visits]) => ({ country, visits })).sort((a, b) => b.visits - a.visits),
      botMatrix: Object.values(botMatrix).sort((a, b) => b.total - a.total),
      botPages: Object.entries(botPages).map(([slug, hits]) => ({ slug, hits })).sort((a, b) => b.hits - a.hits).slice(0, 12),
    };
  }

  const renderTable = (id, rows, cols, defaultCol) => renderSortableTable(id, rows, cols, defaultCol, state.sort);

  function renderAll() {
    const v = computeView(state.days);
    const gh = DATA.github || {};
    const banner = document.getElementById('empty-banner');
    if (banner) banner.classList.toggle('hidden', !(DATA.meta.mode === 'live' && v.totalViews === 0));

    const compV = v.groupViews.compare || 0;
    const hostV = (v.groupViews.host_guide || 0) + (v.groupViews.guides_index || 0);
    const searchV = (v.chTotals.organic_search || 0) + (v.chTotals.ai_search || 0);
    const totalCh = Object.values(v.chTotals).reduce((a, b) => a + b, 0);
    const winShare = v.totalViews ? (v.totalWindows / v.totalViews) * 100 : 0;
    const funnelConv = v.totalViews ? (v.totalInstallers / v.totalViews) * 100 : 0;
    const dos = gh.downloads_by_os || {
      windows_exe: 0, windows_msi: 0, windows: gh.windows_installers || 0,
      macos: 0, linux: 0, total_installers: gh.windows_installers || 0, extensions: 0, other: 0
    };
    document.getElementById('kpi-strip').innerHTML = [
      {
        label: 'Visitor-days / Views',
        val: `${fmtNum(v.totalUniques)} <span style="font-size:13px;font-weight:500;color:#98aea1">/ ${fmtNum(v.totalViews)} views</span>`,
        sub: `${fmtPct(v.totalViews ? compV / v.totalViews * 100 : 0)} Compare · ${fmtPct(v.totalViews ? hostV / v.totalViews * 100 : 0)} Host Guides`,
        cls: ''
      },
      { label: 'Organic & AI Search', val: fmtNum(searchV), sub: `${fmtPct(totalCh ? searchV / totalCh * 100 : 0)} of all visits (${fmtNum(v.chTotals.ai_search || 0)} AI)`, cls: 'violet' },
      { label: 'Installer clicks', val: fmtNum(v.totalInstallers), sub: `${fmtNum(v.totalCta)} CTA clicks · ${fmtPct(funnelConv)} clicks per view`, cls: 'amber' },
      { label: 'Windows Desktop Share', val: fmtPct(winShare), sub: `${fmtNum(v.totalWindows)} Win · ${fmtPct(v.totalViews ? v.totalDesktop / v.totalViews * 100 : 0)} desktop`, cls: 'sky' },
      {
        label: 'Total Installers (All OS)',
        val: gh.available ? `${fmtNum(dos.total_installers)} <span style="font-size:14px;color:#fbbf24">★ ${fmtNum(gh.stars)}</span>` : '—',
        sub: gh.available ? `Win ${fmtNum(dos.windows)} · macOS ${fmtNum(dos.macos)} · Linux ${fmtNum(dos.linux)} · Ext ${fmtNum(dos.extensions)}` : (gh.error || 'Unavailable'),
        cls: ''
      },
      { label: 'Search & AI Bot Crawls', val: fmtNum(v.totalBots), sub: `G:${fmtNum(v.gbotTotal)} · B:${fmtNum(v.bbotTotal)} · AI:${fmtNum(v.aibotTotal)}`, cls: 'sky' },
    ].map(k => `<div class="kpi-card ${k.cls}"><div class="kpi-label">${k.label}</div><div class="kpi-value">${k.val}</div><div class="kpi-sub">${k.sub}</div></div>`).join('');

    renderTrendChart(document.getElementById('chart-trend'), v.daily);
    renderDonutChart(document.getElementById('chart-channels'), Object.entries(CHANNEL_LABELS).map(([k, label]) => ({
      label, value: v.chTotals[k] || 0, color: CHANNEL_COLORS[k] || COLORS.slate
    })).filter(x => x.value > 0));
    renderStarsChart(document.getElementById('chart-stars'), gh.stars_history || [], gh.releases || [], !!gh.available, gh.error);
    const dlNote = document.getElementById('gh-dl-note');
    if (dlNote && gh.available) {
      dlNote.textContent = `${fmtNum(dos.total_installers)} installers · ${fmtNum(dos.extensions)} ext zips · ${fmtNum(gh.all_assets)} all assets (${gh.latest_tag || 'latest'})`;
    }
    renderOsDownloadBars(document.getElementById('chart-gh-os'), dos, !!gh.available, gh.error);
    renderReleasesTable(document.getElementById('tbl-gh-releases'), gh.releases || [], dos, !!gh.available, gh.error);
    renderHorizontalBars(document.getElementById('chart-groups'), [
      { label: 'Comparisons (/compare & /*-alternative)', v1: compV },
      { label: 'Host Guides (/guides/*)', v1: hostV },
      { label: 'Home (/)', v1: v.groupViews.home || 0 },
      { label: 'Download (/download/)', v1: v.groupViews.download || 0 },
    ], { l1: 'views', c1: COLORS.moss });
    const topPages = [...v.comparisons, ...v.hosts].sort((a, b) => b.views - a.views).slice(0, 8);
    renderTable('tbl-top-pages', topPages, [
      { k: 'name', label: 'Page', render: r => `<b>${esc(r.short_name || r.name)}</b> <span class="mono">${esc(r.path)}</span>` },
      { k: 'views', label: 'Views', num: true, render: r => fmtNum(r.views) },
      { k: 'uniques', label: 'Uniques', num: true, render: r => fmtNum(r.uniques) },
      { k: 'cta', label: 'CTA Clicks', num: true, render: r => fmtNum(r.cta) },
      { k: 'ctr', label: 'CTR', num: true, render: r => fmtPct(r.ctr) },
      { k: 'installers', label: 'Installer clicks', num: true, render: r => fmtNum(r.installers) },
    ], 'views');

    renderFleetAndExtensions(v, gh, DATA.extensions || {}, (DATA.audit && DATA.audit.smartscreen_survival) || {});
    renderCatalogTabs(v, renderTable);
    renderSourcesTab(v, gh, DATA.gsc || {}, DATA.bing || {}, state, renderTable);
    renderFunnelTab(v, renderTable);
    renderCrawlersTab(v, (DATA.audit && DATA.audit.opportunities) || [], renderTable);
  }

  document.querySelectorAll('.range-btn').forEach(btn => {
    btn.addEventListener('click', () => {
      state.days = Number(btn.getAttribute('data-days'));
      document.querySelectorAll('.range-btn').forEach(b => b.classList.toggle('active', b === btn));
      renderAll();
    });
  });
  document.querySelectorAll('.tab-btn').forEach(btn => {
    btn.addEventListener('click', () => {
      state.tab = btn.getAttribute('data-tab');
      document.querySelectorAll('.tab-btn').forEach(b => b.classList.toggle('active', b === btn));
      document.querySelectorAll('.panel').forEach(p => p.classList.toggle('active', p.id === 'panel-' + state.tab));
    });
  });
  document.querySelectorAll('.filter-pill').forEach(btn => {
    btn.addEventListener('click', () => {
      state.refGroup = btn.getAttribute('data-ref-group');
      document.querySelectorAll('.filter-pill').forEach(b => b.classList.toggle('active', b === btn));
      renderAll();
    });
  });
  renderAll();
})();
"""
