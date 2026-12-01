import React, { useEffect, useRef, useState } from "react";
import { openPath, type ClearcoteStatus } from "../../api";
import { emitLog } from "../../lib/telemetry";
import { EXTENSION_STORES } from "../extensionLinks";
import { Icon, ic } from "../icons";
import { THEMES } from "../themes";
import {
  getCachedClearcoteStatus,
  preloadClearcoteStatus,
  setCachedClearcoteStatus,
  useClearcoteInstall,
} from "../ui/useClearcoteInstall";
import "./welcomeWizard.css";

export interface WelcomeWizardProps {
  onDismiss: () => void;
  onSettingChange?: (tab: "appearance" | "network", key: string, value: string | boolean) => void;
  currentTheme?: string;
  acrylic?: boolean;
}

const STEPS = [
  { id: "solver", label: "Solver Engine", icon: ic.shield, description: "Set up the optional solver runtime." },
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
}: WelcomeWizardProps) {
  const dialogRef = useRef<HTMLDialogElement>(null);
  const [step, setStep] = useState<Step>("solver");
  const [clearcote, setClearcote] = useState<ClearcoteStatus | null>(() => getCachedClearcoteStatus());
  const [statusError, setStatusError] = useState<string>("");
  const [selectedTheme, setSelectedTheme] = useState(currentTheme);
  const [selectedAcrylic, setSelectedAcrylic] = useState(acrylic);
  const [adblockLists, setAdblockLists] = useState(true);
  const [linkError, setLinkError] = useState("");

  useEffect(() => {
    const dialog = dialogRef.current;
    dialog?.showModal();
    return () => dialog?.close();
  }, []);

  useEffect(() => {
    let active = true;
    preloadClearcoteStatus({ force: true }).then(
      (status) => {
        if (!active) return;
        setStatusError("");
        setClearcote(status);
      },
      (error: unknown) => {
        void emitLog("WARNING", "ui:wizard", "Clearcote status unavailable", {}, error);
        if (!active) return;
        setStatusError("Could not verify Clearcote status.");
      },
    );
    return () => { active = false; };
  }, []);

  const { install, start: installClearcote } = useClearcoteInstall((done) => {
    if (done.status) {
      setCachedClearcoteStatus(done.status);
      setClearcote(done.status);
    }
  });

  const stepIndex = STEPS.findIndex((item) => item.id === step);
  const current = STEPS[stepIndex];

  function selectTheme(theme: (typeof THEMES)[number]) {
    setSelectedTheme(theme.id);
    onSettingChange?.("appearance", "themeName", theme.id);
    onSettingChange?.("appearance", "colorAccent", theme.accent);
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
          <h2 id="setup-title">Setup Wizard</h2>
          <p>{current.description}</p>
        </div>
        <button type="button" className="ui-btn ghost" onClick={onDismiss} aria-label="Close setup wizard">
          <Icon d={ic.close} size={13} />
        </button>
      </header>

      <nav className="setup-steps" aria-label="Setup steps">
        {STEPS.map((item, index) => (
          <button key={item.id} type="button" aria-current={step === item.id ? "step" : undefined}
            data-completed={index < stepIndex || undefined} disabled={install.running}
            onClick={() => setStep(item.id)}>
            {index + 1}. {item.label}
          </button>
        ))}
      </nav>

      <div className="setup-body">
        {step === "solver" && (
          <>
            <section className="setup-card">
              <h3>Clearcote Anti-Bot Chromium Runtime</h3>
              <p>Handles supported Cloudflare challenges during downloads and reuses clearance cookies for the same site.</p>
            </section>

            {clearcote === null ? (
              <section className="setup-card">
                <h3>{statusError ? "Solver status unavailable" : "Checking Clearcote status…"}</h3>
                <p>{statusError || "Verifying whether Clearcote is already installed on this machine."}</p>
              </section>
            ) : clearcote.installed ? (
              <section className="setup-card">
                <h3 className="setup-success">Clearcote is installed and verified</h3>
                <p>{clearcote.version ? `Version ${clearcote.version} · ` : ""}{clearcote.size_mb} MB</p>
              </section>
            ) : (
              <>
                {install.running && (
                  <div className="setup-card">
                    <div className="setup-progress-label">
                      <span>{install.message}</span><span>{install.percent}%</span>
                    </div>
                    <progress value={install.percent} max={100} aria-label="Clearcote install progress" />
                  </div>
                )}
                {install.error && <p className="setup-error" role="alert">{install.error}</p>}
              </>
            )}

            <label className="setup-card setup-option">
              <input type="checkbox" checked={adblockLists} onChange={(event) => {
                setAdblockLists(event.target.checked);
                onSettingChange?.("network", "adblockFullLists", event.target.checked);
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
                onSettingChange?.("appearance", "acrylic", event.target.checked);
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
              <p>Send links and media to MossDL from your browser. You can also turn on automatic download capture and share site sessions with MossDL.</p>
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
            {(clearcote === null || !clearcote.installed) && (
              <button type="button" className="ui-btn ghost" onClick={() => setStep("appearance")}>Skip for now</button>
            )}
            {clearcote === null ? (
              <button type="button" className="btn-accent ui-primary" disabled>
                Checking…
              </button>
            ) : clearcote.installed ? (
              <button type="button" className="btn-accent ui-primary" onClick={() => setStep("appearance")}>Next</button>
            ) : (
              <button type="button" className="btn-accent ui-primary" onClick={installClearcote} disabled={install.running}>
                {install.running ? "Installing…" : "Install Clearcote (about 230 MB)"}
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
