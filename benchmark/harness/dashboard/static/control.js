// Run page: configure and start a run. Defaults are runs/headline.sh.
import { resumeRun, stopRun } from "./live.js";
import { api, attempt, clientName, el, state, swatch } from "./util.js";

const root = document.getElementById("page-run");
const OPTION_LABELS = {
  "mossdl.mode": "MossDL mode", "mossdl.core_path": "MossDL transfer-core.exe", "aria2.port": "aria2 RPC port (blank = 6800)",
  "motrix.version": "Motrix version label", "mister.ipc": "Mister DM ipc.json", "xdm.version": "XDM version label",
  "jdownloader.jd_home": "JDownloader folder",
};
let meta = null, config = null, active = [], error = "", preview = "";

export const setMeta = (value) => { meta = value; config = structuredClone(value.defaults); };

export function setActive(list) {
  const changed = JSON.stringify(list) !== JSON.stringify(active);
  active = list;
  if (changed && !root.hidden) renderStatus();
}

export async function show() {
  render();
  await refresh();
}

// Validates on the server; the command shown is the one Start would run.
async function refresh() {
  try {
    preview = (await api("preview", config)).command;
    error = "";
  } catch (failure) {
    [preview, error] = ["", failure.message];
  }
  renderStatus();
}

function change(key, value) {
  config[key] = value;
  refresh();
}

function toggle(key, id, on) {
  const all = key === "scenarios" ? meta.scenarios.map((s) => s.name) : meta.clients.map((c) => c.id);
  const chosen = new Set(config[key]);
  on ? chosen.add(id) : chosen.delete(id);
  // headline order first, then catalogue order, so the default selection gives headline.sh's exact arguments
  const order = [...new Set([...meta.defaults[key], ...all])];
  if (key === "clients" && meta.options.includes(`${id}.confirmed`)) config.opts[`${id}.confirmed`] = on ? "1" : "";
  config[key] = order.filter((item) => chosen.has(item));
  render();
  refresh();
}

function field(label, control, wide) {
  return el("label", { class: `field${wide ? " wide" : ""}` }, label, control);
}
const textInput = (value, set) => el("input", { type: "text", value: value ?? "", spellcheck: false, onchange: (e) => set(e.target.value.trim()) });
const numberInput = (value, set, min, max, step = 1) => el("input", { type: "number", value: value ?? "", min, max, step,
  onchange: (e) => set(e.target.value === "" ? null : Number(e.target.value)) });
function select(value, options, set) {
  const node = el("select", { onchange: (e) => set(e.target.value) }, options.map(([v, label]) => el("option", { value: v }, label)));
  node.value = value ?? "";
  return node;
}

function picks(key, items, extra) {
  return el("div", {}, items.map((item) => el("label", { class: "check" },
    el("input", { type: "checkbox", checked: config[key].includes(item.id), onchange: (e) => toggle(key, item.id, e.target.checked) }),
    el("span", {}, extra === "swatch" ? swatch(item.id) : null, item.title, item.note ? el("small", {}, item.note) : null))));
}

function render() {
  const scenarios = meta.scenarios.map((s) => ({ id: s.name, title: s.name, note: `${s.description} Default ${s.trials} rounds.` }));
  const clients = meta.clients.map((c) => ({ id: c.id, title: c.name, note: c.id === "mossdl" || c.id === "aria2" ? null
    : "Selecting it confirms you configured this app for the benchmark." }));
  const reset = () => { config = structuredClone(meta.defaults); render(); refresh(); };
  root.replaceChildren(
    el("div", { class: "head" }, el("h1", {}, "Run"), el("span", { class: "sub" }, "Defaults match runs/headline.sh"),
      el("span", { class: "spacer" }), el("button", { onclick: reset }, "Reset to defaults")),
    el("div", { id: "run-status" }),
    el("div", { class: "grid2 stack" },
      el("div", { class: "card" }, el("h2", {}, "Scenarios"), picks("scenarios", scenarios)),
      el("div", { class: "card" }, el("h2", {}, "Clients"), picks("clients", clients, "swatch"))),
    trialsCard(), isolationCard(), optionsCard());
  renderStatus();
}

function trialsCard() {
  const isPublic = config.scenarios.includes("public-cdn");
  return el("div", { class: "card" }, el("h2", {}, "Trials"), el("div", { class: "fields" },
    field("Run id", textInput(config.run_id, (v) => change("run_id", v))),
    field("Policy", select(config.policy, [["defaults", "defaults (as shipped)"], ["equalized", "equalized"], ["both", "both"]], (v) => change("policy", v))),
    field("Rounds (0 = scenario default)", numberInput(config.trials, (v) => change("trials", v ?? 0), 0, 100)),
    field("Warm-up rounds", numberInput(config.warmup, (v) => change("warmup", v ?? 0), 0, 5)),
    field("Connections (equalized)", numberInput(config.connections, (v) => change("connections", v), 1, 64)),
    field("Concurrent (equalized)", numberInput(config.concurrent, (v) => change("concurrent", v), 1, 64)),
    field("Adaptive rounds", select(config.adaptive ? "1" : "", [["", "off (fixed rounds)"], ["1", "on (stop when precise)"]],
      (v) => { change("adaptive", v === "1"); render(); })),
    config.adaptive ? [field("Most rounds", numberInput(config.max_trials, (v) => change("max_trials", v), 1, 100)),
      field("CI half-width target (share of median)", numberInput(config.ci_target, (v) => change("ci_target", v), 0.01, 0.99, 0.01)),
      field("Slow cap in seconds (blank = none)", numberInput(config.slow_cap, (v) => change("slow_cap", v), 1, 86400))] : null,
    isPublic ? [field("Public URL", textInput(config.public_url, (v) => change("public_url", v)), true),
      field("SHA-256", textInput(config.public_sha256, (v) => change("public_sha256", v)), true),
      field("Size in bytes", textInput(config.public_size, (v) => change("public_size", v)))] : null));
}

function isolationCard() {
  const check = (key, label) => el("label", { class: "check" },
    el("input", { type: "checkbox", checked: config[key], onchange: (e) => change(key, e.target.checked) }), label);
  const priority = (key) => select(config[key], [["", "unchanged"], ...meta.priorities.map((p) => [p, p.replace("_", " ")])], (v) => change(key, v || null));
  return el("div", { class: "card" }, el("h2", {}, "Isolation and noise"), el("div", { class: "fields" },
    field(`Client CPUs (of 0-${meta.logical_cpus - 1})`, textInput(config.cpus, (v) => change("cpus", v || null))),
    field("Client priority", priority("priority")),
    field("Harness CPUs", textInput(config.harness_cpus, (v) => change("harness_cpus", v || null))),
    field("Harness priority", priority("harness_priority")),
    field("Max outside CPU % (blank = record only)", numberInput(config.max_outside_cpu, (v) => change("max_outside_cpu", v), 1, 100)),
    field("Noise re-runs per trial", numberInput(config.noise_retries, (v) => change("noise_retries", v ?? 0), 0, 10))),
  check("desktop", "Start clients on the hidden desktop MossDLBench"),
  check("manage_apps", "Start resident apps when needed and close them at the end"));
}

function optionsCard() {
  const keys = Object.keys(OPTION_LABELS).filter((key) => config.clients.includes(key.split(".")[0]));
  if (!keys.length) return "";
  const set = (key, value) => { config.opts[key] = value; refresh(); };
  return el("div", { class: "card" }, el("h2", {}, "Client options"), el("div", { class: "fields" }, keys.map((key) =>
    field(OPTION_LABELS[key], key === "mossdl.mode"
      ? select(config.opts[key], [["engine", "engine (the app's engine)"], ["core", "core (engineering reference)"]], (v) => set(key, v))
      : textInput(config.opts[key], (v) => set(key, v)), /path|ipc|home/.test(key)))));
}

function renderStatus() {
  const box = document.getElementById("run-status");
  if (!box) return;
  const start = () => attempt(async () => {
    const result = await api("start", config);
    config.run_id = (await api("meta")).defaults.run_id;
    location.hash = `live?run=${encodeURIComponent(result.run_id)}`;
  });
  const missing = config.clients.filter((id) => !meta.clients.some((c) => c.id === id));
  box.replaceChildren(
    ...active.map((run) => el("div", { class: "card head" }, state(run.stopping ? "stopping" : "running", run.run_id || `pid ${run.pid}`),
      el("span", { class: "sub" }, "Only one run at a time. Closing this page or the dashboard does not stop it."), el("span", { class: "spacer" }),
      el("a", { class: "button", href: `#live?run=${encodeURIComponent(run.run_id)}` }, "Watch"),
      el("button", { class: "danger", disabled: Boolean(run.stopping) || !run.run_id, onclick: () => stopRun(run.run_id) }, "Stop"))),
    missing.length ? el("p", { class: "notice" }, `Not available in this harness: ${missing.map(clientName).join(", ")}`) : "",
    el("div", { class: "card" }, error ? el("p", { class: "error", role: "alert" }, error) : el("pre", {}, preview || "…"),
      el("div", { class: "head", style: { margin: "12px 0 0" } },
        el("button", { class: "primary", disabled: Boolean(error) || (active.length > 0 && !meta.allow_concurrent), onclick: start }, "Start run"),
        el("button", { onclick: () => pickResume() }, "Resume an interrupted run…"))));
}

async function pickResume() {
  await attempt(async () => {
    const runs = (await api("runs")).filter((r) => !r.active && !r.error && r.records);
    const choice = select(runs[0]?.run_id, runs.map((r) => [r.run_id, r.run_id]), () => {});
    const dialog = el("dialog", {}, el("h2", {}, "Resume a run"), field("Run", choice),
      el("div", { class: "row" }, el("button", { onclick: () => dialog.close("") }, "Cancel"),
        el("button", { class: "primary", onclick: () => dialog.close("ok") }, "Next")));
    dialog.addEventListener("close", () => { dialog.remove(); if (dialog.returnValue === "ok" && choice.value) resumeRun(choice.value); });
    document.body.append(dialog);
    dialog.showModal();
  });
}
