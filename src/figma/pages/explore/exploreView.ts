// Turns the Explore tree into visible rows: filtering, sorting, alternative
// groupings, expansion and tri-state checkbox state. Pure functions only.
import { KINDS } from "../../../lib/fileKinds.ts";
import { siteOf, walk, type ExploreNode } from "./exploreModel.ts";
import { compileSearch, type SearchProbe } from "./exploreSearch.ts";

export type GroupBy = "site" | "source" | "kind" | "host";
export type SizeBucket = "any" | "small" | "medium" | "large";
export type SortKey = "name" | "kind" | "size" | "host" | "match" | "added";

export interface ViewState {
  kind: string;
  /** Hosts to show; empty means every host. */
  hosts: string[];
  query: string;
  size: SizeBucket;
  groupBy: GroupBy;
  showLow: boolean;
  sort: { key: SortKey; dir: 1 | -1 } | null;
  open: Record<string, boolean>;
  removed: Set<string>;
  /** What the search may ask about a row beyond the tree itself. */
  probe?: SearchProbe;
  /** Rows the search and filters let through; derived by applySearch, never stored. */
  shown?: Set<string>;
}

export interface Row { node: ExploreNode; depth: number; parent: ExploreNode | null; flat: boolean }

export const initialView: ViewState = {
  kind: "all", hosts: [], query: "", size: "any", groupBy: "site", showLow: true, sort: null, open: {}, removed: new Set(),
};

/** Rows the user can send to Downloads directly as files. */
export const isDownloadable = (n: ExploreNode) => n.type === "file" && Boolean(n.url);

/** Followable intermediary links/buttons (e.g. shortlinks or mirror part wrappers). */
export const isFollowableTarget = (n: ExploreNode) => Boolean(n.followable && n.type !== "file" && (n.url || n.type === "button"));

/**
 * What starts open: anything the engine is working on, pages the user asked
 * for, and whatever leads to a high-scoring download. Everything else starts
 * collapsed so the promising rows are what you see first.
 */
export function isOpen(n: ExploreNode, view: ViewState): boolean {
  const key = openKey(n, view);
  if (key in view.open) return view.open[key];
  // Results are never buried: a search opens everything it finds.
  if (filtering(view)) return true;
  if (n.busy || n.children.some((c) => c.busy)) return true;
  if (n.low) return false;
  if (n.openByDefault) return true;
  if (n.type === "source" || n.type === "site") {
    return Boolean(n.hot) || n.origin.kind === "crawl" || n.via === "Pasted" || n.children.some((c) => c.origin.kind === "crawl");
  }
  return Boolean(n.hot);
}

/** Collapsing search results is remembered apart from the tree's own state. */
export const openKey = (n: ExploreNode, view: ViewState) => (filtering(view) ? `search:${n.id}` : n.id);
export const clearSearchOpen = (open: ViewState["open"]): ViewState["open"] =>
  Object.fromEntries(Object.entries(open).filter(([key]) => !key.startsWith("search:")));

const hidden = (n: ExploreNode, view: ViewState) => view.removed.has(n.id) || (Boolean(n.low) && !view.showLow);
const faceted = (view: ViewState) => view.kind !== "all" || view.hosts.length > 0 || view.size !== "any";
export const filtering = (view: ViewState) => faceted(view) || !compileSearch(view.query).empty;
const MB = 1024 * 1024;
const SIZE_TEST: Record<SizeBucket, (bytes: number) => boolean> = {
  any: () => true, small: (b) => b < MB, medium: (b) => b >= MB && b <= 100 * MB, large: (b) => b > 100 * MB,
};

function facetsMatch(n: ExploreNode, view: ViewState): boolean {
  if (!isDownloadable(n)) return false;
  if (view.kind !== "all" && n.kind !== view.kind) return false;
  if (view.hosts.length && !view.hosts.includes(n.host ?? "")) return false;
  return view.size === "any" || (n.size != null && SIZE_TEST[view.size](n.size));
}

/**
 * Works out which rows the search and filters let through. Searching for a page
 * or folder by name shows what is inside it, so this needs the whole tree.
 */
export function applySearch(tree: ExploreNode[], view: ViewState): ViewState {
  if (!filtering(view)) return { ...view, shown: undefined };
  const search = compileSearch(view.query);
  const facets = faceted(view);
  const shown = new Set<string>();
  const visit = (n: ExploreNode, insideHit: boolean) => {
    const hit = search.matches(n, view.probe);
    const inside = insideHit || (hit && search.textOnly);
    if ((hit || inside) && (!facets || facetsMatch(n, view))) shown.add(n.id);
    n.children.forEach((child) => visit(child, inside));
  };
  tree.forEach((root) => visit(root, false));
  return { ...view, shown };
}
const passes = (n: ExploreNode, view: ViewState) => !view.shown || view.shown.has(n.id);
function visible(n: ExploreNode, view: ViewState): boolean {
  if (hidden(n, view)) return false;
  return passes(n, view) || n.children.some((c) => visible(c, view));
}

const SORT: Record<SortKey, (n: ExploreNode) => string | number> = {
  name: (n) => n.label.toLowerCase(),
  kind: (n) => n.ext ?? "",
  size: (n) => n.size ?? -1,
  host: (n) => n.host ?? "",
  match: (n) => n.match ?? -1,
  added: (n) => n.addedAt ?? 0,
};
function sorted(list: ExploreNode[], view: ViewState): ExploreNode[] {
  if (!view.sort) return list;
  const key = SORT[view.sort.key], dir = view.sort.dir;
  return [...list].sort((a, b) => (key(a) > key(b) ? 1 : key(a) < key(b) ? -1 : 0) * dir);
}

/** "Group by kind/host" re-slices the same file rows into virtual groups. */
function regroup(tree: ExploreNode[], view: ViewState): ExploreNode[] {
  if (view.groupBy === "source") return tree;
  if (view.groupBy === "site") return bySite(tree);
  const groups = new Map<string, ExploreNode[]>();
  walk(tree, (n) => {
    if (!isDownloadable(n)) return;
    const key = (view.groupBy === "kind" ? n.kind : n.host) || "other";
    groups.set(key, [...(groups.get(key) ?? []), n]);
  });
  return [...groups].map(([key, children]) => ({
    id: `by-${view.groupBy}:${key}`, type: "group" as const, children, origin: { kind: "none" as const },
    label: view.groupBy === "kind" ? KINDS[key]?.label ?? key : key,
  }));
}

/**
 * One header per site; a site with a single page shows that page directly,
 * a site with several pages lists them underneath.
 */
function bySite(tree: ExploreNode[]): ExploreNode[] {
  const sites = new Map<string, ExploreNode[]>();
  const order: string[] = [];
  for (const root of tree) {
    const key = root.url ? siteOf(root.url) : root.id;
    if (!sites.has(key)) { sites.set(key, []); order.push(key); }
    sites.get(key)!.push(root);
  }
  return order.map((key) => {
    const pages = sites.get(key)!;
    if (pages.length === 1) return pages[0];
    return {
      id: `site:${key}`, type: "site" as const, label: key, host: key, url: `https://${key}`, children: pages,
      origin: { kind: "none" as const }, hot: pages.some((p) => p.hot),
      addedAt: Math.max(...pages.map((p) => p.addedAt ?? 0)), batchIds: pages.flatMap((p) => p.batchIds ?? []),
    };
  });
}

export function visibleRows(tree: ExploreNode[], given: ViewState): Row[] {
  const view = given.shown ? given : applySearch(tree, given);
  const rows: Row[] = [];
  const virtual = view.groupBy === "kind" || view.groupBy === "host";
  const visit = (n: ExploreNode, depth: number, parent: ExploreNode | null, flat: boolean) => {
    if (!visible(n, view)) return;
    rows.push({ node: n, depth, parent, flat });
    if (!isOpen(n, view) || !n.children.length) return;
    for (const child of sorted(n.children, view)) {
      if (virtual) { if (visible(child, view)) rows.push({ node: child, depth: depth + 1, parent: n, flat: true }); }
      else visit(child, depth + 1, n, false);
    }
  };
  for (const root of regroup(tree, view)) visit(root, 0, null, false);
  return rows;
}

/** Downloadable files at or under a node, leaving out what is hidden or filtered away. */
export function filesUnder(n: ExploreNode, view: ViewState): ExploreNode[] {
  const out: ExploreNode[] = [];
  walk([n], (x) => { if (isDownloadable(x) && !hidden(x, view) && passes(x, view)) out.push(x); });
  return out;
}

/** Followable links/buttons at or under a node, leaving out hidden or filtered rows. */
export function followablesUnder(n: ExploreNode, view: ViewState): ExploreNode[] {
  const out: ExploreNode[] = [];
  walk([n], (x) => { if (isFollowableTarget(x) && !hidden(x, view) && passes(x, view)) out.push(x); });
  return out;
}

export type CheckState = "on" | "off" | "mixed";
export function checkState(n: ExploreNode, selected: Set<string>, view: ViewState): CheckState {
  const files = filesUnder(n, view);
  if (files.length) {
    const count = files.filter((f) => selected.has(f.id)).length;
    return count === 0 ? "off" : count === files.length ? "on" : "mixed";
  }
  const links = followablesUnder(n, view);
  if (links.length) {
    const count = links.filter((f) => selected.has(f.id)).length;
    return count === 0 ? "off" : count === links.length ? "on" : "mixed";
  }
  return selected.has(n.id) ? "on" : "off";
}

/** Checking a parent checks everything shown beneath it; unchecking clears it all. */
export function setChecked(selected: Set<string>, nodes: ExploreNode[], on: boolean, view: ViewState): Set<string> {
  const next = new Set(selected);
  for (const n of nodes) {
    walk([n], (x) => { if (!on) next.delete(x.id); else if (!hidden(x, view) && passes(x, view)) next.add(x.id); });
  }
  return next;
}

/** Every downloadable file the selection covers, de-duplicated. */
export function selectedFiles(tree: ExploreNode[], selected: Set<string>, view: ViewState): ExploreNode[] {
  const out = new Map<string, ExploreNode>();
  walk(tree, (n) => { if (selected.has(n.id) && isDownloadable(n) && !hidden(n, view)) out.set(n.id, n); });
  return [...out.values()];
}

/**
 * Topmost visible nodes covered by a selection, so Delete removes selected
 * site/page/folder headers and unfollowable rows without leaving shells behind.
 */
export function selectedRemoveTargets(rows: Row[], selected: Set<string>): ExploreNode[] {
  const out: ExploreNode[] = [];
  const chosen = new Set<string>();
  const rowById = new Map(rows.map((r) => [r.node.id, r]));
  const hasSelectedAncestor = (row: Row): boolean => {
    let parent = row.parent;
    while (parent) {
      if (chosen.has(parent.id) || selected.has(parent.id)) return true;
      parent = rowById.get(parent.id)?.parent ?? null;
    }
    return false;
  };
  for (const row of rows) {
    if (!selected.has(row.node.id) || hasSelectedAncestor(row)) continue;
    chosen.add(row.node.id);
    out.push(row.node);
  }
  return out;
}

/** Every followable link/button the selection covers, de-duplicated. */
export function selectedFollowables(tree: ExploreNode[], selected: Set<string>, view: ViewState): ExploreNode[] {
  const out = new Map<string, ExploreNode>();
  walk(tree, (n) => { if (selected.has(n.id) && isFollowableTarget(n) && !hidden(n, view)) out.set(n.id, n); });
  return [...out.values()];
}

export function facetCounts(tree: ExploreNode[], view: ViewState) {
  const kinds: Record<string, number> = { all: 0 };
  const hosts: Record<string, number> = {};
  walk(tree, (n) => {
    // Noise (bot challenges, analytics) is not something to filter by.
    if (!isDownloadable(n) || n.low || view.removed.has(n.id)) return;
    kinds.all++;
    const k = n.kind || "other";
    kinds[k] = (kinds[k] ?? 0) + 1;
    if (n.host) hosts[n.host] = (hosts[n.host] ?? 0) + 1;
  });
  return { kinds, hosts };
}

/** What a header row summarises: file count, total known size, best score. */
export function summarize(n: ExploreNode, view: ViewState) {
  const files = filesUnder(n, view);
  return {
    files: files.length,
    size: files.reduce((sum, f) => sum + (f.size ?? 0), 0),
    best: files.reduce((m, f) => Math.max(m, f.match ?? 0), 0),
    pages: n.type === "site" ? n.children.length : 0,
  };
}

export type ExploreEnterAction = "download-selection" | "toggle-open" | "primary";

/**
 * Resolves what pressing Enter on a focused Explore tree row should do.
 * Container/header rows always toggle expand/collapse and never bulk-download.
 */
export function exploreEnterAction(node: ExploreNode, selection: readonly ExploreNode[]): ExploreEnterAction {
  if (node.type === "site" || node.type === "source" || node.type === "group" || node.type === "folder") {
    return "toggle-open";
  }
  if (selection.length > 1 && selection.some((s) => s.id === node.id)) {
    return "download-selection";
  }
  return "primary";
}

/** Exact vertical footprint (height + top margin) matching explore.css for row windowing. */
export function exploreRowHeight(row: Row): number {
  const { type } = row.node;
  if (type === "site" || (type === "source" && row.depth === 0)) return 46;
  if (type === "source") return 36;
  if (type === "group") return 26;
  return 30;
}

/** Cumulative pixel offsets (length = rows.length + 1) for O(log N) row windowing. */
export function buildRowOffsets(rows: readonly Row[]): number[] {
  const offsets = new Array<number>(rows.length + 1);
  offsets[0] = 0;
  for (let i = 0; i < rows.length; i++) {
    offsets[i + 1] = offsets[i] + exploreRowHeight(rows[i]);
  }
  return offsets;
}

export interface RowWindow {
  start: number;
  end: number;
  topPad: number;
  bottomPad: number;
}

/** Computes the visible [start, end) slice and top/bottom spacer heights for virtualized rendering. */
export function computeRowWindow(offsets: readonly number[], scrollTop: number, viewportHeight: number, overscan = 12): RowWindow {
  const count = Math.max(0, offsets.length - 1);
  if (count === 0) return { start: 0, end: 0, topPad: 0, bottomPad: 0 };
  const total = offsets[count];
  const top = Math.max(0, scrollTop);
  const bottom = top + Math.max(1, viewportHeight);

  // Binary search for first row whose bottom edge exceeds `top`.
  let lo = 0;
  let hi = count;
  while (lo < hi) {
    const mid = (lo + hi) >>> 1;
    if (offsets[mid + 1] <= top) lo = mid + 1;
    else hi = mid;
  }
  const start = Math.max(0, lo - overscan);

  // Binary search for first row whose top edge exceeds `bottom`.
  lo = start;
  hi = count;
  while (lo < hi) {
    const mid = (lo + hi) >>> 1;
    if (offsets[mid] < bottom) lo = mid + 1;
    else hi = mid;
  }
  const end = Math.min(count, lo + overscan);

  return {
    start,
    end,
    topPad: offsets[start],
    bottomPad: Math.max(0, total - offsets[end]),
  };
}
