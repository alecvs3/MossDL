import React, { useState } from "react";
import { useTranslation } from "react-i18next";
import { cleanDisplayPath } from "../../../lib/chartMath";
import { Icon, ic } from "../../icons";
import { useDownloadFolder } from "../../ui/useDownloadFolder";

/** The main download folder in Settings. A typed path is checked when editing ends, not on every key. */
export function DownloadFolderField({ folder, onPick, onSave }: {
  folder: string;
  onPick?: () => Promise<string | null>;
  onSave: (folder: string) => void;
}) {
  const { t } = useTranslation();
  const { failed, choose } = useDownloadFolder("ui:settings");
  const [draft, setDraft] = useState<string | null>(null);
  const [picking, setPicking] = useState(false);
  const shown = cleanDisplayPath(folder);
  const save = async (path: string) => onSave(path);

  async function commitTyped() {
    if (draft === null) return;
    const typed = draft.trim();
    await choose(shown, async () => typed, save);
    setDraft((now) => (now === draft ? null : now));
  }

  async function browse() {
    if (!onPick) return;
    setPicking(true);
    await choose(shown, onPick, save);
    setPicking(false);
  }

  return (
    <div style={{ width: "254px" }}>
      <div className="flex items-center gap-1.5">
        <input
          type="text"
          className="win-input"
          aria-label={t("settingsExt.defaultSaveLocation")}
          value={draft ?? shown}
          onChange={(e) => setDraft(e.target.value)}
          onBlur={() => void commitTyped()}
          onKeyDown={(e) => { if (e.key === "Enter") e.currentTarget.blur(); }}
          style={{ width: "220px" }}
        />
        <button
          type="button"
          title={t("settingsExt.chooseDefaultSaveFolder")}
          aria-label={t("settingsExt.chooseDefaultSaveFolder")}
          disabled={picking}
          className="w-7 h-7 rounded-md flex items-center justify-center cursor-pointer transition-colors hover:bg-[var(--surface-12)] hover:text-[var(--ink-90)]"
          onClick={() => void browse()}
          style={{
            background: "var(--surface-08)",
            color: "var(--ink-50)",
            border: "1px solid var(--line-09)",
          }}
        >
          <Icon d={ic.folder} size={12} />
        </button>
      </div>
      {failed && (
        <p role="alert" style={{ marginTop: 4, fontSize: "10.5px", lineHeight: 1.4, color: "var(--danger)" }}>
          {t("wizard.folderError")}
        </p>
      )}
    </div>
  );
}
