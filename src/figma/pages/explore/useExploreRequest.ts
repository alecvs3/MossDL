// The optional "What are you looking for?" request and the setting that turns it on.
import { useCallback, useEffect, useState } from "react";
import { getUiSettings, updateUiSettings, type UiSettings } from "../../../api";
import { emitLog } from "../../../lib/telemetry";

export const MAX_REQUEST = 300;

const readEnabled = (settings: UiSettings): boolean =>
  (settings.general as Record<string, unknown> | undefined)?.exploreRequest === true;

export function useExploreRequest(isActive: boolean) {
  const [enabled, setEnabled] = useState(false);
  const [request, setRequest] = useState("");

  useEffect(() => {
    if (!isActive) return;
    void getUiSettings().then(
      (settings) => setEnabled(readEnabled(settings)),
      (error: unknown) => void emitLog("WARNING", "ui:explore", "Could not read the request setting", {}, error),
    );
  }, [isActive]);

  const toggle = useCallback(async (on: boolean) => {
    const saved = await updateUiSettings({ general: { exploreRequest: on } } as Partial<UiSettings>);
    setEnabled(readEnabled(saved.settings));
  }, []);

  return { enabled, toggle, request, setRequest };
}
