import React, { useCallback, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { engine, openPath } from "../../api";

type RarStatus = {
  available: boolean;
  builtin?: boolean;
  engine?: string;
  seven_zip_available?: boolean;
  path?: string;
};

export function ArchiveSetup() {
  const { t } = useTranslation();
  const [status, setStatus] = useState<RarStatus>();
  const [error, setError] = useState("");
  const [checking, setChecking] = useState(false);
  const inFlight = useRef(false);
  const check = useCallback(async () => {
    if (inFlight.current) return;
    inFlight.current = true;
    setChecking(true);
    setError("");
    try {
      setStatus(await engine<RarStatus>("media_components", { action: "rar_status" }));
    } catch (e) {
      setStatus(undefined);
      setError(String(e));
    } finally {
      inFlight.current = false;
      setChecking(false);
    }
  }, []);

  useEffect(() => { void check(); }, [check]);
  useEffect(() => {
    if (!status || status.available) return;
    window.addEventListener("focus", check);
    return () => window.removeEventListener("focus", check);
  }, [check, status]);

  const builtinReady = Boolean(status?.builtin && status?.available);

  return (
    <section className="setup-card setup-option flex-wrap">
      <div className="flex-1" aria-live="polite">
        <strong title={status?.path}>
          {builtinReady
            ? `Built-in Archive Engine · ${t("settingsExt.mediaStatusReady")}`
            : `7-Zip${status?.available ? ` · ${t("settingsExt.mediaStatusReady")}` : ""}`}
        </strong>
        {checking ? <p>{t("common.checking")}</p> : status && (
          <p>
            {builtinReady
              ? t("mediaSetup.rarReady")
              : t(status.available ? "mediaSetup.rarReady" : status.path ? "mediaSetup.rarInvalid" : "mediaSetup.rarMissing")}
          </p>
        )}
        {error && <p className="setup-error" role="alert">{error}</p>}
      </div>
      {status && !status.available && (
        <button className="ui-btn" type="button" disabled={checking}
          onClick={() => void openPath("https://www.7-zip.org/download.html").catch(e => setError(String(e)))}>
          {t("mediaSetup.getSevenZip")}
        </button>
      )}
      {!status?.available && <button className="ui-btn" type="button" disabled={checking}
        onClick={() => void check()}>{t("mediaSetup.recheck")}</button>}
    </section>
  );
}
