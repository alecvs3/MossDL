import React, { useEffect, useRef, useState } from "react";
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
import "./welcomeWizard.css";

function StealthBrowserCard({
  title,
  subtitle,
  status,
  install,
  statusError,
}: {
  title: string;
  subtitle: string;
  status: ClearcoteStatus | null;
  install: CamoufoxInstall;
  statusError: string;
}) {
  return (
    <section className="setup-card">
      {status === null ? (
        <>
          <h3>{title} · {statusError ? "Unavailable" : "Checking…"}</h3>
          <p>{statusError || subtitle}</p>
        </>
      ) : status.installed ? (
        <>
          <h3 className="setup-success">{title} installed and verified</h3>
          <p>{status.version ? `Version ${status.version} · ` : ""}{status.size_mb} MB</p>
        </>
      ) : (
        <>
          <h3>{title}</h3>
          <p>{subtitle}</p>
          {install.running && (
            <div style={{ marginTop: 8 }}>
              <div className="setup-progress-label">
                <span>{install.message || `Installing ${title}…`}</span>
                <span>{install.percent}%</span>
              </div>
              <progress value={install.percent} max={100} aria-label={`${title} install progress`} />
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
  onSettingChange?: (tab: "appearance" | "network", key: string, value: string | boolean) => void;
  currentTheme?: string;
  acrylic?: boolean;
  sandboxMode?: boolean;
  sandboxDir?: string | null;
}

const STEPS = [
  { id: "solver", label: "Stealth Browsers", icon: ic.shield, description: "Set up Clearcote & slim Camoufox for captchas and protected pages." },
  { id: "appearance", label: "Appearance", icon: ic.palette, description: "Choose a theme and window material." },
  { id: "extension", label: "Browser Extension", icon: ic.globe, description: "Connect your browser to MossDL." },
] as const;

type Step = (typeof STEPS)[number]["id"];
const SETUP_GUIDE = "https://mossdownloader.com/docs/extension/";

export function WelcomeWizard({
  onDismiss,
  onSettingChange,
  currentTheme = "midnight",
  acrylic = true,
  sandboxMode = false,
  sandboxDir = null,
}: WelcomeWizardProps) {
  const dialogRef = useRef<HTMLDialogElement>(null);
  const [step, setStep] = useState<Step>("solver");
  const [clearcote, setClearcote] = useState<ClearcoteStatus | null>(() => (sandboxMode ? null : getCachedClearcoteStatus()));
  const [camoufox, setCamoufox] = useState<CamoufoxStatus | null>(() => (sandboxMode ? null : getCachedCamoufoxStatus()));
  const [clearcoteError, setClearcoteError] = useState<string>("");
  const [camoufoxError, setCamoufoxError] = useState<string>("");
  const [selectedTheme, setSelectedTheme] = useState(currentTheme);
  const [selectedAcrylic, setSelectedAcrylic] = useState(acrylic);
  const [adblockLists, setAdblockLists] = useState(true);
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
      .catch(() => {});
    return () => { active = false; };
  }, [sandboxMode]);

  useEffect(() => {
    let active = true;
    const fetchClearcote = sandboxMode ? checkClearcoteStatus(sandboxDir) : preloadClearcoteStatus({ force: true });
    const fetchCamoufox = sandboxMode ? checkCamoufoxStatus(sandboxDir) : preloadCamoufoxStatus({ force: true });
    fetchClearcote.then(
      (status) => { if (active) { setClearcoteError(""); setClearcote(status); } },
      (error: unknown) => {
        void emitLog("WARNING", "ui:wizard", "Clearcote status unavailable", {}, error);
        if (active) setClearcoteError("Could not verify Clearcote status.");
      },
    );
    fetchCamoufox.then(
      (status) => { if (active) { setCamoufoxError(""); setCamoufox(status); } },
      (error: unknown) => {
        void emitLog("WARNING", "ui:wizard", "Camoufox status unavailable", {}, error);
        if (active) setCamoufoxError("Could not verify Camoufox status.");
      },
    );
    return () => { active = false; };
  }, [sandboxMode, sandboxDir]);

  const { batch, start: startBatch } = useStealthBrowsersInstall((state) => {
    if (state.items.clearcote.status) setClearcote(state.items.clearcote.status);
    if (state.items.camoufox.status) setCamoufox(state.items.camoufox.status);
  }, { skipCacheSync: sandboxMode });

  const anyInstalling = batch.running;
  const checkingBrowsers = clearcote === null || camoufox === null;
  const bothInstalled = Boolean(clearcote?.installed && camoufox?.installed);
  const nodeItem = batch.items.node;
  const clearcoteInstall = batch.items.clearcote;
  const camoufoxInstall = batch.items.camoufox;
  const activeSandboxDir = batch.sandbox_dir ?? sandboxDir;

  const installStealthBrowsers = () => {
    if (!batch.running) void startBatch(["node", "clearcote", "camoufox"], sandboxMode ? activeSandboxDir : undefined);
  };

  const stepIndex = STEPS.findIndex((item) => item.id === step);
  const current = STEPS[stepIndex];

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
      setLinkError("Could not open the link in your browser.");
    });
  }

  return (
    <dialog ref={dialogRef} className="modal-panel setup-wizard" aria-labelledby="setup-title"
      onCancel={(event) => { event.preventDefault(); onDismiss(); }}>
      <header className="setup-header">
        <span className="setup-icon" aria-hidden="true"><Icon d={current.icon} size={18} /></span>
        <div className="setup-title">
          <h2 id="setup-title">{sandboxMode ? "Setup Wizard (Fresh Sandbox)" : "Setup Wizard"}</h2>
          <p>{current.description}</p>
        </div>
        <button type="button" className="ui-btn ghost" onClick={onDismiss} aria-label="Close setup wizard">
          <Icon d={ic.close} size={13} />
        </button>
      </header>

      <nav className="setup-steps" aria-label="Setup steps">
        {STEPS.map((item, index) => (
          <button key={item.id} type="button" aria-current={step === item.id ? "step" : undefined}
            data-completed={index < stepIndex || undefined} disabled={anyInstalling}
            onClick={() => setStep(item.id)}>
            {index + 1}. {item.label}
          </button>
        ))}
      </nav>

      <div className="setup-body">
        {sandboxMode && (
          <section className="setup-card setup-sandbox-banner" role="status">
            <h3>Dev Fresh-Install Sandbox</h3>
            <p>
              Acting as a brand-new install with zero prerequisites (ignoring host Node.js, Clearcote, and Camoufox).
              Downloads extract into an ephemeral temp directory and are deleted immediately after verification.
            </p>
            {activeSandboxDir && <code className="setup-sandbox-path">{activeSandboxDir}</code>}
            {batch.sandbox_cleaned && (
              <p className="setup-success">Temp sandbox downloads verified and immediately deleted from disk.</p>
            )}
          </section>
        )}

        {step === "solver" && (
          <>
            {(nodeItem.running || nodeItem.error || (sandboxMode && nodeItem.installed)) && (
              <section className="setup-card">
                <h3 className={nodeItem.installed && !nodeItem.running ? "setup-success" : undefined}>
                  {nodeItem.installed && !nodeItem.running
                    ? "Browser Driver Runtime (Node.js) installed and verified"
                    : "Browser Driver Runtime (Node.js)"}
                </h3>
                {nodeItem.installed && !nodeItem.running && nodeItem.status && (
                  <p>{nodeItem.status.version ? `Version ${nodeItem.status.version} · ` : ""}{nodeItem.status.size_mb} MB</p>
                )}
                {nodeItem.running && (
                  <div style={{ marginTop: 6 }}>
                    <div className="setup-progress-label">
                      <span>{nodeItem.message || "Preparing Node.js driver…"}</span>
                      <span>{nodeItem.percent}%</span>
                    </div>
                    <progress value={nodeItem.percent} max={100} aria-label="Node driver install progress" />
                  </div>
                )}
                {nodeItem.error && <p className="setup-error" role="alert">{nodeItem.error}</p>}
              </section>
            )}
            <StealthBrowserCard
              title="Clearcote (Chromium)"
              subtitle="Primary stealth runtime for Cloudflare challenges, JS-rendered pages, and clearance cookie reuse (slim ~210 MB download)."
              status={clearcote}
              install={clearcoteInstall}
              statusError={clearcoteError}
            />
            <StealthBrowserCard
              title="Camoufox (Slim Gecko)"
              subtitle="Secondary stealth fallback when Chromium-based checks stay gated (slim ~170 MB download via HTTP Range, skipping 2 GB of font packs)."
              status={camoufox}
              install={camoufoxInstall}
              statusError={camoufoxError}
            />

            <label className="setup-card setup-option">
              <input type="checkbox" checked={adblockLists} onChange={(event) => {
                setAdblockLists(event.target.checked);
                if (!sandboxMode) onSettingChange?.("network", "adblockFullLists", event.target.checked);
              }} />
              <span>
                <strong>Block ads with uBlock Origin’s filter lists</strong>
                <span className="setup-detail">Downloads about 4 MB of filters to skip ads and fake download buttons during page scans.</span>
              </span>
            </label>
          </>
        )}

        {step === "appearance" && (
          <>
            <section className="setup-theme-grid" aria-label="Interface theme">
              {THEMES.map((theme) => (
                <button key={theme.id} type="button" className="setup-card setup-choice"
                  aria-pressed={selectedTheme === theme.id} onClick={() => selectTheme(theme)}>
                  <strong>{theme.name}</strong>
                  <span className="setup-theme-preview" aria-hidden="true">
                    {[theme.preview.surface, theme.preview.accent, theme.preview.success].map((color, index) => (
                      <span key={index} style={{ backgroundColor: color }} />
                    ))}
                  </span>
                  <span className="setup-detail">{theme.description}</span>
                </button>
              ))}
            </section>

            <label className="setup-card setup-option">
              <input type="checkbox" checked={selectedAcrylic} onChange={(event) => {
                setSelectedAcrylic(event.target.checked);
                if (!sandboxMode) onSettingChange?.("appearance", "acrylic", event.target.checked);
              }} />
              <span>
                <strong>Frosted Glass Blur</strong>
                <span className="setup-detail">Use Acrylic blur and Windows Mica behind panels.</span>
              </span>
            </label>
          </>
        )}

        {step === "extension" && (
          <>
            <section className="setup-card">
              <h3>MossDL Capture</h3>
              <p>Send links and media to MossDL from your browser. MossDL automatically registers its native bridge on startup for Chrome, Edge, Brave, Chromium, Vivaldi, Opera, and Firefox.</p>
              {bridgeStatus && (
                <div style={{ marginTop: 8, display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8, flexWrap: "wrap" }}>
                  <span className={bridgeStatus.installed ? "setup-success" : "setup-error"}>
                    {bridgeStatus.installed
                      ? "Native bridge registered for Chrome, Edge, Brave, and Firefox"
                      : (bridgeStatus.issues?.[0] || "Native bridge needs repair")}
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
                          .catch((err) => setLinkError(`Could not repair bridge: ${String(err)}`))
                          .finally(() => setBridgeBusy(false));
                      }}
                    >
                      {bridgeBusy ? "Repairing…" : "Repair connection"}
                    </button>
                  )}
                </div>
              )}
            </section>

            <section aria-labelledby="setup-stores">
              <h3 id="setup-stores" className="setup-section-label">Install from your browser’s store</h3>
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
                <h3>Manual installation</h3>
                <p>Use the setup guide to load an unpacked copy of the extension.</p>
              </div>
              <button type="button" className="ui-btn" onClick={() => openWizardLink(SETUP_GUIDE)}>
                Setup Guide <Icon d={ic.externalLink} size={11} />
              </button>
            </section>
            {linkError && <p className="setup-error" role="alert">{linkError}</p>}
          </>
        )}
      </div>

      <footer className="setup-footer">
        {step === "solver" && (
          <>
            {!bothInstalled && (
              <button type="button" className="ui-btn ghost" onClick={() => setStep("appearance")}>Skip for now</button>
            )}
            {checkingBrowsers ? (
              <button type="button" className="btn-accent ui-primary" disabled>
                Checking…
              </button>
            ) : bothInstalled ? (
              <button type="button" className="btn-accent ui-primary" onClick={() => setStep("appearance")}>Next</button>
            ) : (
              <button type="button" className="btn-accent ui-primary" onClick={installStealthBrowsers} disabled={anyInstalling}>
                {anyInstalling ? "Installing stealth browsers…" : "Install stealth browsers for captchas"}
              </button>
            )}
          </>
        )}
        {step === "appearance" && (
          <>
            <button type="button" className="ui-btn ghost" onClick={() => setStep("solver")}>Back</button>
            <button type="button" className="btn-accent ui-primary" onClick={() => setStep("extension")}>Next</button>
          </>
        )}
        {step === "extension" && (
          <>
            <button type="button" className="ui-btn ghost" onClick={() => setStep("appearance")}>Back</button>
            <button type="button" className="btn-accent ui-primary" onClick={onDismiss}>Finish Setup</button>
          </>
        )}
      </footer>
    </dialog>
  );
}
