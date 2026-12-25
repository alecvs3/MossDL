import { ArchivePasswordButton } from "./ArchivePasswordDialog";
import { InnerArchivesButton } from "./InnerArchivesDialog";
import { innerArchiveOwner } from "../innerArchives";
import { archiveTarget } from "../archiveTargets";
import React, { useState, useMemo } from "react";
import { useTranslation } from "react-i18next";
import { HostCell, ProgressCell, SizeCell, progressTone } from "../ui/DownloadCells";
import { KindTile } from "../ui/KindTile";
import type { DownloadWithHistory } from "../types";
import {
  aggregatePackageStatus,
  archiveProgress,
  fmtBytes,
  isArchiveDrivenStage,
  isGenuinelyDownloading,
  isTransferRunning,
  packageProgress,
  packageStageCarrier,
  pct,
  stoppedExtraction,
} from "../types";
import { ColumnCells, type ColumnLayout } from "../ui/ColumnHeader";
import { Icon, ic } from "../icons";
import { StatusBadge } from "../ui/StatusBadge";
import { NeedsUserActions } from "./NeedsUserActions";
import { OtherHosts } from "./OtherHosts";
import { otherHosts, sharedHosts } from "../../lib/otherHosts";
import { isWaitingForUser, stopReason } from "../../lib/stopReason";
import { isFailedPart, isPausablePart, isResumablePart, isRunningPart } from "../packageActions";
import { TypeChip } from "../ui/TypeChip";
import { isSameDownloadData } from "./DownloadRow";

interface DownloadPackageRowProps {
  packageName: string;
  packageKind?: "archive" | "collection";
  collectionSubtype?: import("../types").CollectionSubtype;
  tasks: DownloadWithHistory[];
  selectedIds: string[];
  focusedId: string | null;
  onSelectRow: (e: React.MouseEvent, id: string) => void;
  onSelectPackage: (e: React.MouseEvent, tasks: DownloadWithHistory[]) => void;
  onFocusRow: (id: string, detail?: number) => void;
  onOpenSheet: (id: string) => void;
  onOpenFile?: (task: DownloadWithHistory) => void;
  onOpenPackageFolder?: (tasks: DownloadWithHistory[]) => void;
  onTaskAction?: (task: DownloadWithHistory, action: "pause" | "resume" | "stop" | "restart") => void;
  onBulkAction?: (action: "pause" | "resume" | "stop" | "restart", ids: string[]) => void;
  onRemoveTask: (id: string) => void;
  onRemovePackage: (tasks: DownloadWithHistory[]) => void;
  onSelectAllPackage: (tasks: DownloadWithHistory[], select: boolean) => void;
  onContextMenu: (e: React.MouseEvent, task: DownloadWithHistory, packageTaskIds?: string[]) => void;
  showSpeeds?: boolean;
  columns: ColumnLayout;
  /**
   * Expansion state, owned by the parent.
   *
   * Packages are rendered inside status groups (Transferring / Waiting /
   * Completed / Failed). When a package's derived status changes it moves
   * between groups, so React unmounts and remounts this row -- discarding any
   * local expansion state and snapping an open package shut mid-download.
   * Hoisting it keeps the row open across that move. Falls back to local state
   * when the parent does not supply it.
   */
  collapsed?: boolean;
  onToggleCollapsed?: () => void;
}

function arePackageRowPropsEqual(prev: DownloadPackageRowProps, next: DownloadPackageRowProps): boolean {
  if (
    prev.packageName !== next.packageName ||
    prev.packageKind !== next.packageKind ||
    prev.collectionSubtype !== next.collectionSubtype ||
    prev.collapsed !== next.collapsed ||
    prev.showSpeeds !== next.showSpeeds ||
    prev.columns !== next.columns ||
    prev.tasks.length !== next.tasks.length
  ) {
    return false;
  }
  const prevSel = new Set(prev.selectedIds);
  const nextSel = new Set(next.selectedIds);
  for (let i = 0; i < prev.tasks.length; i += 1) {
    const a = prev.tasks[i];
    const b = next.tasks[i];
    if (!isSameDownloadData(a, b)) return false;
    if (prevSel.has(a.id) !== nextSel.has(b.id)) return false;
    if ((prev.focusedId === a.id) !== (next.focusedId === b.id)) return false;
  }
  return true;
}

export const DownloadPackageRow: React.FC<DownloadPackageRowProps> = React.memo(({
  packageName,
  packageKind,
  collectionSubtype,
  tasks,
  selectedIds,
  focusedId,
  onSelectRow,
  onSelectPackage,
  onFocusRow,
  onOpenSheet,
  onOpenFile,
  onOpenPackageFolder,
  onTaskAction,
  onBulkAction,
  onRemoveTask,
  onRemovePackage,
  onSelectAllPackage,
  onContextMenu,
  showSpeeds = true,
  columns,
  collapsed: collapsedProp,
  onToggleCollapsed,
}) => {
  const { t } = useTranslation();
  // Subordinate files start fully collapsed by default per user specification.
  // Local state is only the fallback; see `collapsed` in the props docstring for
  // why the parent normally owns this.
  const [localCollapsed, setLocalCollapsed] = useState(true);
  const controlled = collapsedProp !== undefined;
  const collapsed = controlled ? collapsedProp : localCollapsed;
  const toggleCollapsed = () => {
    if (controlled) onToggleCollapsed?.();
    else setLocalCollapsed((p) => !p);
  };

  // Sort tasks by explicit part/track/episode number first, then natural filename order.
  const sortedTasks = useMemo(() => {
    return [...tasks].sort((a, b) => {
      const pa = typeof a.packagePartNumber === "number" ? a.packagePartNumber : null;
      const pb = typeof b.packagePartNumber === "number" ? b.packagePartNumber : null;
      if (pa !== null && pb !== null && pa !== pb) return pa - pb;
      if (pa !== null && pb === null) return -1;
      if (pa === null && pb !== null) return 1;
      return a.name.localeCompare(b.name, undefined, { numeric: true });
    });
  }, [tasks]);

  const isCollection =
    packageKind === "collection" ||
    sortedTasks.some((t) => t.packageKind === "collection" || Boolean(t.packageKey?.startsWith("collection:")));
  const effectiveSubtype =
    collectionSubtype ||
    sortedTasks.find((t) => t.collectionSubtype)?.collectionSubtype ||
    (isCollection ? "collection" : undefined);

  const packageIconCategory = useMemo(() => {
    if (!isCollection) return "archives";
    if (effectiveSubtype === "album") return "music";
    if (effectiveSubtype === "series" || effectiveSubtype === "playlist") return "videos";
    if (effectiveSubtype === "gallery") return "pictures";
    const counts = new Map<string, number>();
    for (const task of sortedTasks) {
      const cat = (task.category || "").toLowerCase();
      if (cat && cat !== "other") counts.set(cat, (counts.get(cat) || 0) + 1);
    }
    let best = "other";
    let bestCount = 0;
    for (const [cat, count] of counts.entries()) {
      if (count > bestCount) {
        best = cat;
        bestCount = count;
      }
    }
    return best;
  }, [isCollection, effectiveSubtype, sortedTasks]);

  const totalParts = sortedTasks.length;
  const selectedInPackage = sortedTasks.filter((t) => selectedIds.includes(t.id));
  const isAllSelected = selectedInPackage.length === totalParts && totalParts > 0;
  const isPartiallySelected = selectedInPackage.length > 0 && !isAllSelected;
  const isPackageFocused = isAllSelected && focusedId !== null && sortedTasks.some((t) => t.id === focusedId);

  // Stage-aware aggregate metrics. packageProgress keeps MB units at the call
  // site and converts the engine's byte-level stage_detail internally.
  const progress = useMemo(() => packageProgress(sortedTasks), [sortedTasks]);
  const totalSize = progress.totalMB;
  const totalSpeed = progress.speedMBps;
  const aggregatePct = progress.percent;

  const overallStatus = useMemo(() => aggregatePackageStatus(sortedTasks), [sortedTasks]);
  const anyNeedsUser = overallStatus === "needs_user";
  const anyPaused = overallStatus === "paused";
  const anyError = overallStatus === "error";
  const activeTask = sortedTasks.find((t) => isGenuinelyDownloading(t));
  const archiveTask = sortedTasks.find((t) => isArchiveDrivenStage(t) || t.rawState === "postprocessing");
  const pkgExtracting = !!archiveTask && !activeTask;
  const pkgArch = pkgExtracting ? archiveProgress(archiveTask) : null;
  const headerBarPct = pkgExtracting && pkgArch && pkgArch.totalMB > 0 ? pkgArch.percent : aggregatePct;
  // An extraction that failed or waits for input: the reason is the package's status.
  const stoppedTask = sortedTasks.find((t) => stoppedExtraction(t));
  const packageComplete = sortedTasks.every((t) => t.status === "completed") && !archiveTask && !stoppedTask;
  const genuinelyDownloading = !!activeTask;
  const failedParts = sortedTasks.filter(isFailedPart);
  // Pause also covers parts still resolving, in a hoster timer or at a CAPTCHA:
  // keying it on streaming parts made the button a no-op until bytes flowed.
  const canPause = sortedTasks.some(isRunningPart);


  // Aggregate ETA: live extraction ETA while extracting, download ETA while downloading.
  const etaText = pkgExtracting
    ? (pkgArch?.etaText ?? "—")
    : genuinelyDownloading && totalSpeed > 0 && progress.remainingMB > 0
      ? (() => {
          const secs = Math.ceil(progress.remainingMB / totalSpeed);
          if (secs < 60) return `${secs}s`;
          if (secs < 3600) return `${Math.floor(secs / 60)}m`;
          return `${Math.floor(secs / 3600)}h ${Math.floor((secs % 3600) / 60)}m`;
        })()
      : packageComplete
      ? "Done"
      : "—";

  const handleMasterCheckboxClick = (e: React.MouseEvent) => {
    e.stopPropagation();
    onSelectAllPackage(sortedTasks, !isAllSelected);
  };

  const runBulk = (action: "pause" | "resume" | "restart", targets: DownloadWithHistory[]) => {
    if (!targets.length) return;
    if (onBulkAction) onBulkAction(action, targets.map((t) => t.id));
    else targets.forEach((t) => onTaskAction?.(t, action));
  };

  const handleTogglePackage = (e: React.MouseEvent) => {
    e.stopPropagation();
    if (canPause) runBulk("pause", sortedTasks.filter(isPausablePart));
    else if (sortedTasks.some(isResumablePart)) runBulk("resume", sortedTasks.filter(isResumablePart));
    else runBulk("restart", failedParts);
  };
  const toggleRetries = !canPause && !sortedTasks.some(isResumablePart) && failedParts.length > 0;

  // The engine's reason the next part is held back (cooldown, CAPTCHA lane, slot).
  const waitingPart = sortedTasks.find(isTransferRunning) ?? sortedTasks.find((t) => t.waitCode);
  const resolvingTask = sortedTasks.find((t) =>
    (t.stage && ["resolving_metadata", "hoster_wait_timer", "captcha_challenge_detected", "captcha_solving", "captcha_verifying", "direct_link_acquired"].includes(t.stage)) ||
    t.rawState === "resolving"
  );
  const activeIndex = activeTask ? sortedTasks.indexOf(activeTask) + 1 : 0;
  // The part (or stopped extraction) that waits for the user names what it needs.
  const needsUserPart = sortedTasks.find((t) => isWaitingForUser(t));
  const statusDetail = anyNeedsUser && (needsUserPart || !activeTask)
    ? (needsUserPart ?? sortedTasks.find((t) => t.status === "needs_user") ?? stoppedTask)?.detailedStatus || t("shellExt.pkgVerificationRequired")
    : activeTask
    ? t("shellExt.pkgDownloading", { index: activeIndex, total: totalParts })
    : resolvingTask
    ? (resolvingTask.detailedStatus || t("shellExt.pkgPreResolving"))
    : archiveTask
    ? (archiveTask.detailedStatus ||
        (archiveTask.stage === "unraring_extracting"
          ? t("shellExt.pkgExtracting")
          : archiveTask.stage === "archive_cleanup"
          ? t("shellExt.pkgCleaningUpArchives")
          : t("shellExt.pkgWaitingForArchiveParts")))
    : stoppedTask
    ? stoppedTask.detailedStatus || t("shellExt.pkgExtractionFailed")
    : packageComplete
    ? (isCollection ? t("shellExt.pkgAllItemsCompleted", { defaultValue: "All Items Completed" }) : t("shellExt.pkgAllPartsCompleted"))
    : anyPaused
    ? t("shellExt.paused")
    : anyError
    ? (isCollection ? t("shellExt.pkgErrorInItem", { defaultValue: "Error in Item" }) : t("shellExt.pkgErrorInPart"))
    : waitingPart?.detailedStatus || t("shellExt.pkgQueued");
  // A failed part stays visible on the collapsed header while its siblings run.
  const headerDetail = failedParts.length && !anyError ? t("shellExt.pkgHeaderWithFailed", { detail: statusDetail, count: failedParts.length }) : statusDetail;
  // Canonical lifecycle stage surfaced on the package header. A running hoster
  // countdown outranks an active transfer: it is transient, time-critical and
  // shown nowhere else on a collapsed package, whereas "Downloading" is already
  // conveyed by the progress bar and speed column. Preferring the transfer meant
  // that once part 1 started downloading, every sibling's countdown became
  // invisible unless the package happened to be expanded.
  const stageCarrier = packageStageCarrier(sortedTasks)
    ?? (anyPaused ? sortedTasks.find((t) => t.status === "paused" && stopReason(t)) ?? sortedTasks.find((t) => t.status === "paused") : undefined);
  const activeStage = stageCarrier?.stage;
  const activeStageDetail = stageCarrier?.stageDetail;
  const activeStageEnteredAt = stageCarrier?.stageEnteredAt;

  return (
    <div className="dl-pkg">
      {/* ── Package Header Row ────────────────────────────────── */}
      <div
        className={`dl-row dl-row-pkg group${isAllSelected ? " selected" : ""}${isPartiallySelected ? " partial-selected" : ""}${isPackageFocused ? " focused" : ""}${collapsed ? "" : " open"}${(anyNeedsUser || anyError) && sharedHosts(sortedTasks).length ? " host-stopped" : ""}`}
        role="row"
        aria-selected={isAllSelected}
        aria-expanded={!collapsed}
        onClick={(e) => {
          e.stopPropagation();
          onSelectPackage(e, sortedTasks);
        }}
        onDoubleClick={(e) => {
          e.stopPropagation();
          toggleCollapsed();
        }}
        onContextMenu={(e) => {
          e.preventDefault();
          e.stopPropagation();
          onContextMenu(e, sortedTasks[0], sortedTasks.map((t) => t.id));
        }}
      >
        {pkgExtracting && (
          <div
            className="dl-row-accent"
            style={{ background: "var(--archive-accent)", boxShadow: "0 0 4px var(--archive-glow)" }}
          />
        )}
        {/* Progress Fill Background */}
        <div className="dl-row-progress" style={{ height: "2px" }}>
          <div
            className={`dl-row-progress-fill ${genuinelyDownloading || pkgExtracting ? "progress-shimmer" : ""}`}
            style={{
              width: `${headerBarPct}%`,
              ...(pkgExtracting ? { background: "var(--archive-fill)", boxShadow: "0 0 4px var(--archive-glow)" } : {}),
            }}
          />
        </div>

        <ColumnCells
          layout={columns}
          cells={{
            select: (
              <button
                type="button"
                className={`download-select-trigger${isAllSelected || isPartiallySelected ? " selected" : ""}`}
                aria-label={isAllSelected ? t("shellExt.deselectItem", { name: packageName }) : t("shellExt.selectItem", { name: packageName })}
                onClick={handleMasterCheckboxClick}
                title={
                  isAllSelected
                    ? (isCollection ? t("shellExt.deselectAllItems", { defaultValue: "Deselect all items" }) : t("shellExt.deselectAllParts"))
                    : (isCollection ? t("shellExt.selectAllItems", { defaultValue: "Select all items" }) : t("shellExt.selectAllParts"))
                }
              >
                {isAllSelected ? (
                  <Icon d={ic.check} size={11} />
                ) : isPartiallySelected ? (
                  <div style={{ width: "8px", height: "2px", background: "var(--accent-light)", borderRadius: "1px" }} />
                ) : (
                   <KindTile category={packageIconCategory} size={20} />
                )}
              </button>
            ),
            name: (
              <div className="flex items-center gap-2 min-w-0">
                <button
                  type="button"
                  onClick={(e) => {
                    e.stopPropagation();
                    toggleCollapsed();
                  }}
                  onDoubleClick={(e) => e.stopPropagation()}
                  className="w-5 h-5 -ml-0.5 rounded flex items-center justify-center shrink-0 transition-colors hover:bg-[var(--surface-08)]"
                  style={{ color: "var(--ink-45)" }}
                  title={
                    collapsed
                      ? (isCollection ? t("shellExt.expandItems", { defaultValue: "Expand items" }) : t("shellExt.expandParts"))
                      : (isCollection ? t("shellExt.collapseItems", { defaultValue: "Collapse items" }) : t("shellExt.collapseParts"))
                  }
                  aria-label={collapsed ? t("shellExt.expandItem", { name: packageName }) : t("shellExt.collapseItem", { name: packageName })}
                  aria-expanded={!collapsed}
                >
                  <Icon d={collapsed ? ic.chevronRight : ic.chevronDown} size={12} />
                </button>
                <span className="truncate font-semibold dl-name" style={{ fontSize: "12px", lineHeight: 1.25 }} title={isCollection ? `${packageName} (${totalParts} items)` : t("shellExt.packageNamePartsTitle", { name: packageName, count: totalParts })}>
                  {packageName}
                </span>
                <span
                  style={{
                    fontSize: "9.5px",
                    fontWeight: 700,
                    padding: "1px 5px",
                    borderRadius: "3px",
                    background: "rgba(96, 165, 250, 0.15)",
                    color: "var(--accent-light)",
                    fontFamily: "var(--font-mono)",
                    fontVariantNumeric: "tabular-nums",
                    flexShrink: 0,
                  }}
                >
                  {isCollection
                    ? effectiveSubtype === "album"
                      ? t("shellExt.tracksCountBadge", { count: totalParts, defaultValue: "{{count}} Tracks" })
                      : effectiveSubtype === "series"
                      ? t("shellExt.episodesCountBadge", { count: totalParts, defaultValue: "{{count}} Episodes" })
                      : t("shellExt.itemsCountBadge", { count: totalParts, defaultValue: "{{count}} Items" })
                    : t("shellExt.partsCountBadge", { count: totalParts })}
                </span>
                {selectedInPackage.length > 0 && (
                  <span style={{ fontSize: "9.5px", color: "var(--ink-45)", fontFamily: "var(--font-mono)", fontVariantNumeric: "tabular-nums", flexShrink: 0 }}>
                    ({selectedInPackage.length}/{totalParts})
                  </span>
                )}
                <OtherHosts tasks={sortedTasks} />
              </div>
            ),
            status: sortedTasks.some(task => archiveTarget(task)?.password) ? <ArchivePasswordButton tasks={sortedTasks} /> : !pkgExtracting && innerArchiveOwner(sortedTasks) ? <InnerArchivesButton tasks={sortedTasks} /> : (
              <StatusBadge
                status={overallStatus as any}
                rawState={stageCarrier?.rawState ?? waitingPart?.rawState}
                detailedStatus={headerDetail}
                waitUntil={stageCarrier ? undefined : waitingPart?.waitUntil}
                stage={activeStage}
                stageDetail={activeStageDetail}
                stageEnteredAt={activeStageEnteredAt}
                error={(needsUserPart ?? (anyPaused ? stageCarrier : undefined))?.error}
                pausedReason={anyPaused ? stageCarrier?.pausedReason : undefined}
              />
            ),
            type: <TypeChip type="ARCHIVE" />,
            speed: showSpeeds ? (
              <span
                style={{
                  fontSize: "9px",
                  color: pkgExtracting
                    ? (pkgArch && pkgArch.speedMBps > 0 ? "var(--archive-accent)" : "var(--ink-30)")
                    : genuinelyDownloading
                      ? "var(--success)"
                      : "var(--ink-30)",
                  fontFamily: "var(--font-mono)",
                }}
              >
                {pkgExtracting
                  ? (pkgArch && pkgArch.speedMBps > 0 ? `${fmtBytes(pkgArch.speedMBps)}/s` : "—")
                  : genuinelyDownloading
                    ? `${fmtBytes(totalSpeed)}/s`
                    : "—"}
              </span>
            ) : null,
            eta: (
              <span style={{ fontSize: "9px", color: pkgExtracting ? "var(--archive-accent)" : "var(--ink-35)", fontFamily: "var(--font-mono)" }}>{etaText}</span>
            ),
            pct: <ProgressCell percent={headerBarPct} tone={pkgExtracting ? "archiving" : progressTone(overallStatus)} />,
            size: pkgExtracting && pkgArch && pkgArch.totalMB > 0
              ? <SizeCell done={pkgArch.extractedMB} total={pkgArch.totalMB} showDone />
              : <SizeCell done={totalSize * aggregatePct / 100} total={totalSize} showDone={overallStatus !== "completed" && aggregatePct > 0} />,
            host: <HostCell url={sortedTasks[0]?.url} />,
            added: (
              <span className="truncate" style={{ fontSize: "9.5px", color: "var(--ink-35)", fontFamily: "var(--font-mono)" }}>
                {sortedTasks[0]?.added ?? "—"}
              </span>
            ),
            folder: (
              <span className="truncate" style={{ fontSize: "9.5px", color: "var(--ink-35)" }} title={sortedTasks[0]?.destination}>
                {sortedTasks[0]?.destination || "—"}
              </span>
            ),
            actions: (
              <div
                className="flex items-center gap-1 justify-end opacity-0 group-hover:opacity-100 focus-within:opacity-100 transition-opacity"
                onClick={(e) => e.stopPropagation()}
                onDoubleClick={(e) => e.stopPropagation()}
              >
                {packageComplete ? (
                  onOpenPackageFolder && (
                    <button
                      type="button"
                      onClick={() => onOpenPackageFolder(sortedTasks)}
                      className="w-5 h-5 rounded flex items-center justify-center row-action-btn row-action-btn-primary"
                      title={t("shellExt.openPackageFolder")}
                      aria-label={t("shellExt.openFolderForItem", { name: packageName })}
                    >
                      <Icon d={ic.folder} size={9} />
                    </button>
                  )
                ) : (
                  <button
                    type="button"
                    onClick={handleTogglePackage}
                    className="w-5 h-5 rounded flex items-center justify-center row-action-btn row-action-btn-primary"
                    title={canPause ? t("shellExt.pauseAllParts") : toggleRetries ? t("shellExt.retryFailedParts", { count: failedParts.length }) : t("shellExt.resumeAllParts")}
                    aria-label={canPause ? t("shellExt.pauseItem", { name: packageName }) : toggleRetries ? t("shellExt.retryFailedPartsOfItem", { name: packageName }) : t("shellExt.resumeItem", { name: packageName })}
                  >
                    <Icon d={canPause ? ic.pause : toggleRetries ? ic.refreshCw : ic.play} size={9} />
                  </button>
                )}
                {failedParts.length > 0 && !toggleRetries && (
                  <button
                    type="button"
                    onClick={() => runBulk("restart", failedParts)}
                    className="w-5 h-5 rounded flex items-center justify-center row-action-btn row-action-btn-retry"
                    title={t("shellExt.retryFailedParts", { count: failedParts.length })}
                    aria-label={t("shellExt.retryFailedPartsOfItem", { name: packageName })}
                  >
                    <Icon d={ic.refreshCw} size={9} />
                  </button>
                )}
                <button
                  type="button"
                  onClick={() => onRemovePackage(sortedTasks)}
                  className="w-5 h-5 rounded flex items-center justify-center row-action-btn row-action-btn-danger"
                  title={t("shellExt.deletePackage")}
                  aria-label={t("shellExt.deleteItem", { name: packageName })}
                >
                  <Icon d={ic.trash} size={9} />
                </button>
              </div>
            ),
          }}
        />
      </div>

      {/* ── Subordinate Part Files (Compact Small Rows) ─────── */}
      {!collapsed && (
        <div className="dl-pkg-parts">
          {sortedTasks.map((d, idx) => {
            const p = pct(d);
            const isSelected = selectedIds.includes(d.id);
            const isFocused = focusedId === d.id;
            const partNum = idx + 1;
            const formattedPart = String(partNum).padStart(2, "0");

            return (
              <div
                key={d.id}
                className={`dl-row-small group${isSelected ? " selected" : ""}${isFocused ? " focused" : ""}${otherHosts(d).length ? " host-stopped" : ""}`}
                role="row"
                aria-selected={isSelected}
                onClick={(e) => {
                  e.stopPropagation();
                  e.ctrlKey || e.metaKey || e.shiftKey ? onSelectRow(e, d.id) : onFocusRow(d.id, e.detail);
                }}
                onDoubleClick={(e) => {
                  e.stopPropagation();
                  if (d.status === "completed" && onOpenFile) onOpenFile(d);
                  else onOpenSheet(d.id);
                }}
                onContextMenu={(e) => {
                  e.preventDefault();
                  e.stopPropagation();
                  onContextMenu(e, d);
                }}
              >
                <div className="dl-row-progress" style={{ height: "1px" }}>
                  <div
                    className={`dl-row-progress-fill ${isGenuinelyDownloading(d) ? "progress-shimmer" : ""}`}
                    style={{ width: `${p}%` }}
                  />
                </div>

                <ColumnCells
                  layout={columns}
                  cells={{
                    select: (
                      <button
                        type="button"
                        className={`download-select-trigger${isSelected ? " selected" : ""}`}
                        aria-label={isSelected ? t("shellExt.deselectItem", { name: d.name }) : t("shellExt.selectItem", { name: d.name })}
                        onClick={(e) => {
                          e.stopPropagation();
                          onSelectRow(e, d.id);
                        }}
                      >
                        {isSelected ? (
                          <Icon d={ic.check} size={9} />
                        ) : (
                          <span style={{ fontSize: "9.5px", color: "var(--ink-45)", fontFamily: "var(--font-mono)", fontVariantNumeric: "tabular-nums" }}>{formattedPart}</span>
                        )}
                      </button>
                    ),
                    name: (
                      <div className="flex items-center gap-1.5 min-w-0" style={{ paddingLeft: "14px" }}>
                        <span
                          className="truncate font-medium dl-name"
                          style={{ fontSize: "11px", lineHeight: 1.25, color: isSelected ? "var(--ink-90)" : "var(--ink-70)", fontFamily: "var(--font-mono)" }}
                          title={d.name}
                        >
                          {d.name}
                        </span>
                        <OtherHosts tasks={[d]} />
                      </div>
                    ),
                    status: archiveTarget(d)?.password ? <ArchivePasswordButton tasks={[d]} /> : innerArchiveOwner([d]) ? <InnerArchivesButton tasks={[d]} /> : (
                      <StatusBadge
                        status={d.status}
                        rawState={d.rawState}
                        detailedStatus={d.detailedStatus}
                        stage={d.stage}
                        stageDetail={d.stageDetail}
                        stageEnteredAt={d.stageEnteredAt}
                        error={d.error}
                        pausedReason={d.pausedReason}
                        waitUntil={d.waitUntil}
                      />
                    ),
                    type: <TypeChip type={d.type} />,
                    speed: showSpeeds ? (
                      <span style={{ fontSize: "9.5px", color: isGenuinelyDownloading(d) ? "var(--success)" : "var(--ink-45)", fontFamily: "var(--font-mono)", fontVariantNumeric: "tabular-nums" }}>
                        {isGenuinelyDownloading(d) ? `${fmtBytes(d.speed)}/s` : d.status === "paused" ? t("shellExt.paused") : "—"}
                      </span>
                    ) : null,
                    eta: (
                      <span style={{ fontSize: "9.5px", color: "var(--ink-45)", fontFamily: "var(--font-mono)", fontVariantNumeric: "tabular-nums" }}>
                        {isGenuinelyDownloading(d) ? d.eta : "—"}
                      </span>
                    ),
                    pct: <ProgressCell percent={p} tone={progressTone(d.status)} />,
                    size: <SizeCell done={d.downloaded} total={d.size} showDone={d.status !== "completed" && d.downloaded > 0} />,
                    host: <HostCell url={d.url} />,
                    added: (
                      <span className="truncate" style={{ fontSize: "9.5px", color: "var(--ink-45)", fontFamily: "var(--font-mono)" }}>{d.added}</span>
                    ),
                    folder: (
                      <span className="truncate" style={{ fontSize: "9.5px", color: "var(--ink-45)" }} title={d.destination}>
                        {d.destination || "—"}
                      </span>
                    ),
                    actions: (
                      <div
                        className="flex items-center gap-1 justify-end opacity-0 group-hover:opacity-100 focus-within:opacity-100 transition-opacity"
                        onClick={(e) => e.stopPropagation()}
                      >
                        {isWaitingForUser(d) ? (
                          <NeedsUserActions d={d} btn="w-5 h-5" iconSize={9} onRetry={() => onTaskAction?.(d, "restart")} />
                        ) : d.status === "error" || d.status === "cancelled" ? (
                          <button
                            type="button"
                            onClick={() => onTaskAction?.(d, "restart")}
                            className="w-5 h-5 rounded flex items-center justify-center row-action-btn row-action-btn-retry"
                            title={t("shellExt.retryPart")}
                            aria-label={t("shellExt.retryItem", { name: d.name })}
                          >
                            <Icon d={ic.refreshCw} size={9} />
                          </button>
                        ) : d.status === "downloading" || d.status === "paused" || d.status === "queued" ? (
                          <button
                            type="button"
                            onClick={() => onTaskAction?.(d, isTransferRunning(d) ? "pause" : "resume")}
                            className="w-5 h-5 rounded flex items-center justify-center row-action-btn row-action-btn-primary"
                            title={isTransferRunning(d) ? t("shellExt.toolbarPause") : t("shellExt.toolbarResume")}
                            aria-label={isTransferRunning(d) ? t("shellExt.pauseItem", { name: d.name }) : t("shellExt.resumeItem", { name: d.name })}
                          >
                            <Icon d={isTransferRunning(d) ? ic.pause : ic.play} size={9} />
                          </button>
                        ) : d.status === "completed" && onOpenFile ? (
                          <button
                            type="button"
                            onClick={() => onOpenFile(d)}
                            className="w-5 h-5 rounded flex items-center justify-center row-action-btn row-action-btn-primary"
                            title={d.extractedDirectory ? "Open extracted folder" : t("shellExt.openFile")}
                            aria-label={t("shellExt.openItem", { name: d.name })}
                          >
                            <Icon d={d.extractedDirectory ? ic.folder : ic.externalLink} size={9} />
                          </button>
                        ) : null}
                        <button
                          type="button"
                          onClick={() => onRemoveTask(d.id)}
                          className="w-5 h-5 rounded flex items-center justify-center row-action-btn row-action-btn-danger"
                          title={t("shellExt.removePart")}
                          aria-label={t("shellExt.removeItem", { name: d.name })}
                        >
                          <Icon d={ic.trash} size={9} />
                        </button>
                      </div>
                    ),
                  }}
                />
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}, arePackageRowPropsEqual);
