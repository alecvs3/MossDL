// Which Explore rows are an archive, and the links that make it up.
import { archiveName, archiveParts, withSiblings } from "../../archivePreview.ts";
import { walk, type ExploreNode } from "./exploreModel.ts";
import { isDownloadable, isFollowableTarget } from "./exploreView.ts";

const nameOf = (n: ExploreNode): string | undefined =>
  n.url ? archiveName(n.label, n.origin.kind === "matrix" ? n.origin.element.filename_hint : undefined, n.url) : undefined;

export function exploreArchive(nodes: ExploreNode[], tree: ExploreNode[]): ExploreNode[] | null {
  if (nodes.length !== 1) return archiveParts(nodes, nameOf);
  const all: ExploreNode[] = [];
  walk(tree, (n) => { if (isDownloadable(n) || isFollowableTarget(n)) all.push(n); });
  // Mirrors of one archive share its name, so parts must come from the same host.
  return withSiblings(nodes[0], all, nameOf, (a, b) => a.host === b.host);
}

export const exploreArchiveName = (n: ExploreNode): string => nameOf(n) ?? n.label;
