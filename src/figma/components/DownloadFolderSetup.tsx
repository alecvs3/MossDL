import React from "react";
import { useTranslation } from "react-i18next";
import { cleanDisplayPath } from "../../lib/chartMath";
import { useDownloadFolder } from "../ui/useDownloadFolder";

/** The setup wizard's card for the main download folder. */
export function DownloadFolderSetup({ folder, busy, onBusyChange, onPick, onSave }: {
  folder: string;
  busy: boolean;
  onBusyChange: (busy: boolean) => void;
  onPick: () => Promise<string | null>;
  onSave: (folder: string) => Promise<void>;
}) {
  const { t } = useTranslation();
  const { failed, choose } = useDownloadFolder("ui:wizard");
  const shown = cleanDisplayPath(folder);

  async function browse() {
    onBusyChange(true);
    await choose(shown, onPick, onSave);
    onBusyChange(false);
  }

  return (
    <section className="setup-card setup-option">
      <div style={{ minWidth: 0 }}>
        <h3 id="setup-folder">{t("settingsExt.defaultSaveLocation")}</h3>
        <p>{t("settingsExt.defaultSaveLocationSub")}</p>
        <code className="setup-sandbox-path" dir="ltr">{shown}</code>
        {failed && <div className="setup-error" role="alert" style={{ marginTop: 6 }}>{t("wizard.folderError")}</div>}
      </div>
      <button type="button" className="ui-btn" style={{ flex: "none" }} disabled={busy}
        title={t("settingsExt.chooseDefaultSaveFolder")} aria-describedby="setup-folder" onClick={() => void browse()}>
        {t("common.browse")}
      </button>
    </section>
  );
}
