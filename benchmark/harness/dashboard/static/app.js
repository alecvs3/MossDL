// Entry point: page routing by hash, and the status line shared by all pages.
import * as control from "./control.js";
import * as isolation from "./isolation.js";
import * as live from "./live.js";
import * as results from "./results.js";
import { api, el, hideTip, setNames, state } from "./util.js";

const pages = { live, run: control, results, isolation };
const status = document.getElementById("nav-status");

function route() {
  const [name, query = ""] = location.hash.slice(1).split("?");
  const page = pages[name] ? name : "live";
  hideTip();
  for (const key of Object.keys(pages)) {
    document.getElementById(`page-${key}`).hidden = key !== page;
    const link = document.querySelector(`nav a[href="#${key}"]`);
    key === page ? link.setAttribute("aria-current", "page") : link.removeAttribute("aria-current");
  }
  return pages[page].show(new URLSearchParams(query));
}

live.onStatus((data, problem) => {
  control.setActive(data?.active || []);
  const active = data?.active || [];
  status.replaceChildren(problem ? state("interrupted", problem)
    : active.length ? el("div", {}, active.map((a) => el("div", {}, state("running", a.run_id || `pid ${a.pid}`)))) : "No run in progress");
});

try {
  const meta = await api("meta");
  setNames(meta.clients);
  control.setMeta(meta);
  addEventListener("hashchange", route);
  live.connect(null);
  await route();
} catch (error) {
  document.querySelector("main").replaceChildren(el("p", { class: "error", role: "alert" }, `Cannot start: ${error.message}`));
}
