import React from "react";
import { useTranslation } from "react-i18next";
import type { DownloadWithHistory } from "../types";
import { Icon, ic } from "../icons";
import { copyText } from "../ui/copyText";
import { isPausablePart } from "../packageActions";
import { canPerformTransferAction, getCommandState, normalizeTaskStatus } from "../commands";
import { resolveTargetIds } from "../../lib/rangeSelection";

export const GlobalToolbar = React.memo(function GlobalToolbar({
  downloads,
  selectedIds = [],
  focusedId = null,
  onTaskAction,
  onBulkAction,
  onRequestDelete,
  onClearCompleted,
  onAddUrl,
  onOpenFolder,
  onDeduplicate,
}: {
  downloads: DownloadWithHistory[];
  selectedIds?: string[];
  focusedId?: string | null;
  onTaskAction?: (task: DownloadWithHistory, action: "pause" | "resume" | "stop" | "restart") => void;
  onBulkAction?: (action: "pause" | "resume" | "stop" | "restart", ids: string[]) => void;
  onRequestDelete?: (ids: string[]) => void;
  onClearCompleted?: () => void;
  onAddUrl: () => void;
  onOpenFolder?: (path: string) => void;
  onDeduplicate?: () => void;
}) {
  const { t } = useTranslation();
  const { targetIds, selected, scope, activeIds, resumableIds, pausableIds, failed, folderTarget, dupCount } = React.useMemo(() => {
    const targetIds = resolveTargetIds(selectedIds, focusedId, downloads.map((d) => d.id));
    const selected = downloads.filter((d) => targetIds.includes(d.id));
    const scope = targetIds.length ? selected : downloads;
    const activeIds = scope
      .filter((d) => canPerformTransferAction(normalizeTaskStatus(d.status), "stop"))
      .map((d) => d.id);
    const resumableIds = scope
      .filter((d) => canPerformTransferAction(normalizeTaskStatus(d.status), "resume"))
      .map((d) => d.id);
    const pausableIds = scope
      .filter((d) => isPausablePart(d) && canPerformTransferAction(normalizeTaskStatus(d.status), "pause"))
      .map((d) => d.id);
    const failed = scope.filter((d) => d.status === "error");
    const folderTarget = [...selected, ...downloads].find((d) => d.destination)?.destination;

    const seen = new Map<string, number>();
    for (const d of downloads) {
      const key = (d as { source_fingerprint?: string }).source_fingerprint || `${d.url}|${d.size}`;
      seen.set(key, (seen.get(key) ?? 0) + 1);
    }
    const dupCount = [...seen.values()].filter((c) => c > 1).reduce((a, c) => a + c - 1, 0);

    return { targetIds, selected, scope, activeIds, resumableIds, pausableIds, failed, folderTarget, dupCount };
  }, [downloads, selectedIds, focusedId]);

  const deleteState = getCommandState("delete-selected", { selectedCount: targetIds.length, capabilities: {} });

  const groups: {
    label: string;
    icon: string;
    title: string;
    action?: () => void;
    disabled?: boolean;
    variant: "resume" | "pause" | "stop" | "retry" | "clear" | "folder" | "delete" | "copy" | "add-url" | "dedupe";
    badge?: number;
  }[][] = [
    [
      {
        label: t("shellExt.toolbarResume"),
        icon: ic.playAll,
        title: targetIds.length ? t("shellExt.toolbarResumeSelected") : t("shellExt.toolbarResumeAll"),
        action: () => onBulkAction?.("resume", resumableIds),
        disabled: resumableIds.length === 0,
        variant: "resume",
      },
      {
        label: t("shellExt.toolbarPause"),
        icon: ic.pauseAll,
        title: targetIds.length ? t("shellExt.toolbarPauseSelected") : t("shellExt.toolbarPauseAll"),
        action: () => onBulkAction?.("pause", pausableIds),
        disabled: pausableIds.length === 0,
        variant: "pause",
      },
      {
        label: t("shellExt.toolbarStop"),
        icon: ic.stopAll,
        title: targetIds.length ? t("shellExt.toolbarStopSelected") : t("shellExt.toolbarStopAll"),
        action: () => onBulkAction?.("stop", activeIds),
        disabled: activeIds.length === 0,
        variant: "stop",
      },
    ],
    [
      {
        label: t("shellExt.toolbarRetry"),
        icon: ic.refreshCw,
        title: t("shellExt.toolbarRetryFailed"),
        action: () => {
          if (onBulkAction) onBulkAction("restart", failed.map((task) => task.id));
          else failed.forEach((task) => onTaskAction?.(task, "restart"));
        },
        disabled: failed.length === 0,
        variant: "retry",
      },
      {
        label: t("shellExt.toolbarDedupe"),
        icon: ic.dedupe,
        title: dupCount > 0 ? t("shellExt.toolbarDedupeTitleCount", { count: dupCount }) : t("shellExt.toolbarDedupeTitle"),
        action: () => onDeduplicate?.(),
        disabled: dupCount === 0,
        variant: "dedupe",
        badge: dupCount > 0 ? dupCount : undefined,
      },
      {
        label: t("shellExt.toolbarClear"),
        icon: ic.clearDone,
        title: t("shellExt.toolbarClearCompleted"),
        action: () => onClearCompleted?.(),
        disabled: !downloads.some((d) => d.status === "completed"),
        variant: "clear",
      },
      {
        label: t("shellExt.toolbarFolder"),
        icon: ic.folder,
        title: t("shellExt.toolbarOpenFolder"),
        action: () => {
          if (folderTarget) onOpenFolder?.(folderTarget);
        },
        disabled: !folderTarget || !onOpenFolder,
        variant: "folder",
      },
    ],
    [
      {
        label: t("shellExt.toolbarDelete"),
        icon: ic.trash,
        title: t("shellExt.toolbarDeleteSelected"),
        action: () => onRequestDelete?.(selected.map((task) => task.id)),
        disabled: !deleteState.enabled,
        variant: "delete",
      },
      {
        label: t("shellExt.toolbarCopy"),
        icon: ic.clipboardList,
        title: t("shellExt.toolbarCopyUrl"),
        action: () => {
          const urls = selected.map((d) => d.url).join("\n");
          if (urls) copyText(urls, selected.length > 1 ? "addresses" : "address");
        },
        disabled: selected.length === 0,
        variant: "copy",
      },
      {
        label: t("shellExt.toolbarAddUrl"),
        icon: ic.plus,
        title: t("shellExt.toolbarAddUrl"),
        action: onAddUrl,
        variant: "add-url",
      },
    ],
  ];

  return (
    <div className="dl-toolbar shrink-0" aria-label={t("shellExt.transferActions")}>
      {groups.map((grp, gi) => (
        <React.Fragment key={gi}>
          {gi > 0 && <div className="dl-toolbar-sep" />}
          <div className="dl-toolbar-group">
            {grp.map((b) => (
              <button
                key={b.title}
                title={b.title}
                onClick={b.disabled ? undefined : b.action}
                disabled={b.disabled}
                className={`dl-toolbar-btn btn-${b.variant}`}
                style={{ position: "relative" }}
              >
                <Icon d={b.icon} size={16} className="dl-toolbar-icon" />
                <span className="dl-toolbar-label">{b.label}</span>
                {b.badge !== undefined && b.badge > 0 && (
                  <span
                    style={{
                      position: "absolute",
                      top: 2,
                      right: 2,
                      background: "var(--accent)",
                      color: "var(--on-accent)",
                      borderRadius: "9px",
                      fontSize: "10px",
                      lineHeight: 1.1,
                      padding: "1px 5px",
                      pointerEvents: "none",
                      fontWeight: 700,
                      fontVariantNumeric: "tabular-nums",
                    }}
                  >
                    {b.badge}
                  </span>
                )}
              </button>
            ))}
          </div>
        </React.Fragment>
      ))}
    </div>
  );
});
