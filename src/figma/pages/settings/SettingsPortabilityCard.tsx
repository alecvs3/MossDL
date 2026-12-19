import React, { useState } from "react";
import { useTranslation } from "react-i18next";
import {
  deleteMissingTasks,
  findMissingTasks,
  settingsExport,
  settingsImportApply,
  settingsImportPreview,
  type SettingDiffEntry,
} from "../../../api";
import { SectionLabel, SettingRow } from "../../ui/SettingsControls";

type Props = {
  onSettingsImported?: () => void;
};

export function SettingsPortabilityCard({ onSettingsImported }: Props) {
  const { t } = useTranslation();
  const [status, setStatus] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [importOpen, setImportOpen] = useState(false);
  const [importText, setImportText] = useState("");
  const [diffs, setDiffs] = useState<SettingDiffEntry[] | null>(null);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [missingIds, setMissingIds] = useState<string[] | null>(null);
  const [busy, setBusy] = useState(false);

  const keyOf = (d: SettingDiffEntry) => `${d.section}.${d.key}`;

  async function handleCopyExport() {
    setBusy(true);
    setError(null);
    setStatus(null);
    try {
      const res = await settingsExport();
      await navigator.clipboard.writeText(res.text);
      setStatus(t("settingsPortability.copied"));
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(false);
    }
  }

  async function handlePreviewImport() {
    if (!importText.trim()) return;
    setBusy(true);
    setError(null);
    setStatus(null);
    try {
      const res = await settingsImportPreview(importText);
      setDiffs(res.diffs);
      setSelected(new Set(res.diffs.filter((d) => d.default_checked).map(keyOf)));
      if (res.diffs.length === 0) {
        setStatus(t("settingsPortability.noChanges"));
      }
    } catch (e) {
      setError(String(e));
      setDiffs(null);
    } finally {
      setBusy(false);
    }
  }

  async function handleApplyImport() {
    if (!diffs || selected.size === 0) return;
    setBusy(true);
    setError(null);
    try {
      const chosen = diffs
        .filter((d) => selected.has(keyOf(d)))
        .map((d) => ({ section: d.section, key: d.key }));
      const res = await settingsImportApply(importText, chosen);
      setStatus(t("settingsPortability.appliedCount", { count: res.applied_count }));
      setDiffs(null);
      setImportText("");
      setImportOpen(false);
      onSettingsImported?.();
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(false);
    }
  }

  async function handleCheckMissing() {
    setBusy(true);
    setError(null);
    setStatus(null);
    try {
      const res = await findMissingTasks();
      setMissingIds(res.missing_ids);
      if (res.missing_ids.length === 0) {
        setStatus(t("settingsPortability.noneMissing", { checked: res.checked }));
      }
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(false);
    }
  }

  async function handleDeleteMissing() {
    if (!missingIds || missingIds.length === 0) return;
    setBusy(true);
    setError(null);
    try {
      const res = await deleteMissingTasks(missingIds);
      setMissingIds(null);
      setStatus(t("settingsPortability.removedMissing", { count: res.deleted_count }));
      onSettingsImported?.();
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      <SectionLabel title={t("settingsPortability.sectionTitle")} />
      <SettingRow
        settingId="Export and import settings"
        label={t("settingsPortability.exportImportLabel")}
        sub={t("settingsPortability.exportImportSub")}
      >
        <div className="flex items-center gap-1.5">
          <button type="button" className="win-btn text-[11px]" disabled={busy} onClick={() => void handleCopyExport()}>
            {t("settingsPortability.copySettings")}
          </button>
          <button
            type="button"
            className="win-btn text-[11px]"
            disabled={busy}
            onClick={() => {
              setImportOpen((v) => !v);
              setDiffs(null);
              setError(null);
            }}
          >
            {t("settingsPortability.importSettings")}
          </button>
        </div>
      </SettingRow>

      {importOpen && (
        <div className="rounded-lg border border-[var(--border-subtle)] bg-[var(--surface-sunken)] p-3 space-y-2 mb-2">
          <textarea
            className="win-input w-full text-[11px] font-mono min-h-[84px]"
            value={importText}
            onChange={(e) => setImportText(e.target.value)}
            placeholder={t("settingsPortability.pastePlaceholder")}
          />
          <div className="flex items-center gap-2">
            <button type="button" className="win-btn text-[11px]" disabled={busy || !importText.trim()} onClick={() => void handlePreviewImport()}>
              {t("settingsPortability.previewChanges")}
            </button>
            {diffs && diffs.length > 0 && (
              <button type="button" className="win-btn text-[11px]" disabled={busy || selected.size === 0} onClick={() => void handleApplyImport()}>
                {t("settingsPortability.applySelected", { count: selected.size, total: diffs.length })}
              </button>
            )}
          </div>
          {diffs && diffs.length > 0 && (
            <div className="max-h-40 overflow-y-auto space-y-1 pt-1">
              {diffs.map((d) => {
                const k = keyOf(d);
                const checked = selected.has(k);
                return (
                  <label key={k} className="flex items-center justify-between gap-2 text-[11px] text-[var(--ink-80)] cursor-pointer">
                    <span className="flex items-center gap-1.5 min-w-0">
                      <input
                        type="checkbox"
                        checked={checked}
                        onChange={() => {
                          setSelected((prev) => {
                            const next = new Set(prev);
                            if (next.has(k)) next.delete(k);
                            else next.add(k);
                            return next;
                          });
                        }}
                      />
                      <span className="truncate font-mono">{k}</span>
                      {d.warning === "executable_path" && (
                        <span className="text-[10px] text-[var(--amber)]">{t("settingsPortability.execWarning")}</span>
                      )}
                    </span>
                    <span className="text-[10px] text-[var(--ink-50)] truncate max-w-[160px]">
                      {String(d.current_value ?? "—")} → {String(d.incoming_value ?? "—")}
                    </span>
                  </label>
                );
              })}
            </div>
          )}
        </div>
      )}

      <SettingRow
        settingId="Delete missing downloads"
        label={t("settingsPortability.deleteMissingLabel")}
        sub={t("settingsPortability.deleteMissingSub")}
      >
        <div className="flex items-center gap-1.5">
          <button type="button" className="win-btn text-[11px]" disabled={busy} onClick={() => void handleCheckMissing()}>
            {t("settingsPortability.scanMissing")}
          </button>
          {missingIds && missingIds.length > 0 && (
            <button type="button" className="win-btn text-[11px]" disabled={busy} onClick={() => void handleDeleteMissing()}>
              {t("settingsPortability.confirmDeleteMissing", { count: missingIds.length })}
            </button>
          )}
        </div>
      </SettingRow>

      {status && <p className="text-[11px] text-[var(--ink-70)] px-1 pb-1">{status}</p>}
      {error && <p className="text-[11px] text-[var(--red)] px-1 pb-1">{error}</p>}
    </>
  );
}
