import assert from "node:assert/strict";
import { build } from "esbuild";

const YT_URL = "https://www.youtube.com/watch?v=dQw4w9WgXcQ";

const harness = {
  states: [],
  refs: [],
  memos: [],
  effects: [],
  cleanups: [],
  stateCursor: 0,
  refCursor: 0,
  memoCursor: 0,
  effectCursor: 0,
  pendingEffects: [],
  analyzeCalls: [],
};

globalThis.__addUrlTest = harness;

const timers = [];
globalThis.window = {
  setTimeout(fn, delay) {
    const id = timers.length + 1;
    timers.push({ id, fn, delay, cleared: false });
    return id;
  },
  clearTimeout(id) {
    const entry = timers.find((t) => t.id === id);
    if (entry) entry.cleared = true;
  },
  addEventListener() {},
  removeEventListener() {},
};

const compiled = await build({
  entryPoints: ["src/figma/components/AddUrlWindow.tsx"],
  bundle: true,
  write: false,
  platform: "node",
  format: "esm",
  jsx: "automatic",
  plugins: [
    {
      name: "add-url-window-test-stubs",
      setup(builder) {
        builder.onResolve({ filter: /^react$/ }, () => ({ path: "react", namespace: "stub" }));
        builder.onResolve({ filter: /^react\/jsx-runtime$/ }, () => ({ path: "jsx", namespace: "stub" }));
        builder.onResolve({ filter: /^react-i18next$/ }, () => ({ path: "i18n", namespace: "stub" }));
        builder.onResolve({ filter: /\/api$/ }, () => ({ path: "api", namespace: "stub" }));
        builder.onResolve({ filter: /\/MediaOptionsPanel$/ }, () => ({ path: "media-panel", namespace: "stub" }));
        builder.onResolve({ filter: /\/ProviderTreePicker$/ }, () => ({ path: "tree-picker", namespace: "stub" }));
        builder.onResolve({ filter: /\/SiteIcon$/ }, () => ({ path: "site-icon", namespace: "stub" }));
        builder.onLoad({ filter: /.*/, namespace: "stub" }, ({ path }) => {
          if (path === "react") {
            return {
              loader: "js",
              contents: `
                const h = () => globalThis.__addUrlTest;
                function depsChanged(prev, next) {
                  if (!prev || !next || prev.length !== next.length) return true;
                  for (let i = 0; i < prev.length; i++) {
                    if (!Object.is(prev[i], next[i])) return true;
                  }
                  return false;
                }
                export function useState(initial) {
                  const s = h();
                  const i = s.stateCursor++;
                  if (!(i in s.states)) s.states[i] = typeof initial === "function" ? initial() : initial;
                  const set = (next) => {
                    s.states[i] = typeof next === "function" ? next(s.states[i]) : next;
                  };
                  return [s.states[i], set];
                }
                export function useRef(initial) {
                  const s = h();
                  const i = s.refCursor++;
                  if (!(i in s.refs)) s.refs[i] = { current: initial };
                  return s.refs[i];
                }
                export function useMemo(factory, deps) {
                  const s = h();
                  const i = s.memoCursor++;
                  const prev = s.memos[i];
                  if (!prev || depsChanged(prev.deps, deps)) {
                    const value = factory();
                    s.memos[i] = { value, deps };
                    return value;
                  }
                  return prev.value;
                }
                export function useEffect(fn, deps) {
                  const s = h();
                  const i = s.effectCursor++;
                  const prev = s.effects[i];
                  if (!prev || deps === undefined || depsChanged(prev.deps, deps)) {
                    s.effects[i] = { fn, deps };
                    s.pendingEffects.push(i);
                  }
                }
                export function createContext(v) {
                  return { Provider: () => null, _currentValue: v };
                }
                export function useContext(ctx) {
                  return ctx?._currentValue;
                }
                export default { useState, useRef, useMemo, useEffect, createContext, useContext };
              `,
            };
          }
          if (path === "jsx") {
            return {
              loader: "js",
              contents: `
                export const Fragment = Symbol("Fragment");
                export const jsx = (type, props) => ({ type, props });
                export const jsxs = jsx;
              `,
            };
          }
          if (path === "i18n") {
            return {
              loader: "js",
              contents: `export function useTranslation() { return { t: (k) => k }; }`,
            };
          }
          if (path === "api") {
            return {
              loader: "js",
              contents: `
                export async function analyzeLink(url) {
                  globalThis.__addUrlTest.analyzeCalls.push(url);
                  return {
                    kind: "hoster",
                    url,
                    provider_id: "media",
                    provider_name: "YouTube",
                    media_kind: "video",
                  };
                }
                export async function enumerateProvider() { return []; }
                export async function revealInFolder() {}
                export async function useAsOtherHost() {}
                export async function parseCurl() { throw new Error("not a cURL command"); }
              `,
            };
          }
          if (path === "media-panel") {
            return {
              loader: "js",
              contents: `
                export const DEFAULT_MEDIA_OPTIONS = {};
                export function MediaOptionsPanel(props) { return { type: "MediaOptionsPanel", props }; }
              `,
            };
          }
          if (path === "tree-picker") {
            return { loader: "js", contents: `export function ProviderTreePicker() { return null; }` };
          }
          if (path === "site-icon") {
            return { loader: "js", contents: `export function SiteIcon() { return null; }` };
          }
          return { loader: "js", contents: "" };
        });
      },
    },
  ],
});

const { AddUrlWindow } = await import(
  "data:text/javascript;base64," + Buffer.from(compiled.outputFiles[0].text).toString("base64")
);

function renderTree(node) {
  if (!node || typeof node !== "object") return node;
  if (Array.isArray(node)) return node.map(renderTree);
  if (typeof node.type === "function") {
    return renderTree(node.type(node.props));
  }
  const props = node.props ? { ...node.props } : {};
  if ("children" in props) props.children = renderTree(props.children);
  return { ...node, props };
}

function findNodes(node, pred, out = []) {
  if (!node || typeof node !== "object") return out;
  if (Array.isArray(node)) {
    for (const item of node) findNodes(item, pred, out);
    return out;
  }
  if (pred(node)) out.push(node);
  if (node.props && "children" in node.props) findNodes(node.props.children, pred, out);
  return out;
}

async function flush(props) {
  let tree = null;
  for (let pass = 0; pass < 6; pass++) {
    harness.stateCursor = 0;
    harness.refCursor = 0;
    harness.memoCursor = 0;
    harness.effectCursor = 0;
    tree = renderTree(AddUrlWindow(props));
    const ran = harness.pendingEffects.splice(0);
    for (const idx of ran) {
      if (typeof harness.cleanups[idx] === "function") harness.cleanups[idx]();
      harness.cleanups[idx] = harness.effects[idx].fn();
    }
    const pendingTimers = timers.splice(0).filter((t) => !t.cleared);
    for (const t of pendingTimers) t.fn();
    await new Promise((r) => setImmediate(r));
    if (!ran.length && !pendingTimers.length) break;
  }
  return tree;
}

const baseProps = {
  onClose() {},
  onAdd() {},
  defaultSavePath: "/tmp/downloads",
};

// 1. First capture of YouTube video opens MediaOptionsPanel with Download enabled.
let tree = await flush({ ...baseProps, open: true, initialUrl: YT_URL, lockedUrl: true, captureBatchId: "batch-1" });
assert.equal(harness.analyzeCalls.length, 1);
assert.equal(findNodes(tree, (n) => n.type === "MediaOptionsPanel").length, 1);
let downloadButtons = findNodes(tree, (n) => n.type === "button" && n.props?.className === "dlg-button primary");
assert.equal(downloadButtons.length, 1);
assert.equal(downloadButtons[0].props.disabled, false);

// 2. Cancel the captured download window.
tree = await flush({ ...baseProps, open: false, initialUrl: undefined, lockedUrl: false, captureBatchId: undefined });
assert.equal(tree, null);

// 3. Re-capture the EXACT SAME YouTube video from the extension.
tree = await flush({ ...baseProps, open: true, initialUrl: YT_URL, lockedUrl: true, captureBatchId: "batch-2" });
assert.equal(harness.analyzeCalls.length, 2, "re-capturing the same URL must re-run analyzeLink");
assert.equal(
  findNodes(tree, (n) => n.type === "MediaOptionsPanel").length,
  1,
  "re-capturing the same YouTube video must open the video download panel, not the empty generic dialog"
);
downloadButtons = findNodes(tree, (n) => n.type === "button" && n.props?.className === "dlg-button primary");
assert.equal(downloadButtons.length, 1);
assert.equal(downloadButtons[0].props.disabled, false, "Download button must be enabled on re-capture");

// 4. Capture a video whose link is already in an open, manually opened window.
await flush({ ...baseProps, open: false });
Object.defineProperty(globalThis, "navigator", {
  value: { clipboard: { readText: async () => YT_URL } },
  configurable: true,
});
await flush({ ...baseProps, open: true });
tree = await flush({ ...baseProps, open: true });
assert.equal(harness.analyzeCalls.length, 3, "the clipboard link is analyzed in the manual window");
assert.equal(findNodes(tree, (n) => n.type === "MediaOptionsPanel").length, 1);
tree = await flush({ ...baseProps, open: true, initialUrl: YT_URL, lockedUrl: true, captureBatchId: "batch-3" });
assert.equal(harness.analyzeCalls.length, 4, "capturing the link already in the open window must re-run analyzeLink");
assert.equal(findNodes(tree, (n) => n.type === "MediaOptionsPanel").length, 1);
downloadButtons = findNodes(tree, (n) => n.type === "button" && n.props?.className === "dlg-button primary");
assert.equal(downloadButtons[0].props.disabled, false, "Download button must be enabled when capturing into an open window");

console.log("AddUrlWindow re-capture tests passed");
