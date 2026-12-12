"""Dark forest MossDL CSS theme for the self-contained SEO dashboard."""

DASHBOARD_CSS = r"""
:root {
  --bg: #101613;
  --bg-elev: #16201b;
  --bg-hover: #1b2822;
  --border: #24362d;
  --border-soft: #1c2a23;
  --text: #edf4ef;
  --text-muted: #98aea1;
  --text-dim: #6f8779;
  --moss: #4ade80;
  --moss-dim: rgba(74, 222, 128, 0.14);
  --amber: #fbbf24;
  --amber-dim: rgba(251, 191, 36, 0.14);
  --sky: #38bdf8;
  --sky-dim: rgba(56, 189, 248, 0.14);
  --rose: #f87171;
  --rose-dim: rgba(248, 113, 113, 0.14);
  --violet: #a78bfa;
  --violet-dim: rgba(167, 139, 250, 0.14);
  --radius: 12px;
  --shadow: 0 8px 28px rgba(0, 0, 0, 0.32);
}
* { box-sizing: border-box; }
html, body {
  margin: 0;
  padding: 0;
  background: radial-gradient(1200px 600px at 15% -10%, rgba(74, 222, 128, 0.08), transparent 60%), var(--bg);
  color: var(--text);
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Inter, Roboto, sans-serif;
  font-size: 14px;
  line-height: 1.5;
  -webkit-font-smoothing: antialiased;
}
.wrap { max-width: 1380px; margin: 0 auto; padding: 24px 24px 56px; }
header.topbar {
  display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between;
  gap: 16px; padding-bottom: 18px; border-bottom: 1px solid var(--border);
}
.brand { display: flex; align-items: center; gap: 12px; }
.brand-mark {
  width: 38px; height: 38px; border-radius: 10px;
  background: linear-gradient(135deg, #22c55e, #15803d);
  display: grid; place-items: center; font-weight: 800; font-size: 18px; color: #07120b;
  box-shadow: 0 4px 16px rgba(74, 222, 128, 0.25);
}
.brand h1 { margin: 0; font-size: 20px; font-weight: 700; letter-spacing: -0.02em; }
.brand-sub { color: var(--text-muted); font-size: 12.5px; display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.pill {
  display: inline-flex; align-items: center; gap: 5px; padding: 2px 9px; border-radius: 999px;
  font-size: 11px; font-weight: 600; letter-spacing: 0.02em; text-transform: uppercase;
}
.pill-live { background: var(--moss-dim); color: var(--moss); border: 1px solid rgba(74, 222, 128, 0.35); }
.pill-demo { background: var(--amber-dim); color: var(--amber); border: 1px solid rgba(251, 191, 36, 0.35); }
.pill-sky { background: var(--sky-dim); color: var(--sky); }
.pill-rose { background: var(--rose-dim); color: var(--rose); }
.pill-violet { background: var(--violet-dim); color: var(--violet); }
.controls { display: flex; align-items: center; gap: 8px; }
.range-group {
  display: inline-flex; background: var(--bg-elev); border: 1px solid var(--border);
  border-radius: 10px; padding: 3px; gap: 2px;
}
.range-btn {
  background: transparent; color: var(--text-muted); border: 0; border-radius: 7px;
  padding: 6px 12px; font-size: 12.5px; font-weight: 600; cursor: pointer; transition: all .15s;
}
.range-btn:hover { color: var(--text); }
.range-btn.active { background: var(--moss-dim); color: var(--moss); }
.banner {
  margin-top: 16px; padding: 14px 18px; border-radius: var(--radius);
  background: linear-gradient(90deg, rgba(56, 189, 248, 0.10), rgba(74, 222, 128, 0.06));
  border: 1px solid rgba(56, 189, 248, 0.32); display: flex; gap: 12px; align-items: flex-start;
}
.banner.hidden { display: none; }
.banner-title { font-weight: 600; color: var(--sky); margin-bottom: 2px; }
.banner-body { color: var(--text-muted); font-size: 13px; }
.kpi-grid {
  display: grid; grid-template-columns: repeat(6, minmax(0, 1fr));
  gap: 14px; margin: 20px 0 22px;
}
@media (max-width: 1200px) { .kpi-grid { grid-template-columns: repeat(3, minmax(0, 1fr)); } }
@media (max-width: 680px) { .kpi-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); } }
.kpi-card {
  background: var(--bg-elev); border: 1px solid var(--border); border-radius: var(--radius);
  padding: 15px 16px; position: relative; overflow: hidden; box-shadow: var(--shadow);
}
.kpi-card::before {
  content: ""; position: absolute; top: 0; left: 0; right: 0; height: 2px;
  background: linear-gradient(90deg, var(--moss), transparent);
}
.kpi-card.amber::before { background: linear-gradient(90deg, var(--amber), transparent); }
.kpi-card.sky::before { background: linear-gradient(90deg, var(--sky), transparent); }
.kpi-card.violet::before { background: linear-gradient(90deg, var(--violet), transparent); }
.kpi-label { font-size: 11.5px; text-transform: uppercase; letter-spacing: 0.05em; color: var(--text-muted); font-weight: 600; }
.kpi-value { font-size: 26px; font-weight: 700; letter-spacing: -0.02em; margin: 6px 0 4px; font-variant-numeric: tabular-nums; }
.kpi-sub { font-size: 12px; color: var(--text-dim); }
nav.tabs {
  display: flex; gap: 6px; overflow-x: auto; padding-bottom: 2px;
  border-bottom: 1px solid var(--border); margin-bottom: 20px;
}
.tab-btn {
  background: transparent; border: 0; border-bottom: 2px solid transparent;
  color: var(--text-muted); padding: 10px 14px; font-size: 13.5px; font-weight: 600;
  cursor: pointer; white-space: nowrap; transition: all .15s;
}
.tab-btn:hover { color: var(--text); }
.tab-btn.active { color: var(--moss); border-bottom-color: var(--moss); }
.panel { display: none; }
.panel.active { display: block; }
.grid-2 { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 16px; margin-bottom: 16px; }
.grid-12 { display: grid; grid-template-columns: 1.65fr 1fr; gap: 16px; margin-bottom: 16px; }
.grid-os { display: grid; grid-template-columns: 1fr 1.65fr; gap: 18px; align-items: start; }
@media (max-width: 980px) { .grid-2, .grid-12, .grid-os { grid-template-columns: 1fr; } }
.card {
  background: var(--bg-elev); border: 1px solid var(--border); border-radius: var(--radius);
  padding: 18px; box-shadow: var(--shadow); margin-bottom: 16px;
}
.grid-2 > .card, .grid-12 > .card { margin-bottom: 0; }
.card-head {
  display: flex; align-items: center; justify-content: space-between; gap: 12px;
  margin-bottom: 14px; flex-wrap: wrap;
}
.card-title { font-size: 15px; font-weight: 650; margin: 0; }
.card-note { font-size: 12px; color: var(--text-dim); }
.filter-pills { display: flex; gap: 6px; flex-wrap: wrap; }
.filter-pill {
  background: var(--bg); color: var(--text-muted); border: 1px solid var(--border);
  border-radius: 999px; padding: 4px 11px; font-size: 12px; font-weight: 600; cursor: pointer;
}
.filter-pill.active { background: var(--moss-dim); color: var(--moss); border-color: rgba(74, 222, 128, 0.4); }
.table-wrap { overflow-x: auto; }
table { width: 100%; border-collapse: collapse; font-variant-numeric: tabular-nums; }
th, td { padding: 10px 10px; text-align: left; border-bottom: 1px solid var(--border-soft); font-size: 13px; }
th {
  color: var(--text-muted); font-size: 11.5px; text-transform: uppercase; letter-spacing: 0.04em;
  font-weight: 600; cursor: pointer; user-select: none; white-space: nowrap;
}
th:hover { color: var(--text); }
th.num, td.num { text-align: right; }
tbody tr:hover { background: var(--bg-hover); }
tfoot td { border-top: 1px solid var(--border); border-bottom: 0; font-weight: 700; background: rgba(74, 222, 128, 0.05); }
.mono { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size: 12px; color: var(--text-muted); }
.badge {
  display: inline-block; padding: 2px 8px; border-radius: 999px; font-size: 11px; font-weight: 600;
}
.b-ok { background: var(--moss-dim); color: var(--moss); }
.b-warn { background: var(--amber-dim); color: var(--amber); }
.b-high { background: var(--rose-dim); color: var(--rose); }
.b-info { background: var(--sky-dim); color: var(--sky); }
.b-grp { background: rgba(255, 255, 255, 0.06); color: var(--text-muted); }
.opp-list { display: grid; gap: 12px; }
.opp-card {
  background: rgba(16, 22, 19, 0.65); border: 1px solid var(--border); border-left: 3px solid var(--sky);
  border-radius: 10px; padding: 13px 15px;
}
.opp-card.high { border-left-color: var(--rose); }
.opp-card.medium { border-left-color: var(--amber); }
.opp-card.info { border-left-color: var(--moss); }
.opp-head { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; margin-bottom: 4px; }
.opp-title { font-weight: 650; font-size: 14px; }
.opp-detail { color: var(--text-muted); font-size: 13px; margin: 3px 0 6px; }
.opp-action { color: var(--moss); font-size: 12.5px; }
.chart-box { width: 100%; min-height: 210px; position: relative; }
.chart-empty { color: var(--text-dim); font-size: 13px; padding: 36px 12px; text-align: center; }
.tip-note {
  background: rgba(56, 189, 248, 0.08); border: 1px dashed rgba(56, 189, 248, 0.35);
  border-radius: 8px; padding: 12px 14px; font-size: 12.5px; color: var(--text-muted);
}
.tip-note code { color: var(--sky); font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size: 12px; }
.legend { display: flex; flex-wrap: wrap; gap: 14px; margin-top: 10px; font-size: 12px; color: var(--text-muted); }
.legend-item { display: inline-flex; align-items: center; gap: 6px; }
.dot { width: 9px; height: 9px; border-radius: 50%; display: inline-block; }
.funnel-grid { display: grid; gap: 12px; }
.funnel-row { display: grid; grid-template-columns: 190px 1fr 110px; gap: 12px; align-items: center; }
@media (max-width: 640px) { .funnel-row { grid-template-columns: 1fr; gap: 4px; } }
.funnel-bar-bg { background: var(--bg); border: 1px solid var(--border-soft); border-radius: 8px; height: 28px; overflow: hidden; }
.funnel-bar-fill { height: 100%; border-radius: 7px; transition: width .25s ease; }
#tooltip {
  position: fixed; pointer-events: none; z-index: 9999; display: none;
  background: #0c120f; border: 1px solid var(--border); border-radius: 8px;
  padding: 8px 11px; font-size: 12px; color: var(--text); box-shadow: var(--shadow);
  max-width: 260px;
}
"""
