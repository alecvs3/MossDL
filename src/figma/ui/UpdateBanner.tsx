import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { checkForUpdate, installUpdate, type UpdateCheck } from "../../api";

export function UpdateBanner() {
  const { t } = useTranslation();
  const [update, setUpdate] = useState<UpdateCheck | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    if (!("__TAURI_INTERNALS__" in window)) return;
    let cancelled = false;
    const runCheck = () => {
      if (cancelled) return;
      void checkForUpdate().then(result => {
        if (!cancelled) setUpdate(result);
      }).catch(error => console.warn("[Updater] Automatic check failed", error));
    };
    if (typeof window.setTimeout === "function") {
      const timerId = window.setTimeout(runCheck, 8000);
      return () => {
        cancelled = true;
        window.clearTimeout(timerId);
      };
    }
    runCheck();
    return () => { cancelled = true; };
  }, []);
  if (!update?.configured || !update.available) return null;
  const install = async () => {
    setBusy(true);
    setError(null);
    try { await installUpdate(); }
    catch (error) { setError(error instanceof Error ? error.message : String(error)); }
    finally { setBusy(false); }
  };
  return (
    <div role="status" className="shell-banner ok">
      <span className="flex-1 truncate">
        {t("shellExt.updateAvailable", { version: update.version })}
        {error && <span role="alert" style={{ color: "var(--danger)" }}> {t("shellExt.updateFailed", { error })}</span>}
      </span>
      <button type="button" className="ui-primary shrink-0" style={{ height: 24, fontSize: 11 }} disabled={busy} onClick={() => void install()}>
        {busy ? t("shellExt.installing") : t("shellExt.installUpdate")}
      </button>
      <button type="button" className="ui-btn ghost sm shrink-0" disabled={busy} onClick={() => setUpdate(null)} aria-label={t("shellExt.dismissUpdateNotification")}>
        {t("shellExt.later")}
      </button>
    </div>
  );
}
