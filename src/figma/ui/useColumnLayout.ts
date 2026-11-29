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
  dropToWidth,
  fitToWidth,
  gridTemplate,
  isDefaultState,
  loadColumnState,
  minTableWidth,
  saveColumnState,
  visibleColumns,
  type ColumnDef,
  type ColumnState,
} from "../../lib/columnLayout";

export type { ColumnDef, ColumnState } from "../../lib/columnLayout";

/** Extra room so an auto-fitted column doesn't clip its own text. */
const FIT_PADDING = 18;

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
   * row. Pass null to repaint the committed layout.
   */
  preview: (state: ColumnState | null) => void;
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

function resolveLayout(defs: ColumnDef[], preferred: ColumnState, viewport: TableViewport | null) {
  // Gaps are counted before dropping: each dropped column frees one more.
  const room = (count: number) => viewport ? viewport.width - viewport.rowInset - Math.max(0, count - 1) * viewport.gap : Infinity;
  const kept = dropToWidth(defs, preferred, room(visibleColumns(defs, preferred).length));
  const columns = visibleColumns(defs, kept);
  const gaps = Math.max(0, columns.length - 1);
  const available = room(columns.length);
  const renderedState = fitToWidth(defs, kept, available);
  const tracksWidth = minTableWidth(defs, renderedState);
  const pin = columns.find((def) => def.pinEnd);
  return {
    columns,
    renderedState,
    overflows: tracksWidth > available,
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
 * Measures the widest rendered cell of a column. Cells opt in with
 * `data-col="<id>"`, which every row does, including package parts.
 */
function measureColumn(container: HTMLElement | null, id: string): number | null {
  if (!container) return null;
  const cells = container.querySelectorAll<HTMLElement>(`[data-col="${CSS.escape(id)}"]`);
  let widest = 0;
  cells.forEach((cell) => {
    const content = cell.firstElementChild as HTMLElement | null;
    widest = Math.max(widest, (content ?? cell).scrollWidth);
  });
  return widest > 0 ? widest + FIT_PADDING : null;
}

export function useColumnLayout(storageKey: string, defs: ColumnDef[]): ColumnLayout {
  const [state, setState] = useState<ColumnState>(() => loadColumnState(storageKey, defs));
  const [viewport, setViewport] = useState<TableViewport | null>(null);
  const containerRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => saveColumnState(storageKey, state), [storageKey, state]);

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

  const rendered = useMemo(() => resolveLayout(defs, state, viewport), [defs, state, viewport]);

  const preview = useCallback((next: ColumnState | null) => {
    const el = containerRef.current;
    if (!el) return;
    const layout = next ? resolveLayout(defs, next, viewport) : rendered;
    for (const [key, value] of Object.entries(layout.variables)) el.style.setProperty(key, value);
    el.toggleAttribute("data-overflows", layout.overflows);
  }, [defs, rendered, viewport]);

  const fitColumn = useCallback((id: string) => {
    const measured = measureColumn(containerRef.current, id);
    if (measured) setState((current) => autoFitColumn(defs, current, id, measured));
  }, [defs]);

  const fitAll = useCallback(() => {
    const measured: Record<string, number> = {};
    for (const def of defs) {
      if (!canResize(def)) continue;
      const value = measureColumn(containerRef.current, def.id);
      if (value) measured[def.id] = value;
    }
    setState((current) => autoFitAll(defs, current, measured));
  }, [defs]);

  const reset = useCallback(() => {
    setState(defaultState(defs));
  }, [defs]);

  return {
    defs,
    state,
    ...rendered,
    attachContainer,
    isDefault: useMemo(() => isDefaultState(defs, state), [defs, state]),
    setState,
    preview,
    reset,
    fitColumn,
    fitAll,
  };
}
