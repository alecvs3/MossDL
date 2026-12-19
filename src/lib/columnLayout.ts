// Column model for the app's tables: sizing, ordering, visibility and auto-fit.
//
// The logic follows TanStack Table's column features (MIT), cloned for
// reference in clone_reference/tanstack-table:
//   packages/table-core/src/features/column-sizing/columnSizingFeature.utils.ts
//   packages/table-core/src/features/column-resizing/columnResizingFeature.utils.ts
//   packages/table-core/src/features/column-ordering/columnOrderingFeature.utils.ts
//
// The rules that matter, and that a hand-rolled version gets wrong:
//   * a size is always clamp(minSize, size, maxSize) — dragging never removes a
//     column, it stops at the minimum;
//   * a drag is measured from the size captured at pointer-down plus the total
//     delta, never from the live rendered width, so it cannot drift;
//   * saved order is reconciled against the current definitions: known ids in
//     saved order, unknown ids dropped, new ones appended in definition order.
//
// Rendering lives in figma/ui/ColumnHeader.tsx.

export type ColumnAlign = "left" | "center" | "right";

export interface ColumnDef {
  id: string;
  /** Header label. Empty for affordance columns such as selection. */
  title: string;
  /** Optional i18n key for live-localized column header rendering. */
  titleKey?: string;
  /** Starting width in px. A flexible column ignores it until it is dragged. */
  size?: number;
  minSize?: number;
  maxSize?: number;
  /** Takes the leftover space; exactly one column should set this. */
  flex?: boolean;
  align?: ColumnAlign;
  /** Affordance columns: never resized, moved or hidden. */
  locked?: boolean;
  /** Keeps the trailing action column at the viewport edge when scrolling. */
  pinEnd?: boolean;
  enableResizing?: boolean;
  enableHiding?: boolean;
  sortKey?: string;
  /** Leaves a window too narrow for every column's minimum; lowest goes first. */
  dropOrder?: number;
  /** Available in the column menu, but off until the user turns it on. */
  hiddenByDefault?: boolean;
  description?: string;
}

export interface ColumnState {
  order: string[];
  /** Explicit sizes; columns without an entry use their definition size. */
  sizing: Record<string, number>;
  /** Only columns the user turned off; everything else is visible. */
  hidden: string[];
}

export const DEFAULT_COLUMN_SIZE = 150;
export const DEFAULT_MIN_SIZE = 32;
export const DEFAULT_MAX_SIZE = 1200;

const clone = (state: ColumnState): ColumnState => ({
  order: [...state.order],
  sizing: { ...state.sizing },
  hidden: [...state.hidden],
});

/** Flexible columns are resizable too: dragging one pins it to that width. */
export const canResize = (def: ColumnDef): boolean => !def.locked && (def.enableResizing ?? true);
/** True while a flexible column still absorbs the leftover space. */
export const isFlexing = (def: ColumnDef, state: ColumnState): boolean =>
  Boolean(def.flex) && !Object.prototype.hasOwnProperty.call(state.sizing, def.id);
export const canHide = (def: ColumnDef): boolean => !def.locked && (def.enableHiding ?? true);
export const canReorder = (def: ColumnDef): boolean => !def.locked;

export function columnSize(def: ColumnDef, state?: ColumnState): number {
  const stored = state && Object.prototype.hasOwnProperty.call(state.sizing, def.id)
    ? state.sizing[def.id]
    : undefined;
  return Math.min(
    Math.max(def.minSize ?? DEFAULT_MIN_SIZE, stored ?? def.size ?? DEFAULT_COLUMN_SIZE),
    def.maxSize ?? DEFAULT_MAX_SIZE
  );
}

export function defaultState(defs: ColumnDef[]): ColumnState {
  return {
    order: defs.map((def) => def.id),
    sizing: {},
    hidden: defs.filter((def) => def.hiddenByDefault && canHide(def)).map((def) => def.id),
  };
}

/**
 * Reconciles saved state with the current definitions so a stored layout keeps
 * working after columns are added, removed or renamed.
 */
export function normalizeState(defs: ColumnDef[], saved?: Partial<ColumnState> | null): ColumnState {
  const known = new Map(defs.map((def) => [def.id, def]));
  if (!saved) return defaultState(defs);

  const order: string[] = [];
  for (const id of saved.order ?? []) {
    if (known.has(id) && !order.includes(id)) order.push(id);
  }
  defs.forEach((def, index) => {
    if (order.includes(def.id)) return;
    const previous = defs[index - 1]?.id;
    const at = previous ? order.indexOf(previous) + 1 : 0;
    order.splice(at < 0 ? order.length : at, 0, def.id);
  });

  const sizing: Record<string, number> = {};
  for (const [id, value] of Object.entries(saved.sizing ?? {})) {
    const def = known.get(id);
    if (!def || !canResize(def) || !Number.isFinite(value)) continue;
    sizing[id] = columnSize(def, { order, sizing: { [id]: value }, hidden: [] });
  }

  const hidden = (saved.hidden ?? []).filter((id) => known.get(id) && canHide(known.get(id)!));
  const seen = new Set([...(saved.order ?? []), ...Object.keys(saved.sizing ?? {}), ...(saved.hidden ?? [])]);
  for (const def of defs) {
    // A column added since the save keeps its default visibility.
    if (def.hiddenByDefault && !seen.has(def.id) && !hidden.includes(def.id)) hidden.push(def.id);
  }
  const pinnedEnd = defs.find((def) => def.pinEnd)?.id;
  return { order: pinnedEnd ? [...order.filter((id) => id !== pinnedEnd), pinnedEnd] : order, sizing, hidden };
}

export function visibleColumns(defs: ColumnDef[], state: ColumnState): ColumnDef[] {
  const known = new Map(defs.map((def) => [def.id, def]));
  return state.order
    .map((id) => known.get(id))
    .filter((def): def is ColumnDef => Boolean(def) && !state.hidden.includes(def!.id));
}

/** CSS grid template for the header and every row, so they always line up. */
export function gridTemplate(defs: ColumnDef[], state: ColumnState): string {
  const columns = visibleColumns(defs, state);
  const hasFlexibleColumn = columns.some((def) => isFlexing(def, state));
  return columns
    .map((def) => {
      if (isFlexing(def, state)) return `minmax(${def.minSize ?? DEFAULT_MIN_SIZE}px, 1fr)`;
      const width = `${columnSize(def, state)}px`;
      return def.pinEnd && !hasFlexibleColumn ? `minmax(${width}, 1fr)` : width;
    })
    .join(" ");
}

export function minTableWidth(defs: ColumnDef[], state: ColumnState): number {
  return visibleColumns(defs, state).reduce(
    (total, def) => total + (isFlexing(def, state) ? def.minSize ?? DEFAULT_MIN_SIZE : columnSize(def, state)),
    0
  );
}

/** Sets a size, clamped to the column's bounds. Never hides the column. */
export function setColumnSize(defs: ColumnDef[], state: ColumnState, id: string, size: number): ColumnState {
  const def = defs.find((item) => item.id === id);
  if (!def || !canResize(def) || !Number.isFinite(size)) return state;
  // Sizing a flexible column pins it; "Reset columns" hands the slack back.
  const next = clone(state);
  next.sizing[id] = columnSize(def, { ...state, sizing: { ...state.sizing, [id]: Math.round(size) } });
  return next;
}

export function toggleColumn(defs: ColumnDef[], state: ColumnState, id: string): ColumnState {
  const def = defs.find((item) => item.id === id);
  if (!def || !canHide(def)) return state;
  const next = clone(state);
  if (next.hidden.includes(id)) {
    next.hidden = next.hidden.filter((item) => item !== id);
  } else if (visibleColumns(defs, state).filter((column) => !column.locked).length > 1) {
    // Never hide the last content column: that would leave an empty table.
    next.hidden.push(id);
  }
  return next;
}

/** Moves `id` before `beforeId`, or to the end of the scrollable columns when null. */
export function moveColumn(defs: ColumnDef[], state: ColumnState, id: string, beforeId: string | null): ColumnState {
  const def = defs.find((item) => item.id === id);
  if (!def || !canReorder(def)) return state;
  const targetId = beforeId ?? defs.find((item) => item.pinEnd)?.id;
  const target = defs.find((item) => item.id === targetId);
  if (targetId && (!target || (!canReorder(target) && !target.pinEnd))) return state;
  const next = clone(state);
  const from = next.order.indexOf(id);
  if (from === -1) return state;
  next.order.splice(from, 1);
  const at = targetId ? next.order.indexOf(targetId) : next.order.length;
  next.order.splice(at === -1 ? next.order.length : at, 0, id);
  return next;
}

export function autoFitColumn(defs: ColumnDef[], state: ColumnState, id: string, measured: number): ColumnState {
  return setColumnSize(defs, state, id, measured);
}

export function autoFitAll(defs: ColumnDef[], state: ColumnState, measured: Record<string, number>): ColumnState {
  let next = state;
  for (const [id, value] of Object.entries(measured)) next = autoFitColumn(defs, next, id, value);
  return next;
}

export function isDefaultState(defs: ColumnDef[], state: ColumnState): boolean {
  const base = defaultState(defs);
  if ([...state.hidden].sort().join() !== [...base.hidden].sort().join()) return false;
  if (state.order.join() !== base.order.join()) return false;
  return Object.keys(state.sizing).length === 0;
}

/** The flexible column keeps this much until every other column is at its minimum. */
const FLEX_COMFORT = 200;

/**
 * Fits tracks to the viewport without altering the user's preferred sizes: the
 * saved widths return with the space. Columns give way in this order, each as
 * far as it goes before the next: a dragged flexible column down to a readable
 * width, columns at their default size, columns the user sized, and only then
 * the flexible column's last bit. Widths dragged in a maximised window used to
 * push the last columns off the edge of a smaller one. `hold` is the column
 * being dragged: it never gives way, so it follows the cursor 1:1.
 */
export function fitToWidth(defs: ColumnDef[], state: ColumnState, available: number, hold?: string): ColumnState {
  const min = (def: ColumnDef) => def.minSize ?? DEFAULT_MIN_SIZE;
  const comfort = (def: ColumnDef) => Math.max(min(def), Math.min(FLEX_COMFORT, columnSize(def, state)));
  const visible = visibleColumns(defs, state).filter((def) => canResize(def) && def.id !== hold);
  const flexing = visible.find((def) => isFlexing(def, state));
  // A flexing column has no width of its own to give up, only room to ask for.
  let over = minTableWidth(defs, state) - available + (flexing ? Math.max(0, FLEX_COMFORT - min(flexing)) : 0);
  if (over <= 0) return state;

  const next = clone(state);
  const pinned = visible.filter((def) => def.flex && def !== flexing);
  const fixed = visible.filter((def) => !def.flex);
  const dragged = (def: ColumnDef) => Object.hasOwn(state.sizing, def.id);
  const shrink = (tier: ColumnDef[], floor: (def: ColumnDef) => number) => {
    if (over <= 0) return;
    const sizes = tier.map((def) => columnSize(def, next));
    const total = tier.reduce((sum, def, i) => sum + Math.max(0, sizes[i] - floor(def)), 0);
    if (total <= 0) return;
    const keep = Math.max(0, 1 - over / total);
    tier.forEach((def, i) => {
      // Rounding down leaves any remainder to the flexible or trailing track.
      const width = Math.floor(floor(def) + Math.max(0, sizes[i] - floor(def)) * keep);
      over -= sizes[i] - width;
      next.sizing[def.id] = width;
    });
  };
  shrink(pinned, comfort);
  shrink(fixed.filter((def) => !dragged(def)), min);
  shrink(fixed.filter(dragged), min);
  shrink(pinned, min);
  return next;
}

/** Drops low-priority columns until the minimums fit. What the user hid is not touched. */
export function dropToWidth(defs: ColumnDef[], state: ColumnState, available: number, hold?: string): ColumnState {
  let next = state;
  const smallest = () => visibleColumns(defs, next).reduce(
    (total, def) => total + (canResize(def) && def.id !== hold ? def.minSize ?? DEFAULT_MIN_SIZE : columnSize(def, next)), 0);
  const order = defs.filter((def) => def.dropOrder !== undefined).sort((a, b) => a.dropOrder! - b.dropOrder!);
  for (const def of order) {
    if (smallest() <= available) break;
    if (!next.hidden.includes(def.id)) next = { ...next, hidden: [...next.hidden, def.id] };
  }
  return next;
}

/**
 * The layout a table renders at a given width: low-priority columns leave
 * first, then the rest shrink. `room(count)` is the width left for `count`
 * columns once the gaps between them are taken, since each dropped column
 * frees one gap. The saved state is not changed. `hold` is the column being
 * dragged (see `fitToWidth`).
 */
export function fitLayout(defs: ColumnDef[], state: ColumnState, room: (count: number) => number, hold?: string) {
  const kept = dropToWidth(defs, state, room(visibleColumns(defs, state).length), hold);
  const columns = visibleColumns(defs, kept);
  const available = room(columns.length);
  const fitted = fitToWidth(defs, kept, available, hold);
  return { columns, state: fitted, available, overflows: minTableWidth(defs, fitted) > available };
}

export function loadColumnState(key: string, defs: ColumnDef[]): ColumnState {
  try {
    const raw = typeof localStorage === "undefined" ? null : localStorage.getItem(key);
    return normalizeState(defs, raw ? (JSON.parse(raw) as Partial<ColumnState>) : null);
  } catch {
    return defaultState(defs);
  }
}

export function saveColumnState(key: string, state: ColumnState): void {
  try {
    if (typeof localStorage !== "undefined") localStorage.setItem(key, JSON.stringify(state));
  } catch {
    // A full or blocked storage quota must never break the table.
  }
}
