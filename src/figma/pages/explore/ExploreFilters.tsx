// Explore's right-hand filter column: kind, hosts (several at
// once), size, grouping. Sections collapse; Reset clears every filter.
import React, { useState } from "react";
import { useTranslation } from "react-i18next";
import { Icon, ic } from "../../icons";
import { KINDS } from "../../../lib/fileKinds";
import { KindTile } from "../../ui/KindTile";
import { HostIcon } from "./ExploreRow";
import { initialView, type GroupBy, type SizeBucket, type ViewState } from "./exploreView";

const SIZES = [
  ["any", "exploreExt.filterSizeAny"],
  ["small", "exploreExt.filterSizeSmall"],
  ["medium", "exploreExt.filterSizeMedium"],
  ["large", "exploreExt.filterSizeLarge"],
] as const satisfies readonly (readonly [SizeBucket, string])[];
const GROUPS = [
  ["site", "exploreExt.filterGroupSite"],
  ["source", "exploreExt.filterGroupPage"],
  ["kind", "exploreExt.filterGroupFileType"],
  ["host", "exploreExt.filterGroupHost"],
] as const satisfies readonly (readonly [GroupBy, string])[];

function Section({ id, title, children, action }: { id: string; title: string; children: React.ReactNode; action?: React.ReactNode }) {
  const [open, setOpen] = useState(true);
  return (
    <div role="group" aria-labelledby={`xp-f-${id}`} className="xp-fsec">
      <div className="xp-fh">
        <button type="button" id={`xp-f-${id}`} className="xp-fh-toggle" aria-expanded={open} onClick={() => setOpen((v) => !v)}>
          {title}
          <span className={`xp-fh-chev${open ? " open" : ""}`} aria-hidden="true"><Icon d={ic.chevronDown} size={10} /></span>
        </button>
        {action}
      </div>
      {open && children}
    </div>
  );
}

export function ExploreFilters({ view, counts, onChange, describe, onDescribe }: {
  view: ViewState;
  counts: { kinds: Record<string, number>; hosts: Record<string, number> };
  onChange: (patch: Partial<ViewState>) => void;
  /** Whether the "What are you looking for?" box is shown. */
  describe: boolean;
  onDescribe: (on: boolean) => void;
}) {
  const { t } = useTranslation();
  const [hostQuery, setHostQuery] = useState("");
  const kinds = ["all", ...Object.keys(KINDS).filter((k) => counts.kinds[k])];
  const hosts = Object.entries(counts.hosts)
    .filter(([h]) => !hostQuery || h.includes(hostQuery.toLowerCase()))
    .sort((a, b) => b[1] - a[1]);
  const changed = view.kind !== "all" || view.hosts.length > 0 || view.size !== "any" || view.groupBy !== initialView.groupBy || view.showLow !== initialView.showLow;

  return (
    <aside className="xp-filters" aria-label={t("exploreExt.filtersLabel")}>
      <div className="xp-filters-head">
        <span><Icon d={ic.sliders} size={12} /> {t("exploreExt.filtersLabel")}</span>
        <button type="button" className="xp-fh-clear" disabled={!changed}
          onClick={() => { onChange({ kind: "all", hosts: [], size: "any", groupBy: initialView.groupBy, showLow: initialView.showLow }); setHostQuery(""); }}>
          {t("exploreExt.filtersReset")}
        </button>
      </div>
      <Section id="kind" title={t("exploreExt.filterGroupFileType")}>
        {kinds.map((k) => (
          <button key={k} type="button" className={`xp-fi${view.kind === k ? " on" : ""}`} aria-pressed={view.kind === k}
            onClick={() => onChange({ kind: k })}>
            {k === "all" ? <span className="xp-all-tile" aria-hidden="true"><Icon d={ic.layers} size={11} /></span> : <KindTile category={k} size={16} />}
            <span className="truncate">{k === "all" ? t("exploreExt.filtersAllFiles") : KINDS[k].label}</span>
            <span className="xp-count">{counts.kinds[k] ?? 0}</span>
          </button>
        ))}
      </Section>

      {Object.keys(counts.hosts).length > 0 && (
        <Section id="host" title={t("exploreExt.filterGroupHost")}
          action={view.hosts.length > 0 ? <button type="button" className="xp-fh-clear" onClick={() => onChange({ hosts: [] })}>{t("exploreExt.filtersClear")}</button> : undefined}>
          {Object.keys(counts.hosts).length > 6 && (
            <label className="xp-filter-q small">
              <Icon d={ic.search} size={11} />
              <input value={hostQuery} onChange={(e) => setHostQuery(e.target.value)} placeholder={t("exploreExt.filtersFilterHosts")} aria-label={t("exploreExt.filtersFilterHosts")} />
            </label>
          )}
          {hosts.map(([host, n]) => {
            const on = view.hosts.includes(host);
            return (
              <button key={host} type="button" className={`xp-fi${on ? " on" : ""}`} role="checkbox" aria-checked={on}
                title={t("exploreExt.filtersPickHosts")}
                onClick={() => onChange({ hosts: on ? view.hosts.filter((h) => h !== host) : [...view.hosts, host] })}>
                <span className={`xp-mini-check${on ? " on" : ""}`} aria-hidden="true" />
                <HostIcon host={host} size={14} />
                <span className="truncate">{host}</span>
                <span className="xp-count">{n}</span>
              </button>
            );
          })}
        </Section>
      )}

      <Section id="size" title={t("exploreExt.filtersSize")}>
        <div role="radiogroup" aria-label={t("exploreExt.filtersSize")}>
          {SIZES.map(([id, labelKey]) => (
            <button key={id} type="button" role="radio" aria-checked={view.size === id} className={`xp-fi${view.size === id ? " on" : ""}`}
              onClick={() => onChange({ size: id })}>
              <span className={`xp-radio${view.size === id ? " on" : ""}`} aria-hidden="true" />
              <span className="truncate">{t(labelKey)}</span>
            </button>
          ))}
        </div>
      </Section>

      <Section id="group" title={t("exploreExt.filtersGroupBy")}>
        <select className="xp-select" value={view.groupBy} onChange={(e) => onChange({ groupBy: e.target.value as GroupBy })} aria-label={t("exploreExt.filtersGroupBy")}>
          {GROUPS.map(([id, labelKey]) => <option key={id} value={id}>{t(labelKey)}</option>)}
        </select>
        <button type="button" className="xp-fi" role="switch" aria-checked={view.showLow} onClick={() => onChange({ showLow: !view.showLow })}>
          <span className="truncate">{t("exploreExt.filtersShowLowConfidence")}</span>
          <span className={`xp-switch${view.showLow ? " on" : ""}`} aria-hidden="true" />
        </button>
        <button type="button" className="xp-fi" role="switch" aria-checked={describe} title={t("exploreExt.requestTitle")} onClick={() => onDescribe(!describe)}>
          <span className="truncate">{t("exploreExt.requestSwitch")}</span>
          <span className={`xp-switch${describe ? " on" : ""}`} aria-hidden="true" />
        </button>
      </Section>
    </aside>
  );
}
