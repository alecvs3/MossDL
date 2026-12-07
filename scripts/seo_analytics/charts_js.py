"""Pure inline SVG chart builders with hover tooltips for the SEO dashboard."""

CHARTS_JS = r"""
const COLORS = {
  moss: '#4ade80',
  amber: '#fbbf24',
  sky: '#38bdf8',
  violet: '#a78bfa',
  rose: '#f87171',
  slate: '#94a3b8',
};

const CHANNEL_COLORS = {
  organic_search: COLORS.moss,
  ai_search: COLORS.violet,
  social: COLORS.amber,
  directory: COLORS.sky,
  direct: COLORS.slate,
  referral: COLORS.rose,
};

const CHANNEL_LABELS = {
  organic_search: 'Organic Search',
  ai_search: 'AI Search',
  social: 'Social',
  directory: 'Directories',
  direct: 'Direct',
  referral: 'Referral',
};

function fmtNum(n) {
  return Number(n || 0).toLocaleString('en-US');
}

function fmtPct(n) {
  return Number(n || 0).toFixed(1) + '%';
}

function esc(s) {
  return String(s == null ? '' : s)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;')
    .replace(/>/g, '&gt;').replace(/"/g, '&quot;');
}

const tipEl = () => document.getElementById('tooltip');
function showTip(ev, html) {
  const t = tipEl();
  if (!t) return;
  t.innerHTML = html;
  t.style.display = 'block';
  const x = Math.min(window.innerWidth - 270, ev.clientX + 14);
  const y = Math.max(12, ev.clientY - 12);
  t.style.left = x + 'px';
  t.style.top = y + 'px';
}
function hideTip() {
  const t = tipEl();
  if (t) t.style.display = 'none';
}

function renderTrendChart(el, series) {
  if (!el) return;
  if (!series.length || series.every(d => d.views === 0 && d.conversions === 0)) {
    el.innerHTML = '<div class="chart-empty">No daily traffic recorded in this timeframe yet.</div>';
    return;
  }
  const W = 720, H = 240, pad = { t: 18, r: 22, b: 30, l: 48 };
  const iw = W - pad.l - pad.r, ih = H - pad.t - pad.b;
  const maxV = Math.max(1, ...series.map(d => d.views));
  const maxC = Math.max(1, ...series.map(d => d.conversions));
  const stepX = series.length > 1 ? iw / (series.length - 1) : iw;

  const pts = series.map((d, i) => {
    const x = pad.l + (series.length > 1 ? i * stepX : iw / 2);
    const y = pad.t + ih - (d.views / maxV) * ih;
    return [x, y];
  });
  const hasUniques = series.some(d => (d.uniques || 0) > 0);
  const uniqPts = series.map((d, i) => {
    const x = pts[i][0];
    const y = pad.t + ih - ((d.uniques || 0) / maxV) * ih;
    return [x, y];
  });
  const linePath = pts.map((p, i) => (i === 0 ? 'M' : 'L') + p[0].toFixed(1) + ',' + p[1].toFixed(1)).join(' ');
  const uniqPath = uniqPts.map((p, i) => (i === 0 ? 'M' : 'L') + p[0].toFixed(1) + ',' + p[1].toFixed(1)).join(' ');
  const areaPath = linePath + ` L${pts[pts.length - 1][0].toFixed(1)},${(pad.t + ih).toFixed(1)} L${pts[0][0].toFixed(1)},${(pad.t + ih).toFixed(1)} Z`;

  let grid = '';
  for (let i = 0; i <= 4; i++) {
    const y = pad.t + (ih / 4) * i;
    const val = Math.round(maxV * (1 - i / 4));
    grid += `<line x1="${pad.l}" y1="${y}" x2="${W - pad.r}" y2="${y}" stroke="#1c2a23" stroke-dasharray="3,3"/>`;
    grid += `<text x="${pad.l - 8}" y="${y + 4}" text-anchor="end" fill="#6f8779" font-size="11">${fmtNum(val)}</text>`;
  }

  const barW = Math.max(4, Math.min(18, (iw / Math.max(series.length, 1)) * 0.45));
  let bars = '', hits = '', xLabels = '';
  const labelEvery = Math.max(1, Math.ceil(series.length / 7));
  series.forEach((d, i) => {
    const x = pts[i][0];
    const ch = (d.conversions / maxC) * (ih * 0.45);
    const cy = pad.t + ih - ch;
    bars += `<rect x="${(x - barW / 2).toFixed(1)}" y="${cy.toFixed(1)}" width="${barW.toFixed(1)}" height="${ch.toFixed(1)}" rx="2" fill="${COLORS.amber}" fill-opacity="0.72"/>`;
    hits += `<rect data-idx="${i}" x="${(x - Math.max(stepX / 2, 8)).toFixed(1)}" y="${pad.t}" width="${Math.max(stepX, 16).toFixed(1)}" height="${ih}" fill="transparent" class="trend-hit"/>`;
    if (i % labelEvery === 0 || i === series.length - 1) {
      xLabels += `<text x="${x.toFixed(1)}" y="${H - 8}" text-anchor="middle" fill="#6f8779" font-size="10.5">${esc(d.day.slice(5))}</text>`;
    }
  });

  el.innerHTML = `
    <svg viewBox="0 0 ${W} ${H}" width="100%" height="${H}" style="display:block">
      <defs>
        <linearGradient id="mossArea" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0%" stop-color="${COLORS.moss}" stop-opacity="0.34"/>
          <stop offset="100%" stop-color="${COLORS.moss}" stop-opacity="0.02"/>
        </linearGradient>
      </defs>
      ${grid}
      <path d="${areaPath}" fill="url(#mossArea)"/>
      <path d="${linePath}" fill="none" stroke="${COLORS.moss}" stroke-width="2.2"/>
      ${hasUniques ? `<path d="${uniqPath}" fill="none" stroke="${COLORS.sky}" stroke-width="2" stroke-dasharray="5,3"/>` : ''}
      ${bars}
      ${xLabels}
      ${hits}
    </svg>
    <div class="legend">
      <span class="legend-item"><span class="dot" style="background:${COLORS.moss}"></span>Daily Page Views</span>
      <span class="legend-item"><span class="dot" style="background:${COLORS.sky}"></span>Unique Visitors</span>
      <span class="legend-item"><span class="dot" style="background:${COLORS.amber}"></span>Download CTA + Installer Events</span>
    </div>`;

  el.querySelectorAll('.trend-hit').forEach(node => {
    node.addEventListener('mousemove', ev => {
      const d = series[Number(node.getAttribute('data-idx'))];
      showTip(ev, `<strong>${esc(d.day)}</strong><br/>Unique Visitors: <b>${fmtNum(d.uniques || 0)}</b><br/>Page Views: <b>${fmtNum(d.views)}</b><br/>CTA Clicks: <b>${fmtNum(d.cta)}</b><br/>Installers: <b>${fmtNum(d.installers)}</b>`);
    });
    node.addEventListener('mouseleave', hideTip);
  });
}

function renderDonutChart(el, items) {
  if (!el) return;
  const total = items.reduce((a, b) => a + b.value, 0);
  if (!total) {
    el.innerHTML = '<div class="chart-empty">No channel visits recorded in this window.</div>';
    return;
  }
  const r = 64, cx = 86, cy = 86, circ = 2 * Math.PI * r;
  let offset = 0, segs = '', rows = '';
  items.forEach(item => {
    const frac = item.value / total;
    const len = frac * circ;
    segs += `<circle cx="${cx}" cy="${cy}" r="${r}" fill="none" stroke="${item.color}" stroke-width="22" stroke-dasharray="${len.toFixed(2)} ${(circ - len).toFixed(2)}" stroke-dashoffset="${(-offset).toFixed(2)}" transform="rotate(-90 ${cx} ${cy})"/>`;
    offset += len;
    rows += `<div style="display:flex;justify-content:space-between;align-items:center;gap:10px;padding:4px 0;font-size:12.5px">
      <span class="legend-item"><span class="dot" style="background:${item.color}"></span>${esc(item.label)}</span>
      <span style="font-variant-numeric:tabular-nums"><b>${fmtNum(item.value)}</b> <span style="color:#6f8779">(${fmtPct(frac * 100)})</span></span>
    </div>`;
  });
  el.innerHTML = `
    <div style="display:flex;align-items:center;gap:20px;flex-wrap:wrap">
      <svg width="172" height="172" viewBox="0 0 172 172" style="flex:0 0 auto">
        <circle cx="${cx}" cy="${cy}" r="${r}" fill="none" stroke="#1c2a23" stroke-width="22"/>
        ${segs}
        <text x="${cx}" y="${cy - 2}" text-anchor="middle" fill="#edf4ef" font-size="18" font-weight="700">${fmtNum(total)}</text>
        <text x="${cx}" y="${cy + 14}" text-anchor="middle" fill="#6f8779" font-size="10.5">VISITS</text>
      </svg>
      <div style="flex:1;min-width:170px">${rows}</div>
    </div>`;
}

function renderHorizontalBars(el, rows, opts) {
  if (!el) return;
  if (!rows.length || rows.every(r => (r.v1 || 0) === 0 && (r.v2 || 0) === 0)) {
    el.innerHTML = '<div class="chart-empty">No traffic recorded for this section yet.</div>';
    return;
  }
  const max1 = Math.max(1, ...rows.map(r => r.v1 || 0));
  const max2 = opts.dual ? Math.max(1, ...rows.map(r => r.v2 || 0)) : 1;
  const html = rows.map(r => {
    const w1 = ((r.v1 || 0) / max1) * 100;
    const w2 = opts.dual ? ((r.v2 || 0) / max2) * 100 : 0;
    return `<div style="margin-bottom:10px">
      <div style="display:flex;justify-content:space-between;font-size:12.5px;margin-bottom:4px">
        <span>${esc(r.label)}</span>
        <span style="color:#98aea1;font-variant-numeric:tabular-nums">
          <b style="color:#edf4ef">${fmtNum(r.v1)}</b> ${esc(opts.l1 || '')}
          ${opts.dual ? ` · <b style="color:${opts.c2 || COLORS.amber}">${fmtNum(r.v2)}</b> ${esc(opts.l2 || '')}` : ''}
        </span>
      </div>
      <div style="background:#101613;border-radius:6px;height:8px;overflow:hidden">
        <div style="width:${w1.toFixed(1)}%;height:100%;background:${opts.c1 || COLORS.moss};border-radius:6px"></div>
      </div>
      ${opts.dual ? `<div style="background:#101613;border-radius:6px;height:6px;overflow:hidden;margin-top:3px">
        <div style="width:${w2.toFixed(1)}%;height:100%;background:${opts.c2 || COLORS.amber};border-radius:6px"></div>
      </div>` : ''}
    </div>`;
  }).join('');
  el.innerHTML = html;
}

function renderFunnelChart(el, stages) {
  if (!el) return;
  const maxV = Math.max(1, ...stages.map(s => s.value));
  const colors = [COLORS.sky, COLORS.moss, COLORS.amber, COLORS.violet];
  el.innerHTML = '<div class="funnel-grid">' + stages.map((s, i) => {
    const w = Math.max(s.value > 0 ? 4 : 0, (s.value / maxV) * 100);
    const rate = i === 0 ? '100%' : (stages[i - 1].value > 0 ? fmtPct((s.value / stages[i - 1].value) * 100) : '0.0%');
    return `<div class="funnel-row">
      <div><div style="font-weight:600;font-size:13px">${esc(s.label)}</div><div style="font-size:11.5px;color:#6f8779">${esc(s.sub)}</div></div>
      <div class="funnel-bar-bg"><div class="funnel-bar-fill" style="width:${w.toFixed(1)}%;background:${colors[i % colors.length]}"></div></div>
      <div style="text-align:right;font-variant-numeric:tabular-nums"><b>${fmtNum(s.value)}</b><div style="font-size:11.5px;color:#98aea1">${i === 0 ? 'Baseline' : rate + ' prev'}</div></div>
    </div>`;
  }).join('') + '</div>';
}

function renderSortableTable(id, rows, cols, defaultCol, sortState) {
  const el = document.getElementById(id);
  if (!el) return;
  const cfg = sortState[id] || { col: defaultCol, dir: 'desc' };
  const sorted = [...rows].sort((a, b) => {
    const av = a[cfg.col], bv = b[cfg.col];
    const cmp = typeof av === 'number' && typeof bv === 'number' ? av - bv : String(av || '').localeCompare(String(bv || ''));
    return cfg.dir === 'asc' ? cmp : -cmp;
  });
  const thead = '<thead><tr>' + cols.map(c => {
    const arrow = cfg.col === c.k ? (cfg.dir === 'asc' ? ' ▲' : ' ▼') : '';
    return `<th class="${c.num ? 'num' : ''}" data-sort="${c.k}">${esc(c.label)}${arrow}</th>`;
  }).join('') + '</tr></thead>';
  const tbody = '<tbody>' + (sorted.length ? sorted.map(r => '<tr>' + cols.map(c =>
    `<td class="${c.num ? 'num' : ''}">${c.render ? c.render(r) : esc(r[c.k])}</td>`
  ).join('') + '</tr>').join('') : `<tr><td colspan="${cols.length}" style="color:#6f8779;text-align:center;padding:22px">No rows recorded yet.</td></tr>`) + '</tbody>';
  el.innerHTML = `<table>${thead}${tbody}</table>`;
  el.querySelectorAll('th[data-sort]').forEach(th => {
    th.addEventListener('click', () => {
      const col = th.getAttribute('data-sort');
      const cur = sortState[id] || { col: defaultCol, dir: 'desc' };
      sortState[id] = { col, dir: cur.col === col && cur.dir === 'desc' ? 'asc' : 'desc' };
      renderSortableTable(id, rows, cols, defaultCol, sortState);
    });
  });
}

function renderOsDownloadBars(el, dos, available, errMsg) {
  if (!el) return;
  if (!available) {
    el.innerHTML = `<div class="chart-empty">GitHub release data unavailable (${esc(errMsg || 'skipped')}).</div>`;
    return;
  }
  const instTotal = +dos.total_installers || 0;
  const extTotal = +dos.extensions || 0;
  const allTracked = instTotal + extTotal;
  if (!allTracked) {
    el.innerHTML = '<div class="chart-empty">No GitHub release downloads recorded yet.</div>';
    return;
  }
  const maxVal = Math.max(1, +dos.windows || 0, +dos.macos || 0, +dos.linux || 0, extTotal);
  const rows = [
    {
      label: 'Windows (.exe + .msi)',
      sub: `${fmtNum(dos.windows_exe)} .exe · ${fmtNum(dos.windows_msi)} .msi`,
      val: +dos.windows || 0,
      pct: instTotal ? ((+dos.windows || 0) / instTotal) * 100 : 0,
      pctLabel: 'of installers',
      color: COLORS.sky,
    },
    {
      label: 'macOS (.dmg)',
      sub: 'Apple Silicon & Intel disk images',
      val: +dos.macos || 0,
      pct: instTotal ? ((+dos.macos || 0) / instTotal) * 100 : 0,
      pctLabel: 'of installers',
      color: COLORS.violet,
    },
    {
      label: 'Linux (.AppImage / .deb / .rpm)',
      sub: 'AppImage, Debian & RPM packages',
      val: +dos.linux || 0,
      pct: instTotal ? ((+dos.linux || 0) / instTotal) * 100 : 0,
      pctLabel: 'of installers',
      color: COLORS.moss,
    },
    {
      label: 'Browser Extensions (.zip)',
      sub: 'Chrome, Edge & Firefox release zips',
      val: extTotal,
      pct: allTracked ? (extTotal / allTracked) * 100 : 0,
      pctLabel: 'of total DLs',
      color: COLORS.amber,
    },
  ];
  el.innerHTML = rows.map(r => {
    const w = (r.val / maxVal) * 100;
    return `<div style="margin-bottom:13px">
      <div style="display:flex;justify-content:space-between;align-items:baseline;gap:8px;font-size:12.5px;margin-bottom:3px">
        <span><b>${esc(r.label)}</b></span>
        <span style="color:#98aea1;font-variant-numeric:tabular-nums;white-space:nowrap">
          <b style="color:#edf4ef">${fmtNum(r.val)}</b> <span style="color:#6f8779">(${fmtPct(r.pct)} ${esc(r.pctLabel)})</span>
        </span>
      </div>
      <div style="background:#101613;border-radius:6px;height:9px;overflow:hidden">
        <div style="width:${w.toFixed(1)}%;height:100%;background:${r.color};border-radius:6px"></div>
      </div>
      <div style="font-size:11.5px;color:#6f8779;margin-top:3px">${esc(r.sub)}</div>
    </div>`;
  }).join('');
}

function renderReleasesTable(el, releases, dos, available, errMsg) {
  if (!el) return;
  if (!available) {
    el.innerHTML = `<div class="chart-empty">GitHub release data unavailable (${esc(errMsg || 'skipped')}).</div>`;
    return;
  }
  const rows = releases || [];
  const body = rows.length ? rows.map(r => {
    const win = r.windows != null ? +r.windows : (+r.installer_downloads || 0);
    const mac = +r.macos || 0;
    const lin = +r.linux || 0;
    const tot = r.installer_downloads != null ? +r.installer_downloads : (win + mac + lin);
    const ext = +r.extensions || 0;
    return `<tr>
      <td><b class="mono" style="color:#edf4ef">${esc(r.tag)}</b></td>
      <td class="mono">${esc(r.published_at || '—')}</td>
      <td class="num">${fmtNum(win)}</td>
      <td class="num">${fmtNum(mac)}</td>
      <td class="num">${fmtNum(lin)}</td>
      <td class="num"><b>${fmtNum(tot)}</b></td>
      <td class="num">${fmtNum(ext)}</td>
    </tr>`;
  }).join('') : '<tr><td colspan="7" style="color:#6f8779;text-align:center;padding:22px">No published releases found.</td></tr>';
  const foot = `<tfoot><tr>
    <td>All-Time Total</td>
    <td class="mono">—</td>
    <td class="num">${fmtNum(dos.windows)}</td>
    <td class="num">${fmtNum(dos.macos)}</td>
    <td class="num">${fmtNum(dos.linux)}</td>
    <td class="num">${fmtNum(dos.total_installers)}</td>
    <td class="num">${fmtNum(dos.extensions)}</td>
  </tr></tfoot>`;
  el.innerHTML = `<table>
    <thead><tr>
      <th>Release</th><th>Date</th><th class="num">Windows</th><th class="num">macOS</th>
      <th class="num">Linux</th><th class="num">Total Installers</th><th class="num">Ext Zips</th>
    </tr></thead>
    <tbody>${body}</tbody>${foot}
  </table>`;
}
"""
