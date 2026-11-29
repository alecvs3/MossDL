// Isolation page: polled only while it is open, so it adds no load otherwise.
import { api, attempt, client, el, num, pct, state, table } from "./util.js";

const root = document.getElementById("page-isolation");
let timer = 0;

export function show() {
  clearInterval(timer);
  timer = setInterval(update, 4000);
  return update();
}

async function update() {
  if (root.hidden || document.visibilityState === "hidden") return;
  await attempt(async () => render(await api("isolation"))).then((ok) => { if (ok === undefined) clearInterval(timer); });
}

const cpus = (list) => {
  if (!list?.length) return "all";
  const runs = [];
  for (const cpu of list) {
    const last = runs[runs.length - 1];
    if (last && cpu === last[1] + 1) last[1] = cpu;
    else runs.push([cpu, cpu]);
  }
  return runs.map(([a, b]) => (a === b ? `${a}` : `${a}–${b}`)).join(", ");
};

// Identical windows of one process (e.g. stacked "Download complete" dialogs) on one row, most first.
function grouped(windows) {
  const groups = new Map();
  for (const w of windows) {
    const key = JSON.stringify([w.pid, w.class, w.title]);
    groups.set(key, { ...w, count: (groups.get(key)?.count || 0) + 1 });
  }
  return [...groups.values()].sort((a, b) => b.count - a.count);
}

function facts(items) {
  return el("dl", { class: "facts" }, items.flatMap(([label, value]) => [el("dt", {}, label), el("dd", {}, value)]));
}

function render(data) {
  const s = data.settings, cpu = data.cpu;
  const settings = data.run_id ? facts([
    ["Run", data.run_id], ["Mode", s.mode || "starting"], ["Hidden desktop", s.desktop || "not used"],
    ["Client CPUs", cpus(s.cpus)], ["Client priority", s.priority || "unchanged"],
    ["Harness CPUs", cpus(s.harness_cpus)], ["Harness priority", s.harness_priority || "unchanged"],
    ["Noise limit", data.threshold_pct ? `${data.threshold_pct}% outside CPU` : "record only"]])
    : el("p", { class: "muted" }, "No run is active, so nothing is isolated right now.");
  const over = data.threshold_pct && cpu.outside_pct > data.threshold_pct;
  root.replaceChildren(
    el("div", { class: "head" }, el("h1", {}, "Isolation"), el("span", { class: "sub" }, "Updates every 4 s while this page is open")),
    el("div", { class: "grid2 stack" },
      el("div", { class: "card" }, el("h2", {}, "Settings of the active run"), settings),
      el("div", { class: "card" }, el("h2", {}, "Machine CPU"),
        cpu.total_pct === null ? el("p", { class: "muted" }, "Measuring…") : el("div", {},
          el("div", { class: "meter", role: "img", ariaLabel: `benchmark ${pct(cpu.benchmark_pct)}, outside ${pct(cpu.outside_pct)}` },
            el("i", { class: "bench", style: { width: `${cpu.benchmark_pct}%` } }), el("i", { class: "outside", style: { width: `${cpu.outside_pct}%` } })),
          facts([["Outside the benchmark", over ? state("rejected", `${pct(cpu.outside_pct)}, over the limit`) : pct(cpu.outside_pct)],
            ["Benchmark", pct(cpu.benchmark_pct)], ["Whole machine", `${pct(cpu.total_pct)} of ${data.logical_cpus} logical CPUs`],
            ["Window", `${num(cpu.window_s)} s`]])),
        el("p", { class: "sub" }, "A live indicator. The guard uses the runner's own average over each trial, listed below."))),
    el("div", { class: "card" }, el("h2", {}, `Windows on ${data.desktop} (${data.windows?.length ?? 0})`),
      data.windows_problem ? el("p", { class: "muted" }, data.windows_problem)
        : data.windows.length ? table(["Title", "Class", { label: "PID", num: true }, { label: "Count", num: true }], grouped(data.windows).map((w) => el("tr", {},
          el("td", { class: "wrap" }, w.title || "(no title)"), el("td", { class: "muted" }, w.class), el("td", { class: "num" }, String(w.pid)), el("td", { class: "num" }, String(w.count)))))
          : el("p", { class: "muted" }, "No visible windows.")),
    el("div", { class: "card" }, el("h2", {}, `Managed processes (${data.processes.length})`),
      data.processes.length ? table(["Process", "Role", { label: "PID", num: true }, { label: "CPU % of machine", num: true }, { label: "RAM MiB", num: true },
        "Priority", "CPUs"], data.processes.map((p) => el("tr", {}, el("td", {}, p.name), el("td", {}, p.role), el("td", { class: "num" }, String(p.pid)),
        el("td", { class: "num" }, pct(p.cpu_pct)), el("td", { class: "num" }, num(p.rss_mib, 0)), el("td", {}, p.priority),
        el("td", {}, p.affinity.length === data.logical_cpus ? "all" : cpus(p.affinity)))))
        : el("p", { class: "muted" }, "None.")),
    el("div", { class: "card" }, el("h2", {}, "Outside CPU of recent trials"),
      data.recent_noise.length ? table(["Client", "Scenario", { label: "Average outside CPU", num: true }, "Guard"],
        data.recent_noise.slice().reverse().map((n) => el("tr", {}, el("td", {}, client(n.client)), el("td", {}, n.scenario),
          el("td", { class: "num" }, pct(n.pct)), el("td", {}, n.rejected ? state("rejected", "rejected, re-run") : "kept"))))
        : el("p", { class: "muted" }, "None yet.")));
  return true;
}
