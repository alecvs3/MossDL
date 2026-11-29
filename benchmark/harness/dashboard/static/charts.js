// Inline SVG charts (CHART_SPEC.md): zero-based linear axes, median with IQR and min-max, n always shown,
// clients sorted by median in every chart by the same rule, failures named in grey text.
import { auto, colour, hideTip, num, showTip, svg } from "./util.js";

const ROW = 30, TOP = 4, AXIS = 26, LABEL = 200, VALUE = 64, COUNT = 44;

function ticks(max) {
  const raw = max / 5, power = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 2.5, 5, 10].map((m) => m * power).find((s) => s >= raw);
  const out = [];
  for (let i = 0; i * step <= max * 1.0001; i++) out.push(i * step);
  return out;
}

// Why a client has no mark, in words.
function reason(row) {
  if (!row.n) return "no kept trial";
  if (row.statuses === `unsupported=${row.n}`) return "not supported";
  return row.n_ok ? "not measured" : `failed ${row.n - row.n_ok}/${row.n}`;
}

function rowLabel(row) {
  // CHART_SPEC: core mode may appear only as an engineering reference.
  const name = row.mode === "core" ? "MossDL transfer core" : row.client;
  return row.mode && row.mode !== "core" ? `${name} [${row.mode}]` : name;
}

function stats(row, metric) {
  const get = (part) => row[`${metric}_${part}`];
  return { median: get("median"), q1: get("q1"), q3: get("q3"), min: get("min"), max: get("max"),
    lo: get("ci95_lo"), hi: get("ci95_hi") };
}

function tipRows(row, s, unit) {
  const range = (a, b) => `${auto(a)} – ${auto(b)}`;
  return [
    ["Median", `${auto(s.median)} ${unit}`], ["IQR", range(s.q1, s.q3)], ["Min – max", range(s.min, s.max)],
    ["95% CI of median", s.lo === undefined ? "n < 3" : range(s.lo, s.hi)], ["Trials ok / n", `${row.n_ok} / ${row.n}`],
    ...(row.n_noise_rejected ? [["Noise re-runs", String(row.n_noise_rejected)]] : []),
    ...(row.n_noise_kept_over ? [["Kept over noise limit", String(row.n_noise_kept_over)]] : []),
    ...(row.stop ? [["Adaptive stop", String(row.stop)]] : []),
    ...(row.version ? [["Version", String(row.version).slice(0, 40)]] : []),
  ];
}

// kind "dot": median dot, IQR whisker, min-max line, faint trial dots. kind "bar": bar to the median
// with the same spread drawn over its end.
export function chart({ rows, points, metric, unit, kind, order, width, title }) {
  const sign = order === "asc" ? 1 : -1;
  const has = rows.filter((r) => r[`${metric}_median`] !== undefined)
    .sort((a, b) => sign * (a[`${metric}_median`] - b[`${metric}_median`]) || a.client.localeCompare(b.client));
  const none = rows.filter((r) => r[`${metric}_median`] === undefined).sort((a, b) => a.client.localeCompare(b.client));
  const label = Math.min(LABEL, width * 0.42), plot = Math.max(80, width - label - VALUE - COUNT - 12);
  const height = TOP + ROW * rows.length + AXIS, bottom = height - AXIS;
  const top = Math.max(0, ...has.map((r) => r[`${metric}_max`])) || 1;
  const marks = ticks(top * 1.04), domain = Math.max(top * 1.04, marks[marks.length - 1]);
  const x = (v) => label + (v / domain) * plot;
  const root = svg("svg", { class: "chart", width, height, viewBox: `0 0 ${width} ${height}`, role: "group", "aria-label": title });
  for (const tick of marks) {
    root.append(svg("line", { class: tick ? "grid" : "axis", x1: x(tick), x2: x(tick), y1: TOP, y2: bottom }),
      text(x(tick), bottom + 15, num(tick, Number.isInteger(tick) ? 0 : tick * 10 % 1 ? 2 : 1), "tick", "middle"));
  }
  root.append(text(label + plot + VALUE, bottom + 15, unit, "tick", "end"));
  [...has, ...none].forEach((row, index) => {
    const y = TOP + index * ROW + ROW / 2, s = stats(row, metric), ink = colour(row.adapter), name = rowLabel(row);
    const measured = s.median !== undefined;
    const g = svg("g", { class: "row", tabindex: 0, role: "img",
      "aria-label": measured ? `${name}: median ${auto(s.median)} ${unit}, range ${auto(s.min)} to ${auto(s.max)}, ${row.n_ok} of ${row.n} trials ok`
        : `${name}: ${reason(row)}` });
    g.append(svg("rect", { class: "hit", x: 0, y: y - ROW / 2, width, height: ROW, rx: 4 }),
      svg("circle", { cx: 5, cy: y, r: 5, fill: ink }), fit(text(17, y + 4, name), label - 20));
    if (measured) {
      const own = points.filter((p) => p.client === row.client && p.policy === row.policy && p.mode === row.mode);
      (kind === "bar" ? bar : dot)(g, { s, x, y, ink, own: own.map((p) => p[metric]).filter((v) => v !== null && v !== undefined) });
      g.append(text(label + plot + VALUE, y + 4, auto(s.median), "value", "end"));
    } else {
      g.append(text(label + 8, y + 4, reason(row), "muted"));
    }
    g.append(text(width, y + 4, `${row.n_ok}/${row.n}`, "muted", "end"));
    const tip = (event) => showTip(event, name, measured ? tipRows(row, s, unit)
      : [["Result", reason(row)], ...(row.errors ? [["Detail", row.errors.slice(0, 90)]] : [])]);
    g.addEventListener("pointermove", tip);
    g.addEventListener("focus", tip);
    g.addEventListener("pointerleave", hideTip);
    g.addEventListener("blur", hideTip);
    root.append(g);
  });
  return root;
}

function text(x, y, content, cls = "", anchor = "start") {
  const node = svg("text", { x, y, class: cls, "text-anchor": anchor });
  node.textContent = content;
  return node;
}

// Shorten a label that does not fit; the full name stays in the tooltip and the table.
function fit(node, room) {
  const most = Math.floor(room / 6.6);
  if (node.textContent.length > most) node.textContent = `${node.textContent.slice(0, Math.max(1, most - 1)).trimEnd()}…`;
  return node;
}

function dot(g, { s, x, y, ink, own }) {
  g.append(svg("line", { x1: x(s.min), x2: x(s.max), y1: y, y2: y, stroke: ink, "stroke-width": 1.5, opacity: 0.7 }),
    svg("line", { x1: x(s.q1), x2: x(s.q3), y1: y, y2: y, stroke: ink, "stroke-width": 5, opacity: 0.5 }),
    ...own.map((v) => svg("circle", { cx: x(v), cy: y, r: 3, fill: ink, opacity: 0.45 })),
    svg("circle", { cx: x(s.median), cy: y, r: 5.5, fill: ink, stroke: "#17191d", "stroke-width": 2 }));
}

function bar(g, { s, x, y, ink }) {
  const x0 = x(0), end = Math.max(x0 + 1, x(s.median)), r = Math.min(4, (end - x0) / 2), h = 6;
  g.append(svg("path", { fill: ink, d: `M${x0},${y - h}H${end - r}a${r},${r} 0 0 1 ${r},${r}V${y + h - r}a${r},${r} 0 0 1 ${-r},${r}H${x0}Z` }),
    ...(s.min === s.max ? [] : [["#17191d", 4], ["#f0efec", 1.5]]).map(([stroke, w]) => svg("path", { // light tick on a dark halo: legible on and off the bar
      stroke, "stroke-width": w, fill: "none",
      d: `M${x(s.min)},${y}H${x(s.max)}M${x(s.q1)},${y - 4}V${y + 4}M${x(s.q3)},${y - 4}V${y + 4}` })));
}
