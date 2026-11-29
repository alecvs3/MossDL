// Results page: past runs, charts, table, downloads.
import { chart } from "./charts.js";
import { api, attempt, auto, client, el, num, state, swatch, table, when } from "./util.js";

const root = document.getElementById("page-results");
const view = { runs: [], run: null, data: null, policy: "all", tab: "charts" };
const body = el("div");
let resizeFrame = 0;

export async function show(params) {
  const wanted = params.get("run");
  root.replaceChildren(body);
  body.classList.add("loading");
  await attempt(async () => {
    view.runs = await api("runs");
    if (wanted !== view.run) Object.assign(view, { run: wanted, policy: "all" });
    view.data = view.run ? await api(`runs/${encodeURIComponent(view.run)}/summary`) : null;
    view.run ? renderRun() : renderList();
  });
  body.classList.remove("loading");
}

addEventListener("resize", () => {
  cancelAnimationFrame(resizeFrame);
  resizeFrame = requestAnimationFrame(() => { if (!root.hidden && view.run && view.data) renderRun(); });
});

function renderList() {
  const open = (run) => { location.hash = `results?run=${encodeURIComponent(run.run_id)}`; };
  const rows = view.runs.map((run) => el("tr", { class: "pick", onclick: () => open(run) },
    el("td", {}, el("a", { class: "button", href: `#results?run=${encodeURIComponent(run.run_id)}` }, run.run_id)),
    el("td", {}, run.active ? state("running") : ""),
    el("td", {}, when(run.first)),
    el("td", { class: "num" }, run.error ? "" : `${run.ok}/${run.measured}`),
    el("td", { class: "wrap" }, run.error || run.scenarios.join(", ")),
    el("td", {}, run.error ? "" : el("span", { title: run.clients.join(", ") }, run.clients.map(swatch), String(run.clients.length)))));
  body.replaceChildren(
    el("div", { class: "head" }, el("h1", {}, "Results"), el("span", { class: "sub" }, `${view.runs.length} runs`)),
    el("div", { class: "card" }, rows.length
      ? table(["Run", "", "Started", { label: "ok / measured", num: true }, "Scenarios", "Clients"], rows)
      : el("p", { class: "muted" }, "No results yet. Start a run on the Run page.")));
}

function header() {
  const { data } = view, id = encodeURIComponent(view.run);
  const policies = [...new Set(data.rows.map((r) => r.policy))].sort();
  const policy = el("select", { onchange: (e) => { view.policy = e.target.value; renderRun(); } },
    el("option", { value: "all" }, "All policies"), policies.map((p) => el("option", { value: p }, p)));
  policy.value = view.policy;
  const tab = (name, label) => el("button", { ariaPressed: String(view.tab === name), class: view.tab === name ? "primary" : "",
    onclick: () => { view.tab = name; renderRun(); } }, label);
  const facts = [data.setup === "loopback" ? "Loopback: server and clients on the same PC" : data.setup, data.env.cpu,
    data.env.isolation?.mode && `isolation: ${data.env.isolation.mode}`, when(Date.parse(data.env.captured_at) / 1000)];
  return [
    el("div", { class: "head" }, el("a", { class: "button", href: "#results" }, "All runs"), el("h1", {}, view.run),
      data.active ? state("running") : null, el("span", { class: "spacer" }),
      el("div", { class: "downloads" }, [["jsonl", "JSONL"], ["csv", "CSV"], ["env", "Environment"], ["log", "Log"]].map(([kind, label]) =>
        el("a", { class: "button", href: `/api/runs/${id}/${kind}` }, label)))),
    el("div", { class: "head" }, el("label", { class: "sub" }, "Policy ", policy), tab("charts", "Charts"), tab("table", "Table"),
      el("span", { class: "sub" }, facts.filter(Boolean).join(" · "))),
  ];
}

function notices() {
  const { data } = view, out = [];
  const add = (message, cls = "notice") => out.push(el("div", { class: cls }, message));
  if (data.active) add("This run is still in progress; the numbers below will change.");
  if (data.bad_lines) add(`${data.bad_lines} unreadable line(s) in the results file were left out.`);
  const few = data.rows.filter((r) => r.n_ok > 0 && r.n_ok < 3).length;
  if (few) add(`${few} result(s) have fewer than 3 successful trials: no confidence interval, not evidence of a difference.`);
  if (data.rows.some((r) => r.scenario === "smoke")) add("The smoke scenario is a harness self-test. Its numbers are not for publishing.");
  if (data.rows.some((r) => r.mode === "core")) add("Core mode is an engineering reference, not the MossDL app.", "notice quiet");
  const rejected = data.rows.reduce((sum, r) => sum + (r.n_noise_rejected || 0), 0);
  const kept = data.rows.reduce((sum, r) => sum + (r.n_noise_kept_over || 0), 0);
  if (rejected || kept) add(`Noise guard: ${rejected} trial(s) rejected and re-run; ${kept} kept over the limit after the retries.`, "notice quiet");
  return out;
}

function renderRun() {
  const rows = view.data.rows.filter((r) => view.policy === "all" || r.policy === view.policy);
  body.replaceChildren(...header(), ...notices());
  if (!rows.length) return body.append(el("div", { class: "card muted" }, "No measured trials yet."));
  return view.tab === "table" ? body.append(tableCard(rows)) : charts(rows);
}

function charts(rows) {
  const ids = [...new Map(rows.map((r) => [r.adapter, r.client])).entries()].sort((a, b) => a[1].localeCompare(b[1]));
  body.append(el("div", { class: "card" },
    el("div", { class: "legend" }, ids.map(([id]) => client(id))),
    el("div", { class: "key" }, "Throughput: dot = median, thick band = IQR, thin line = min–max, faint dots = trials. "
      + "Bars: median, with IQR ticks and min–max line. Axes start at 0. Right column: trials ok / n. "
      + "Every chart is sorted by its own median, best first; only successful, non-warm-up trials that passed the noise guard count.")));
  const groups = [...new Map(rows.map((r) => [`${r.scenario}\n${r.policy}`, [r.scenario, r.policy]])).values()];
  for (const [scenario, policy] of groups) {
    const own = rows.filter((r) => r.scenario === scenario && r.policy === policy);
    const points = view.data.points.filter((p) => p.scenario === scenario && p.policy === policy);
    const bytes = view.data.scenario_bytes[scenario];
    const charts = el("div", { class: "charts" });
    body.append(el("div", { class: "card" }, el("h2", {}, `${scenario} · ${policy} · ${view.data.setup}`),
      el("div", { class: "sub" }, `median and spread · ${nLabel(own)}${bytes ? ` · ${num(bytes / 2 ** 20, 0)} MiB payload` : ""}`), charts));
    const add = (parent, spec) => {
      const box = el("div", {}, el("p", { class: "chart-title" }, spec.title));
      parent.append(box);
      box.append(chart({ rows: own, points, width: Math.max(280, box.clientWidth), ...spec, title: `${scenario}, ${policy}: ${spec.title}` }));
    };
    add(charts, { title: "Throughput (MiB/s, higher is better)", metric: "goodput_mib_s", unit: "MiB/s", kind: "dot", order: "desc" });
    const pair = el("div", { class: "pair" });
    charts.append(pair);
    add(pair, { title: "CPU time (seconds, lower is better)", metric: "cpu_s", unit: "s", kind: "bar", order: "asc" });
    add(pair, { title: "Peak RAM (MiB, lower is better)", metric: "peak_wset_mib", unit: "MiB", kind: "bar", order: "asc" });
  }
}

function nLabel(rows) {
  const counts = rows.filter((r) => r.n_ok).map((r) => r.n);
  if (!counts.length) return "no successful trials";
  const low = Math.min(...counts), high = Math.max(...counts);
  return low === high ? `n = ${low} per client` : `n = ${low}–${high} per client`;
}

function tableCard(rows) {
  const spread = (r, m, f = auto) => (r[`${m}_median`] === undefined ? "" : `${f(r[`${m}_median`])} (${f(r[`${m}_q1`])}–${f(r[`${m}_q3`])})`);
  const range = (r, m) => (r[`${m}_min`] === undefined ? "" : `${auto(r[`${m}_min`])}–${auto(r[`${m}_max`])}`);
  const cells = (r) => [spread(r, "goodput_mib_s"), range(r, "goodput_mib_s"), spread(r, "total_s"), spread(r, "cpu_s"),
    spread(r, "peak_wset_mib"), spread(r, "server_peak_connections"), spread(r, "outside_cpu_pct")];
  const numeric = ["MiB/s median (IQR)", "MiB/s min–max", "Total s", "CPU s", "Peak RAM MiB", "Connections", "Outside CPU %"];
  const sorted = [...rows].sort((a, b) => a.scenario.localeCompare(b.scenario) || a.policy.localeCompare(b.policy)
    || (b.goodput_mib_s_median ?? -1) - (a.goodput_mib_s_median ?? -1));
  return el("div", { class: "card" }, table(
    ["Scenario", "Policy", "Client", { label: "ok/n", num: true }, ...numeric.map((label) => ({ label, num: true })),
      { label: "Noise re-runs", num: true }, "Version", "Errors"],
    sorted.map((r) => el("tr", {}, el("td", {}, r.scenario), el("td", {}, r.policy),
      el("td", {}, swatch(r.adapter), r.mode ? `${r.client} [${r.mode}]` : r.client),
      el("td", { class: "num" }, `${r.n_ok}/${r.n}`), cells(r).map((c) => el("td", { class: "num" }, c)),
      el("td", { class: "num" }, String(r.n_noise_rejected || "")), el("td", { class: "muted" }, String(r.version || "").slice(0, 34)),
      el("td", { class: "wrap" }, r.errors || "")))));
}
