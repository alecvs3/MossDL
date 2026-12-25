// One Explore row. Levels are told apart by shape, not by margin lines:
// site/page rows are bands with a favicon tile and a summary, groups are
// small headings, files are indented with a muted file-type tile.
import React from "react";
import { useTranslation } from "react-i18next";
import i18n from "../../../i18n";
import { formatBytes } from "../../../lib/format";
import { Icon, ic } from "../../icons";
import { SiteIcon } from "../../ui/SiteIcon";
import { KindTile, SiteTile } from "../../ui/KindTile";
import { ColumnCells, type ColumnLayout } from "../../ui/ColumnHeader";
import type { LinkProbeOutcome } from "../../../api";
import type { ExploreNode } from "./exploreModel";
import { reasonText } from "./exploreAsks";
import { knownReasons, REASON_KEY } from "./exploreRated";
import { REFUSING_KEY } from "./exploreRefusing";
import type { CheckState, Row, summarize } from "./exploreView";

const TYPE_ICON: Partial<Record<ExploreNode["type"], string>> = {
  button: ic.cursor, step: ic.step, folder: ic.folder, link: ic.link,
};
const TYPE_WORD_KEY = {
  site: "exploreExt.rowTypeSite",
  source: "exploreExt.rowTypePage",
  group: "exploreExt.rowTypeGroup",
  button: "exploreExt.rowTypeButton",
  step: "exploreExt.rowTypeStep",
  folder: "exploreExt.rowTypeFolder",
  link: "exploreExt.rowTypeLink",
  file: "exploreExt.rowTypeFile",
} as const satisfies Record<ExploreNode["type"], string>;
const INDENT = 18;

export function HostIcon({ host, size = 14 }: { host?: string; size?: number }) {
  return host ? <SiteIcon host={host} size={size} /> : null;
}

export function ago(ms?: number): string {
  if (!ms) return "";
  const s = Math.max(0, Math.round((Date.now() - ms) / 1000));
  if (s < 45) return i18n.t("exploreExt.timeJustNow");
  if (s < 3600) return i18n.t("exploreExt.timeMinAgo", { count: Math.round(s / 60) });
  if (s < 86400) return i18n.t("exploreExt.timeHourAgo", { count: Math.round(s / 3600) });
  return i18n.t("exploreExt.timeDayAgo", { count: Math.round(s / 86400) });
}

export const ExploreRow = React.memo(function ExploreRow({
  row, columns, check, directlySelected, open, focused, fresh, queued, refusing, probe, summary, onToggleOpen, onCheck, onPrimary, onMenu, onShowPage,
  canDownloadFolder, onRowMouseDown, onRowDoubleClick, onRowContextMenu,
}: {
  row: Row;
  columns: ColumnLayout;
  check: CheckState;
  directlySelected?: boolean;
  open: boolean;
  focused: boolean;
  queued: boolean;
  /** What this mirror's host wants right now. */
  refusing?: keyof typeof REFUSING_KEY;
  /** Optional live HEAD/Range probe result from transfer-core `probe_links`. */
  probe?: LinkProbeOutcome;
  /** Appeared while the page was open. */
  fresh: boolean;
  /** Totals for header rows (site, page, group). */
  summary?: ReturnType<typeof summarize>;
  canDownloadFolder?: boolean;
  onToggleOpen: (n: ExploreNode) => void;
  onCheck: (n: ExploreNode, e: React.MouseEvent) => void;
  onPrimary: (n: ExploreNode) => void;
  onMenu: (n: ExploreNode, e: React.MouseEvent) => void;
  onShowPage: (n: ExploreNode) => void;
  onRowMouseDown?: (n: ExploreNode, e: React.MouseEvent) => void;
  onRowDoubleClick?: (n: ExploreNode, e: React.MouseEvent) => void;
  onRowContextMenu?: (n: ExploreNode, e: React.MouseEvent) => void;
}) {
  const { t } = useTranslation();
  const n = row.node;
  const header = n.type === "site" || n.type === "source";
  // Prefer a real folder/page title over the URL path; fall back to path only when untitled.
  const normLabel = n.label.trim().toLowerCase().replace(/^www\./, "");
  const hasRealTitle = Boolean(normLabel && normLabel !== (n.host || "").toLowerCase() && n.label !== n.url);
  const pathLabel = n.type === "source" && row.depth > 0 && n.sub ? n.sub.replace(/^[^/]+\//, "/") : null;
  const title = hasRealTitle ? n.label : (pathLabel ?? n.label);
  const rowSelected = check === "on" && (directlySelected ?? true);
  const hasKids = n.children.length > 0 || Boolean(n.busy);
  const canFollow = Boolean(n.followable && n.type !== "file");
  const canDownload = n.type === "file" && Boolean(n.url);
  const canPrimary = canFollow || canDownload || (header && (Boolean(summary?.files) || Boolean(canDownloadFolder))) || (n.type === "folder" && Boolean(canDownloadFolder));
  const primaryLabel = canFollow
    ? t("exploreExt.rowFollow")
    : header
      ? t("exploreExt.rowDownloadBestMatch")
      : n.type === "folder"
        ? t("exploreExt.rowDownloadAllParts")
        : t("exploreExt.rowAddToDownloads");
  const size = n.size ?? probe?.size_bytes ?? (header && summary?.size ? summary.size : null);
  const match = n.match ?? (header ? summary?.best : undefined);
  const label = [
    t(TYPE_WORD_KEY[n.type]),
    n.label,
    size ? formatBytes(size) : n.sizeText,
    n.host,
    match ? t("exploreExt.rowMatchPercent", { match }) : "",
    queued ? t("exploreExt.rowInDownloadsLower") : "",
    refusing ? t(REFUSING_KEY[refusing]) : "",
  ]
    .filter(Boolean).join(", ");

  const icon = header ? (
    <SiteTile>{n.host ? <SiteIcon host={n.host} size={14} /> : <Icon d={ic.link} size={13} />}</SiteTile>
  ) : n.type === "group" ? null : n.type === "file" ? (
    <KindTile category={n.kind} />
  ) : (
    <span className="xp-ico" aria-hidden="true"><Icon d={TYPE_ICON[n.type] ?? ic.link} size={14} /></span>
  );

  return (
    <div
      id={`xr-${n.id}`}
      className={`dt-row xp-row xp-${n.type}${rowSelected ? " selected" : ""}${focused ? " focused" : ""}${n.low ? " low" : ""}${n.best ? " best" : ""}${fresh ? " fresh" : ""}${refusing ? " refusing" : ""}${open ? " open" : ""}${row.depth ? " nested" : ""}`}
      role="row"
      aria-level={row.depth + 1}
      aria-expanded={hasKids ? open : undefined}
      aria-selected={rowSelected}
      aria-label={label}
      data-row-id={n.id}
      onMouseDown={onRowMouseDown ? (e) => onRowMouseDown(n, e) : undefined}
      onDoubleClick={onRowDoubleClick ? (e) => onRowDoubleClick(n, e) : undefined}
      onContextMenu={onRowContextMenu ? (e) => onRowContextMenu(n, e) : undefined}
    >
      <ColumnCells
        layout={columns}
        cells={{
          select: (
            <span
              className={`xp-check ${check}`}
              data-check
              onMouseDown={(e) => { e.preventDefault(); e.stopPropagation(); onCheck(n, e); }}
              title={check === "on" ? t("exploreExt.rowUnselect") : t("exploreExt.rowSelect")}
              aria-hidden="true"
            />
          ),
          name: (
            <div className="xp-name" style={{ paddingLeft: row.depth * INDENT }}>
              <span
                className={`xp-chev${hasKids ? "" : " none"}${open ? " open" : ""}`}
                onMouseDown={(e) => { e.stopPropagation(); if (hasKids) onToggleOpen(n); }}
                title={open ? t("exploreExt.rowCollapse") : t("exploreExt.rowExpand")}
                aria-hidden="true"
              >
                <Icon d={ic.chevronRight} size={10} />
              </span>
              {icon}
              <span className="xp-label" title={[title, n.hostName, n.url].filter(Boolean).join("\n")}>{title}</span>
              {fresh && <span className="xp-new">{t("exploreExt.rowNew")}</span>}
              {n.best && <span className="xp-star" title={t("exploreExt.rowBestMatch")} aria-label={t("exploreExt.rowBestMatch")}>★</span>}
              {header && summary && (
                <span className="xp-count-chip">
                  {summary.pages ? `${t("exploreExt.rowPageCount", { count: summary.pages })} · ` : ""}{t("exploreExt.rowFileCount", { count: summary.files })}
                </span>
              )}
              {n.type === "group" && <span className="xp-count-chip">{n.children.length}</span>}
              {n.via && n.type === "source" && <span className={`xp-tag${n.via === "Captured" ? " info" : ""}`}>{n.via}</span>}
              {queued && <span className="xp-tag ok"><Icon d={ic.check} size={9} /> {t("exploreExt.rowInDownloads")}</span>}
              {probe?.is_trap_exe && (
                <span className="xp-tag danger" title="Tiny executable stub — possible ad trap">Trap .exe</span>
              )}
              {probe && !probe.is_trap_exe && !probe.alive && (
                <span className="xp-tag danger" title={probe.error || (probe.status ? `HTTP ${probe.status}` : "Unreachable")}>Dead</span>
              )}
              {probe && !probe.is_trap_exe && probe.alive && (
                <span className="xp-tag ok" title={`${probe.latency_ms} ms${probe.accept_ranges ? " · Resumable" : ""}`}>
                  Live · {probe.latency_ms}ms
                </span>
              )}
              {refusing && <span className="xp-tag">{t(REFUSING_KEY[refusing])}</span>}
              {n.tag && <span className={`xp-tag ${n.tag.tone}`} title={n.tag.text}>{n.tag.text}</span>}
              {n.sub && title !== pathLabel && <span className="xp-sub" title={n.sub}>{n.sub}</span>}
              {n.busy && <><span className="xp-spin" aria-hidden="true" /><span className="xp-sub">{n.busy}</span></>}
              {!n.busy && n.followable && n.type !== "file" && <span className="xp-hint">{t("exploreExt.rowDoubleClickFollow")}</span>}
              {!n.busy && !n.followable && n.terminalReason && n.type !== "file" && !header && <span className="xp-hint">{reasonText(n.terminalReason, t)}</span>}
              {!n.busy && n.type === "file" && !queued && <span className="xp-hint">{t("exploreExt.rowDoubleClickDownload")}</span>}
            </div>
          ),
          kind: n.ext ? <span className="xp-kind">{n.ext}</span> : null,
          size: <span className="xp-num">{size ? formatBytes(size) : n.sizeText ?? ""}</span>,
          host: n.host && n.type !== "group" ? (
            <span className="xp-host"><HostIcon host={n.host} /><span className="truncate">{n.host}</span></span>
          ) : null,
          match: match ? (
            <span className={`xp-match${match >= 85 ? " hi" : ""}`} title={n.chance == null ? t("exploreExt.rowMatchPercent", { match })
              : [t("exploreExt.requestChance", { match }), ...knownReasons(n.reasons).map((r) => t(REASON_KEY[r]))].join("\n")}>
              <span className="xp-bar" aria-hidden="true"><span style={{ width: `${match}%` }} /></span>
              <b>{match}%</b>
            </span>
          ) : null,
          added: n.type === "group" ? null : <span className="xp-when" title={n.addedAt ? new Date(n.addedAt).toLocaleString() : undefined}>{ago(n.addedAt)}</span>,
          url: n.url ? <span className="xp-sub truncate" title={n.url}>{n.url}</span> : null,
          actions: n.type === "group" ? null : (
            <span className="xp-acts">
              {canPrimary && (
                <button type="button" className="xp-act-primary" tabIndex={-1} title={primaryLabel} aria-label={primaryLabel}
                  onClick={(e) => { e.stopPropagation(); onPrimary(n); }}>
                  <Icon d={canFollow ? ic.play : ic.download} size={12} />
                </button>
              )}
              {n.stuck && !n.busy && (
                <button type="button" tabIndex={-1} title={t("exploreExt.pageShow")} aria-label={t("exploreExt.pageShow")}
                  onClick={(e) => { e.stopPropagation(); onShowPage(n); }}>
                  <Icon d={ic.eye} size={12} />
                </button>
              )}
              <button type="button" className="xp-act-menu" tabIndex={-1} title={t("exploreExt.rowMoreActionsTitle")} aria-label={t("exploreExt.rowMoreActionsAria")}
                onClick={(e) => { e.stopPropagation(); onMenu(n, e); }}>
                <Icon d={ic.dots} size={12} />
              </button>
            </span>
          ),
        }}
      />
    </div>
  );
});
