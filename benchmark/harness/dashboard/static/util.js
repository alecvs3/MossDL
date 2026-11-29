// Shared helpers: DOM building (text only, never innerHTML), API calls, formatting, client colours.

export function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (value === null || value === undefined || value === false) continue;
    if (key === "class") node.className = value;
    else if (key === "style") Object.assign(node.style, value);
    else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else if (key in node && key !== "list") node[key] = value;
    else node.setAttribute(key, value === true ? "" : value);
  }
  node.append(...children.flat().filter((c) => c !== null && c !== undefined && c !== false));
  return node;
}

export function svg(tag, attrs = {}, ...children) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [key, value] of Object.entries(attrs)) if (value !== null && value !== undefined) node.setAttribute(key, value);
  node.append(...children.flat().filter((c) => c !== null && c !== undefined));
  return node;
}

export async function api(path, body) {
  const options = body === undefined ? {} : {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  };
  const response = await fetch(`/api/${path}`, options);
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
  return data;
}

export function toast(message, bad = false) {
  const node = el("div", { class: `toast${bad ? " bad" : ""}`, role: bad ? "alert" : "status" }, message);
  const close = () => node.remove();
  node.append(" ", el("button", { onclick: close, ariaLabel: "Dismiss" }, "Dismiss"));
  document.getElementById("toasts").append(node);
}

// Runs an action and reports its failure to the operator.
export async function attempt(action) {
  try {
    return await action();
  } catch (error) {
    toast(error.message, true);
    return undefined;
  }
}

export function confirmDialog(title, detail, action) {
  return new Promise((resolve) => {
    const dialog = el("dialog", {}, el("h2", {}, title), detail,
      el("div", { class: "row" },
        el("button", { onclick: () => dialog.close("") }, "Cancel"),
        el("button", { class: "primary", onclick: () => dialog.close("ok") }, action)));
    dialog.addEventListener("close", () => { dialog.remove(); resolve(dialog.returnValue === "ok"); });
    document.body.append(dialog);
    dialog.showModal();
  });
}

// ---- formatting ----
export const num = (v, digits = 1) => (v === null || v === undefined ? "" : v.toLocaleString("en-US", {
  minimumFractionDigits: digits, maximumFractionDigits: digits }));
export const auto = (v) => num(v, v === null || v === undefined || Math.abs(v) >= 100 ? 0 : Math.abs(v) >= 10 ? 1 : 2);
export const pct = (v) => (v === null || v === undefined ? "" : `${num(v, 1)}%`);
export const when = (t) => (t ? new Date(t * 1000).toLocaleString([], { dateStyle: "medium", timeStyle: "short" }) : "");
export function duration(seconds) {
  if (seconds === null || seconds === undefined) return "unknown";
  const s = Math.max(0, Math.round(seconds));
  if (s < 60) return `${s} s`;
  if (s < 3600) return `${Math.floor(s / 60)} min ${s % 60} s`;
  return `${Math.floor(s / 3600)} h ${Math.floor((s % 3600) / 60)} min`;
}

export const STATES = {
  ok: ["good", "✓"], finished: ["good", "✓"], running: ["good", "▶"], failed: ["bad", "✗"],
  error: ["bad", "✗"], timeout: ["bad", "⧖"], interrupted: ["warn", "■"], stopping: ["warn", "■"],
  rejected: ["warn", "↻"], unsupported: ["", "–"],
};
export function state(name, text = name) {
  const [tone, icon] = STATES[name] || ["", "•"];
  return el("span", { class: `state ${tone}`, "data-icon": icon }, text);
}

// ---- clients: one fixed colour per client, slots given alphabetically (no client is favoured). The
// two aria2-based references are neutral greys; every mark is also labelled directly with its name.
const COLOURS = {
  abdm: "#3987e5", fdm: "#d95926", idm: "#199e70", jdownloader: "#c98500", mister: "#d55181",
  mossdl: "#0ca30c", motrix: "#9085e9", xdm: "#e66767", aria2: "#a9abb3", persepolis: "#757983",
};
export const colour = (id) => COLOURS[id] || "#a9abb3";
export const swatch = (id) => el("span", { class: "swatch", style: { background: colour(id) } });

let names = {};
export const setNames = (clients) => { names = Object.fromEntries(clients.map((c) => [c.id, c.name])); };
export const clientName = (id) => names[id] || id;
export const client = (id) => el("span", {}, swatch(id), clientName(id));

// ---- tooltip ----
export function showTip(event, title, rows) {
  const tip = document.getElementById("tooltip");
  tip.replaceChildren(el("strong", {}, title), ...rows.map(([label, value]) => el("div", {}, label, el("b", {}, value))));
  tip.hidden = false;
  const box = tip.getBoundingClientRect();
  const at = event.type === "focus" ? event.target.getBoundingClientRect() : null;
  const x = at ? at.left + at.width / 2 : event.clientX, y = at ? at.bottom : event.clientY;
  tip.style.left = `${Math.max(8, Math.min(x + 14, innerWidth - box.width - 8))}px`;
  tip.style.top = `${y + 16 + box.height > innerHeight ? y - box.height - 12 : y + 16}px`;
}
export const hideTip = () => { document.getElementById("tooltip").hidden = true; };

export function table(headers, rows, className = "") {
  return el("div", { class: `scroll ${className}` }, el("table", {},
    el("thead", {}, el("tr", {}, headers.map((h) => el("th", { class: h.num ? "num" : "" }, h.label ?? h)))),
    el("tbody", {}, rows)));
}
