import React, { useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import {
  DEV_PSEUDO_LANGUAGES,
  SUPPORTED_LANGUAGES,
  detectSystemLocale,
  getLanguageMeta,
  normalizeLanguageSetting,
  type LanguageOption,
} from "../../i18n/languages";
import { Icon, ic } from "../icons";

export interface LanguagePickerProps {
  /** Persisted language setting (`"auto"`, BCP-47 code, or legacy display name). */
  value: string;
  onChange: (nextCode: string) => void;
  /** `"compact"` renders a sleek globe pill (for Setup Wizard header / toolbars); `"full"` renders a settings control. */
  variant?: "compact" | "full";
  className?: string;
}

export function LanguagePicker({
  value,
  onChange,
  variant = "full",
  className = "",
}: LanguagePickerProps) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const containerRef = useRef<HTMLDivElement>(null);
  const searchRef = useRef<HTMLInputElement>(null);

  const normalized = normalizeLanguageSetting(value);
  const systemCode = useMemo(() => detectSystemLocale(), []);
  const systemMeta = useMemo(() => getLanguageMeta(systemCode), [systemCode]);
  const activeMeta = useMemo(
    () => (normalized === "auto" ? systemMeta : getLanguageMeta(normalized)),
    [normalized, systemMeta],
  );

  const allOptions = useMemo<readonly LanguageOption[]>(() => {
    const isDev = Boolean((import.meta as unknown as { env?: { DEV?: boolean } }).env?.DEV);
    return isDev ? [...SUPPORTED_LANGUAGES, ...DEV_PSEUDO_LANGUAGES] : SUPPORTED_LANGUAGES;
  }, []);

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return allOptions;
    return allOptions.filter(
      (opt) =>
        opt.nativeName.toLowerCase().includes(q) ||
        opt.englishName.toLowerCase().includes(q) ||
        opt.code.toLowerCase().includes(q) ||
        opt.searchTerms?.some((term) => term.toLowerCase().includes(q)),
    );
  }, [allOptions, query]);

  useEffect(() => {
    if (!open) return;
    const onPointerDown = (e: MouseEvent) => {
      if (containerRef.current && !containerRef.current.contains(e.target as Node)) {
        setOpen(false);
      }
    };
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.preventDefault();
        e.stopPropagation();
        setOpen(false);
      }
    };
    document.addEventListener("mousedown", onPointerDown);
    document.addEventListener("keydown", onKeyDown, true);
    requestAnimationFrame(() => searchRef.current?.focus());
    return () => {
      document.removeEventListener("mousedown", onPointerDown);
      document.removeEventListener("keydown", onKeyDown, true);
    };
  }, [open]);

  const handleSelect = (code: string) => {
    onChange(code);
    setOpen(false);
    setQuery("");
  };

  const buttonLabel =
    normalized === "auto"
      ? variant === "compact"
        ? activeMeta.nativeName
        : t("language.systemDefault", { language: systemMeta.nativeName })
      : activeMeta.nativeName;

  return (
    <div ref={containerRef} className={`relative inline-block ${className}`}>
      <button
        type="button"
        onClick={() => setOpen((prev) => !prev)}
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-label={t("language.switcherAria")}
        title={t("language.switcherAria")}
        className={
          variant === "compact"
            ? "inline-flex items-center gap-1.5 rounded-md border border-[var(--border)] bg-[var(--surface-2)] px-2.5 py-1 text-[12px] font-medium text-[var(--text-primary)] transition-colors hover:bg-[var(--surface-3)] cursor-pointer"
            : "win-select inline-flex min-w-[220px] items-center justify-between gap-2 text-start cursor-pointer"
        }
      >
        <span className="inline-flex items-center gap-1.5 truncate">
          <Icon d={ic.globe} size={13} style={{ color: "var(--accent)", flexShrink: 0 }} />
          <span className="truncate">{buttonLabel}</span>
        </span>
        <Icon
          d={ic.chevronDown}
          size={11}
          style={{
            opacity: 0.7,
            flexShrink: 0,
            transform: open ? "rotate(180deg)" : undefined,
            transition: "transform 120ms ease",
          }}
        />
      </button>

      {open && (
        <div
          role="listbox"
          aria-label={t("language.label")}
          className="fixed z-[1400] mt-1.5 w-[280px] overflow-hidden rounded-lg border border-[var(--border-strong)] bg-[var(--surface-menu)] shadow-2xl"
          style={(() => {
            const rect = containerRef.current?.getBoundingClientRect();
            if (!rect) return { backdropFilter: "blur(16px)" };
            const spaceBelow = window.innerHeight - rect.bottom - 12;
            const openUp = spaceBelow < 260 && rect.top > 280;
            const left = Math.max(8, Math.min(rect.right - 280, window.innerWidth - 288));
            return {
              backdropFilter: "blur(16px)",
              left,
              ...(openUp ? { bottom: window.innerHeight - rect.top + 6 } : { top: rect.bottom + 4 }),
            };
          })()}
        >
          <div className="border-b border-[var(--border)] p-2">
            <input
              ref={searchRef}
              type="text"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder={t("language.searchPlaceholder")}
              className="w-full rounded-md border border-[var(--border)] bg-[var(--surface-2)] px-2.5 py-1.5 text-[12px] text-[var(--text-primary)] placeholder:text-[var(--text-muted)] focus:border-[var(--accent)] focus:outline-none"
            />
          </div>

          <div className="max-h-[280px] overflow-y-auto p-1">
            {!query.trim() && (
              <button
                type="button"
                role="option"
                aria-selected={normalized === "auto"}
                onClick={() => handleSelect("auto")}
                className={`flex w-full items-center justify-between gap-2 rounded-md px-2.5 py-1.5 text-start text-[12px] transition-colors cursor-pointer ${
                  normalized === "auto"
                    ? "bg-[var(--accent-soft)] text-[var(--text-primary)] font-medium"
                    : "text-[var(--text-primary)] hover:bg-[var(--surface-2)]"
                }`}
              >
                <span className="truncate">
                  {t("language.systemDefault", { language: systemMeta.nativeName })}
                </span>
                {normalized === "auto" && (
                  <Icon d={ic.check} size={13} style={{ color: "var(--accent)", flexShrink: 0 }} />
                )}
              </button>
            )}

            {filtered.length === 0 ? (
              <div className="px-3 py-4 text-center text-[12px] text-[var(--text-muted)]">
                {t("language.noMatches")}
              </div>
            ) : (
              filtered.map((opt) => {
                const selected = normalized === opt.code;
                return (
                  <button
                    key={opt.code}
                    type="button"
                    role="option"
                    aria-selected={selected}
                    onClick={() => handleSelect(opt.code)}
                    className={`flex w-full items-center justify-between gap-2 rounded-md px-2.5 py-1.5 text-start text-[12px] transition-colors cursor-pointer ${
                      selected
                        ? "bg-[var(--accent-soft)] text-[var(--text-primary)] font-medium"
                        : "text-[var(--text-primary)] hover:bg-[var(--surface-2)]"
                    }`}
                  >
                    <span className="flex min-w-0 flex-col">
                      <span className="truncate">{opt.nativeName}</span>
                      <span className="truncate text-[11px] text-[var(--text-muted)]">
                        {opt.englishName}
                      </span>
                    </span>
                    <span className="flex items-center gap-1.5 shrink-0">
                      {opt.dir === "rtl" && (
                        <span className="rounded bg-[var(--surface-3)] px-1 py-0.5 text-[10px] font-medium text-[var(--text-muted)]">
                          {t("language.rtlBadge")}
                        </span>
                      )}
                      {selected && (
                        <Icon d={ic.check} size={13} style={{ color: "var(--accent)" }} />
                      )}
                    </span>
                  </button>
                );
              })
            )}
          </div>
        </div>
      )}
    </div>
  );
}
