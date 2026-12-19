// "Updates" in Settings > General: check the release feed and install, with
// every outcome stated (including builds that were not released with updates).
import React, { useState } from "react";
import { useTranslation } from "react-i18next";
import discordIcon from "../assets/brand/discord.svg";
import { openPath, checkForUpdate, installUpdate, type UpdateCheck } from "../../api";
import { SectionLabel, SettingRow } from "../ui/SettingsControls";

const message = (e: unknown) => (e instanceof Error ? e.message : String(e));

export function UpdateSettings() {
  const { t } = useTranslation();
  const [communityError, setCommunityError] = useState("");
  const [result, setResult] = useState<UpdateCheck | null>(null);
  const [busy, setBusy] = useState<"check" | "install" | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [lastAction, setLastAction] = useState<"check" | "install">("check");

  const run = async (kind: "check" | "install") => {
    setBusy(kind);
    setLastAction(kind);
    setError(null);
    try {
      if (kind === "check") setResult(await checkForUpdate());
      else await installUpdate();
    } catch (e) { setError(message(e)); }
    finally { setBusy(null); }
  };

  const status = error
    ? t(lastAction === "install" ? "settingsExt.updateInstallError" : "settingsExt.updateCheckError", { error })
    : !result ? t("settingsExt.updateNotChecked")
    : !result.configured ? t("settingsExt.updateNotConfigured")
    : result.available ? t("settingsExt.updateAvailable", { version: result.version, current: result.current })
    : t("settingsExt.updateLatest");
  return (
    <>
      <SectionLabel title={t("settings.tabs.updates")} />
      <SettingRow settingId="App updates" label={t("settingsExt.appUpdates")} sub={status}>
        {result?.available ? (
          <button type="button" className="btn-accent px-3 py-1 rounded text-xs font-medium" disabled={busy !== null} onClick={() => void run("install")}>
            {busy === "install" ? t("settingsExt.updateInstalling") : t("settingsExt.updateInstallRestart")}
          </button>
        ) : (
          <button type="button" className="btn-accent px-3 py-1 rounded text-xs font-medium" disabled={busy !== null} onClick={() => void run("check")}>
            {busy === "check" ? t("common.checking") : t("settingsExt.updateCheckNow")}
          </button>
        )}
      </SettingRow>
      <SettingRow settingId="Discord" label="MossDL Discord" sub={t("settingsExt.discordCommunity")}>
        <button type="button" className="ui-btn flex items-center gap-2" style={{ background: "#4752c4", color: "white" }}
          onClick={() => void openPath("https://discord.gg/EfgvaACc6m").catch(e => setCommunityError(message(e)))}>
          <img src={discordIcon} width={18} height={18} alt="" /> Discord ↗
        </button>
        {communityError && <span role="alert">{communityError}</span>}
      </SettingRow>
    </>
  );
}
