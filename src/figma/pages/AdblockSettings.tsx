// Ad blocking settings: the switch, whether to fetch uBlock Origin's full
// lists, and what the engine actually has on disk.
import React, { useCallback, useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { getAdblockStatus, updateFilterLists, type AdblockStatus } from "../../api";
import { formatBytes } from "../../lib/format";
import { emitLog } from "../../lib/telemetry";
import { SectionLabel, SettingRow, Toggle } from "../ui/SettingsControls";
import { toast } from "../ui/Toasts";

export function AdblockSettings({ on, fullLists, onToggle }: {
  on: boolean;
  fullLists: boolean;
  onToggle: (key: "adblock" | "adblockFullLists") => void;
}) {
  const { t } = useTranslation();
  const [status, setStatus] = useState<AdblockStatus | null>(null);
  const [busy, setBusy] = useState(false);

  const age = (seconds: number | null) => {
    if (!seconds) return t("settingsExt.adblockAgeNever");
    const days = Math.floor((Date.now() / 1000 - seconds) / 86400);
    return days <= 0 ? t("settingsExt.adblockAgeToday") : days === 1 ? t("settingsExt.adblockAgeYesterday") : t("settingsExt.adblockAgeDays", { days });
  };

  const load = useCallback(async () => {
    try { setStatus(await getAdblockStatus()); }
    catch (e) { void emitLog("WARNING", "ui:settings", "Filter list status failed", {}, e); }
  }, []);
  useEffect(() => { void load(); }, [load]);

  const update = async () => {
    setBusy(true);
    try {
      const results = await updateFilterLists();
      const failed = Object.entries(results).filter(([, r]) => !r.ok);
      toast(
        failed.length
          ? t("settingsExt.adblockUpdatePartialFail", { lists: failed.map(([n]) => n).join(", ") })
          : t("settingsExt.adblockUpdated"),
        { tone: failed.length ? "danger" : "ok" }
      );
    } catch (e) {
      toast(t("settingsExt.adblockUpdateFailed", { error: e instanceof Error ? e.message : String(e) }), { tone: "danger" });
    } finally {
      setBusy(false);
      void load();
    }
  };

  const listBytes = (status?.lists ?? []).reduce((sum, l) => sum + (l.bytes ?? 0), 0);
  const newest = Math.max(0, ...(status?.lists ?? []).map((l) => l.updated_at ?? 0));
  return (
    <>
      <SectionLabel title={t("settingsExt.adblockSection")} />
      <SettingRow
        settingId="Block ads and trackers"
        label={t("settingsExt.adblockEnable")}
        sub={t("settingsExt.adblockEnableSub")}
      >
        <Toggle on={on} onToggle={() => onToggle("adblock")} />
      </SettingRow>
      {on && (
        <>
          <SettingRow
            settingId="Full filter lists"
            label={t("settingsExt.adblockFullLists")}
            sub={t("settingsExt.adblockFullListsSub")}
            indent
          >
            <Toggle on={fullLists} onToggle={() => onToggle("adblockFullLists")} />
          </SettingRow>
          <SettingRow
            indent
            settingId="Lists on this computer"
            label={t("settingsExt.adblockLocalLists")}
            sub={
              status?.builtin_only
                ? t("settingsExt.adblockBuiltinOnly")
                : t("settingsExt.adblockListsSummary", {
                    listSize: formatBytes(listBytes),
                    cacheSize: formatBytes(status?.cache_bytes ?? 0),
                    age: age(newest),
                  })
            }
          >
            <button type="button" className="btn-accent px-3 py-1 rounded text-xs font-medium" disabled={busy || !fullLists} onClick={() => void update()}>
              {busy ? t("settingsExt.updating") : t("settingsExt.updateNow")}
            </button>
          </SettingRow>
        </>
      )}
    </>
  );
}
