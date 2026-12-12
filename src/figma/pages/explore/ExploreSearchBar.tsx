// Explore's search bar: filters the tree as you type, with property filters
// (see exploreSearch.ts). Enter moves to the results; a pasted address explores.
import React, { useState } from "react";
import { useTranslation } from "react-i18next";
import { Icon, ic } from "../../icons";
import { ActionMenu } from "../../ui/ActionMenu";
import { asUrl, SEARCH_HELP } from "./exploreSearch";

export function ExploreSearchBar({ query, canEnter, inputRef, onChange, onExplore, onEnterResults }: {
  query: string;
  /** There are results to move into. */
  canEnter: boolean;
  inputRef: React.RefObject<HTMLInputElement | null>;
  onChange: (query: string) => void;
  onExplore: (url: string) => void;
  onEnterResults: () => void;
}) {
  const { t } = useTranslation();
  const [help, setHelp] = useState<{ x: number; y: number } | null>(null);
  const url = asUrl(query);

  const insert = (text: string) => {
    const next = `${query.trimEnd()}${query.trim() ? " " : ""}${text}`;
    onChange(next);
    const at = text === "\"\"" ? next.length - 1 : next.length;
    // After the menu has handed focus back and the new value is in the field.
    requestAnimationFrame(() => {
      inputRef.current?.focus();
      inputRef.current?.setSelectionRange(at, at);
    });
  };

  const onKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === "Escape" && query) {
      e.preventDefault();
      e.stopPropagation();
      onChange("");
    } else if (e.key === "Enter") {
      e.preventDefault();
      if (url) { onExplore(url); onChange(""); }
      else if (canEnter) onEnterResults();
    } else if (e.key === "ArrowDown" && canEnter) {
      e.preventDefault();
      onEnterResults();
    }
  };

  return (
    <>
      <label className="xp-url" role="search" title={url ? t("exploreExt.searchBarExploreTitle") : t("exploreExt.searchBarDefaultTitle")}>
        <Icon d={ic.search} size={13} />
        <input
          ref={inputRef}
          value={query}
          onChange={(e) => onChange(e.target.value)}
          onKeyDown={onKeyDown}
          placeholder={t("exploreExt.searchBarPlaceholder")}
          aria-label={t("exploreExt.searchBarAriaLabel")}
          spellCheck={false}
        />
        {query && (
          <button type="button" className="xp-recent-btn" title={t("exploreExt.searchBarClearTitle")} aria-label={t("exploreExt.searchBarClearAria")}
            onClick={() => { onChange(""); inputRef.current?.focus(); }}>
            <Icon d={ic.close} size={11} />
          </button>
        )}
        <button type="button" className="xp-recent-btn" title={t("exploreExt.searchBarFilters")} aria-label={t("exploreExt.searchBarFilters")} aria-haspopup="menu"
          onClick={(e) => {
            const r = (e.currentTarget.closest(".xp-url") as HTMLElement).getBoundingClientRect();
            setHelp({ x: r.left, y: r.bottom + 4 });
          }}>
          <Icon d={ic.info} size={12} />
        </button>
      </label>
      {help && (
        <ActionMenu x={help.x} y={help.y} label={t("exploreExt.searchBarFilters")} onClose={() => setHelp(null)}
          items={[
            { heading: t("exploreExt.searchBarNarrowHeading") },
            ...SEARCH_HELP.map((h) => ({ label: h.what, onSelect: () => insert(h.insert) })),
          ]} />
      )}
    </>
  );
}
