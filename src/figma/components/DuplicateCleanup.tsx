import { forwardRef, useImperativeHandle, useState } from "react";
import { useTranslation } from "react-i18next";
import { duplicateTasks, removeDuplicateTasks } from "../../api";
import { emitLog } from "../../lib/telemetry";
import { ic } from "../icons";
import { toast } from "../ui/Toasts";
import { ConfirmDialog } from "./ConfirmDialog";

export interface DuplicateCleanupHandle { ask: () => void }

/** "Remove duplicate downloads": the engine finds the copies, the user confirms the number. */
export const DuplicateCleanup = forwardRef<DuplicateCleanupHandle, { onDone?: () => unknown }>(function DuplicateCleanup({ onDone }, ref) {
  const { t } = useTranslation();
  const [ids, setIds] = useState<string[]>([]);
  const report = (error: unknown) => {
    void emitLog("WARNING", "ui:downloads", "Could not remove duplicate downloads", {}, error);
    toast(error instanceof Error ? error.message : String(error), { tone: "danger" });
  };
  useImperativeHandle(ref, () => ({
    ask: () => void duplicateTasks()
      .then((found) => { if (found.length) setIds(found); else toast(t("shellExt.dedupeNone")); })
      .catch(report),
  }));
  return (
    <ConfirmDialog
      open={ids.length > 0}
      title={t("shellExt.toolbarDedupeTitle")}
      body={t("shellExt.dedupeBody", { number: ids.length })}
      confirmLabel={t("shellExt.remove")}
      confirmIcon={ic.dedupe}
      cancelLabel={t("shellExt.cancel")}
      onCancel={() => setIds([])}
      onConfirm={() => { setIds([]); void removeDuplicateTasks(ids).then(onDone).catch(report); }}
    />
  );
});
