import { failureCode } from "../../lib/failureReason";
import React, { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { stageCountdownRemaining, type DownloadStatus, type HistoryStatus } from "../types";
import type { TaskState } from "../../api";
import { formatDuration } from "../../lib/format";

interface StatusBadgeProps {
  status: DownloadStatus | HistoryStatus;
  rawState?: TaskState;
  detailedStatus?: string;
  stage?: string;
  stageDetail?: Record<string, unknown>;
  stageEnteredAt?: number;
  error?: string;
  pausedReason?: string;
  /** Unix seconds when an engine-reported queue wait (cooldown, schedule) ends. */
  waitUntil?: number;
}

// Canonical lifecycle stage presentation. Colors key off the engine-owned
// stage taxonomy; detailedStatus is display text only, never matched on.
const STAGE_STYLE: Record<string, { c: string; bg: string; dot: boolean }> = {
  resolving_metadata: { c: "#38bdf8", bg: "rgba(56, 189, 248, 0.16)", dot: true },
  hoster_wait_timer: { c: "#fbbf24", bg: "rgba(251, 191, 36, 0.18)", dot: true },
  captcha_challenge_detected: { c: "#a78bfa", bg: "rgba(167, 139, 250, 0.18)", dot: true },
  captcha_solving: { c: "#a78bfa", bg: "rgba(167, 139, 250, 0.18)", dot: true },
  captcha_verifying: { c: "#a78bfa", bg: "rgba(167, 139, 250, 0.18)", dot: true },
  direct_link_acquired: { c: "var(--success)", bg: "rgba(52, 211, 153, 0.18)", dot: true },
  downloading: { c: "var(--accent-light)", bg: "rgba(0,120,212,0.18)", dot: true },
  verifying_integrity: { c: "#a78bfa", bg: "rgba(167, 139, 250, 0.18)", dot: true },
  unraring_pending: { c: "#c084fc", bg: "rgba(192, 132, 252, 0.18)", dot: true },
  unraring_extracting: { c: "#c084fc", bg: "rgba(192, 132, 252, 0.18)", dot: true },
  archive_cleanup: { c: "#c084fc", bg: "rgba(192, 132, 252, 0.18)", dot: true },
  archive_failed: { c: "var(--danger)", bg: "rgba(239,68,68,0.16)", dot: false },
  archive_needs_user: { c: "#fbbf24", bg: "rgba(251, 191, 36, 0.18)", dot: false },
  completed: { c: "var(--success)", bg: "rgba(20,174,92,0.14)", dot: false },
  failed: { c: "var(--danger)", bg: "rgba(239,68,68,0.16)", dot: false },
};

type ClockListener = (nowSeconds: number) => void;

const clockListeners = new Set<ClockListener>();
let clockTimerId: number | undefined;
let visibilityBound = false;

function notifyClockListeners(): void {
  const now = Date.now() / 1000;
  for (const listener of clockListeners) {
    listener(now);
  }
}

function stopClockTimer(): void {
  if (clockTimerId !== undefined) {
    window.clearInterval(clockTimerId);
    clockTimerId = undefined;
  }
}

function startClockTimer(): void {
  if (clockTimerId !== undefined || clockListeners.size === 0) return;
  if (typeof document !== "undefined" && document.hidden) return;
  clockTimerId = window.setInterval(notifyClockListeners, 1000);
}

function handleClockVisibilityChange(): void {
  if (typeof document === "undefined") return;
  if (document.hidden) {
    stopClockTimer();
  } else if (clockListeners.size > 0) {
    notifyClockListeners();
    startClockTimer();
  }
}

function subscribeSharedClock(listener: ClockListener): () => void {
  clockListeners.add(listener);
  if (!visibilityBound && typeof document !== "undefined") {
    document.addEventListener("visibilitychange", handleClockVisibilityChange);
    visibilityBound = true;
  }
  startClockTimer();
  return () => {
    clockListeners.delete(listener);
    if (clockListeners.size === 0) {
      stopClockTimer();
      if (visibilityBound && typeof document !== "undefined") {
        document.removeEventListener("visibilitychange", handleClockVisibilityChange);
        visibilityBound = false;
      }
    }
  };
}

export function StatusBadge({ status, rawState, detailedStatus, stage, stageDetail, stageEnteredAt, error, pausedReason, waitUntil }: StatusBadgeProps) {
  const { t } = useTranslation();
  // Tick once per second via a single shared clock while projecting an engine-timed wait.
  const [clock, setClock] = useState(() => Date.now() / 1000);
  const queuedWait = rawState === "queued" && typeof waitUntil === "number" && waitUntil > clock;
  const countingDown = (!!rawState && stage === "hoster_wait_timer") || queuedWait;
  useEffect(() => {
    if (!countingDown) return;
    setClock(Date.now() / 1000);
    return subscribeSharedClock(setClock);
  }, [countingDown]);

  let c = "var(--accent-light)";
  let bg = "rgba(0,120,212,0.18)";
  let label = t("downloads.status.downloading");
  let dot = false;

  const localizedPausedReason = pausedReason
    ? pausedReason.includes("Paused when MossDL closed")
      ? t("downloads.status.pausedOnClose")
      : pausedReason.includes("Partial file missing on disk")
        ? t("downloads.status.partialMissing")
        : pausedReason
    : "";

  if (rawState) {
    // Live countdown anchored to the engine stage entry timestamp.
    if (stage === "hoster_wait_timer") {
      const remaining = stageCountdownRemaining({ stage, stageDetail, stageEnteredAt }, clock);
      c = "#fbbf24";
      bg = "rgba(251, 191, 36, 0.18)";
      label = remaining !== null ? `${t("downloads.status.waitingTimer")} (${remaining}s)` : t("downloads.status.waitingTimer");
      dot = true;
    } else if (stage && STAGE_STYLE[stage]) {
      const style = STAGE_STYLE[stage];
      c = style.c;
      bg = style.bg;
      const staleDownloading =
        stage === "downloading" &&
        (rawState === "paused" || rawState === "needs_user" || rawState === "failed" || rawState === "completed");
      dot = style.dot && !staleDownloading;
      label = detailedStatus || stage;
    } else {
      switch (rawState) {
        case "pending_probe":
          c = "var(--ink-45)";
          bg = "var(--surface-08)";
          label = detailedStatus || t("downloads.status.waitingPart1");
          dot = false;
          break;
        case "resolving":
          c = "#38bdf8";
          bg = "rgba(56, 189, 248, 0.16)";
          label = detailedStatus || t("downloads.status.gettingMetadata");
          dot = true;
          break;
        case "preflight":
          c = "#38bdf8";
          bg = "rgba(56, 189, 248, 0.16)";
          label = detailedStatus || t("downloads.status.resolving");
          dot = true;
          break;
        case "queued":
          c = "var(--ink-45)";
          bg = "var(--surface-08)";
          label = queuedWait
            ? `${detailedStatus || t("downloads.status.waiting")} (${formatDuration(waitUntil! - clock)})`
            : detailedStatus || t("downloads.status.queued");
          dot = false;
          break;
        case "downloading":
          c = "var(--accent-light)";
          bg = "rgba(0,120,212,0.18)";
          label = detailedStatus || t("downloads.status.downloading");
          dot = true;
          break;
        case "verifying":
          c = "#a78bfa";
          bg = "rgba(167, 139, 250, 0.18)";
          label = detailedStatus || t("downloads.status.verifying");
          dot = true;
          break;
        case "postprocessing":
          c = "#c084fc";
          bg = "rgba(192, 132, 252, 0.18)";
          label = detailedStatus || t("downloads.status.extracting");
          dot = true;
          break;
        case "needs_user":
          c = "#fbbf24";
          bg = "rgba(251, 191, 36, 0.18)";
          label = detailedStatus || t("downloads.status.captcha");
          dot = true;
          break;
        case "retrying":
          c = "#f97316";
          bg = "rgba(249, 115, 22, 0.18)";
          label = detailedStatus || t("common.retry");
          dot = true;
          break;
        case "paused":
          c = "var(--warning)";
          bg = "rgba(245,158,11,0.16)";
          label = detailedStatus || (localizedPausedReason ? `${t("downloads.status.paused")}: ${localizedPausedReason}` : t("downloads.status.paused"));
          dot = false;
          break;
        case "completed":
          c = "var(--success)";
          bg = "rgba(20,174,92,0.14)";
          label = "Completed";
          dot = false;
          break;
        case "canceled":
          c = "var(--ink-35)";
          bg = "var(--surface-08)";
          label = "Cancelled";
          dot = false;
          break;
        case "failed":
          c = "var(--danger)";
          bg = "rgba(239,68,68,0.16)";
          label = detailedStatus || (error ? `Failed: ${error}` : "Failed");
          dot = false;
          break;
        default:
          label = detailedStatus || rawState;
          break;
      }
    }
  } else {
    const config = {
      downloading: { c: "var(--accent-light)", bg: "rgba(0,120,212,0.18)", label: detailedStatus || "Downloading", dot: true },
      paused: { c: "var(--warning)", bg: "rgba(245,158,11,0.16)", label: "Paused", dot: false },
      queued: { c: "var(--ink-40)", bg: "var(--surface-08)", label: detailedStatus || "Starting", dot: false },
      error: { c: "var(--danger)", bg: "rgba(239,68,68,0.16)", label: "Failed", dot: false },
      completed: { c: "var(--success)", bg: "rgba(20,174,92,0.14)", label: "Completed", dot: false },
      cancelled: { c: "var(--ink-35)", bg: "var(--surface-08)", label: "Cancelled", dot: false },
      failed: { c: "var(--danger)", bg: "rgba(239,68,68,0.16)", label: "Failed", dot: false },
      needs_user: { c: "var(--warning)", bg: "rgba(245,158,11,0.16)", label: "Action Needed", dot: true },
    }[status] || { c: "var(--ink-40)", bg: "var(--surface-08)", label: String(status), dot: false };
    c = config.c;
    bg = config.bg;
    label = config.label;
    dot = config.dot;
  }

  const failure = failureCode(rawState, stageDetail);
  const tooltip = failure ? [t(`errors.failure.${failure}.help`), error].filter(Boolean).join("\n") : error || pausedReason || label;

  return (
    <span
      className="inline-flex items-center gap-1 rounded-full px-2 py-0.5 shrink-0 max-w-full"
      title={tooltip}
      style={{
        background: bg,
        color: c,
        fontSize: "9.5px",
        fontWeight: 600,
        fontVariantNumeric: "tabular-nums",
        border: `1px solid color-mix(in srgb, ${c} 22%, transparent)`,
        whiteSpace: "nowrap",
        overflow: "hidden",
        textOverflow: "ellipsis",
      }}
    >
      {dot && <span className="w-1.5 h-1.5 rounded-full pulse-dot shrink-0" style={{ background: c }} />}
      <span className="truncate">{label}</span>
    </span>
  );
}
