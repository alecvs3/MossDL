// Totals under the Downloads list: how many are in each state, the total
// size, and the combined speed. Every number comes from the engine's tasks.
import React from "react";
import { useTranslation } from "react-i18next";
import type { DownloadWithHistory } from "../types";
import { BYTES_PER_MB, isGenuinelyDownloading } from "../types";
import { formatBytes, formatSpeed } from "../../lib/format";
import { isSolving, isWaitingForUser } from "../../lib/stopReason";
import { Icon, ic } from "../icons";

export function DownloadsStatusBar({ downloads, selectedCount }: { downloads: DownloadWithHistory[]; selectedCount: number }) {
  const { t } = useTranslation();
  if (!downloads.length) return null;
  const count = (pred: (d: DownloadWithHistory) => boolean) => downloads.filter(pred).length;
  const active = downloads.filter(isGenuinelyDownloading);
  const parts: [number, string, string?][] = [
    [active.length, t("downloads.status.downloading").toLowerCase(), "active"],
    [count((d) => d.status === "queued"), t("downloads.status.queued").toLowerCase()],
    [count(isSolving), t("downloads.status.resolving").toLowerCase()],
    [count(isWaitingForUser), t("downloads.status.needsYou").toLowerCase()],
    [count((d) => d.status === "paused"), t("downloads.status.paused").toLowerCase()],
    [count((d) => d.status === "completed"), t("downloads.status.completed").toLowerCase()],
    [count((d) => d.status === "error"), t("downloads.status.failed").toLowerCase(), "bad"],
  ];
  // The desktop projection represents size and speed in MiB and MiB/s.
  const total = downloads.reduce((sum, d) => sum + (d.size || 0), 0) * BYTES_PER_MB;
  const speed = active.reduce((sum, d) => sum + (d.speed || 0), 0) * BYTES_PER_MB;
  return (
    <div className="dl-status" role="status" aria-live="off">
      <span>
        {t("common.itemCount", { count: downloads.length })}
        {selectedCount ? ` (${t("common.selectedCount", { count: selectedCount })})` : ""}
      </span>
      {parts.filter(([n]) => n > 0).map(([n, label, tone]) => (
        <span key={label} className={tone ? `dl-status-${tone}` : undefined}>{n} {label}</span>
      ))}
      {total > 0 && <span data-bidi="ltr">{formatBytes(total)}</span>}
      <span className="grow" />
      <span className="dl-status-speed" data-bidi="ltr" title={t("downloads.columns.speed")}>
        <Icon d={ic.download} size={11} /> {speed > 0 ? formatSpeed(speed) : "—"}
      </span>
    </div>
  );
}
