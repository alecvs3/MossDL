import React, { useEffect, useMemo, useState } from "react";
import { fetchSelectionAggregate, type SelectionAggregate } from "../../api";
import { formatBytes, formatDuration, formatSpeed } from "../../lib/format";
import { Icon, ic } from "../icons";
import type { DownloadWithHistory } from "../types";

const MB = 1024 * 1024;

function computeLocalAggregate(tasks: DownloadWithHistory[]): SelectionAggregate {
  let active_count = 0;
  let paused_count = 0;
  let completed_count = 0;
  let failed_count = 0;
  let queued_count = 0;
  let needs_user_count = 0;
  let total_bytes = 0;
  let downloaded_bytes = 0;
  let remaining_bytes = 0;
  let combined_speed_bps = 0;
  let longest_eta_seconds: number | null = null;
  let non_resumable_active_count = 0;
  let non_resumable_at_risk_bytes = 0;

  for (const d of tasks) {
    if (d.status === "completed") completed_count += 1;
    else if (d.status === "paused") paused_count += 1;
    else if (d.status === "error" || d.status === "cancelled") failed_count += 1;
    else if (d.status === "queued") queued_count += 1;
    else if (d.status === "needs_user") needs_user_count += 1;
    else active_count += 1;

    const sizeB = Math.max(0, Math.round(d.size * MB));
    const doneB = sizeB > 0 ? Math.min(sizeB, Math.max(0, Math.round(d.downloaded * MB))) : Math.max(0, Math.round(d.downloaded * MB));
    const remB = Math.max(0, sizeB - doneB);
    total_bytes += sizeB;
    downloaded_bytes += doneB;
    remaining_bytes += remB;

    if (d.status === "downloading") {
      const speedBps = Math.max(0, d.speed * MB);
      combined_speed_bps += speedBps;
      if (speedBps > 0 && remB > 0) {
        const eta = remB / speedBps;
        longest_eta_seconds = longest_eta_seconds === null ? eta : Math.max(longest_eta_seconds, eta);
      }
      if (d.acceptRanges === false && doneB > 0) {
        non_resumable_active_count += 1;
        non_resumable_at_risk_bytes += doneB;
      }
    }
  }

  const progress_percent =
    total_bytes > 0
      ? Math.min(100, Math.max(0, (downloaded_bytes / total_bytes) * 100))
      : tasks.length > 0 && completed_count === tasks.length
      ? 100
      : 0;

  return {
    count: tasks.length,
    active_count,
    paused_count,
    completed_count,
    failed_count,
    queued_count,
    needs_user_count,
    total_bytes,
    downloaded_bytes,
    remaining_bytes,
    progress_percent,
    combined_speed_bps,
    longest_eta_seconds,
    non_resumable_active_count,
    non_resumable_at_risk_bytes,
  };
}

export function MultiSelectionInspector({
  committedIds,
  tasks,
  open,
  onClose,
  onPause,
  onResume,
  onRetryFailed,
  onRemove,
}: {
  committedIds: string[];
  tasks: DownloadWithHistory[];
  open: boolean;
  onClose: () => void;
  onPause: () => void;
  onResume: () => void;
  onRetryFailed: () => void;
  onRemove: () => void;
}) {
  const [rustAgg, setRustAgg] = useState<SelectionAggregate | null>(null);
  const committedKey = committedIds.join(",");

  // Query pure-Rust `tasks_aggregate_summary` only on committed selection changes
  // (never during 60fps marquee drag).
  useEffect(() => {
    if (!open || committedIds.length < 2) {
      setRustAgg(null);
      return;
    }
    let cancelled = false;
    void fetchSelectionAggregate(committedIds)
      .then((res) => {
        if (!cancelled && res.count > 0) setRustAgg(res);
      })
      .catch(() => {
        // Local fallback remains authoritative if IPC is unavailable (e.g. unit tests)
      });
    return () => {
      cancelled = true;
    };
  }, [open, committedKey, tasks.length]);

  const localAgg = useMemo(() => computeLocalAggregate(tasks), [tasks]);
  const agg = rustAgg && rustAgg.count === tasks.length ? rustAgg : localAgg;

  if (!open || tasks.length < 2) return null;

  const pct = Math.round(agg.progress_percent);

  return (
    <div className="dl-sheet dl-sheet-open" onClick={(e) => e.stopPropagation()}>
      <div
        className="flex justify-center pt-2.5 pb-1 shrink-0 cursor-pointer select-none"
        onClick={onClose}
      >
        <div style={{ width: 36, height: 4, borderRadius: 2, background: "var(--surface-20)" }} />
      </div>

      <div
        className="relative flex items-center justify-between gap-2.5 px-4 pb-2.5 shrink-0"
        style={{ borderBottom: "1px solid var(--line-07)" }}
      >
        <div className="flex items-center gap-2 min-w-0">
          <Icon d={ic.layers} size={13} style={{ color: "var(--accent-light)" }} />
          <span style={{ fontSize: "12px", fontWeight: 700, color: "var(--ink-90)" }}>
            {agg.count} Downloads Selected
          </span>
          <div className="flex items-center gap-1.5 flex-wrap">
            {agg.active_count > 0 && (
              <span className="px-1.5 py-0.5 rounded" style={{ fontSize: "9.5px", background: "rgba(59,130,246,0.16)", color: "var(--accent-light)" }}>
                {agg.active_count} active
              </span>
            )}
            {agg.paused_count > 0 && (
              <span className="px-1.5 py-0.5 rounded" style={{ fontSize: "9.5px", background: "rgba(245,158,11,0.16)", color: "var(--warning)" }}>
                {agg.paused_count} paused
              </span>
            )}
            {agg.completed_count > 0 && (
              <span className="px-1.5 py-0.5 rounded" style={{ fontSize: "9.5px", background: "rgba(34,197,94,0.16)", color: "var(--success)" }}>
                {agg.completed_count} done
              </span>
            )}
            {agg.failed_count > 0 && (
              <span className="px-1.5 py-0.5 rounded" style={{ fontSize: "9.5px", background: "rgba(239,68,68,0.16)", color: "var(--danger)" }}>
                {agg.failed_count} failed
              </span>
            )}
          </div>
        </div>
        <button
          type="button"
          onClick={onClose}
          className="w-6 h-6 flex items-center justify-center rounded transition-colors"
          style={{ color: "var(--ink-35)" }}
          aria-label="Close aggregate inspector"
        >
          <Icon d={ic.close} size={12} />
        </button>

        <div className="dl-sheet-progress-track pointer-events-none">
          <div
            className="dl-sheet-progress-fill"
            data-status={agg.active_count > 0 ? "downloading" : agg.completed_count === agg.count ? "completed" : "paused"}
            style={{ width: `${pct}%` }}
          />
        </div>
      </div>

      <div className="px-4 py-3 space-y-3">
        <div className="grid grid-cols-3 gap-3">
          <div className="rounded-lg px-3 py-2" style={{ background: "var(--surface-05)", border: "1px solid var(--line-07)" }}>
            <div style={{ fontSize: "9.5px", fontWeight: 600, letterSpacing: "0.06em", textTransform: "uppercase", color: "var(--ink-40)" }}>
              Combined Size
            </div>
            <div className="mt-1" style={{ fontSize: "12.5px", fontWeight: 700, fontFamily: "var(--font-mono)", color: "var(--ink-90)" }}>
              {formatBytes(agg.downloaded_bytes)}{" "}
              <span style={{ color: "var(--ink-45)", fontWeight: 500 }}>/ {formatBytes(agg.total_bytes)}</span>
            </div>
            <div style={{ fontSize: "10px", color: "var(--ink-45)", fontFamily: "var(--font-mono)" }}>
              {pct}% complete · {formatBytes(agg.remaining_bytes)} left
            </div>
          </div>

          <div className="rounded-lg px-3 py-2" style={{ background: "var(--surface-05)", border: "1px solid var(--line-07)" }}>
            <div style={{ fontSize: "9.5px", fontWeight: 600, letterSpacing: "0.06em", textTransform: "uppercase", color: "var(--ink-40)" }}>
              Combined Speed
            </div>
            <div className="mt-1" style={{ fontSize: "12.5px", fontWeight: 700, fontFamily: "var(--font-mono)", color: agg.combined_speed_bps > 0 ? "var(--success)" : "var(--ink-60)" }}>
              {formatSpeed(agg.combined_speed_bps)}
            </div>
            <div style={{ fontSize: "10px", color: "var(--ink-45)" }}>
              {agg.active_count > 0 ? `Across ${agg.active_count} active` : "No active transfers"}
            </div>
          </div>

          <div className="rounded-lg px-3 py-2" style={{ background: "var(--surface-05)", border: "1px solid var(--line-07)" }}>
            <div style={{ fontSize: "9.5px", fontWeight: 600, letterSpacing: "0.06em", textTransform: "uppercase", color: "var(--ink-40)" }}>
              Longest ETA
            </div>
            <div className="mt-1" style={{ fontSize: "12.5px", fontWeight: 700, fontFamily: "var(--font-mono)", color: "var(--ink-90)" }}>
              {agg.longest_eta_seconds !== null ? formatDuration(agg.longest_eta_seconds) : "—"}
            </div>
            <div style={{ fontSize: "10px", color: "var(--ink-45)" }}>
              Slowest active transfer
            </div>
          </div>
        </div>

        {agg.non_resumable_active_count > 0 && (
          <div
            className="rounded-lg px-3 py-2 flex items-center gap-2"
            style={{ background: "rgba(245,158,11,0.1)", border: "1px solid rgba(245,158,11,0.28)", fontSize: "11px", color: "var(--warning)" }}
          >
            <Icon d={ic.alertTriangle} size={13} />
            <span>
              {agg.non_resumable_active_count} active download{agg.non_resumable_active_count > 1 ? "s are" : " is"} non-resumable (
              <strong>{formatBytes(agg.non_resumable_at_risk_bytes)}</strong> at risk if paused).
            </span>
          </div>
        )}

        <div className="flex items-center gap-2 pt-0.5">
          <button
            type="button"
            onClick={onPause}
            className="flex items-center gap-1.5 px-3 py-1.5 rounded text-xs font-medium cursor-pointer"
            style={{ background: "var(--surface-08)", color: "var(--ink-80)" }}
          >
            <Icon d={ic.pause} size={11} /> Pause
          </button>
          <button
            type="button"
            onClick={onResume}
            className="flex items-center gap-1.5 px-3 py-1.5 rounded text-xs font-medium cursor-pointer"
            style={{ background: "var(--surface-08)", color: "var(--ink-80)" }}
          >
            <Icon d={ic.play} size={11} /> Resume
          </button>
          {agg.failed_count > 0 && (
            <button
              type="button"
              onClick={onRetryFailed}
              className="flex items-center gap-1.5 px-3 py-1.5 rounded text-xs font-medium cursor-pointer"
              style={{ background: "var(--surface-08)", color: "var(--ink-80)" }}
            >
              <Icon d={ic.refreshCw} size={11} /> Retry Failed ({agg.failed_count})
            </button>
          )}
          <button
            type="button"
            onClick={onRemove}
            className="flex items-center gap-1.5 px-3 py-1.5 rounded text-xs font-medium cursor-pointer ml-auto"
            style={{ background: "rgba(239,68,68,0.12)", color: "var(--danger)" }}
          >
            <Icon d={ic.trash} size={11} /> Remove
          </button>
        </div>
      </div>
    </div>
  );
}
