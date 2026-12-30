export type ProviderTreeItem = {
  item_id?: string;
  display_name: string;
  relative_path: string;
  size?: number | null;
  metadata: Record<string, unknown>;
  /** Canonical per-item URL (used by yt-dlp playlists, gallery-dl, feeds, open dirs). */
  source_url?: string | null;
  /** Duration in seconds for audio/video items. */
  duration?: number | null;
  /** 1-based track/episode index; preserves album/playlist order over alphabetical sort. */
  track_number?: number | null;
  /** Short badge pill such as "DRM", "1080p", "FLAC", "MP3". */
  quality_badge?: string | null;
  /** Optional thumbnail URL (proxied through engine when rendered). */
  thumbnail?: string | null;
  /** True when the track/item is DRM-blocked (e.g. SoundCloud Go+ preview-only). */
  drm_protected?: boolean;
};

export type PickerNode = ProviderTreeItem & {
  id: string;
  folder: boolean;
  /** Why a listed entry cannot be downloaded; such rows are shown but never selectable. */
  unsupportedReason?: string;
  children: PickerNode[];
  fileCount: number;
  directChildCount: number;
  autoCollapsedReason?: "large branch" | "depth limit" | "preview limit";
};

export const AUTO_EXPANSION_CHILD_LIMIT = 5;
export const AUTO_EXPANSION_NODE_LIMIT = 120;
export const AUTO_EXPANSION_DEPTH_LIMIT = 8;

function nodeKey(node: PickerNode): string {
  return String(node.metadata.node || node.id);
}

export function buildPickerTree(items: ProviderTreeItem[]): PickerNode[] {
  const nodes = items.map((item, index) => ({
    ...item,
    id: item.item_id || `item-${index}`,
    folder: item.metadata?.type === "folder",
    unsupportedReason: item.metadata?.type === "unsupported"
      ? String(item.metadata.unsupported_reason || "Cannot be downloaded") : undefined,
    children: [] as PickerNode[],
    fileCount: 0,
    directChildCount: 0,
  }));
  const byNode = new Map<string, PickerNode>();
  for (const node of nodes) {
    byNode.set(node.id, node);
    byNode.set(nodeKey(node), node);
  }
  const roots: PickerNode[] = [];
  for (const node of nodes) {
    const parentId = node.metadata?.parent_id;
    const parent = parentId === undefined || parentId === null || parentId === ""
      ? undefined : byNode.get(String(parentId));
    if (parent?.folder) parent.children.push(node);
    else roots.push(node);
  }
  const compareNodes = (left: PickerNode, right: PickerNode): number => {
    const folderDiff = Number(right.folder) - Number(left.folder);
    if (folderDiff !== 0) return folderDiff;
    const leftTrack = typeof left.track_number === "number" ? left.track_number : Number.POSITIVE_INFINITY;
    const rightTrack = typeof right.track_number === "number" ? right.track_number : Number.POSITIVE_INFINITY;
    if (leftTrack !== rightTrack) return leftTrack - rightTrack;
    return left.display_name.localeCompare(right.display_name);
  };
  const annotate = (node: PickerNode): number => {
    node.children.sort(compareNodes);
    node.directChildCount = node.children.length;
    node.fileCount = node.folder
      ? node.children.reduce((sum, child) => sum + annotate(child), 0)
      : node.drm_protected || node.unsupportedReason
      ? 0
      : 1;
    return node.fileCount;
  };
  roots.sort(compareNodes);
  roots.forEach(annotate);
  return roots;
}

export function descendantFiles(node: PickerNode): string[] {
  if (node.folder) return node.children.flatMap(descendantFiles);
  if (node.drm_protected || node.unsupportedReason) return [];
  return [node.id];
}

/**
 * Choose a compact, deterministic initial view. Root folders are opened first,
 * then eligible branches are expanded breadth-first so deep leaves cannot
 * consume the whole preview before sibling folders are visible.
 */
export function initiallyExpanded(
  roots: PickerNode[],
  maxVisibleNodes = AUTO_EXPANSION_NODE_LIMIT,
  maxDepth = AUTO_EXPANSION_DEPTH_LIMIT,
): string[] {
  const expanded: string[] = [];
  const queue: Array<{ node: PickerNode; depth: number }> = [];
  let visibleNodes = roots.length;

  for (const root of roots) {
    root.autoCollapsedReason = undefined;
    if (!root.folder) continue;
    expanded.push(root.id);
    visibleNodes += root.children.length;
    queue.push(...root.children.filter((child) => child.folder).map((node) => ({ node, depth: 1 })));
  }

  while (queue.length) {
    const entry = queue.shift()!;
    const { node, depth } = entry;
    node.autoCollapsedReason = undefined;
    if (depth >= maxDepth) {
      node.autoCollapsedReason = "depth limit";
      continue;
    }
    if (node.directChildCount > AUTO_EXPANSION_CHILD_LIMIT) {
      node.autoCollapsedReason = "large branch";
      continue;
    }
    if (visibleNodes + node.children.length > maxVisibleNodes) {
      node.autoCollapsedReason = "preview limit";
      continue;
    }
    expanded.push(node.id);
    visibleNodes += node.children.length;
    queue.push(...node.children.filter((child) => child.folder).map((child) => ({ node: child, depth: depth + 1 })));
  }
  return expanded;
}

export function allFileIds(nodes: PickerNode[]): string[] {
  return nodes.flatMap((node) => descendantFiles(node));
}
