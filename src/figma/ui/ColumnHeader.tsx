// Column header shared by every table: resize (pointer or keyboard), reorder,
// hide, sort and auto-fit.
//
// The drag follows TanStack Table's columnResizingFeature (MIT), cloned for
// reference in clone_reference/tanstack-table: the size at pointer-down is
// captured once and every move applies the total delta to it. Moves are
// painted through `layout.preview` (a CSS variable write, no React render) and
// committed to state once, on release.
import React, { useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import {
  canHide,
  canReorder,
  canResize,
  columnSize,
  isFlexing,
  moveColumn,
  setColumnSize,
  toggleColumn,
  DEFAULT_MAX_SIZE,
  DEFAULT_MIN_SIZE,
  type ColumnDef,
} from "../../lib/columnLayout";
import { ActionMenu, isMenuKey, menuAnchor, type MenuEntry } from "./ActionMenu";
import type { ColumnLayout } from "./useColumnLayout";

export type { ColumnDef } from "../../lib/columnLayout";
export type { ColumnLayout } from "./useColumnLayout";
export { useColumnLayout } from "./useColumnLayout";
export { ColumnCells, TableScroll } from "./DataTable";

/** Keyboard resize steps, in px. */
const KEY_STEP = 8;
const KEY_STEP_LARGE = 32;
/** Minimum horizontal drag distance (px) before a header click becomes a column reorder. */
const REORDER_THRESHOLD = 5;

function SortChevron({ dir }: { dir: "asc" | "desc" }) {
  return (
    <span className={`dl-col-sort${dir === "desc" ? " desc" : ""}`} aria-hidden="true">
      <svg width="9" height="6" viewBox="0 0 9 6" fill="none">
        <path
          d="M1.25 4.75L4.5 1.5L7.75 4.75"
          stroke="currentColor"
          strokeWidth="1.25"
          strokeLinecap="round"
          strokeLinejoin="round"
        />
      </svg>
    </span>
  );
}

interface ReorderDrag {
  id: string;
  title: string;
  width: number;
  left: number;
  fromIndex: number;
  toIndex: number;
  settling: boolean;
}

export function ColumnHeader({
  layout,
  className = "",
  style,
  sortKey,
  sortDir,
  onSort,
  leading,
  dataTour,
}: {
  layout: ColumnLayout;
  className?: string;
  style?: React.CSSProperties;
  sortKey?: string | null;
  sortDir?: "asc" | "desc";
  onSort?: (key: string) => void;
  /** Content for a locked leading column's header cell, e.g. a select-all checkbox. */
  leading?: Partial<Record<string, React.ReactNode>>;
  /** Optional `data-tour` spotlight anchor attribute. */
  dataTour?: string;
}) {
  const { t } = useTranslation();
  const colTitle = (def: ColumnDef) =>
    def.titleKey ? t(def.titleKey as never, { defaultValue: def.title }) : def.title;
  const { defs, state, renderedState, columns, setState, preview, reset, fitColumn, fitAll } = layout;
  const [menu, setMenu] = useState<{ x: number; y: number; colId?: string } | null>(null);
  const [resizingId, setResizingId] = useState<string | null>(null);
  const [reorderDrag, setReorderDrag] = useState<ReorderDrag | null>(null);
  const suppressClickRef = useRef(false);
  const headerRef = useRef<HTMLDivElement | null>(null);

  const startResize = (event: React.PointerEvent, def: ColumnDef) => {
    if (!canResize(def) || event.button !== 0) return;
    event.preventDefault();
    event.stopPropagation();
    const cell = (event.currentTarget as HTMLElement).closest("[data-header-cell]") as HTMLElement | null;
    const startX = event.clientX;
    // The shell can be zoomed, so pointer pixels and layout pixels differ.
    const rendered = cell?.getBoundingClientRect().width ?? 0;
    const startSize = cell?.offsetWidth || rendered || columnSize(def, renderedState);
    const scale = rendered > 0 && startSize > 0 ? rendered / startSize : 1;

    // Start from the layout on screen, which may be fitted to the window, so
    // nothing jumps when the drag begins. Freeze any currently-flexing column
    // at its rendered pixel width so dragging a divider to its right moves 1:1
    // with the cursor instead of shrinking the flex column behind your back
    // (Windows File Explorer model).
    let base = renderedState;
    for (const col of columns) {
      if (col.id !== def.id && isFlexing(col, base)) {
        const flexEl = headerRef.current?.querySelector<HTMLElement>(
          `[data-header-cell="${CSS.escape(col.id)}"]`
        );
        const flexWidth = flexEl?.offsetWidth;
        if (flexWidth && flexWidth > 0) {
          base = setColumnSize(defs, base, col.id, flexWidth);
        }
      }
    }

    let latest = base;
    let frame: number | null = null;
    let latestX = startX;

    const paint = () => {
      frame = null;
      const next = latestX === startX ? base : setColumnSize(defs, base, def.id, startSize + (latestX - startX) / scale);
      latest = preview(next, def.id) ?? next;
    };
    const onMove = (move: PointerEvent) => {
      latestX = move.clientX;
      if (frame === null) frame = requestAnimationFrame(paint);
    };
    const onUp = () => {
      if (frame !== null) cancelAnimationFrame(frame);
      paint();
      // Keep the widths as painted, so nothing moves on release. Columns the
      // fit only dropped for space are not saved as hidden.
      setState({ ...latest, hidden: state.hidden });
      setResizingId(null);
      window.removeEventListener("pointermove", onMove);
      window.removeEventListener("pointerup", onUp);
      window.removeEventListener("pointercancel", onUp);
      document.body.classList.remove("col-resizing");
    };

    setResizingId(def.id);
    document.body.classList.add("col-resizing");
    window.addEventListener("pointermove", onMove);
    window.addEventListener("pointerup", onUp);
    window.addEventListener("pointercancel", onUp);
  };

  const resizeByKey = (event: React.KeyboardEvent, def: ColumnDef) => {
    const step = event.shiftKey ? KEY_STEP_LARGE : KEY_STEP;
    const current = event.currentTarget.parentElement?.offsetWidth || columnSize(def, renderedState);
    const target =
      event.key === "ArrowLeft" ? current - step
      : event.key === "ArrowRight" ? current + step
      : event.key === "Home" ? def.minSize ?? DEFAULT_MIN_SIZE
      : event.key === "End" ? def.maxSize ?? DEFAULT_MAX_SIZE
      : null;
    if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      fitColumn(def.id);
      return;
    }
    if (target === null) return;
    event.preventDefault();
    setState((s) => setColumnSize(defs, s, def.id, target));
  };

  const startReorder = (event: React.PointerEvent, def: ColumnDef) => {
    if (!canReorder(def) || event.button !== 0 || reorderDrag) return;
    if ((event.target as HTMLElement).closest(".dl-col-grip")) return;
    const header = headerRef.current;
    const cell = event.currentTarget as HTMLElement;
    if (!header) return;

    const startX = event.clientX;
    const headerRect = header.getBoundingClientRect();
    const cellRect = cell.getBoundingClientRect();
    const grabOffset = startX - cellRect.left;
    const scale = cell.offsetWidth > 0 ? cellRect.width / cell.offsetWidth : 1;
    const dragWidth = cell.offsetWidth;

    // Pre-capture reorderable cell bounds for live sliding and exact settle targets.
    const targets = columns
      .filter((col) => canReorder(col))
      .map((col) => {
        const el = header.querySelector<HTMLElement>(`[data-header-cell="${CSS.escape(col.id)}"]`);
        const rect = el?.getBoundingClientRect();
        if (!rect || !el) return null;
        return {
          id: col.id,
          mid: rect.left + rect.width / 2,
          localLeft: (rect.left - headerRect.left) / scale,
          localRight: (rect.right - headerRect.left) / scale,
        };
      })
      .filter((item): item is { id: string; mid: number; localLeft: number; localRight: number } => Boolean(item));

    const fromIndex = targets.findIndex((t) => t.id === def.id);
    if (fromIndex === -1) return;

    let dragging = false;
    let currentTo = fromIndex;
    let settleTimer: number | null = null;

    const detachListeners = () => {
      window.removeEventListener("pointermove", onMove);
      window.removeEventListener("pointerup", onUp);
      window.removeEventListener("pointercancel", onCancel);
      window.removeEventListener("keydown", onKey);
      document.body.classList.remove("col-reordering");
    };

    const onMove = (move: PointerEvent) => {
      if (!dragging) {
        if (Math.abs(move.clientX - startX) < REORDER_THRESHOLD) return;
        dragging = true;
        suppressClickRef.current = true;
        document.body.classList.add("col-reordering");
      }

      const minLeft = targets[0].localLeft;
      const maxLeft = Math.max(minLeft, targets[targets.length - 1].localRight - dragWidth);
      const rawLeft = (move.clientX - grabOffset - headerRect.left) / scale;
      const clampedLeft = Math.max(minLeft, Math.min(maxLeft, rawLeft));

      let toIndex = fromIndex;
      if (move.clientX < targets[fromIndex].mid) {
        for (let i = 0; i < fromIndex; i++) {
          if (move.clientX < targets[i].mid) {
            toIndex = i;
            break;
          }
        }
      } else {
        for (let i = targets.length - 1; i > fromIndex; i--) {
          if (move.clientX > targets[i].mid) {
            toIndex = i;
            break;
          }
        }
      }
      currentTo = toIndex;
      setReorderDrag({
        id: def.id,
        title: def.title,
        width: dragWidth,
        left: clampedLeft,
        fromIndex,
        toIndex,
        settling: false,
      });
    };

    const onUp = () => {
      detachListeners();
      if (!dragging) return;

      const targetLeft =
        currentTo < fromIndex ? targets[currentTo].localLeft
        : currentTo > fromIndex ? targets[currentTo].localRight - dragWidth
        : targets[fromIndex].localLeft;

      // Glide the floating header smoothly into its open slot, then commit.
      setReorderDrag({
        id: def.id,
        title: def.title,
        width: dragWidth,
        left: targetLeft,
        fromIndex,
        toIndex: currentTo,
        settling: true,
      });

      const beforeId =
        currentTo < fromIndex ? targets[currentTo].id
        : currentTo > fromIndex ? targets[currentTo + 1]?.id ?? null
        : undefined;

      settleTimer = window.setTimeout(() => {
        if (beforeId !== undefined) {
          setState((current) => moveColumn(defs, current, def.id, beforeId));
        }
        setReorderDrag(null);
        suppressClickRef.current = false;
      }, 150);
    };

    const onCancel = () => {
      if (settleTimer !== null) window.clearTimeout(settleTimer);
      detachListeners();
      setReorderDrag(null);
      suppressClickRef.current = false;
    };

    const onKey = (keyEvent: KeyboardEvent) => {
      if (keyEvent.key === "Escape") onCancel();
    };

    window.addEventListener("pointermove", onMove);
    window.addEventListener("pointerup", onUp);
    window.addEventListener("pointercancel", onCancel);
    window.addEventListener("keydown", onKey);
  };

  const openMenuAt = (x: number, y: number, colId?: string) => setMenu({ x, y, colId });

  const reorderableIds = columns.filter((def) => canReorder(def)).map((def) => def.id);
  const menuCol = menu?.colId ? defs.find((def) => def.id === menu.colId && canResize(def) && def.title) : undefined;
  const menuItems: MenuEntry[] = [
    ...(menuCol ? [{ label: t("shellExt.sizeColumnToFit", { column: colTitle(menuCol) }), onSelect: () => fitColumn(menuCol.id) }] : []),
    { label: t("shellExt.sizeAllColumnsToFit"), onSelect: fitAll },
    { label: t("shellExt.resetColumns"), onSelect: reset, disabled: layout.isDefault },
    "-",
    { heading: t("shellExt.columns") },
    ...defs.filter((def) => canHide(def) && def.title).map((def) => ({
      label: colTitle(def),
      checked: !state.hidden.includes(def.id),
      keepOpen: true,
      onSelect: () => setState((current) => toggleColumn(defs, current, def.id)),
    })),
  ];

  return (
    <>
      <div
        ref={headerRef}
        className={`dl-col-header ${className}`}
        style={style}
        data-tour={dataTour}
        // Header clicks must not reach the list's "click empty space to clear selection".
        onClick={(event) => event.stopPropagation()}
        onContextMenu={(event) => {
          event.preventDefault();
          const cell = (event.target as HTMLElement).closest<HTMLElement>("[data-header-cell]");
          openMenuAt(event.clientX, event.clientY, cell?.dataset.headerCell);
        }}
        onKeyDown={(event) => {
          if (isMenuKey(event) && headerRef.current) {
            event.preventDefault();
            const at = menuAnchor(headerRef.current);
            openMenuAt(at.x, at.y);
          }
        }}
        role="row"
      >
        {columns.map((def) => {
          const sortable = Boolean(def.sortKey && onSort);
          const active = sortable && sortKey === def.sortKey;
          const resizable = canResize(def);
          const reorderable = canReorder(def);
          const size = columnSize(def, renderedState);
          const isDragged = reorderDrag?.id === def.id;
          let shiftX = 0;
          if (reorderDrag && reorderable && !isDragged) {
            const idx = reorderableIds.indexOf(def.id);
            if (reorderDrag.toIndex < reorderDrag.fromIndex && idx >= reorderDrag.toIndex && idx < reorderDrag.fromIndex) {
              shiftX = reorderDrag.width;
            } else if (reorderDrag.toIndex > reorderDrag.fromIndex && idx > reorderDrag.fromIndex && idx <= reorderDrag.toIndex) {
              shiftX = -reorderDrag.width;
            }
          }
          return (
            <div
              key={def.id}
              data-header-cell={def.id}
              data-align={def.align}
              data-pin-end={def.pinEnd || undefined}
              data-interactive={(!def.locked && (sortable || resizable || reorderable)) || undefined}
              data-sorted={active || undefined}
              className={`dl-col-head${isDragged ? " dragging" : ""}${reorderDrag ? " reordering" : ""}${resizingId === def.id ? " resizing" : ""}`}
              style={reorderDrag && reorderable && !isDragged ? { transform: `translate3d(${shiftX}px, 0, 0)` } : undefined}
              onPointerDown={(event) => startReorder(event, def)}
              title={def.description || colTitle(def) || undefined}
              role="columnheader"
              aria-label={colTitle(def) || def.description}
              aria-sort={active ? (sortDir === "asc" ? "ascending" : "descending") : sortable ? "none" : undefined}
            >
              {active && <SortChevron dir={sortDir === "asc" ? "asc" : "desc"} />}
              {leading?.[def.id] ?? (sortable ? (
                <button
                  type="button"
                  className="dl-col-head-label sortable"
                  onClick={() => {
                    if (suppressClickRef.current) return;
                    onSort?.(def.sortKey!);
                  }}
                  title={colTitle(def)}
                >
                  <span className="dl-col-head-text">{colTitle(def)}</span>
                </button>
              ) : (
                <span className="dl-col-head-label">
                  <span className="dl-col-head-text">{colTitle(def)}</span>
                </span>
              ))}
              {resizable && (
                <span
                  className="dl-col-grip"
                  tabIndex={0}
                  onClick={(event) => event.stopPropagation()}
                  onPointerDown={(event) => startResize(event, def)}
                  onDoubleClick={(event) => {
                    event.stopPropagation();
                    fitColumn(def.id);
                  }}
                  onKeyDown={(event) => resizeByKey(event, def)}
                  title={t("shellExt.dragToResizeColumn", { column: colTitle(def) })}
                  role="separator"
                  aria-orientation="vertical"
                  aria-label={t("shellExt.resizeColumn", { column: colTitle(def) })}
                  aria-valuenow={size}
                  aria-valuemin={def.minSize ?? DEFAULT_MIN_SIZE}
                  aria-valuemax={def.maxSize ?? DEFAULT_MAX_SIZE}
                />
              )}
            </div>
          );
        })}
        {reorderDrag && (
          <div
            className={`dl-col-drag-ghost${reorderDrag.settling ? " settling" : ""}`}
            style={{ width: `${reorderDrag.width}px`, transform: `translate3d(${reorderDrag.left}px, 0, 0)` }}
            aria-hidden="true"
          >
            <span className="dl-col-head-text">{reorderDrag.title}</span>
          </div>
        )}
      </div>

      {menu && (
        <ActionMenu
          x={menu.x}
          y={menu.y}
          label={t("shellExt.columns")}
          className="column-menu"
          onClose={() => setMenu(null)}
          items={menuItems}
        />
      )}
    </>
  );
}
