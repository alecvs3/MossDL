// Filter field folded into the empty tail of the Downloads column header.
// Collapsed it is a search icon; focus (click or the global Ctrl+F
// "focus-search" hotkey, which finds inputs by their "Filter" placeholder)
// grows it to a third of the table. It stays open while a filter is applied.
import React, { useRef } from "react";
import { Icon, ic } from "../icons";

export function DownloadsFind({ value, onChange }: { value: string; onChange: (next: string) => void }) {
  const inputRef = useRef<HTMLInputElement | null>(null);
  return (
    <div className="dl-find" data-active={value ? true : undefined} role="search">
      <button
        type="button"
        className="dl-find-icon"
        tabIndex={-1}
        aria-label="Filter downloads"
        title="Filter downloads (Ctrl+F)"
        onClick={() => inputRef.current?.focus()}
      >
        <Icon d={ic.search} size={12} />
      </button>
      <input
        ref={inputRef}
        value={value}
        onChange={(e) => onChange(e.target.value)}
        onKeyDown={(e) => {
          if (e.key !== "Escape") return;
          e.preventDefault();
          e.stopPropagation();
          onChange("");
          e.currentTarget.blur();
        }}
        placeholder="Filter downloads"
        aria-label="Filter downloads"
        spellCheck={false}
      />
      {value && (
        <button
          type="button"
          className="dl-find-clear"
          aria-label="Clear filter"
          title="Clear filter"
          onClick={() => {
            onChange("");
            inputRef.current?.focus();
          }}
        >
          <Icon d={ic.close} size={10} />
        </button>
      )}
    </div>
  );
}
