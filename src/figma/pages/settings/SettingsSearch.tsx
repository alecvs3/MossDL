// Settings search: the box at the top of the section list, and the results that
// replace the page while it has text. ↑/↓ move, Enter opens, Esc clears.
import React, { useRef } from "react";
import { useTranslation } from "react-i18next";
import { Icon, ic } from "../../icons";
import { Toggle } from "../../ui/SettingsControls";
import type { AppSettings, SettingsTab } from "../../types";
import type { SettingEntry, SettingsView } from "./settingsIndex";
import "./settingsSearch.css";

export function SettingsSearchBox({ query, onChange, onOpenFirst }: {
  query: string;
  onChange: (query: string) => void;
  onOpenFirst: () => void;
}) {
  const { t } = useTranslation();
  const ref = useRef<HTMLInputElement | null>(null);
  return (
    <label className="ss-box">
      <Icon d={ic.search} size={12} />
      <input
        ref={ref}
        data-search-input="true"
        value={query}
        onChange={(e) => onChange(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === "Escape" && query) { e.preventDefault(); e.stopPropagation(); onChange(""); }
          else if (e.key === "Enter") { e.preventDefault(); onOpenFirst(); }
          else if (e.key === "ArrowDown") {
            const first = document.querySelector<HTMLElement>("[data-setting-result]");
            if (first) { e.preventDefault(); first.focus(); }
          }
        }}
        placeholder={t("settingsExt.searchSettingsPlaceholder")}
        aria-label={t("settingsExt.searchSettingsPlaceholder")}
        spellCheck={false}
      />
      {query ? (
        <button type="button" className="ss-clear" aria-label={t("settingsExt.clearSearch")} title={t("settingsExt.clearSearchTitle")}
          onClick={() => { onChange(""); ref.current?.focus(); }}>
          <Icon d={ic.close} size={10} />
        </button>
      ) : <kbd>Ctrl F</kbd>}
    </label>
  );
}

export function SettingsResults({ query, results, tabs, settings, onOpen, onToggle }: {
  query: string;
  results: SettingEntry[];
  tabs: { id: SettingsView; icon: string; label: string }[];
  settings: AppSettings;
  onOpen: (entry: SettingEntry) => void;
  onToggle: (tab: SettingsTab, key: keyof AppSettings, value: boolean) => void;
}) {
  const { t } = useTranslation();
  const move = (e: React.KeyboardEvent) => {
    const all = [...document.querySelectorAll<HTMLElement>("[data-setting-result]")];
    const at = all.indexOf(document.activeElement as HTMLElement);
    if (at < 0) return;
    if (e.key === "ArrowDown") { e.preventDefault(); all[Math.min(at + 1, all.length - 1)].focus(); }
    if (e.key === "ArrowUp") { e.preventDefault(); (at === 0 ? document.querySelector<HTMLElement>(".ss-box input") : all[at - 1])?.focus(); }
  };
  if (!results.length) {
    return (
      <div className="ss-empty">
        <Icon d={ic.search} size={24} />
        <p>{t("settingsExt.searchNoMatches", { query: query.trim() })}</p>
      </div>
    );
  }
  // Best matches first, kept together by section.
  const groups = tabs
    .map((tab) => ({ tab, items: results.filter((r) => r.tab === tab.id), first: results.findIndex((r) => r.tab === tab.id) }))
    .filter((g) => g.items.length)
    .sort((a, b) => a.first - b.first);
  return (
    <div className="ss-results" onKeyDown={move}>
      <p className="ss-count" role="status">
        {results.length === 1
          ? t("settingsExt.searchResultOne", { count: results.length })
          : t("settingsExt.searchResultOther", { count: results.length })}
      </p>
      {groups.map(({ tab, items }) => (
        <section key={tab.id} aria-label={tab.label}>
          <h3><Icon d={tab.icon} size={11} /> {tab.label}</h3>
          {items.map((entry) => {
            const on = entry.toggle ? settings[entry.toggle] !== false && Boolean(settings[entry.toggle] ?? true) : false;
            return (
              <div key={`${entry.section}:${entry.label}`} className="ss-row">
                <button type="button" data-setting-result className="ss-open" onClick={() => onOpen(entry)}>
                  <span className="ss-label">{entry.label}</span>
                  <span className="ss-sub">{[entry.section !== tab.label && entry.section !== entry.label ? entry.section : "", entry.sub].filter(Boolean).join(" · ")}</span>
                </button>
                {entry.toggle && <Toggle on={on} label={entry.label} onToggle={() => onToggle(entry.tab as SettingsTab, entry.toggle!, !on)} />}
                <Icon d={entry.page ? ic.externalLink : ic.chevronRight} size={11} style={{ color: "var(--ink-25)", flexShrink: 0 }} />
              </div>
            );
          })}
        </section>
      ))}
    </div>
  );
}
