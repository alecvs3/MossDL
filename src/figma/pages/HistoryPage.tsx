import React, { useEffect, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { HostCell } from "../ui/DownloadCells";
import type { HistoryItem, HistoryStatus } from "../types";
import { fmtBytes } from "../types";
import { selectRange, toggleSelection } from "../../lib/rangeSelection";
import { computePackageSelection } from "../../lib/downloadSelection";
import { openDownloadFolder, openDownloadedFile, revealDownloadedFile } from "../fileActions";
import { Icon, ic } from "../icons";
import { StatusBadge } from "../ui/StatusBadge";
import { KindTile } from "../ui/KindTile";
import { partitionMultiPartItems, type MultiPartPackage } from "../../lib/multipart";
import { getTaskActivityCounts, getTaskTimeline, type TaskActivityCounts, type TaskTimeline } from "../../api";
import { ColumnCells, ColumnHeader, TableScroll, useColumnLayout, type ColumnLayout } from "../ui/ColumnHeader";
import { HISTORY_COLUMNS, HISTORY_COLUMNS_KEY } from "../ui/downloadColumns";
import { InspectButton, TaskTimelineView, fmtDuration, fmtWhen } from "../components/activity";

const STATUS_ACCENT: Record<HistoryStatus, string> = {
  completed: "var(--success)",
  failed: "var(--danger)",
  cancelled: "rgba(148,163,184,0.7)",
};

const FILTERS: Array<"all" | HistoryStatus> = ["all", "completed", "failed", "cancelled"];

type RowProps = {
  item: HistoryItem;
  selected: boolean;
  expanded: boolean;
  counts?: TaskActivityCounts[string];
  onToggle: () => void;
  onSelect: (event: React.MouseEvent) => void;
  onRetry?: (item: HistoryItem) => void;
  nested?: boolean;
  columns: ColumnLayout;
};

function ActivityChips({ counts }: { counts?: TaskActivityCounts[string] }) {
  const { t } = useTranslation();
  if (!counts || (!counts.captchas && !counts.hops)) {
    return <span style={{ fontSize: "9.5px", color: "var(--ink-20)" }}>â€”</span>;
  }
  return (
    <span className="flex items-center gap-1" style={{ fontVariantNumeric: "tabular-nums" }}>
      {counts.captchas > 0 && (
        <span
          className="inline-flex items-center gap-0.5 px-1.5 rounded"
          style={{
            fontSize: "9.5px",
            background: counts.captchas_failed ? "rgba(251,191,36,0.14)" : "rgba(52,211,153,0.12)",
            color: counts.captchas_failed ? "var(--warning)" : "var(--success)",
          }}
          title={`${t("exploreExt.historyCaptchaCount", { count: counts.captchas })}${counts.captchas_failed ? t("exploreExt.historyCaptchaFailedSuffix", { count: counts.captchas_failed }) : ""}`}
        >
          <Icon d={ic.captchas} size={9} />
          {counts.captchas}
        </span>
      )}
      {counts.hops > 0 && (
        <span
          className="inline-flex items-center gap-0.5 px-1.5 rounded"
          style={{ fontSize: "9.5px", background: "rgba(96,165,250,0.12)", color: "var(--accent-light)" }}
          title={t("exploreExt.historyShortlinkStepCount", { count: counts.hops })}
        >
          <Icon d={ic.link} size={9} />
          {counts.hops}
        </span>
      )}
    </span>
  );
}

function TimelinePanel({ taskId, url }: { taskId: string; url: string }) {
  const { t } = useTranslation();
  const [timeline, setTimeline] = useState<TaskTimeline | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    let cancelled = false;
    getTaskTimeline(taskId)
      .then((result) => { if (!cancelled) setTimeline(result); })
      .catch((err) => { if (!cancelled) setError(err instanceof Error ? err.message : String(err)); });
    return () => { cancelled = true; };
  }, [taskId]);
  return (
    <div
      className="mx-2 mb-2 mt-0.5 px-3 py-3 rounded-lg"
      style={{ background: "var(--surface-04)", border: "1px solid var(--line-05)" }}
      onClick={(event) => event.stopPropagation()}
    >
      <div className="flex items-center gap-2 mb-2">
        <span className="truncate flex-1" style={{ fontSize: "10px", color: "var(--ink-45)", fontFamily: "var(--font-mono)" }} title={url}>
          {url}
        </span>
        <InspectButton url={/^https?:\/\//.test(url) ? url : null} label={t("exploreExt.historyOpenSourcePage")} />
      </div>
      {error ? (
        <p style={{ fontSize: "11px", color: "var(--danger)" }}>{t("exploreExt.historyLoadError", { error })}</p>
      ) : timeline ? (
        <TaskTimelineView timeline={timeline} />
      ) : (
        <p style={{ fontSize: "11px", color: "var(--ink-35)" }}>{t("exploreExt.historyLoading")}</p>
      )}
    </div>
  );
}

function HistoryRow({ item, selected, expanded, counts, onToggle, onSelect, onRetry, nested = false, columns }: RowProps) {
  const { t } = useTranslation();
  return (
    <div
      className={`hist-card${selected ? " selected" : ""}${expanded ? " expanded" : ""}${nested ? " nested" : ""}`}
      style={{ "--hist-accent": STATUS_ACCENT[item.status] } as React.CSSProperties}
    >
      <div
        className="dt-row py-1.5 cursor-pointer group"
        role="row"
        aria-selected={selected}
        aria-expanded={expanded}
        onClick={(event) => {
          event.stopPropagation();
          onSelect(event);
        }}
        onDoubleClick={(event) => {
          event.stopPropagation();
          if (item.status === "completed" && item.savedTo) {
            void openDownloadedFile({ ...item, destination: item.savedTo });
          } else {
            onToggle();
          }
        }}
      >
        <ColumnCells
          layout={columns}
          cells={{
            expand: (
              <button
                type="button"
                aria-expanded={expanded}
                aria-label={expanded ? t("exploreExt.historyHideDetailsAria") : t("exploreExt.historyShowDetailsAria")}
                title={expanded ? t("exploreExt.historyHideDetailsTitle") : t("exploreExt.historyShowDetailsTitle")}
                onClick={(event) => {
                  event.stopPropagation();
                  onToggle();
                }}
                className="flex items-center justify-center rounded hover:bg-[var(--surface-08)]"
                style={{ width: 22, height: 22, color: expanded ? "var(--warning)" : "var(--ink-45)" }}
              >
                <Icon d={expanded ? ic.chevronDown : ic.chevronRight} size={13} />
              </button>
            ),
            name: (
              <div className="flex items-center gap-2 min-w-0" style={{ paddingLeft: nested ? 16 : 0 }}>
                <KindTile category={item.category} size={20} />
                <div className="min-w-0">
                  <p className="truncate" style={{ fontSize: "11.5px", fontWeight: 500, color: "var(--ink-85)", lineHeight: 1.25 }} title={item.name}>
                    {item.name}
                  </p>
                  <p
                    className="truncate"
                    style={{ fontSize: "10px", color: item.status === "failed" && item.error ? "var(--danger)" : "var(--ink-45)", marginTop: "1px" }}
                    title={item.error || item.savedTo}
                  >
                    {item.status === "failed" && item.error ? item.error : item.savedTo}
                  </p>
                </div>
              </div>
            ),
            activity: <ActivityChips counts={counts} />,
            size: (
              <span style={{ fontSize: "9.5px", color: "var(--ink-45)", fontFamily: "var(--font-mono)", whiteSpace: "nowrap" }}>
                {fmtBytes(item.size)}
              </span>
            ),
            took: (
              <span style={{ fontSize: "9.5px", color: "var(--ink-40)", fontFamily: "var(--font-mono)", whiteSpace: "nowrap" }}>
                {fmtDuration(item.durationSeconds)}
              </span>
            ),
            status: <StatusBadge status={item.status} />,
            host: <HostCell url={item.url} />,
            folder: (
              <span className="truncate" style={{ fontSize: "9.5px", color: "var(--ink-35)" }} title={item.savedTo}>
                {item.savedTo}
              </span>
            ),
            finished: (
              <span
                className="truncate"
                style={{ fontSize: "9.5px", color: "var(--ink-35)" }}
                title={item.finishedAt ? new Date(item.finishedAt * 1000).toLocaleString() : ""}
              >
                {fmtWhen(item.finishedAt)}
              </span>
            ),
            actions: item.status === "failed" && onRetry ? (
              <button
                type="button"
                className="history-action"
                style={{ padding: "1px 6px", fontSize: "9.5px" }}
                onClick={(event) => {
                  event.stopPropagation();
                  onRetry(item);
                }}
              >
                {t("exploreExt.historyRetry")}
              </button>
            ) : item.status === "completed" && item.savedTo ? (
              <div className="flex items-center gap-1 justify-end opacity-0 group-hover:opacity-100 focus-within:opacity-100 transition-opacity">
                {!item.extractedDirectory && (<button
                  type="button"
                  className="w-5 h-5 rounded flex items-center justify-center row-action-btn row-action-btn-primary"
                  title={t("exploreExt.historyOpenFile")}
                  aria-label={t("exploreExt.historyOpenFileAria", { name: item.name })}
                  onClick={(event) => {
                    event.stopPropagation();
                    void openDownloadedFile({ ...item, destination: item.savedTo });
                  }}
                >
                  <Icon d={ic.externalLink} size={9} />
                </button>)}
                <button
                  type="button"
                  className="w-5 h-5 rounded flex items-center justify-center row-action-btn"
                  title={item.extractedDirectory ? "Open extracted folder" : t("exploreExt.historyShowInFolder")}
                  aria-label={t("exploreExt.historyShowInFolderAria", { name: item.name })}
                  onClick={(event) => {
                    event.stopPropagation();
                    void revealDownloadedFile({ ...item, destination: item.savedTo });
                  }}
                >
                  <Icon d={ic.folder} size={9} />
                </button>
              </div>
            ) : null,
          }}
        />
      </div>
      {expanded && <TimelinePanel taskId={item.id} url={item.url} />}
    </div>
  );
}

function PackageGroup({ pkg, children, statusSummary, columns, selectedIds, onSelectPackage }: {
  pkg: MultiPartPackage<HistoryItem>;
  children: React.ReactNode;
  statusSummary: string;
  columns: ColumnLayout;
  selectedIds: string[];
  onSelectPackage: (event: React.MouseEvent, items: HistoryItem[]) => void;
}) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const failed = pkg.items.some((item) => item.status === "failed");
  const totalSize = pkg.items.reduce((sum, item) => sum + (item.size || 0), 0);
  const allSelected = pkg.items.length > 0 && pkg.items.every((item) => selectedIds.includes(item.id));
  const folderItem = pkg.items.find(item => item.extractedDirectory) ?? pkg.items.find(item => item.savedTo);
  return (
    <div className={`hist-card package${allSelected ? " selected" : ""}${open ? " expanded" : ""}`} style={{ "--hist-accent": failed ? "var(--danger)" : "var(--success)" } as React.CSSProperties}>
      <div
        role="row"
        aria-selected={allSelected}
        aria-expanded={open}
        onClick={(event) => {
          event.stopPropagation();
          onSelectPackage(event, pkg.items);
        }}
        onDoubleClick={(event) => {
          event.stopPropagation();
          setOpen((value) => !value);
        }}
        className="dt-row w-full py-1.5 text-left rounded-lg cursor-pointer group"
      >
        <ColumnCells
          layout={columns}
          cells={{
            expand: (
              <button
                type="button"
                aria-expanded={open}
                aria-label={open ? t("exploreExt.historyCollapsePackageAria", { name: pkg.name }) : t("exploreExt.historyExpandPackageAria", { name: pkg.name })}
                title={open ? t("exploreExt.historyCollapseParts") : t("exploreExt.historyExpandParts")}
                onClick={(event) => {
                  event.stopPropagation();
                  setOpen((value) => !value);
                }}
                onDoubleClick={(event) => event.stopPropagation()}
                className="flex items-center justify-center rounded hover:bg-[var(--surface-08)]"
                style={{ width: 22, height: 22, color: "var(--ink-45)" }}
              >
                <Icon d={open ? ic.chevronDown : ic.chevronRight} size={12} />
              </button>
            ),
            name: (() => {
              const isCol = pkg.kind === "collection";
              const iconCategory = !isCol
                ? "archives"
                : pkg.subtype === "album"
                ? "music"
                : pkg.subtype === "series" || pkg.subtype === "playlist"
                ? "videos"
                : pkg.subtype === "gallery"
                ? "pictures"
                : pkg.items.find((i) => i.category && i.category !== "other")?.category || "other";
              const badge = isCol
                ? pkg.subtype === "album"
                  ? t("shellExt.tracksCountBadge", { count: pkg.items.length, defaultValue: "{{count}} Tracks" })
                  : pkg.subtype === "series"
                  ? t("shellExt.episodesCountBadge", { count: pkg.items.length, defaultValue: "{{count}} Episodes" })
                  : t("shellExt.itemsCountBadge", { count: pkg.items.length, defaultValue: "{{count}} Items" })
                : t("exploreExt.historyPartsBadge", { count: pkg.items.length });
              return (
                <span className="flex items-center gap-2 min-w-0">
                  <KindTile category={iconCategory} size={20} />
                  <span className="px-1.5 rounded shrink-0" style={{ fontSize: "9px", fontWeight: 700, background: "rgba(192,132,252,0.15)", color: "#d8b4fe" }}>
                    {badge}
                  </span>
                  <span className="truncate" style={{ fontSize: "12px", fontWeight: 600, color: "var(--ink-85)", lineHeight: 1.25 }} title={pkg.name}>
                    {pkg.name}
                  </span>
                </span>
              );
            })(),
            activity: <span className="whitespace-nowrap truncate" style={{ fontSize: "9.5px", color: "var(--ink-45)", fontVariantNumeric: "tabular-nums" }}>{statusSummary}</span>,
            size: (
              <span className="whitespace-nowrap truncate" style={{ fontSize: "9.5px", color: "var(--ink-45)", fontFamily: "var(--font-mono)", fontVariantNumeric: "tabular-nums" }}>{fmtBytes(totalSize)}</span>
            ),
            actions: folderItem?.savedTo ? (
              <div className="flex items-center gap-1 justify-end opacity-0 group-hover:opacity-100 focus-within:opacity-100 transition-opacity">
                <button
                  type="button"
                  className="w-5 h-5 rounded flex items-center justify-center row-action-btn row-action-btn-primary"
                  title={t("exploreExt.historyOpenPackageFolder")}
                  aria-label={t("exploreExt.historyOpenPackageFolderAria", { name: pkg.name })}
                  onClick={(event) => {
                    event.stopPropagation();
                    void openDownloadFolder({ ...folderItem, destination: folderItem.savedTo });
                  }}
                >
                  <Icon d={ic.folder} size={9} />
                </button>
              </div>
            ) : null,
          }}
        />
      </div>
      {open && <div className="pb-1">{children}</div>}
    </div>
  );
}

export function HistoryPage({
  items = [],
  selectedIds = [],
  onSelectionChange,
  onRemove,
  onRetry,
  onBulkAction,
  onClear,
  packageSubfolder = true,
}: {
  items?: HistoryItem[];
  selectedIds?: string[];
  onSelectionChange?: (ids: string[]) => void;
  onRemove?: (id: string | string[]) => void;
  onRetry?: (item: HistoryItem) => void;
  onBulkAction?: (action: "pause" | "resume" | "stop" | "restart", ids: string[]) => void;
  onClear?: () => void;
  packageSubfolder?: boolean;
}) {
  const [filter, setFilter] = useState<"all" | HistoryStatus>("all");
  const [search, setSearch] = useState("");
  const [selectionAnchor, setSelectionAnchor] = useState<string | null>(null);
  const [expandedIds, setExpandedIds] = useState<string[]>([]);
  const [counts, setCounts] = useState<TaskActivityCounts>({});
  const columns = useColumnLayout(HISTORY_COLUMNS_KEY, HISTORY_COLUMNS);

  const sorted = useMemo(
    () => [...items].sort((a, b) => (b.finishedAt || 0) - (a.finishedAt || 0)),
    [items]
  );
  const filtered = useMemo(() => {
    const query = search.trim().toLowerCase();
    return sorted.filter((h) => (filter === "all" || h.status === filter) && (!query || h.name.toLowerCase().includes(query)));
  }, [sorted, filter, search]);
  const { packages, standalone } = useMemo(
    () => partitionMultiPartItems(filtered, undefined, { groupRelatedFiles: packageSubfolder }),
    [filtered, packageSubfolder]
  );

  const idsKey = items.map((item) => item.id).join(",");
  useEffect(() => {
    if (!idsKey) {
      setCounts({});
      return;
    }
    let cancelled = false;
    getTaskActivityCounts(idsKey.split(","))
      .then((result) => { if (!cancelled) setCounts(result); })
      .catch(() => {});
    return () => { cancelled = true; };
  }, [idsKey]);

  const totals = useMemo(() => ({
    all: items.length,
    completed: items.filter((item) => item.status === "completed").length,
    failed: items.filter((item) => item.status === "failed").length,
    cancelled: items.filter((item) => item.status === "cancelled").length,
    bytes: items.filter((item) => item.status === "completed").reduce((sum, item) => sum + (item.size || 0), 0),
  }), [items]);

  const visibleOrder = useMemo(
    () => [...packages.flatMap((p) => p.items.map((i) => i.id)), ...standalone.map((i) => i.id)],
    [packages, standalone]
  );
  const selectRow = (event: React.MouseEvent, id: string) => {
    if (event.shiftKey && selectionAnchor) onSelectionChange?.(selectRange(visibleOrder, selectionAnchor, id));
    else if (event.ctrlKey || event.metaKey) onSelectionChange?.(toggleSelection(selectedIds, id));
    else onSelectionChange?.([id]);
    setSelectionAnchor(id);
  };
  const selectPackageRow = (event: React.MouseEvent, pkgItems: HistoryItem[]) => {
    const next = computePackageSelection({
      packageTaskIds: pkgItems.map((i) => i.id),
      selectedIds,
      visualTaskOrder: visibleOrder,
      anchorId: selectionAnchor,
      ctrlOrMeta: event.ctrlKey || event.metaKey,
      shift: event.shiftKey,
    });
    onSelectionChange?.(next.selectedIds);
    setSelectionAnchor(next.anchorId);
  };
  const clearSelection = () => {
    onSelectionChange?.([]);
    setSelectionAnchor(null);
  };
  const toggleExpanded = (id: string) =>
    setExpandedIds((ids) => (ids.includes(id) ? ids.filter((value) => value !== id) : [...ids, id]));

  const renderRow = (item: HistoryItem, nested = false) => (
    <HistoryRow
      key={item.id}
      item={item}
      nested={nested}
      selected={selectedIds.includes(item.id)}
      expanded={expandedIds.includes(item.id)}
      counts={counts[item.id]}
      onToggle={() => toggleExpanded(item.id)}
      onSelect={(event) => selectRow(event, item.id)}
      onRetry={onRetry}
      columns={columns}
    />
  );

  const { t } = useTranslation();
  const filterColor: Record<"all" | HistoryStatus, string> = {
    all: "var(--accent-light)",
    completed: STATUS_ACCENT.completed,
    failed: STATUS_ACCENT.failed,
    cancelled: "#94a3b8",
  };

  return (
    <div className="relative flex flex-col h-full min-h-0">
      <div
        className="flex items-center gap-3 pl-5 pr-4 py-2.5 shrink-0"
        style={{ borderBottom: "1px solid var(--line-07)" }}
      >
        <div className="flex items-center gap-2.5">
          <h1 style={{ fontSize: "12.5px", fontWeight: 700, color: "var(--ink-90)" }}>{t("history.title")}</h1>
          <div className="flex items-center gap-1">
            {FILTERS.map((f) => (
              <button
                key={f}
                onClick={() => setFilter(f)}
                className="px-2 py-0.5 rounded-md transition-all flex items-center gap-1 cursor-pointer"
                style={{
                  fontSize: "10.5px",
                  fontWeight: 600,
                  background: filter === f ? "var(--surface-08)" : "transparent",
                  color: filter === f ? "var(--ink-90)" : "var(--ink-40)",
                  border: filter === f ? `1px solid color-mix(in srgb, ${filterColor[f]} 32%, transparent)` : "1px solid transparent",
                }}
              >
                {f !== "all" && <span className="w-1.5 h-1.5 rounded-full" style={{ background: filterColor[f] }} />}
                {t(`history.filters.${f}`)}
                <span style={{ fontFamily: "var(--font-mono)", fontVariantNumeric: "tabular-nums", fontSize: "9.5px", color: "var(--ink-35)" }}>
                  {totals[f]}
                </span>
              </button>
            ))}
          </div>
        </div>

        <div className="ml-auto flex items-center gap-3">
          <span style={{ fontSize: "10px", color: "var(--ink-35)", fontFamily: "var(--font-mono)", fontVariantNumeric: "tabular-nums" }}>
            {t("exploreExt.historyFinishedSummary", { count: totals.completed, size: fmtBytes(totals.bytes) })}
          </span>
          <div className="relative">
            <div className="absolute left-2.5 top-1/2 -translate-y-1/2 pointer-events-none" style={{ color: "var(--ink-30)" }}>
              <Icon d={ic.search} size={11} />
            </div>
            <input
              data-search-input="true"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              placeholder={t("exploreExt.historySearchPlaceholder")}
              className="win-input"
              style={{ paddingLeft: "26px", width: "168px", paddingTop: "3px", paddingBottom: "3px", fontSize: "11px" }}
            />
          </div>
        </div>
      </div>
      <TableScroll
        layout={columns}
        header={<ColumnHeader layout={columns} />}
        className="px-3 pb-1.5 space-y-0.5"
        style={{ paddingBottom: selectedIds.length > 0 ? "58px" : undefined }}
        role="grid"
        tabIndex={0}
        aria-label={t("exploreExt.historyGridAria")}
        aria-multiselectable="true"
        onKeyDown={(e) => {
          if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "a") {
            e.preventDefault();
            onSelectionChange?.(visibleOrder);
          } else if (e.key === "Escape" && selectedIds.length > 0) {
            e.preventDefault();
            clearSelection();
          }
        }}
        onClick={clearSelection}
      >
        {filtered.length === 0 && (
          <div className="flex flex-col items-center justify-center py-16 gap-2" style={{ color: "var(--ink-30)" }}>
            <Icon d={ic.history} size={28} />
            <p style={{ fontSize: "11.5px" }}>
              {items.length === 0 ? t("exploreExt.historyEmptyAll") : t("exploreExt.historyEmptyFiltered")}
            </p>
          </div>
        )}
        {packages.map((pkg) => {
          const done = pkg.items.filter((item) => item.status === "completed").length;
          return (
            <PackageGroup
              key={pkg.key}
              pkg={pkg}
              statusSummary={t("exploreExt.historyPackageDone", { done, total: pkg.items.length })}
              columns={columns}
              selectedIds={selectedIds}
              onSelectPackage={selectPackageRow}
            >
              {pkg.items.map((item) => renderRow(item, true))}
            </PackageGroup>
          );
        })}
        {standalone.map((item) => renderRow(item))}
      </TableScroll>
      {selectedIds.length > 0 && (
        <div className="dl-select-bar">
          <span style={{ fontSize: "10.5px", fontWeight: 600, color: "var(--ink-70)", fontVariantNumeric: "tabular-nums" }}>
            {t("exploreExt.historySelectedCount", { count: selectedIds.length })}
          </span>
          <button type="button" onClick={() => onRemove?.(selectedIds)} className="history-action danger">
            {t("exploreExt.historyDelete")}
          </button>
          <button
            type="button"
            onClick={() => {
              const failedItems = selectedIds
                .map((id) => items.find((item) => item.id === id))
                .filter((item): item is HistoryItem => Boolean(item && item.status === "failed"));
              if (onBulkAction && failedItems.length > 0) {
                onBulkAction("restart", failedItems.map((item) => item.id));
              } else {
                failedItems.forEach((item) => onRetry?.(item));
              }
            }}
            className="history-action"
          >
            {t("exploreExt.historyRetryFailed")}
          </button>
          <button type="button" onClick={onClear} className="history-action">
            {t("exploreExt.historyClearCompleted")}
          </button>
          <button type="button" onClick={clearSelection} className="history-clear" aria-label={t("exploreExt.historyClearSelectionAria")}>
            Ã—
          </button>
        </div>
      )}
    </div>
  );
}
