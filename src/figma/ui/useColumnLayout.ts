// Column layout state for the app's tables: sizing, order, visibility and
// auto-fit, persisted per table. Rendering lives in ColumnHeader.tsx and
// DataTable.tsx; the pure rules live in lib/columnLayout.ts.
import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  autoFitAll,
  autoFitColumn,
  canResize,
  columnSize,
  defaultState,
  fitLayout,
  gridTemplate,
  isDefaultState,
  loadColumnState,
  minTableWidth,
  saveColumnState,
  type ColumnDef,
  type ColumnState,
} from "../../lib/columnLayout";

export type { ColumnDef, ColumnState } from "../../lib/columnLayout";

/** Extra room matching symmetric header/cell padding so auto-fit never clips text. */
const FIT_CELL_PADDING = 24;
const FIT_HEADER_PADDING = 28;
const FIT_SORT_EXTRA = 14;

export interface ColumnLayout {
  defs: ColumnDef[];
  state: ColumnState;
  renderedState: ColumnState;
  /** Visible columns in display order, computed once per layout change. */
  columns: ColumnDef[];
  variables: Record<string, string>;
  overflows: boolean;
  attachContainer: React.RefCallback<HTMLDivElement>;
  isDefault: boolean;
  setState: React.Dispatch<React.SetStateAction<ColumnState>>;
  /**
   * Paints a layout straight onto the table without a React render, so a
   * resize drag costs one style write per frame instead of re-rendering every
   * row. `hold` is the column being dragged; it keeps its width while the
   * others give way. Returns the layout as painted, or null to repaint the
   * committed layout.
   */
  preview: (state: ColumnState | null, hold?: string) => ColumnState | null;
  reset: () => void;
  fitColumn: (id: string) => void;
  fitAll: () => void;
}

interface TableViewport {
  width: number;
  rowInset: number;
  gap: number;
  paddingStart: number;
  paddingEnd: number;
}

/**
 * Fits the saved layout to the table's width for this render only
 * (lib/columnLayout.ts `fitLayout`). The saved sizes are never rewritten, so
 * widths dragged in a maximised window return when the space does. A drag
 * preview goes through here too, so what the user sees while dragging is what
 * is kept on release.
 */
function resolveLayout(defs: ColumnDef[], state: ColumnState, viewport: TableViewport | null, hold?: string) {
  const room = (count: number) =>
    viewport ? viewport.width - viewport.rowInset - Math.max(0, count - 1) * viewport.gap : Infinity;
  const { columns, state: renderedState, overflows } = fitLayout(defs, state, room, hold);
  const gaps = Math.max(0, columns.length - 1);
  const tracksWidth = minTableWidth(defs, renderedState);
  const pin = columns.find((def) => def.pinEnd);
  return {
    columns,
    renderedState,
    overflows,
    variables: {
      "--dt-cols": gridTemplate(defs, renderedState),
      "--dt-tracks-width": `${tracksWidth}px`,
      "--dt-gaps": String(gaps),
      "--dt-pin-width": `${pin ? columnSize(pin, renderedState) : 0}px`,
      "--dt-scroll-pad-start": `${viewport?.paddingStart ?? 0}px`,
      "--dt-scroll-pad-end": `${viewport?.paddingEnd ?? 0}px`,
    },
  };
}

/**
 * Returns an element's untruncated width even when `max-w-full overflow-hidden`
 * clamps its own `scrollWidth` (e.g., `StatusBadge` pills with `.truncate` text).
 */
function naturalWidth(el: HTMLElement): number {
  let width = el.scrollWidth;
  const cs = getComputedStyle(el);
  if (el.children.length === 0 || (cs.overflowX !== "hidden" && cs.overflowX !== "clip")) {
    return width;
  }
  const padX = (parseFloat(cs.paddingLeft) || 0) + (parseFloat(cs.paddingRight) || 0);
  const borderX = (parseFloat(cs.borderLeftWidth) || 0) + (parseFloat(cs.borderRightWidth) || 0);
  const kids = Array.from(el.children) as HTMLElement[];
  const isRowFlex = cs.display.includes("flex") && !cs.flexDirection.startsWith("column");
  if (isRowFlex) {
    const gap = parseFloat(cs.columnGap || cs.gap) || 0;
    const inner = kids.reduce((sum, kid, idx) => sum + (idx > 0 ? gap : 0) + naturalWidth(kid), 0);
    width = Math.max(width, inner + padX + borderX);
  } else {
    const inner = kids.reduce((max, kid) => Math.max(max, naturalWidth(kid)), 0);
    width = Math.max(width, inner + padX + borderX);
  }
  return width;
}

/**
 * Measures the widest content in a column — both its header label and every
 * rendered body cell (`data-col="<id>"`) — like Windows File Explorer's
 * double-click auto-fit, so it works even on an empty table and never clips
 * the column's own header text.
 */
function measureColumn(container: HTMLElement | null, id: string, sortable: boolean): number | null {
  if (!container) return null;
  const escaped = CSS.escape(id);
  let widest = 0;

  const headerText = container.querySelector<HTMLElement>(`[data-header-cell="${escaped}"] .dl-col-head-text`);
  if (headerText) {
    widest = Math.max(widest, Math.ceil(headerText.scrollWidth) + FIT_HEADER_PADDING + (sortable ? FIT_SORT_EXTRA : 0));
  }

  const cells = container.querySelectorAll<HTMLElement>(`[data-col="${escaped}"]`);
  cells.forEach((cell) => {
    const content = cell.firstElementChild as HTMLElement | null;
    const raw = content ? naturalWidth(content) : cell.scrollWidth;
    if (raw > 0) widest = Math.max(widest, Math.ceil(raw) + FIT_CELL_PADDING);
  });

  return widest > 0 ? widest : null;
}

export function useColumnLayout(storageKey: string, defs: ColumnDef[]): ColumnLayout {
  const [state, setState] = useState<ColumnState>(() => loadColumnState(storageKey, defs));
  const [previewHidden, setPreviewHidden] = useState<string[] | null>(null);
  const [viewport, setViewport] = useState<TableViewport | null>(null);
  const containerRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => saveColumnState(storageKey, state), [storageKey, state]);
  useEffect(() => setPreviewHidden(null), [state]);

  const attachContainer = useCallback((el: HTMLDivElement | null) => {
    containerRef.current = el;
    if (!el) return;
    const measure = (width?: number) => {
      const style = getComputedStyle(el);
      const px = (name: string) => parseFloat(style.getPropertyValue(name)) || 0;
      const paddingStart = px("padding-inline-start");
      const paddingEnd = px("padding-inline-end");
      const contentWidth = width ?? el.clientWidth - paddingStart - paddingEnd;
      if (contentWidth <= 0) return;
      setViewport({
        width: contentWidth,
        rowInset: px("--dt-row-pad-start") + px("--dt-row-pad-end") + 2 * px("--dt-row-border"),
        gap: px("--dt-gap"),
        paddingStart,
        paddingEnd,
      });
    };
    measure();
    const observer = new ResizeObserver(([entry]) => measure(entry.contentRect.width));
    observer.observe(el);
    return () => {
      observer.disconnect();
      containerRef.current = null;
    };
  }, []);

  const effectiveState = useMemo(
    () => (previewHidden ? { ...state, hidden: previewHidden } : state),
    [state, previewHidden],
  );
  const rendered = useMemo(() => resolveLayout(defs, effectiveState, viewport), [defs, effectiveState, viewport]);

  const preview = useCallback((next: ColumnState | null, hold?: string) => {
    const el = containerRef.current;
    if (!el) return null;
    if (!next) {
      setPreviewHidden(null);
      const baseLayout = resolveLayout(defs, state, viewport);
      for (const [key, value] of Object.entries(baseLayout.variables)) el.style.setProperty(key, value);
      el.toggleAttribute("data-overflows", baseLayout.overflows);
      return null;
    }
    const layout = resolveLayout(defs, next, viewport, hold);
    for (const [key, value] of Object.entries(layout.variables)) el.style.setProperty(key, value);
    el.toggleAttribute("data-overflows", layout.overflows);
    const nextHidden = layout.renderedState.hidden;
    setPreviewHidden((prev) => {
      const current = prev ?? rendered.renderedState.hidden;
      if (current.length === nextHidden.length && current.every((id, idx) => id === nextHidden[idx])) {
        return prev;
      }
      return nextHidden;
    });
    return layout.renderedState;
  }, [defs, rendered, state, viewport]);

  const fitColumn = useCallback((id: string) => {
    const def = defs.find((item) => item.id === id);
    const measured = measureColumn(containerRef.current, id, Boolean(def?.sortKey));
    if (measured) setState((current) => autoFitColumn(defs, current, id, measured));
  }, [defs]);

  const fitAll = useCallback(() => {
    const measured: Record<string, number> = {};
    for (const def of defs) {
      if (!canResize(def)) continue;
      const value = measureColumn(containerRef.current, def.id, Boolean(def.sortKey));
      if (value) measured[def.id] = value;
    }
    setState((current) => autoFitAll(defs, current, measured));
  }, [defs]);

  const reset = useCallback(() => {
    setState(defaultState(defs));
  }, [defs]);

  const isDefault = useMemo(() => isDefaultState(defs, state), [defs, state]);

  return useMemo(() => ({
    defs,
    state,
    ...rendered,
    attachContainer,
    isDefault,
    setState,
    preview,
    reset,
    fitColumn,
    fitAll,
  }), [defs, state, rendered, attachContainer, isDefault, preview, reset, fitColumn, fitAll]);
}
