// Unified visual-row selection and keyboard navigation model for lists that
// combine collapsible multi-item packages and standalone items.
import { selectRange } from "./rangeSelection.ts";

export interface PackageGroupLike<T extends { id: string } = { id: string }> {
  key: string;
  name: string;
  tasks: T[];
}

export interface DownloadGroupLike<T extends { id: string } = { id: string }> {
  key: string;
  packages: PackageGroupLike<T>[];
  standaloneItems: T[];
}

export type VisualRow<T extends { id: string } = { id: string }> =
  | { kind: "package"; key: string; name: string; tasks: T[]; taskIds: string[]; collapsed: boolean }
  | { kind: "task"; id: string; task: T; packageKey?: string };

/**
 * Flatten rendered groups into their exact top-to-bottom visual rows (skipping
 * collapsed status groups and collapsed package children).
 */
export function buildVisualRows<T extends { id: string }>(
  groups: readonly DownloadGroupLike<T>[],
  groupCollapsed: Readonly<Record<string, boolean>>,
  pkgCollapsed: Readonly<Record<string, boolean>>
): VisualRow<T>[] {
  const rows: VisualRow<T>[] = [];
  for (const g of groups) {
    if (groupCollapsed[g.key] ?? false) continue;
    for (const pkg of g.packages) {
      const collapsed = pkgCollapsed[pkg.key] ?? true;
      const taskIds = pkg.tasks.map((t) => t.id);
      rows.push({ kind: "package", key: pkg.key, name: pkg.name, tasks: pkg.tasks, taskIds, collapsed });
      if (!collapsed) {
        for (const task of pkg.tasks) {
          rows.push({ kind: "task", id: task.id, task, packageKey: pkg.key });
        }
      }
    }
    for (const task of g.standaloneItems) {
      rows.push({ kind: "task", id: task.id, task });
    }
  }
  return rows;
}

/**
 * Flat task-ID order matching the visual group + package layout so Shift+Click
 * range selection never splits a package across buckets.
 */
export function buildVisualTaskOrder<T extends { id: string }>(
  groups: readonly DownloadGroupLike<T>[],
  groupCollapsed: Readonly<Record<string, boolean>>
): string[] {
  const ids: string[] = [];
  for (const g of groups) {
    if (groupCollapsed[g.key] ?? false) continue;
    for (const pkg of g.packages) {
      for (const task of pkg.tasks) ids.push(task.id);
    }
    for (const task of g.standaloneItems) ids.push(task.id);
  }
  return ids;
}

/** Select or toggle a multi-file package parent row with standard desktop modifiers. */
export function computePackageSelection(params: {
  packageTaskIds: readonly string[];
  selectedIds: readonly string[];
  visualTaskOrder: readonly string[];
  anchorId: string | null;
  ctrlOrMeta: boolean;
  shift: boolean;
}): { selectedIds: string[]; focusedId: string | null; anchorId: string | null } {
  const { packageTaskIds, selectedIds, visualTaskOrder, anchorId, ctrlOrMeta, shift } = params;
  if (packageTaskIds.length === 0) {
    return { selectedIds: [...selectedIds], focusedId: null, anchorId };
  }
  const firstId = packageTaskIds[0];
  const lastId = packageTaskIds[packageTaskIds.length - 1];

  if (shift && anchorId) {
    const anchorIdx = visualTaskOrder.indexOf(anchorId);
    const firstIdx = visualTaskOrder.indexOf(firstId);
    const targetEnd = anchorIdx >= 0 && firstIdx >= 0 && anchorIdx <= firstIdx ? lastId : firstId;
    const range = selectRange(visualTaskOrder, anchorId, targetEnd);
    const merged = Array.from(new Set([...range, ...packageTaskIds]));
    return { selectedIds: merged, focusedId: firstId, anchorId };
  }

  if (ctrlOrMeta) {
    const allSelected = packageTaskIds.every((id) => selectedIds.includes(id));
    const next = allSelected
      ? selectedIds.filter((id) => !packageTaskIds.includes(id))
      : Array.from(new Set([...selectedIds, ...packageTaskIds]));
    return { selectedIds: next, focusedId: firstId, anchorId: firstId };
  }

  return { selectedIds: [...packageTaskIds], focusedId: firstId, anchorId: firstId };
}

/** Find the index of the currently active visual row for keyboard navigation. */
export function findActiveRowIndex<T extends { id: string }>(
  rows: readonly VisualRow<T>[],
  focusedId: string | null,
  selectedIds: readonly string[]
): number {
  if (focusedId) {
    const pkgIdx = rows.findIndex(
      (r) =>
        r.kind === "package" &&
        r.taskIds.includes(focusedId) &&
        (r.collapsed || (r.taskIds.length > 0 && r.taskIds.every((id) => selectedIds.includes(id))))
    );
    if (pkgIdx >= 0) return pkgIdx;
    const taskIdx = rows.findIndex((r) => r.kind === "task" && r.id === focusedId);
    if (taskIdx >= 0) return taskIdx;
  }
  if (selectedIds.length > 0) {
    const firstSel = selectedIds[0];
    const idx = rows.findIndex((r) =>
      r.kind === "package" ? r.taskIds.includes(firstSel) : r.id === firstSel
    );
    if (idx >= 0) return idx;
  }
  return -1;
}
