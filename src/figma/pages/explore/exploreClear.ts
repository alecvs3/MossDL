// What "cleared" means in Explore. Clearing only hides rows: pasted links and
// browser captures stay in the engine, so Undo and other sites keep working.
// Everything on the page (list, filters, footer, selection) reads the tree
// returned here, so a cleared site cannot be counted or acted on.
import type { ExploreNode } from "./exploreModel.ts";
import type { ViewState } from "./exploreView.ts";

/**
 * Ids to hide for some rows. A heading with no engine item of its own ("Pasted
 * links", a captured page, a group) hides what it holds now, not itself, so
 * something added under it later still shows.
 */
export const clearedIds = (nodes: ExploreNode[]): string[] =>
  nodes.flatMap((n) => (n.origin.kind === "none" && n.children.length ? clearedIds(n.children) : [n.id]));

/** The tree without cleared rows, whatever lies under them, and headings left empty. */
export function withoutCleared(nodes: ExploreNode[], removed: ReadonlySet<string>): ExploreNode[] {
  if (!removed.size) return nodes;
  let changed = false;
  const kept = nodes.flatMap((n) => {
    if (removed.has(n.id)) { changed = true; return []; }
    const children = withoutCleared(n.children, removed);
    if (children === n.children) return [n];
    changed = true;
    return n.origin.kind === "none" && !children.length ? [] : [{ ...n, children }];
  });
  return changed ? kept : nodes;
}

/**
 * The search and filters to keep when an address is explored. They were made for the pages listed
 * then, so a page not listed yet starts without them. Exploring a listed page again keeps them.
 */
export function viewForAddress(view: ViewState, tree: ExploreNode[], target: string): ViewState {
  const listed = (n: ExploreNode): boolean => n.url === target && (n.type === "source" || n.type === "site") || (n.type === "site" && n.children.some(listed));
  return tree.some(listed) ? view : { ...view, query: "", kind: "all", hosts: [], size: "any" };
}

export interface FacetCounts { kinds: Record<string, number>; hosts: Record<string, number> }

/**
 * The type and host filters that still have a row to apply to. One left over from
 * a cleared site has no button to turn it off, so it must not filter.
 */
export function liveFacets(view: Pick<ViewState, "kind" | "hosts">, counts: FacetCounts): Pick<ViewState, "kind" | "hosts"> {
  const hosts = view.hosts.filter((h) => counts.hosts[h]);
  return { kind: counts.kinds[view.kind] ? view.kind : "all", hosts: hosts.length === view.hosts.length ? view.hosts : hosts };
}
