// Explore's search bar: filters the tree as you type, with property filters
// (see exploreSearch.ts). Enter moves to the results; a pasted address explores.
import React, { useState } from "react";
import { Icon, ic } from "../../icons";
import { ActionMenu } from "../../ui/ActionMenu";
import { asUrl, SEARCH_HELP } from "./exploreSearch";

export function ExploreSearchBar({ query, found, total, inputRef, onChange, onExplore, onEnterResults }: {
  query: string;
  found: number;
  total: number;
  inputRef: React.RefObject<HTMLInputElement | null>;
  onChange: (query: string) => void;
  onExplore: (url: string) => void;
  onEnterResults: () => void;
}) {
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
      else if (found) onEnterResults();
    } else if (e.key === "ArrowDown" && found) {
      e.preventDefault();
      onEnterResults();
    }
  };

  return (
    <div className="xp-search" role="search">
      <label className="xp-url">
        <Icon d={ic.search} size={13} />
        <input
          ref={inputRef}
          value={query}
          onChange={(e) => onChange(e.target.value)}
          onKeyDown={onKeyDown}
          placeholder="Search names, sites, types, sizes…"
          aria-label="Search everything in Explore"
          spellCheck={false}
        />
        {query ? (
          <>
            <span className="xp-search-count" role="status">{url ? "Enter to explore" : `${found} of ${total}`}</span>
            <button type="button" className="xp-recent-btn" title="Clear search (Esc)" aria-label="Clear search"
              onClick={() => { onChange(""); inputRef.current?.focus(); }}>
              <Icon d={ic.close} size={11} />
            </button>
          </>
        ) : <kbd>Ctrl F</kbd>}
        <button type="button" className="xp-recent-btn" title="Search filters" aria-label="Search filters" aria-haspopup="menu"
          onClick={(e) => {
            const r = (e.currentTarget.closest(".xp-url") as HTMLElement).getBoundingClientRect();
            setHelp({ x: r.right - 320, y: r.bottom + 4 });
          }}>
          <Icon d={ic.info} size={12} />
        </button>
      </label>
      {help && (
        <ActionMenu x={help.x} y={help.y} label="Search filters" onClose={() => setHelp(null)}
          items={[
            { heading: "Narrow the search" },
            ...SEARCH_HELP.map((h) => ({ label: h.what, onSelect: () => insert(h.insert) })),
          ]} />
      )}
    </div>
  );
}
