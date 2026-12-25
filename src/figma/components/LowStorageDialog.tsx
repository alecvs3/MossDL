import React, { useEffect } from "react";
import { Icon, ic } from "../icons";
import { fmtBytes, type Download } from "../types";

export interface LowStorageInfo {
  destination: string;
  freeBytes: number;
  neededBytes: number;
  requiredBytes: number;
  reservedBytes: number;
  marginBytes: number;
  shortfallBytes: number;
}

export function isLowStorageTask(task: Download): boolean {
  return (
    (task.status === "needs_user" || task.rawState === "needs_user") &&
    task.user_action === "disk_space"
  );
}

export function readLowStorageInfo(task: Download): LowStorageInfo {
  const c = (task.user_challenge || {}) as Record<string, unknown>;
  const num = (key: string) => (typeof c[key] === "number" && Number.isFinite(c[key] as number) ? (c[key] as number) : 0);
  const destination = typeof c.destination === "string" && c.destination.trim()
    ? c.destination
    : task.destination || "";
  const freeBytes = num("free_bytes");
  const neededBytes = num("needed_bytes");
  return {
    destination,
    freeBytes,
    neededBytes,
    requiredBytes: num("required_bytes"),
    reservedBytes: num("reserved_bytes"),
    marginBytes: num("margin_bytes"),
    shortfallBytes: num("shortfall_bytes") || Math.max(0, neededBytes - freeBytes),
  };
}

function bytesToLabel(bytes: number): string {
  return fmtBytes(Math.max(0, bytes) / (1024 * 1024));
}

export interface LowStorageDialogProps {
  tasks: Download[];
  onKeepPaused: () => void;
  onOpenFolder?: (path: string) => void;
  onRetry: (ids: string[]) => void;
}

export function LowStorageDialog({ tasks, onKeepPaused, onOpenFolder, onRetry }: LowStorageDialogProps) {
  useEffect(() => {
    if (tasks.length === 0) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault();
        onKeepPaused();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [tasks.length, onKeepPaused]);

  if (tasks.length === 0) return null;

  const primary = readLowStorageInfo(tasks[0]);
  const title =
    tasks.length === 1
      ? "Not Enough Disk Space"
      : `Not Enough Space for ${tasks.length} Downloads`;
  const previewTasks = tasks.slice(0, 4);
  const extraCount = tasks.length - previewTasks.length;

  return (
    <div
      className="modal-overlay"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget) onKeepPaused();
      }}
    >
      <div
        className="modal-panel flex flex-col"
        role="alertdialog"
        aria-modal="true"
        aria-label={title}
        style={{ width: 460 }}
      >
        <div className="flex items-start gap-3 px-5 pt-4 pb-3">
          <div
            className="flex items-center justify-center shrink-0"
            style={{
              width: 30,
              height: 30,
              borderRadius: "var(--radius-control)",
              background: "rgba(245, 158, 11, 0.16)",
              color: "var(--warning)",
            }}
          >
            <Icon d={ic.alertTriangle} size={16} />
          </div>
          <div className="min-w-0 flex-1">
            <h2 style={{ margin: 0, fontSize: "13px", fontWeight: 700, color: "var(--ink-90)" }}>
              {title}
            </h2>
            <p style={{ margin: "4px 0 0", fontSize: "11.5px", color: "var(--ink-70)", lineHeight: 1.55 }}>
              {tasks.length === 1
                ? "This download was paused because the target drive does not have enough free space."
                : "These downloads were paused because the target drive does not have enough free space."}
            </p>
          </div>
        </div>

        <div className="px-5 pb-3 flex flex-col gap-2.5">
          <div
            className="px-3 py-2.5 flex flex-col gap-1.5"
            style={{
              fontSize: "11px",
              color: "var(--ink-70)",
              background: "var(--surface-03)",
              border: "1px solid var(--line-06)",
              borderRadius: "var(--radius-control)",
            }}
          >
            <div className="flex items-center justify-between gap-2">
              <span style={{ color: "var(--ink-55)" }}>Free space</span>
              <span style={{ fontWeight: 600, color: "var(--ink-90)" }}>{bytesToLabel(primary.freeBytes)}</span>
            </div>
            <div className="flex items-center justify-between gap-2">
              <span style={{ color: "var(--ink-55)" }}>Required</span>
              <span style={{ fontWeight: 600, color: "var(--ink-90)" }}>{bytesToLabel(primary.neededBytes)}</span>
            </div>
            {primary.reservedBytes > 0 && (
              <div className="flex items-center justify-between gap-2">
                <span style={{ color: "var(--ink-55)" }}>Reserved by active downloads</span>
                <span>{bytesToLabel(primary.reservedBytes)}</span>
              </div>
            )}
            <div className="flex items-center justify-between gap-2" style={{ borderTop: "1px solid var(--line-06)", paddingTop: 6, marginTop: 2 }}>
              <span style={{ color: "var(--warning)", fontWeight: 600 }}>Free up at least</span>
              <span style={{ color: "var(--warning)", fontWeight: 700 }}>{bytesToLabel(primary.shortfallBytes)}</span>
            </div>
          </div>

          {primary.destination && (
            <div style={{ fontSize: "11px", color: "var(--ink-55)", wordBreak: "break-all" }}>
              <span style={{ fontWeight: 600, color: "var(--ink-70)" }}>Folder: </span>
              {primary.destination}
            </div>
          )}

          <div className="flex flex-col gap-1" style={{ fontSize: "11px", color: "var(--ink-70)" }}>
            {previewTasks.map((task) => (
              <div key={task.id} className="truncate">
                • {task.name}
              </div>
            ))}
            {extraCount > 0 && (
              <div style={{ color: "var(--ink-55)" }}>+ {extraCount} more paused</div>
            )}
          </div>
        </div>

        <div
          className="dlg-footer flex items-center justify-between gap-2"
          style={{ borderTop: "1px solid var(--line-06)", background: "var(--surface-02)" }}
        >
          <div>
            {primary.destination && onOpenFolder && (
              <button
                type="button"
                className="dlg-button"
                onClick={() => onOpenFolder(primary.destination)}
              >
                <Icon d={ic.folder} size={12} />
                Open Folder
              </button>
            )}
          </div>
          <div className="flex items-center gap-2">
            <button type="button" className="dlg-button" onClick={onKeepPaused}>
              Keep Paused
            </button>
            <button
              type="button"
              autoFocus
              className="dlg-button primary"
              onClick={() => onRetry(tasks.map((t) => t.id))}
            >
              <Icon d={ic.play} size={12} />
              Retry
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}
