// Live page: progress of one run, pushed over Server-Sent Events.
import { api, attempt, client, clientName, confirmDialog, duration, el, num, pct, state, table, when } from "./util.js";

const root = document.getElementById("page-live");
let source = null, latest = null, drawn = "", received = 0, ticker = 0, listeners = [], subscribed;

export const onStatus = (fn) => listeners.push(fn);

// One stream for the whole app: it also drives the status line in the navigation.
export function connect(run) {
  if (source && subscribed === run) return;
  source?.close();
  subscribed = run;
  source = new EventSource(run ? `/api/live?run=${encodeURIComponent(run)}` : "/api/live");
  source.onmessage = (message) => {
    latest = JSON.parse(message.data);
    received = Date.now() / 1000;
    listeners.forEach((fn) => fn(latest, null));
    if (root.hidden) return;
    if (content(latest) === drawn) tick(); // only the clock or a heartbeat moved
    else render();
  };
  source.onerror = () => listeners.forEach((fn) => fn(latest, "Dashboard not reachable; reconnecting. The run is not affected."));
}

// Everything that is drawn, without the fields that only move the clocks.
const content = (data) => JSON.stringify({ ...data, run: data.run && { ...data.run, now: 0, last_event: 0, version: 0 } });

export function show(params) {
  connect(params.get("run"));
  clearInterval(ticker);
  ticker = setInterval(() => { if (!root.hidden) tick(); }, 1000); // clock text only
  render();
}

export async function stopRun(id) {
  const ok = await confirmDialog(`Stop ${id}?`, el("p", {}, "The trial in progress is lost; finished trials stay in the results file. "
    + "Clients the harness started are closed. A run started here is asked to clean up first; one started from a terminal is ended directly, "
    + "and the next run restores client settings it left changed."), "Stop run");
  if (ok) await attempt(() => api("stop", { run_id: id }));
}

export async function resumeRun(id) {
  await attempt(async () => {
    const plan = await api(`runs/${encodeURIComponent(id)}/resume`);
    const ok = await confirmDialog(`Resume ${id}?`, el("div", {},
      el("p", {}, "Trials already recorded as ok are kept and skipped. The runner refuses if settings, scenarios or client "
        + "versions changed since the original run."),
      el("ul", {}, plan.missing.map((m) => el("li", {}, `${m.scenario} (${m.policy}): ${m.trials} trials missing`)))), "Resume");
    if (!ok) return;
    await api("resume", { run_id: id });
    location.hash = `live?run=${encodeURIComponent(id)}`;
  });
}

function tick() {
  const run = latest?.run;
  const shift = Date.now() / 1000 - received;
  const set = (id, text) => { const node = document.getElementById(id); if (node) node.textContent = text; };
  if (!run) return;
  const now = run.now + shift;
  if (run.eta) {
    const left = run.eta.seconds - elapsed(run, now);
    set("eta", left > 0 ? duration(left) : "any moment");
  }
  if (run.state === "running") set("elapsed", duration(now - run.started));
  if (run.current?.started) set("trial-clock", `${duration(elapsed(run, now))} so far${run.current.est_seconds ? `, about ${duration(run.current.est_seconds)} expected` : ""}${run.current.inferred ? " (from the seeded order)" : ""}`);
  if (run.last_event) set("last-event", `${duration(now - run.last_event)} ago`);
}
const elapsed = (run, now) => (run.current?.started ? Math.max(0, now - run.current.started) : 0);

function render() {
  const run = latest?.run;
  if (!latest) return root.replaceChildren(el("p", { class: "muted" }, "Connecting…"));
  if (!run) return root.replaceChildren(el("h1", {}, "Live"), el("p", { class: "muted" }, "No run yet. Start one on the Run page."));
  drawn = content(latest);
  const scroll = root.querySelector(".feed")?.scrollTop || 0;
  root.replaceChildren(head(run), overview(run), el("div", { class: "card" }, el("h2", {}, "Trials"), feed(run)),
    el("div", { class: "grid2" }, noise(run), unavailable(run)),
    el("div", { class: "card", style: { marginTop: "14px" } }, el("h2", {}, "Runner log"),
      el("pre", {}, run.log_tail.join("\n") || "No log file for this run.")));
  const list = root.querySelector(".feed");
  if (list) list.scrollTop = scroll;
  return tick();
}

function head(run) {
  const others = latest.active.filter((a) => a.run_id && a.run_id !== run.run_id);
  return el("div", { class: "head" }, el("h1", {}, run.run_id), state(run.stopping ? "stopping" : run.state),
    run.stopping ? el("span", { class: "sub" }, run.stopping) : null,
    others.map((a) => el("a", { class: "button", href: `#live?run=${encodeURIComponent(a.run_id)}` }, `Also running: ${a.run_id}`)),
    el("span", { class: "spacer" }),
    el("a", { class: "button", href: `#results?run=${encodeURIComponent(run.run_id)}` }, "Results"),
    run.state === "interrupted" ? el("button", { class: "primary", disabled: latest.active.length > 0, onclick: () => resumeRun(run.run_id) }, "Resume") : null,
    run.state === "running" ? el("button", { class: "danger", disabled: Boolean(run.stopping), onclick: () => stopRun(run.run_id) }, "Stop") : null);
}

function tile(label, value, note, id, noteId) {
  return el("div", { class: "tile" }, el("span", {}, label), el("b", { id }, value), note || noteId ? el("small", { id: noteId }, note || "") : null);
}

const BASIS = { measured: "from measured trials", planned: "the runner's estimate",
  rough: "rough: some scenarios not measured yet" };

function overview(run) {
  const share = run.total ? run.done / run.total : 0, c = run.current;
  const counts = Object.entries(run.counts).map(([k, v]) => `${v} ${k}`).join(", ");
  return el("div", { class: "card" },
    el("div", { class: "bar-label" }, el("span", {}, run.total ? `${run.done} of ${run.total} trials` : `${run.done} trials (plan unknown)`),
      el("span", {}, run.total ? `${Math.floor(share * 100)}%` : "")),
    el("div", { class: "bar", role: "progressbar", ariaValueNow: String(Math.round(share * 100)), ariaValueMin: "0", ariaValueMax: "100" },
      el("i", { style: { width: `${share * 100}%` } })),
    el("div", { class: "tiles" },
      tile("Time left", run.eta ? "" : run.state === "running" ? "not known yet" : "–", run.eta ? BASIS[run.eta.basis] : "", "eta"),
      tile(run.state === "running" ? "Elapsed" : "Started", run.state === "running" ? "" : when(run.started), "", run.state === "running" ? "elapsed" : "started"),
      tile("Scenario", c?.scenario || "–", c ? `policy ${c.policy}` : ""),
      tile("Client", c?.client ? clientName(c.client) : "–", c?.inferred ? "from the seeded order" : "", "current-client", "trial-clock"),
      tile("Round", c ? `${c.round}${c.warmup ? " (warm-up)" : ""}` : "–", c && run.plan ? `of 0–${run.plan.rounds[c.scenario] - 1}` : ""),
      tile("Outcomes", counts || "none yet", run.last_event ? "" : null, "outcomes", "last-event")),
    run.source === "records" ? el("p", { class: "sub" }, "This run has no events file: progress is read from its result records and log.") : null,
    run.refused.length ? el("p", { class: "error" }, `Resume refused: ${run.refused.join("; ")}`) : null,
    run.bad_lines || run.unknown_events ? el("p", { class: "notice" },
      `${run.bad_lines} unreadable line(s), ${run.unknown_events} unknown event(s) ignored; see the dashboard's console.`) : null);
}

function feed(run) {
  if (!run.feed.length) return el("p", { class: "muted" }, "Waiting for the first trial to finish.");
  return table(["Scenario", "Client", { label: "Round", num: true }, "Status", { label: "MiB/s", num: true }, { label: "Time s", num: true },
    { label: "CPU s", num: true }, { label: "Peak RAM MiB", num: true }, { label: "Outside CPU", num: true }, "Detail"],
  run.feed.map((t) => el("tr", {}, el("td", {}, t.scenario), el("td", {}, client(t.client)),
    el("td", { class: "num" }, t.warmup ? `${t.round} warm-up` : String(t.round)),
    el("td", {}, t.rejected ? state("rejected", "noise, re-run") : state(t.status)),
    el("td", { class: "num" }, num(t.mibs)), el("td", { class: "num" }, num(t.total_s, 2)), el("td", { class: "num" }, num(t.cpu_s)),
    el("td", { class: "num" }, num(t.rss_mib, 0)), el("td", { class: "num" }, pct(t.noise_pct)),
    el("td", { class: "wrap" }, t.error || ""))), "feed");
}

function noise(run) {
  return el("div", { class: "card" }, el("h2", {}, `Noise rejections (${run.noise_count})`),
    run.noise_rejections.length ? el("ul", { class: "plain" }, run.noise_rejections.map((n) => el("li", {}, client(n.client),
      ` · ${n.scenario} round ${n.round} · outside CPU ${pct(n.avg_pct)}${n.threshold ? ` (limit ${n.threshold}%)` : ""}`)))
      : el("p", { class: "muted" }, "None."));
}

function unavailable(run) {
  const items = Object.entries(run.unavailable);
  return el("div", { class: "card" }, el("h2", {}, `Unavailable clients (${items.length})`),
    items.length ? el("ul", { class: "plain" }, items.map(([id, why]) => el("li", {}, client(id), ` · ${why}`)))
      : el("p", { class: "muted" }, "None."));
}
