import { ArchivePasswordButton } from "./ArchivePasswordDialog";
import { InnerArchivesButton } from "./InnerArchivesDialog";
import { innerArchiveOwner } from "../innerArchives";
import { archiveTarget } from "../archiveTargets";
// One download row for every row size. Small, medium and large differ only in
// height and density; all three render through the shared column layout, so
// they honour the same column order, widths and hidden columns as the header.
import React from "react";
import { useTranslation } from "react-i18next";
import { HostCell, ProgressCell, SizeCell, progressTone } from "../ui/DownloadCells";
import { KindTile } from "../ui/KindTile";
import type { DownloadStatus, DownloadWithHistory } from "../types";
import { archiveProgress, fmtBytes, isArchiveStage, isGenuinelyDownloading, isTransferRunning, pct } from "../types";
import { Icon, ic, detectProvider, providerLabel } from "../icons";
import { ColumnCells, type ColumnLayout } from "../ui/ColumnHeader";
import { StatusBadge } from "../ui/StatusBadge";
import { NeedsUserActions } from "./NeedsUserActions";
import { OtherHosts } from "./OtherHosts";
import { hostStopReason, otherHosts } from "../../lib/otherHosts";
import { isWaitingForUser, stopReason } from "../../lib/stopReason";
import { TypeChip } from "../ui/TypeChip";
import { MiddleEllipsisText } from "../ui/MiddleEllipsis";
import { Sparkline } from "../ui/Sparkline";

export type RowSize = "small" | "medium" | "large";

export const STATUS_ACCENT: Record<DownloadStatus, string | null> = {
  downloading: "var(--accent-light)",
  paused: "var(--warning)",
  queued: null,
  error: "var(--danger)",
  completed: "var(--success)",
  cancelled: "#94a3b8",
  needs_user: "var(--warning)",
};

export interface RenameState {
  value: string;
  onChange: (value: string) => void;
  onCommit: () => void;
  onCancel: () => void;
}

interface Props {
  d: DownloadWithHistory;
  size: RowSize;
  columns: ColumnLayout;
  showSpeeds: boolean;
  focused: boolean;
  rename: RenameState | null;
  onClick: (e: React.MouseEvent) => void;
  onDoubleClick: (e: React.MouseEvent) => void;
  onContextMenu: (e: React.MouseEvent) => void;
  onSelect: (e: React.MouseEvent) => void;
  onToggle: () => void;
  onRestart: () => void;
  onOpenFile?: () => void;
  onRevealFolder?: () => void;
  onRemove: () => void;
}

const mono = { fontFamily: "var(--font-mono)", whiteSpace: "nowrap" } as const;

function sameShallowRecord(a?: Record<string, unknown>, b?: Record<string, unknown>): boolean {
  if (a === b) return true;
  if (!a || !b) return false;
  const aKeys = Object.keys(a);
  const bKeys = Object.keys(b);
  if (aKeys.length !== bKeys.length) return false;
  for (const k of aKeys) {
    if (a[k] !== b[k]) return false;
  }
  return true;
}

export function isSameDownloadData(a: DownloadWithHistory, b: DownloadWithHistory): boolean {
  if (a === b) return true;
  return (
    a.id === b.id &&
    a.name === b.name &&
    a.status === b.status &&
    a.rawState === b.rawState &&
    a.stage === b.stage &&
    a.detailedStatus === b.detailedStatus &&
    a.downloaded === b.downloaded &&
    a.size === b.size &&
    a.speed === b.speed &&
    a.eta === b.eta &&
    Boolean(a.selected) === Boolean(b.selected) &&
    a.url === b.url &&
    a.provider === b.provider &&
    a.destination === b.destination &&
    a.extractedDirectory === b.extractedDirectory &&
    a.added === b.added &&
    a.type === b.type &&
    a.category === b.category &&
    a.error === b.error &&
    a.pausedReason === b.pausedReason &&
    a.waitUntil === b.waitUntil &&
    a.waitCode === b.waitCode &&
    a.stageEnteredAt === b.stageEnteredAt &&
    a.acceptRanges === b.acceptRanges &&
    a.speedHistory === b.speedHistory &&
    a.speedBands === b.speedBands &&
    a.user_action === b.user_action &&
    sameShallowRecord(a.user_challenge, b.user_challenge) &&
    sameShallowRecord(
      a.stageDetail as Record<string, unknown> | undefined,
      b.stageDetail as Record<string, unknown> | undefined
    )
  );
}

function areDownloadRowPropsEqual(prev: Props, next: Props): boolean {
  return (
    prev.size === next.size &&
    prev.columns === next.columns &&
    prev.showSpeeds === next.showSpeeds &&
    prev.focused === next.focused &&
    Boolean(prev.rename) === Boolean(next.rename) &&
    prev.rename?.value === next.rename?.value &&
    Boolean(prev.onOpenFile) === Boolean(next.onOpenFile) &&
    Boolean(prev.onRevealFolder) === Boolean(next.onRevealFolder) &&
    isSameDownloadData(prev.d, next.d)
  );
}

export const DownloadRow = React.memo(function DownloadRow({
  d, size, columns, showSpeeds, focused, rename,
  onClick, onDoubleClick, onContextMenu, onSelect, onToggle, onRestart, onOpenFile, onRevealFolder, onRemove,
}: Props) {
  const { t } = useTranslation();
  const p = pct(d);
  const small = size === "small";
  const provider = detectProvider(d.url, d.provider);
  const live = isGenuinelyDownloading(d);
  const waitingForUser = isWaitingForUser(d);
  const hostStopped = otherHosts(d).length > 0;
  const reason = hostStopped ? hostStopReason(d) : waitingForUser ? stopReason(d) : "";
  const extracting = isArchiveStage(d.stage);
  const arch = extracting ? archiveProgress(d) : null;
  const barPct = extracting && arch && arch.totalMB > 0 ? arch.percent : p;
  const accent = extracting
    ? "var(--archive-accent)"
    : d.stage === "archive_failed"
      ? "var(--danger)"
      : d.stage === "archive_needs_user"
        ? "#fbbf24"
        : STATUS_ACCENT[d.status];
  const fill = extracting
    ? "var(--archive-fill)"
    : d.stage === "archive_failed" || d.status === "error"
      ? "rgba(220,80,80,0.55)"
      : d.stage === "archive_needs_user"
        ? "rgba(251,191,36,0.65)"
        : d.status === "paused"
          ? "rgba(200,140,30,0.5)"
          : undefined;
  const btn = small ? "w-5 h-5" : "w-[22px] h-[22px]";
  const iconSize = small ? 9 : 10;

  return (
    <div
      className={`${small ? "dl-row-small" : "dl-row"} group${size === "large" ? " dl-row-large" : ""}${d.selected ? " selected" : ""}${focused ? " focused" : ""}${hostStopped ? " host-stopped" : ""}`}
      data-task-id={d.id}
      role="row"
      aria-selected={d.selected}
      onClick={onClick}
      onDoubleClick={onDoubleClick}
      onContextMenu={onContextMenu}
    >
      {accent && <div className="dl-row-accent" style={{ background: accent, boxShadow: small ? undefined : `0 0 4px color-mix(in srgb, ${accent} 32%, transparent)` }} />}
      <div className="dl-row-progress" style={small ? { height: "1px" } : undefined}>
        <div
          className={`dl-row-progress-fill ${live || extracting ? "progress-shimmer" : ""}`}
          style={{
            width: `${barPct}%`,
            ...(fill ? { background: fill } : {}),
            boxShadow: extracting && !small ? "0 0 4px var(--archive-glow)" : live && !small ? "0 0 3px rgba(77,166,245,0.2)" : undefined,
          }}
        />
      </div>
      <ColumnCells
        layout={columns}
        cells={{
          select: (
            <button
              type="button"
              className={`download-select-trigger${d.selected ? " selected" : ""}`}
              aria-label={d.selected ? t("shellExt.deselectItem", { name: d.name }) : t("shellExt.selectItem", { name: d.name })}
              aria-pressed={d.selected}
              title={d.selected ? t("shellExt.deselectDownload") : t("shellExt.selectDownload")}
              onClick={(e) => { e.stopPropagation(); onSelect(e); }}
            >
              {d.selected ? <Icon d={ic.check} size={small ? 11 : 12} /> : <KindTile category={d.category} size={small ? 18 : size === "large" ? 26 : 22} />}
            </button>
          ),
          name: rename ? (
            <input
              autoFocus
              className="win-input"
              aria-label={t("shellExt.newFileName")}
              style={{ fontSize: "11px", fontWeight: 600, width: "100%", padding: "1px 4px" }}
              value={rename.value}
              onChange={(e) => rename.onChange(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter") rename.onCommit();
                if (e.key === "Escape") rename.onCancel();
                e.stopPropagation();
              }}
              onBlur={rename.onCommit}
              onClick={(e) => e.stopPropagation()}
            />
          ) : (
            <div className={small && hostStopped ? "min-w-0 flex items-center gap-2" : "min-w-0"}>
              <MiddleEllipsisText
                as="p"
                text={d.name}
                className="dl-name"
                style={{ fontSize: small ? "11px" : size === "large" ? "12.5px" : "12px", fontWeight: 600, color: "var(--ink-85)", lineHeight: 1.25 }}
              />
              {!small && (
                <div className="flex items-center gap-2 min-w-0" style={{ marginTop: "2px" }}>
                  <p className="truncate" style={{ fontSize: "10px", color: "var(--ink-45)" }} title={reason || undefined}>
                    {providerLabel(provider)} · {reason ? <span style={{ color: "var(--warning)" }}>{reason}</span> : d.added}
                  </p>
                  {hostStopped && <OtherHosts tasks={[d]} />}
                </div>
              )}
              {small && hostStopped && <OtherHosts tasks={[d]} />}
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
          speed: !showSpeeds ? null : extracting ? (
            <span style={{ ...mono, fontSize: "9px", color: arch && arch.speedMBps > 0 ? "var(--archive-accent)" : "var(--ink-30)" }}>
              {arch && arch.speedMBps > 0 ? `${fmtBytes(arch.speedMBps)}/s` : "—"}
            </span>
          ) : small || !live ? (
            <span style={{ ...mono, fontSize: "9px", color: live ? accent ?? "var(--ink-30)" : "var(--ink-20)" }}>
              {live ? `${fmtBytes(d.speed)}/s` : d.status === "paused" ? t("shellExt.paused") : "—"}
            </span>
          ) : (
            <Sparkline history={d.speedHistory} color="var(--success)" />
          ),
          eta: <span style={{ ...mono, fontSize: "9px", color: extracting ? "var(--archive-accent)" : "var(--ink-30)" }}>{extracting ? (arch?.etaText ?? "—") : live ? d.eta : "—"}</span>,
          pct: <ProgressCell percent={barPct} tone={extracting ? "archiving" : progressTone(d.status)} />,
          size: extracting && arch && arch.totalMB > 0
            ? <SizeCell done={arch.extractedMB} total={arch.totalMB} showDone />
            : <SizeCell done={d.downloaded} total={d.size} showDone={d.status !== "completed" && d.downloaded > 0} />,
          host: <HostCell url={d.url} />,
          added: <span className="truncate" style={{ ...mono, fontSize: "9.5px", color: "var(--ink-35)" }}>{d.added}</span>,
          folder: <span className="truncate" style={{ fontSize: "9.5px", color: "var(--ink-35)" }} title={d.destination}>{d.destination || "—"}</span>,
          actions: (
            <div className="flex items-center gap-1 justify-end opacity-0 group-hover:opacity-100 focus-within:opacity-100 transition-opacity">
              {waitingForUser ? (
                <NeedsUserActions d={d} btn={btn} iconSize={iconSize} onRetry={onRestart} />
              ) : d.status === "error" || d.status === "cancelled" ? (
                <button
                  type="button"
                  onClick={(e) => { e.stopPropagation(); onRestart(); }}
                  className={`${btn} rounded flex items-center justify-center row-action-btn row-action-btn-retry`}
                  title={t("shellExt.retryDownload")}
                  aria-label={t("shellExt.retryItem", { name: d.name })}
                >
                  <Icon d={ic.refreshCw} size={iconSize} />
                </button>
              ) : d.status === "downloading" || d.status === "paused" || d.status === "queued" ? (
                <button
                  type="button"
                  onClick={(e) => { e.stopPropagation(); onToggle(); }}
                  className={`${btn} rounded flex items-center justify-center row-action-btn row-action-btn-primary`}
                  title={isTransferRunning(d) ? t("shellExt.toolbarPause") : t("shellExt.toolbarResume")}
                  aria-label={isTransferRunning(d) ? t("shellExt.pauseItem", { name: d.name }) : t("shellExt.resumeItem", { name: d.name })}
                >
                  <Icon d={isTransferRunning(d) ? ic.pause : ic.play} size={iconSize} />
                </button>
              ) : d.status === "completed" ? (
                <>
                  {onOpenFile && !d.extractedDirectory && (
                    <button
                      type="button"
                      onClick={(e) => { e.stopPropagation(); onOpenFile(); }}
                      className={`${btn} rounded flex items-center justify-center row-action-btn row-action-btn-primary`}
                      title={t("shellExt.openFile")}
                      aria-label={t("shellExt.openItem", { name: d.name })}
                    >
                      <Icon d={ic.externalLink} size={iconSize} />
                    </button>
                  )}
                  {onRevealFolder && (
                    <button
                      type="button"
                      onClick={(e) => { e.stopPropagation(); onRevealFolder(); }}
                      className={`${btn} rounded flex items-center justify-center row-action-btn`}
                      title={d.extractedDirectory ? "Open extracted folder" : t("shellExt.showInFolder")}
                      aria-label={t("shellExt.showItemInFolder", { name: d.name })}
                    >
                      <Icon d={ic.folder} size={iconSize} />
                    </button>
                  )}
                </>
              ) : null}
              <button
                type="button"
                onClick={(e) => { e.stopPropagation(); onRemove(); }}
                className={`${btn} rounded flex items-center justify-center row-action-btn row-action-btn-danger`}
                title={t("shellExt.removeDownload")}
                aria-label={t("shellExt.removeItem", { name: d.name })}
              >
                <Icon d={ic.trash} size={iconSize} />
              </button>
            </div>
          ),
        }}
      />
    </div>
  );
}, areDownloadRowPropsEqual);
