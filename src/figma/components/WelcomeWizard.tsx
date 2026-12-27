import React, { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { applyLanguage } from "../../i18n";
import { DownloadFolderSetup } from "./DownloadFolderSetup";
import { MediaSetup } from "./MediaSetup";
import { LanguagePicker } from "./LanguagePicker";
import {
  checkCamoufoxStatus,
  checkClearcoteStatus,
  getBrowserBridgeStatus,
  repairBrowserBridge,
  openPath,
  type BrowserBridgeStatus,
  type CamoufoxInstall,
  type CamoufoxStatus,
  type ClearcoteStatus,
} from "../../api";
import { emitLog } from "../../lib/telemetry";
import { EXTENSION_STORES } from "../extensionLinks";
import { Icon, ic } from "../icons";
import { THEMES } from "../themes";
import {
  getCachedCamoufoxStatus,
  getCachedClearcoteStatus,
  preloadCamoufoxStatus,
  preloadClearcoteStatus,
  useStealthBrowsersInstall,
} from "../ui/useClearcoteInstall";
import { Toggle } from "../ui/SettingsControls";
import "./welcomeWizard.css";

function StealthBrowserCard({
  title,
  subtitle,
  status,
  install,
  selected, disabled, onChange, size,
  statusError,
}: {
  title: string;
  subtitle: string;
  status: ClearcoteStatus | null;
  install: CamoufoxInstall;
  selected: boolean;
  disabled: boolean;
  onChange: (selected: boolean) => void;
  size: number;
  statusError: string;
}) {
  const { t } = useTranslation();
  return (
    <section className="setup-card setup-browser">
      {status === null ? (
        <>
          <h3>{title} · {statusError ? t("common.unavailable") : t("common.checking")}</h3>
          <p>{statusError || subtitle}</p>
        </>
      ) : status.installed ? (
        <>
          <h3 className="setup-success">
            {status.verification === "discovered" ? title : t("wizard.stealth.installedTitle", { title })}
          </h3>
          <p>
            {status.version
              ? t("wizard.stealth.versionSize", { version: status.version, size: status.size_mb })
              : t("wizard.stealth.sizeOnly", { size: status.size_mb })}
          </p>
        </>
      ) : (
        <>
          <label className="setup-option">
            <input type="checkbox" checked={selected} disabled={disabled}
              aria-label={title} onChange={(event) => onChange(event.target.checked)} />
            <span>
              <strong>{title}</strong>
              <span className="setup-detail">{subtitle}</span>
            </span>
            <span className="setup-size">≈ {t("wizard.stealth.sizeOnly", { size })}</span>
          </label>
          {install.running && (
            <div style={{ marginTop: 8 }}>
              <div className="setup-progress-label">
                <span>{install.message || t("wizard.stealth.installing", { title })}</span>
                <span>{install.percent}%</span>
              </div>
              <progress value={install.percent} max={100} aria-label={t("wizard.stealth.progressAria", { title })} />
            </div>
          )}
          {install.error && <p className="setup-error" role="alert">{install.error}</p>}
        </>
      )}
    </section>
  );
}

export interface WelcomeWizardProps {
  onDismiss: () => void;
  currentAdblockLists?: boolean;
  currentAutoSolve?: boolean;
  onSaveAutoSolve?: (enabled: boolean) => Promise<void>;
  downloadFolder?: string;
  onPickDirectory?: () => Promise<string | null>;
  /** Saves the main download folder; rejects when it could not be saved. */
  onSaveDownloadFolder?: (folder: string) => Promise<void>;
  onSettingChange?: (tab: "appearance" | "network", key: string, value: string | boolean) => void;
  currentTheme?: string;
  currentLanguage?: string;
  acrylic?: boolean;
  sandboxMode?: boolean;
  sandboxDir?: string | null;
}

const STEP_IDS = [
  { id: "protection", icon: ic.shield },
  { id: "solver", icon: ic.download },
  { id: "media", icon: ic.download },
  { id: "appearance", icon: ic.palette },
  { id: "extension", icon: ic.globe },
] as const;

type Step = (typeof STEP_IDS)[number]["id"];
const SETUP_GUIDE = "https://github.com/alecvs3/MossDL#browser-extension";

export function WelcomeWizard({
  onDismiss,
  currentAdblockLists = true,
  currentAutoSolve,
  onSaveAutoSolve,
  downloadFolder = "",
  onPickDirectory,
  onSaveDownloadFolder,
  onSettingChange,
  currentTheme = "midnight",
  currentLanguage = "auto",
  acrylic = false,
  sandboxMode = false,
  sandboxDir = null,
}: WelcomeWizardProps) {
  const { t } = useTranslation();
  const dialogRef = useRef<HTMLDialogElement>(null);
  const [step, setStep] = useState<Step>("protection");
  const [clearcote, setClearcote] = useState<ClearcoteStatus | null>(() => (sandboxMode ? null : getCachedClearcoteStatus()));
  const [camoufox, setCamoufox] = useState<CamoufoxStatus | null>(() => (sandboxMode ? null : getCachedCamoufoxStatus()));
  const [clearcoteError, setClearcoteError] = useState<string>("");
  const [camoufoxError, setCamoufoxError] = useState<string>("");
  const [selectedTheme, setSelectedTheme] = useState(currentTheme);
  const [selectedLanguage, setSelectedLanguage] = useState(currentLanguage);
  const [selectedAcrylic, setSelectedAcrylic] = useState(acrylic);
  const [autoSolve, setAutoSolve] = useState(currentAutoSolve ?? true);
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState(false);
  const [folderBusy, setFolderBusy] = useState(false);
  const [sandboxFolder, setSandboxFolder] = useState<string | null>(null);
  const [adblockLists, setAdblockLists] = useState(currentAdblockLists);
  const [clearcoteSelected, setClearcoteSelected] = useState(true);
  const [camoufoxSelected, setCamoufoxSelected] = useState(true);
  const [starting, setStarting] = useState(false);
  const [linkError, setLinkError] = useState("");
  const [bridgeStatus, setBridgeStatus] = useState<BrowserBridgeStatus | null>(null);
  const [bridgeBusy, setBridgeBusy] = useState(false);

  useEffect(() => {
    const dialog = dialogRef.current;
    dialog?.showModal();
    return () => dialog?.close();
  }, []);

  useEffect(() => {
    if (sandboxMode) return;
    let active = true;
    void getBrowserBridgeStatus()
      .then((status) => { if (active && status) setBridgeStatus(status); })
      .catch((error) => void emitLog("WARNING", "ui:wizard", "Browser bridge unavailable", {}, error));
    return () => { active = false; };
  }, [sandboxMode, step === "extension"]);

  useEffect(() => {
    let active = true;
    const fetchClearcote = sandboxMode ? checkClearcoteStatus(sandboxDir) : preloadClearcoteStatus({ force: true });
    const fetchCamoufox = sandboxMode ? checkCamoufoxStatus(sandboxDir) : preloadCamoufoxStatus({ force: true });
    fetchClearcote.then(
      (status) => { if (active) { setClearcoteError(""); setClearcote(status); } },
      (error: unknown) => {
        void emitLog("WARNING", "ui:wizard", "Clearcote status unavailable", {}, error);
        if (active) setClearcoteError(t("wizard.solver.verifyError", { name: "Clearcote", defaultValue: "Could not verify Clearcote status." }));
      },
    );
    fetchCamoufox.then(
      (status) => { if (active) { setCamoufoxError(""); setCamoufox(status); } },
      (error: unknown) => {
        void emitLog("WARNING", "ui:wizard", "Camoufox status unavailable", {}, error);
        if (active) setCamoufoxError(t("wizard.solver.verifyError", { name: "Camoufox", defaultValue: "Could not verify Camoufox status." }));
      },
    );
    return () => { active = false; };
  }, [sandboxMode, sandboxDir]);

  const { batch, start: startBatch } = useStealthBrowsersInstall((state) => {
    if (state.items.clearcote.status) setClearcote(state.items.clearcote.status);
    if (state.items.camoufox.status) setCamoufox(state.items.camoufox.status);
  }, { skipCacheSync: sandboxMode });

  const anyInstalling = starting || batch.running;
  const locked = saving || folderBusy;
  const clearcoteSupported = clearcote?.supported !== false;
  const checkingBrowsers = (!clearcote && !clearcoteError) || (!camoufox && !camoufoxError);
  const targets: Array<"clearcote" | "camoufox"> = [];
  if (clearcoteSupported && clearcoteSelected && clearcote && !clearcote.installed) targets.push("clearcote");
  if (camoufoxSelected && camoufox && !camoufox.installed) targets.push("camoufox");
  const nodeItem = batch.items.node;
  const clearcoteInstall = batch.items.clearcote;
  const camoufoxInstall = batch.items.camoufox;
  const activeSandboxDir = batch.sandbox_dir ?? sandboxDir;

  async function installStealthBrowsers() {
    if (anyInstalling || !targets.length) return;
    setStarting(true);
    try {
      await startBatch(["node", ...targets], sandboxMode ? activeSandboxDir : undefined);
    } finally {
      setStarting(false);
    }
  }

  const steps = STEP_IDS.filter(item => !sandboxMode || item.id !== "media").map((item) => ({
    ...item,
    label: t(`wizard.steps.${item.id}.label`),
    description: t(`wizard.steps.${item.id}.description`),
  }));
  const stepIndex = steps.findIndex((item) => item.id === step);
  const current = steps[stepIndex];

  async function finish() {
    if (locked) return;
    if (!sandboxMode && onSaveAutoSolve && currentAutoSolve !== autoSolve) {
      setSaving(true);
      setSaveError(false);
      try {
        await onSaveAutoSolve(autoSolve);
      } catch (error) {
        void emitLog("WARNING", "ui:wizard", "Could not save CAPTCHA settings", {}, error);
        setSaveError(true);
        setSaving(false);
        return;
      }
    }
    onDismiss();
  }

  function selectLanguage(code: string) {
    setSelectedLanguage(code);
    void applyLanguage(code);
    if (!sandboxMode) {
      onSettingChange?.("appearance", "language", code);
    }
  }

  function selectTheme(theme: (typeof THEMES)[number]) {
    setSelectedTheme(theme.id);
    if (!sandboxMode) {
      onSettingChange?.("appearance", "themeName", theme.id);
      onSettingChange?.("appearance", "colorAccent", theme.accent);
    }
  }

  function openWizardLink(url: string) {
    setLinkError("");
    void openPath(url).catch((error: unknown) => {
      void emitLog("WARNING", "ui:wizard", "Could not open setup link", { url }, error);
      setLinkError(t("wizard.extension.openLinkError", { defaultValue: "Could not open the link in your browser." }));
    });
  }

  return (
    <dialog ref={dialogRef} className="modal-panel setup-wizard" aria-modal="true" aria-labelledby="setup-title"
      onCancel={(event) => { event.preventDefault(); if (!locked && !anyInstalling) void finish(); }}>
      <header className="setup-header">
        <span className="setup-icon" aria-hidden="true"><Icon d={current.icon} size={18} /></span>
        <div className="setup-title">
          <h2 id="setup-title">{sandboxMode ? t("wizard.titleSandbox") : t("wizard.title")}</h2>
          <p>{current.description}</p>
        </div>
        <LanguagePicker variant="compact" value={selectedLanguage} onChange={selectLanguage} />
        <button type="button" className="dlg-close" disabled={locked || anyInstalling} onClick={() => void finish()} aria-label={t("wizard.closeAria")}>
          <Icon d={ic.close} size={13} />
        </button>
      </header>

      <nav className="setup-steps" aria-label={t("wizard.stepsAria")}>
        {steps.map((item, index) => (
          <button key={item.id} type="button" aria-current={step === item.id ? "step" : undefined}
            data-completed={index < stepIndex || undefined} disabled={locked || (anyInstalling && item.id !== "solver")}
            onClick={() => setStep(item.id)}>
            <span>{index + 1}</span> {item.label}
          </button>
        ))}
      </nav>

      <div className="setup-body" key={step}>
        {sandboxMode && step === "solver" && (
          <section className="setup-card setup-sandbox-banner" role="status">
            <h3>{t("shellExt.wizardSandboxTitle")}</h3>
            <p>
              {t("shellExt.wizardSandboxDesc")}
            </p>
            {activeSandboxDir && <code className="setup-sandbox-path">{activeSandboxDir}</code>}
            {batch.sandbox_cleaned && (
              <p className="setup-success">{t("shellExt.wizardSandboxCleaned")}</p>
            )}
          </section>
        )}

        {step === "protection" && (
          <>
            {onPickDirectory && onSaveDownloadFolder && (
              <DownloadFolderSetup folder={sandboxFolder ?? downloadFolder} busy={folderBusy} onBusyChange={setFolderBusy}
                onPick={onPickDirectory}
                onSave={sandboxMode ? async (folder) => setSandboxFolder(folder) : onSaveDownloadFolder} />
            )}
            <section className="setup-card setup-option">
              <div>
                <h3>{t("captchaSetup.title")}</h3>
                <p>{t("captchaSetup.detail")}</p>
              </div>
              <Toggle label={t("captchaSetup.title")} on={autoSolve} onToggle={() => setAutoSolve(!autoSolve)} />
            </section>
            <section className="setup-card setup-option">
              <div>
                <h3>{t("wizard.stealth.adblockTitle")}</h3>
                <p>{t("wizard.stealth.adblockSubtitle")}</p>
              </div>
              <Toggle label={t("wizard.stealth.adblockTitle")} on={adblockLists} onToggle={() => {
                setAdblockLists(!adblockLists);
                if (!sandboxMode) onSettingChange?.("network", "adblockFullLists", !adblockLists);
              }} />
            </section>
          </>
        )}

        {step === "solver" && (
          <>
            {(nodeItem.running || nodeItem.error || (sandboxMode && nodeItem.installed)) && (
              <section className="setup-card">
                <h3 className={nodeItem.installed && !nodeItem.running ? "setup-success" : undefined}>
                  {nodeItem.installed && !nodeItem.running
                    ? t("shellExt.wizardNodeInstalled")
                    : t("shellExt.wizardNodeTitle")}
                </h3>
                {nodeItem.installed && !nodeItem.running && nodeItem.status && (
                  <p>
                    {nodeItem.status.version ? `${t("shellExt.wizardVersionPrefix", { version: nodeItem.status.version })} · ` : ""}
                    {t("shellExt.wizardSizeMb", { size: nodeItem.status.size_mb })}
                  </p>
                )}
                {nodeItem.running && (
                  <div style={{ marginTop: 6 }}>
                    <div className="setup-progress-label">
                      <span>{nodeItem.message || t("shellExt.wizardPreparingNode")}</span>
                      <span>{nodeItem.percent}%</span>
                    </div>
                    <progress value={nodeItem.percent} max={100} aria-label={t("shellExt.wizardNodeProgressAria")} />
                  </div>
                )}
                {nodeItem.error && <p className="setup-error" role="alert">{nodeItem.error}</p>}
              </section>
            )}
            {clearcoteSupported && (
              <StealthBrowserCard
                title={t("wizard.stealth.clearcoteTitle")}
                subtitle={t("wizard.stealth.clearcoteSubtitle")}
                size={210} selected={clearcoteSelected} onChange={setClearcoteSelected} disabled={anyInstalling}
                status={clearcote}
                install={clearcoteInstall}
                statusError={clearcoteError}
              />
            )}
            <StealthBrowserCard
              title={t("wizard.stealth.camoufoxTitle")}
              subtitle={t("wizard.stealth.camoufoxSubtitle")}
              size={170} selected={camoufoxSelected} onChange={setCamoufoxSelected} disabled={anyInstalling}
              status={camoufox}
              install={camoufoxInstall}
              statusError={camoufoxError}
            />
          </>
        )}

        {step === "media" && <MediaSetup />}

        {step === "appearance" && (
          <>
            <section className="setup-card" style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 12, flexWrap: "wrap" }}>
              <div>
                <h3>{t("wizard.appearance.languageTitle")}</h3>
                <p>{t("wizard.appearance.languageSubtitle")}</p>
              </div>
              <LanguagePicker value={selectedLanguage} onChange={selectLanguage} />
            </section>

            <section className="setup-theme-grid" aria-label={t("wizard.appearance.themeAria")}>
              {THEMES.map((theme) => (
                <button key={theme.id} type="button" className="setup-card setup-choice"
                  aria-pressed={selectedTheme === theme.id} onClick={() => selectTheme(theme)}>
                  <strong>{t(`themes.${theme.id}.name` as never, { defaultValue: theme.name })}</strong>
                  <span className="setup-theme-preview" aria-hidden="true">
                    {[theme.preview.surface, theme.preview.accent, theme.preview.success].map((color, index) => (
                      <span key={index} style={{ backgroundColor: color }} />
                    ))}
                  </span>
                  <span className="setup-detail">{t(`themes.${theme.id}.description` as never, { defaultValue: theme.description })}</span>
                </button>
              ))}
            </section>

            <label className="setup-card setup-option">
              <input type="checkbox" checked={selectedAcrylic} onChange={(event) => {
                setSelectedAcrylic(event.target.checked);
                if (!sandboxMode) onSettingChange?.("appearance", "acrylic", event.target.checked);
              }} />
              <span>
                <strong>{t("wizard.appearance.acrylicTitle")}</strong>
                <span className="setup-detail">{t("wizard.appearance.acrylicSubtitle")}</span>
              </span>
            </label>
          </>
        )}

        {step === "extension" && (
          <>
            <section className="setup-card">
              <h3>{t("shellExt.mossdlCapture")}</h3>
              <p>{t("shellExt.wizardCaptureDesc")}</p>
              {bridgeStatus && (
                <div style={{ marginTop: 8, display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8, flexWrap: "wrap" }}>
                  <span className={bridgeStatus.installed ? "setup-success" : "setup-error"}>
                    {bridgeStatus.installed
                      ? t("shellExt.wizardBridgeRegistered")
                      : (bridgeStatus.issues?.[0] || t("shellExt.wizardBridgeNeedsRepair"))}
                  </span>
                  {!bridgeStatus.installed && (
                    <button
                      type="button"
                      className="ui-btn"
                      disabled={bridgeBusy}
                      onClick={() => {
                        setBridgeBusy(true);
                        void repairBrowserBridge()
                          .then((updated) => { if (updated) setBridgeStatus(updated); })
                          .catch((err) => setLinkError(t("shellExt.wizardBridgeRepairError", { error: String(err) })))
                          .finally(() => setBridgeBusy(false));
                      }}
                    >
                      {bridgeBusy ? t("shellExt.wizardRepairing") : t("shellExt.wizardRepairConnection")}
                    </button>
                  )}
                </div>
              )}
            </section>

            <section aria-labelledby="setup-stores">
              <h3 id="setup-stores" className="setup-section-label">{t("shellExt.wizardInstallFromStore")}</h3>
              <div className="setup-store-grid">
                {Object.values(EXTENSION_STORES).map((store) => (
                  <button key={store.url} type="button" className="setup-card setup-choice" onClick={() => openWizardLink(store.url)}>
                    <strong>{store.name} <Icon d={ic.externalLink} size={11} /></strong>
                    <span className="setup-detail">{store.browsers}</span>
                  </button>
                ))}
              </div>
            </section>

            <section className="setup-card setup-manual">
              <div>
                <h3>{t("shellExt.wizardManualInstallTitle")}</h3>
                <p>{t("shellExt.wizardManualInstallDesc")}</p>
              </div>
              <button type="button" className="ui-btn" onClick={() => openWizardLink(SETUP_GUIDE)}>
                {t("shellExt.wizardSetupGuide")} <Icon d={ic.externalLink} size={11} />
              </button>
            </section>
            {linkError && <p className="setup-error" role="alert">{linkError}</p>}
          </>
        )}
      </div>

      <footer className="setup-footer">
        {stepIndex > 0 && (
          <button type="button" className="ui-btn ghost" disabled={saving || anyInstalling}
            onClick={() => setStep(steps[stepIndex - 1].id)}>{t("common.back")}</button>
        )}
        {step === "solver" && (checkingBrowsers || targets.length > 0 || anyInstalling) ? (
          <>
            <button type="button" className="ui-btn ghost" disabled={anyInstalling}
              onClick={() => setStep(steps[stepIndex + 1].id)}>{t("wizard.footer.skipForNow")}</button>
            <button type="button" className="btn-accent ui-primary" disabled={checkingBrowsers || anyInstalling}
              onClick={() => void installStealthBrowsers()}>
              {anyInstalling ? t("wizard.stealth.installingButton")
                : checkingBrowsers ? t("common.checking") : t("wizard.stealth.installButton")}
            </button>
          </>
        ) : step === "extension" ? (
          <>
            {saveError && <span className="setup-error" role="alert">{t("captchaSetup.saveError")}</span>}
            <button type="button" className="btn-accent ui-primary" disabled={saving || anyInstalling}
              onClick={() => void finish()}>{t("wizard.footer.finish")}</button>
          </>
        ) : (
          <button type="button" className="btn-accent ui-primary" disabled={folderBusy}
            onClick={() => setStep(steps[stepIndex + 1].id)}>
            {t("common.next")} <Icon d={ic.chevronRight} size={13} />
          </button>
        )}
      </footer>
    </dialog>
  );
}
