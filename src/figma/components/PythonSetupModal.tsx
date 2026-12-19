import React, { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Icon, ic } from "../icons";
import { installPythonWinget, checkPythonEnvironment, openPath } from "../../api";

export function PythonSetupModal({
  onDismiss,
  onSuccess,
}: {
  onDismiss?: () => void;
  onSuccess?: () => void;
}) {
  const { t } = useTranslation();
  const [installing, setInstalling] = useState(false);
  const [checking, setChecking] = useState(false);
  const [statusMessage, setStatusMessage] = useState<string | null>(null);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [installedVersion, setInstalledVersion] = useState<string | null>(null);
  const pollIntervalRef = useRef<number | null>(null);
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      if (pollIntervalRef.current !== null) {
        window.clearInterval(pollIntervalRef.current);
        pollIntervalRef.current = null;
      }
    };
  }, []);

  useEffect(() => {
    if (!onDismiss) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.preventDefault();
        onDismiss();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onDismiss]);

  const handleInstallWinget = async () => {
    setInstalling(true);
    setErrorMessage(null);
    setStatusMessage(t("shellExt.pythonLaunchingWinget"));
    try {
      await installPythonWinget();
      setStatusMessage(t("shellExt.pythonInstallLaunched"));
      let attempts = 0;
      if (pollIntervalRef.current !== null) window.clearInterval(pollIntervalRef.current);
      const interval = window.setInterval(async () => {
        if (!mountedRef.current) {
          window.clearInterval(interval);
          return;
        }
        attempts++;
        try {
          const res = await checkPythonEnvironment();
          if (!mountedRef.current) return;
          if (res.installed) {
            window.clearInterval(interval);
            pollIntervalRef.current = null;
            setInstalling(false);
            setInstalledVersion(res.version);
            setStatusMessage(t("shellExt.pythonDetectedSuccess", { version: res.version || "3" }));
            setTimeout(() => {
              if (mountedRef.current) onSuccess?.();
            }, 1500);
          }
        } catch (err) {
          console.warn("[PythonSetupModal] environment poll failed", err);
        }
        if (attempts > 30) {
          window.clearInterval(interval);
          pollIntervalRef.current = null;
          if (mountedRef.current) {
            setInstalling(false);
            setStatusMessage(t("shellExt.pythonInstallerDispatched"));
          }
        }
      }, 3000);
      pollIntervalRef.current = interval;
    } catch (err) {
      setInstalling(false);
      setErrorMessage(err instanceof Error ? err.message : String(err));
    }
  };

  const handleCheckAgain = async () => {
    setChecking(true);
    setErrorMessage(null);
    try {
      const res = await checkPythonEnvironment();
      if (res.installed || res.can_run) {
        setInstalledVersion(res.version);
        setStatusMessage(t("shellExt.pythonReadyLaunching", { version: res.version || "3" }));
        setTimeout(() => {
          onSuccess?.();
        }, 1000);
      } else {
        setErrorMessage(t("shellExt.pythonNotDetectedYet"));
      }
    } catch (err) {
      setErrorMessage(err instanceof Error ? err.message : String(err));
    } finally {
      setChecking(false);
    }
  };

  return (
    <div
      className="modal-overlay"
      style={{ zIndex: 9999 }}
      onMouseDown={(e) => {
        if (onDismiss && e.target === e.currentTarget) onDismiss();
      }}
    >
      <div
        className="modal-panel"
        role="dialog"
        aria-modal="true"
        style={{ maxWidth: 520, border: "1px solid var(--line-12)", boxShadow: "0 24px 60px rgba(0,0,0,0.6)" }}
      >
        {/* Header */}
        <div className="flex items-center justify-between px-6 py-5 shrink-0" style={{ borderBottom: "1px solid var(--line-07)" }}>
          <div className="flex items-center gap-3">
            <div
              className="w-8 h-8 rounded-lg flex items-center justify-center"
              style={{ background: "linear-gradient(135deg, #3b82f6, var(--accent))", boxShadow: "0 2px 10px rgba(0,120,212,0.4)" }}
            >
              <Icon d={ic.cpu} size={18} style={{ color: "var(--on-accent)" }} />
            </div>
            <div>
              <h3 style={{ fontSize: "14px", fontWeight: 700, color: "var(--text-primary)" }}>
                {t("shellExt.pythonSetupTitle")}
              </h3>
              <p style={{ fontSize: "10.5px", color: "var(--text-muted)", marginTop: "2px" }}>
                {t("shellExt.pythonSetupSubtitle")}
              </p>
            </div>
          </div>
          {onDismiss && (
            <button
              type="button"
              onClick={onDismiss}
              aria-label={t("shellExt.close")}
              title={t("shellExt.closeEsc")}
              className="dlg-close"
            >
              <Icon d={ic.close} size={15} />
            </button>
          )}
        </div>

        {/* Content */}
        <div className="px-6 py-5 space-y-4">
          <p style={{ fontSize: "12px", color: "var(--ink-85)", lineHeight: 1.6 }}>
            {t("shellExt.pythonRequiresPrefix")} <strong>{t("shellExt.pythonVersionReq")}</strong> {t("shellExt.pythonRequiresSuffix")}
          </p>

          {statusMessage && (
            <div className="p-3 rounded-lg bg-emerald-500/10 border border-emerald-500/25 flex items-start gap-2.5">
              <Icon d={ic.check} size={14} className="text-[var(--success)] shrink-0 mt-0.5" />
              <p style={{ fontSize: "11px", color: "var(--success)", lineHeight: 1.5 }}>
                {statusMessage}
              </p>
            </div>
          )}

          {errorMessage && (
            <div className="p-3 rounded-lg bg-rose-500/10 border border-rose-500/25 flex items-start gap-2.5">
              <Icon d={ic.alertTriangle} size={14} className="text-[var(--danger)] shrink-0 mt-0.5" />
              <p style={{ fontSize: "11px", color: "var(--danger)", lineHeight: 1.5 }}>
                {errorMessage}
              </p>
            </div>
          )}

          <div className="p-4 rounded-xl bg-[var(--surface-03)] border border-[var(--line-09)] space-y-3">
            <div className="flex items-center justify-between gap-3">
              <div>
                <p style={{ fontSize: "12px", fontWeight: 600, color: "var(--text-primary)" }}>
                  {t("shellExt.pythonRecommendedWinget")}
                </p>
                <p style={{ fontSize: "10px", color: "var(--ink-40)", marginTop: "2px" }}>
                  {t("shellExt.pythonRecommendedWingetDesc")}
                </p>
              </div>
              <button
                type="button"
                disabled={installing || Boolean(installedVersion)}
                onClick={handleInstallWinget}
                className="btn-accent px-4 py-2 rounded-lg font-semibold text-xs transition-all flex items-center gap-2 shrink-0"
              >
                {installing ? (
                  <>
                    <Icon d={ic.refreshCw} size={12} className="spin" />
                    <span>{t("shellExt.installing")}</span>
                  </>
                ) : (
                  <>
                    <Icon d={ic.zap} size={13} />
                    <span>{t("shellExt.installPython3")}</span>
                  </>
                )}
              </button>
            </div>
          </div>

          <div className="p-4 rounded-xl bg-[var(--surface-02)] border border-[var(--line-05)] space-y-2">
            <p style={{ fontSize: "11px", fontWeight: 600, color: "var(--ink-70)" }}>
              {t("shellExt.pythonManualInstall")}
            </p>
            <p style={{ fontSize: "10px", color: "var(--ink-40)", lineHeight: 1.5 }}>
              {t("shellExt.pythonManualInstallPrefix")} <strong>{t("shellExt.pythonAddToPathOption")}</strong> {t("shellExt.pythonManualInstallSuffix")}
            </p>
            <div className="flex items-center gap-3 pt-1">
              <button
                type="button"
                onClick={() => {
                  void openPath("https://www.python.org/downloads/windows/").catch(() => {});
                }}
                className="text-xs text-[var(--accent-light)] hover:underline flex items-center gap-1 cursor-pointer"
              >
                <Icon d={ic.externalLink} size={11} />
                <span>{t("shellExt.openPythonOrgPage")}</span>
              </button>
            </div>
          </div>
        </div>

        {/* Footer */}
        <div
          className="flex items-center justify-between px-6 py-4 shrink-0 bg-[var(--surface-02)]"
          style={{ borderTop: "1px solid var(--line-07)" }}
        >
          <span style={{ fontSize: "10.5px", color: "var(--ink-40)" }}>
            {t("shellExt.pythonNeedHelp")}
          </span>
          <div className="flex items-center gap-3">
            <button
              type="button"
              disabled={checking}
              onClick={handleCheckAgain}
              className="ui-btn"
            >
              <Icon d={ic.refreshCw} size={12} className={checking ? "spin" : ""} />
              <span>{t("shellExt.checkAgainAndLaunch")}</span>
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}
