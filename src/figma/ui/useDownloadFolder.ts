import { useCallback, useState } from "react";
import { validateDownloadDirectory } from "../../api";
import { chooseDownloadFolder } from "../../lib/downloadFolder";
import { emitLog } from "../../lib/telemetry";

/** The one rule for changing the main download folder, shared by the setup wizard and Settings. */
export function useDownloadFolder(source: string) {
  const [failed, setFailed] = useState(false);
  const choose = useCallback(async (
    current: string,
    pick: () => Promise<string | null>,
    save: (folder: string) => Promise<void>,
  ) => {
    setFailed(false);
    const choice = await chooseDownloadFolder({ current, pick, validate: validateDownloadDirectory, save });
    if (choice.status === "unusable") {
      void emitLog("WARNING", source, "Could not use the chosen download folder", { reason: choice.reason });
      setFailed(true);
    }
  }, [source]);
  return { failed, choose };
}
