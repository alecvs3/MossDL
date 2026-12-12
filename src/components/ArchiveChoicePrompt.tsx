import React, { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import type { ArchiveChoice } from "../lib/engineEvents";

export function ArchiveChoicePrompt({
  choice,
  onExtract,
  onKeep,
}: {
  choice: ArchiveChoice;
  onExtract: () => Promise<void>;
  onKeep: () => void;
}) {
  const { t } = useTranslation();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const name = choice.inputPath.split(/[/\\]/).pop() || choice.inputPath;

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !busy) {
        e.preventDefault();
        onKeep();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [busy, onKeep]);

  const handleExtract = async () => {
    setBusy(true);
    setError(null);
    try {
      await onExtract();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div
      className="modal-overlay"
      onMouseDown={(e) => {
        if (!busy && e.target === e.currentTarget) onKeep();
      }}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-label={t("exploreExt.archiveChoiceAriaLabel")}
        className="modal-panel flex flex-col gap-3 p-4"
        style={{ width: "min(420px, calc(100vw - 32px))" }}
      >
        <div>
          <h2 style={{ fontSize: "13px", fontWeight: 700, color: "var(--ink-90)", margin: 0 }}>
            {t("exploreExt.archivePackageReady")}
          </h2>
          <p style={{ fontSize: "11px", color: "var(--ink-60)", margin: "4px 0 0", lineHeight: 1.5 }}>
            {t("exploreExt.archiveFinishedPrefix")}{" "}
            <strong style={{ color: "var(--ink-80)" }}>{name}</strong>{" "}
            {t("exploreExt.archiveFinishedSuffix")}
          </p>
          <p style={{ fontSize: "10px", color: "var(--ink-40)", margin: "6px 0 0", wordBreak: "break-all" }}>
            {choice.inputPath}
          </p>
        </div>
        {error && (
          <p role="alert" style={{ fontSize: "10.5px", color: "var(--danger)", margin: 0 }}>
            {error}
          </p>
        )}
        <div className="flex items-center justify-end gap-2 pt-1">
          <button
            type="button"
            onClick={onKeep}
            disabled={busy}
            className="dlg-button"
          >
            {t("exploreExt.archiveKeep")}
          </button>
          <button
            type="button"
            onClick={() => void handleExtract()}
            disabled={busy}
            className="dlg-button primary"
          >
            {busy ? t("exploreExt.archiveExtracting") : t("exploreExt.archiveExtractNow")}
          </button>
        </div>
      </div>
    </div>
  );
}
