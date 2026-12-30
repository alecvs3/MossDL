import React from "react";
import { Icon, ic } from "../icons";
import { fmtBytes, type DownloadWithHistory } from "../types";
import { MiddleEllipsisText } from "../ui/MiddleEllipsis";
import { findNonResumableAtRisk } from "../../lib/pauseGuard";

export { findNonResumableAtRisk };

export interface PauseGuardRequest {
  /** All tasks the user asked to pause. */
  allTasks: DownloadWithHistory[];
  /** Subset of actively downloading tasks whose server reported Accept-Ranges: none and have progress > 0. */
  nonResumableTasks: DownloadWithHistory[];
  /** Subset of tasks that CAN be safely paused without losing progress. */
  safeTasks: DownloadWithHistory[];
}

export function NonResumablePauseGuard({
  request,
  onCancel,
  onPauseSafeOnly,
  onPauseAllAnyway,
}: {
  request: PauseGuardRequest | null;
  onCancel: () => void;
  onPauseSafeOnly: (safeIds: string[]) => void;
  onPauseAllAnyway: (allIds: string[]) => void;
}) {
  if (!request) return null;

  const atRiskMB = request.nonResumableTasks.reduce((sum, d) => sum + Math.max(0, d.downloaded), 0);
  const single = request.nonResumableTasks.length === 1 ? request.nonResumableTasks[0] : null;
  const hasSafe = request.safeTasks.length > 0;

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center p-4"
      style={{ background: "rgba(0,0,0,0.52)", backdropFilter: "blur(4px)" }}
      role="dialog"
      aria-modal="true"
      aria-label="Non-resumable download warning"
      onClick={onCancel}
    >
      <div
        className="w-full max-w-md rounded-xl p-4 shadow-2xl"
        style={{
          background: "var(--surface-solid, #151922)",
          border: "1px solid rgba(245,158,11,0.38)",
        }}
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-start gap-3">
          <div
            className="w-8 h-8 rounded-lg flex items-center justify-center shrink-0 mt-0.5"
            style={{ background: "rgba(245,158,11,0.16)", color: "var(--warning)" }}
          >
            <Icon d={ic.alertTriangle} size={16} />
          </div>
          <div className="min-w-0 flex-1">
            <h3 style={{ fontSize: "13px", fontWeight: 700, color: "var(--ink-90)" }}>
              {single
                ? "Pausing will lose progress"
                : `Pausing will lose progress on ${request.nonResumableTasks.length} downloads`}
            </h3>
            <p className="mt-1" style={{ fontSize: "11.5px", color: "var(--ink-70)", lineHeight: 1.45 }}>
              The server reported{" "}
              <code style={{ fontFamily: "var(--font-mono)", fontSize: "10.5px", color: "var(--warning)" }}>
                Accept-Ranges: none
              </code>
              . Pausing will discard{" "}
              <strong style={{ color: "var(--ink-90)" }}>{fmtBytes(atRiskMB)}</strong> already downloaded and restart
              from 0% when resumed.
            </p>
            {single ? (
              <div
                className="mt-2 px-2.5 py-1.5 rounded-md"
                style={{ background: "var(--surface-06)", border: "1px solid var(--line-07)" }}
              >
                <MiddleEllipsisText
                  text={single.name}
                  style={{ fontSize: "11px", fontWeight: 600, color: "var(--ink-85)" }}
                />
              </div>
            ) : (
              <div
                className="mt-2 px-2.5 py-1.5 rounded-md space-y-1 max-h-24 overflow-y-auto"
                style={{ background: "var(--surface-06)", border: "1px solid var(--line-07)" }}
              >
                {request.nonResumableTasks.slice(0, 5).map((task) => (
                  <div key={task.id} className="flex items-center justify-between gap-2">
                    <MiddleEllipsisText
                      text={task.name}
                      style={{ fontSize: "10.5px", color: "var(--ink-80)" }}
                    />
                    <span
                      className="shrink-0"
                      style={{ fontSize: "10px", fontFamily: "var(--font-mono)", color: "var(--warning)" }}
                    >
                      {fmtBytes(task.downloaded)}
                    </span>
                  </div>
                ))}
                {request.nonResumableTasks.length > 5 && (
                  <div style={{ fontSize: "10px", color: "var(--ink-45)" }}>
                    +{request.nonResumableTasks.length - 5} more non-resumable
                  </div>
                )}
              </div>
            )}
          </div>
        </div>

        <div className="mt-4 flex items-center justify-end gap-2">
          <button
            type="button"
            onClick={onCancel}
            className="px-3 py-1.5 rounded-md text-xs font-semibold cursor-pointer transition-colors"
            style={{ background: "var(--surface-10)", color: "var(--ink-85)" }}
          >
            Keep Downloading
          </button>
          {hasSafe && (
            <button
              type="button"
              onClick={() => onPauseSafeOnly(request.safeTasks.map((t) => t.id))}
              className="px-3 py-1.5 rounded-md text-xs font-semibold cursor-pointer transition-colors"
              style={{
                background: "rgba(59,130,246,0.18)",
                color: "var(--accent-light)",
                border: "1px solid rgba(59,130,246,0.32)",
              }}
            >
              Pause Resumable Only ({request.safeTasks.length})
            </button>
          )}
          <button
            type="button"
            onClick={() => onPauseAllAnyway(request.allTasks.map((t) => t.id))}
            className="px-3 py-1.5 rounded-md text-xs font-semibold cursor-pointer transition-colors"
            style={{
              background: "rgba(245,158,11,0.22)",
              color: "var(--warning)",
              border: "1px solid rgba(245,158,11,0.4)",
            }}
          >
            Pause Anyway
          </button>
        </div>
      </div>
    </div>
  );
}
