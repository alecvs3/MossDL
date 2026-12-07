"""Pure inline SVG GitHub Stars Over Time chart with release markers and tooltips."""

CHARTS_STARS_JS = r"""
function renderStarsChart(el, history, releases, available, errMsg) {
  if (!el) return;
  if (!available) {
    el.innerHTML = `<div class="chart-empty">GitHub stargazer history unavailable (${esc(errMsg || 'skipped')}).</div>`;
    return;
  }
  const rows = history || [];
  if (!rows.length) {
    el.innerHTML = '<div class="chart-empty">No stargazer timestamps recorded yet.</div>';
    return;
  }
  const W = 980, H = 250, pad = { t: 24, r: 24, b: 32, l: 48 };
  const iw = W - pad.l - pad.r, ih = H - pad.t - pad.b;
  const maxTot = Math.max(1, ...rows.map(d => +d.total_stars || 0));
  const maxNew = Math.max(1, ...rows.map(d => +d.new_stars || 0));
  const stepX = rows.length > 1 ? iw / (rows.length - 1) : iw;

  const pts = rows.map((d, i) => {
    const x = pad.l + (rows.length > 1 ? i * stepX : iw / 2);
    const y = pad.t + ih - ((+d.total_stars || 0) / maxTot) * ih;
    return [x, y];
  });

  // Smooth quadratic path through midpoints for cumulative star curve
  let linePath = `M${pts[0][0].toFixed(1)},${pts[0][1].toFixed(1)}`;
  if (pts.length === 2) {
    linePath += ` L${pts[1][0].toFixed(1)},${pts[1][1].toFixed(1)}`;
  } else if (pts.length > 2) {
    for (let i = 1; i < pts.length - 1; i++) {
      const mx = ((pts[i][0] + pts[i + 1][0]) / 2).toFixed(1);
      const my = ((pts[i][1] + pts[i + 1][1]) / 2).toFixed(1);
      linePath += ` Q${pts[i][0].toFixed(1)},${pts[i][1].toFixed(1)} ${mx},${my}`;
    }
    const last = pts[pts.length - 1];
    linePath += ` T${last[0].toFixed(1)},${last[1].toFixed(1)}`;
  }
  const areaPath = linePath + ` L${pts[pts.length - 1][0].toFixed(1)},${(pad.t + ih).toFixed(1)} L${pts[0][0].toFixed(1)},${(pad.t + ih).toFixed(1)} Z`;

  let grid = '';
  for (let i = 0; i <= 4; i++) {
    const y = pad.t + (ih / 4) * i;
    const val = Math.round(maxTot * (1 - i / 4));
    grid += `<line x1="${pad.l}" y1="${y}" x2="${W - pad.r}" y2="${y}" stroke="#1c2a23" stroke-dasharray="3,3"/>`;
    grid += `<text x="${pad.l - 8}" y="${y + 4}" text-anchor="end" fill="#6f8779" font-size="11">${fmtNum(val)}</text>`;
  }

  // Map release tags onto matching dates in stars_history
  const wantedTags = new Set(['v0.2.0', 'v0.3.0', 'v0.3.3']);
  const relByDay = {};
  (releases || []).forEach(r => {
    const d = (r.published_at || '').slice(0, 10);
    if (!d) return;
    if (wantedTags.has(r.tag) || !relByDay[d]) {
      relByDay[d] = r.tag;
    }
  });

  const barW = Math.max(4, Math.min(18, (iw / Math.max(rows.length, 1)) * 0.42));
  let bars = '', markers = '', hits = '', xLabels = '';
  const labelEvery = Math.max(1, Math.ceil(rows.length / 8));

  rows.forEach((d, i) => {
    const x = pts[i][0];
    const ns = +d.new_stars || 0;
    if (ns > 0) {
      const bh = (ns / maxNew) * (ih * 0.42);
      const by = pad.t + ih - bh;
      bars += `<rect x="${(x - barW / 2).toFixed(1)}" y="${by.toFixed(1)}" width="${barW.toFixed(1)}" height="${bh.toFixed(1)}" rx="2" fill="${COLORS.moss}" fill-opacity="0.72"/>`;
    }
    const relTag = relByDay[d.day];
    if (relTag) {
      markers += `<line x1="${x.toFixed(1)}" y1="${pad.t}" x2="${x.toFixed(1)}" y2="${pad.t + ih}" stroke="${COLORS.sky}" stroke-width="1.4" stroke-dasharray="4,3"/>`;
      markers += `<rect x="${(x - 24).toFixed(1)}" y="${pad.t - 18}" width="48" height="16" rx="4" fill="#101613" stroke="${COLORS.sky}" stroke-opacity="0.6"/>`;
      markers += `<text x="${x.toFixed(1)}" y="${pad.t - 6}" text-anchor="middle" fill="${COLORS.sky}" font-size="10" font-weight="600">${esc(relTag)}</text>`;
    }
    hits += `<rect data-idx="${i}" x="${(x - Math.max(stepX / 2, 8)).toFixed(1)}" y="${pad.t}" width="${Math.max(stepX, 16).toFixed(1)}" height="${ih}" fill="transparent" class="star-hit"/>`;
    if (i % labelEvery === 0 || i === rows.length - 1) {
      xLabels += `<text x="${x.toFixed(1)}" y="${H - 8}" text-anchor="middle" fill="#6f8779" font-size="10.5">${esc(d.day.slice(5))}</text>`;
    }
  });

  el.innerHTML = `
    <svg viewBox="0 0 ${W} ${H}" width="100%" height="${H}" style="display:block">
      <defs>
        <linearGradient id="starArea" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0%" stop-color="${COLORS.amber}" stop-opacity="0.34"/>
          <stop offset="100%" stop-color="${COLORS.amber}" stop-opacity="0.02"/>
        </linearGradient>
      </defs>
      ${grid}
      <path d="${areaPath}" fill="url(#starArea)"/>
      ${bars}
      <path d="${linePath}" fill="none" stroke="${COLORS.amber}" stroke-width="2.4"/>
      ${markers}
      ${xLabels}
      ${hits}
    </svg>
    <div class="legend">
      <span class="legend-item"><span class="dot" style="background:${COLORS.amber}"></span>Cumulative Stars</span>
      <span class="legend-item"><span class="dot" style="background:${COLORS.moss}"></span>Daily New Stars</span>
      <span class="legend-item"><span class="dot" style="background:${COLORS.sky}"></span>Release Marker</span>
    </div>`;

  el.querySelectorAll('.star-hit').forEach(node => {
    node.addEventListener('mousemove', ev => {
      const d = rows[Number(node.getAttribute('data-idx'))];
      const rel = relByDay[d.day];
      showTip(ev, `<strong>${esc(d.day)}</strong>${rel ? ` <span class="badge b-info">${esc(rel)}</span>` : ''}<br/>Total Stars: <b>★ ${fmtNum(d.total_stars)}</b><br/>New Stars: <b>+${fmtNum(d.new_stars)}</b>`);
    });
    node.addEventListener('mouseleave', hideTip);
  });
}
"""
