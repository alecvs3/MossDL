// The engine's solver cascade, in the order it tries them, with what can be
// set for each: on/off, API keys (saved to the engine, shown masked) and
// balances; plus the Clearcote browser and a FlareSolverr endpoint.
import React, { useCallback, useEffect, useState } from "react";
import {
  checkCaptchaBalance, checkFlareSolverrHealth, configureFlareSolverr, getCaptchaConfig,
  saveCaptchaConfig, uninstallCamoufox, uninstallClearcote,
  type CamoufoxStatus, type CaptchaSolverConfig, type ClearcoteInstall, type ClearcoteStatus,
} from "../../../api";
import { emitLog } from "../../../lib/telemetry";
import { Icon, ic } from "../../icons";
import { toast } from "../../ui/Toasts";
import {
  getCachedCamoufoxStatus,
  getCachedClearcoteStatus,
  preloadCamoufoxStatus,
  preloadClearcoteStatus,
  setCachedCamoufoxStatus,
  setCachedClearcoteStatus,
  useCamoufoxInstall,
  useClearcoteInstall,
  useStealthBrowsersInstall,
} from "../../ui/useClearcoteInstall";

const KEYED = new Set(["twocaptcha", "anticaptcha", "capmonster", "audio_speech"]);
const message = (e: unknown) => (e instanceof Error ? e.message : String(e));

function SolverRow({ solver, rank, onChanged }: { solver: CaptchaSolverConfig; rank: number; onChanged: () => void }) {
  const [key, setKey] = useState("");
  const [balance, setBalance] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const save = async (patch: Partial<CaptchaSolverConfig>, done: string) => {
    setBusy(true);
    try { await saveCaptchaConfig({ solvers: [{ id: solver.id, ...patch }] }); toast(done, { tone: "ok" }); setKey(""); onChanged(); }
    catch (e) { toast(`Couldn't save ${solver.name}: ${message(e)}`, { tone: "danger" }); }
    finally { setBusy(false); }
  };
  const checkBalance = async () => {
    setBalance("Checking…");
    try { setBalance(`$${(await checkCaptchaBalance(solver.id)).balance.toFixed(2)}`); }
    catch (e) { setBalance(`Couldn't check: ${message(e)}`); }
  };
  return (
    <div className="cp-solver">
      <span className="cp-rank" title="Tried in this order">{rank}</span>
      <div style={{ minWidth: 0 }}>
        <div className="n">{solver.name}</div>
        {KEYED.has(solver.id) && (
          <>
            <div className="d">{solver.has_key ? `Key saved (${solver.masked_key})` : "No key saved"}{balance ? ` · balance ${balance}` : ""}</div>
            <div className="ui-inline">
              <input className="ui-input mono" type="password" value={key} onChange={(e) => setKey(e.target.value)}
                placeholder={solver.has_key ? "Replace the key" : "API key"} aria-label={`${solver.name} API key`} autoComplete="off" />
              <button type="button" className="ui-btn" disabled={!key.trim() || busy} onClick={() => void save({ api_key: key.trim() }, "Key saved")}>Save key</button>
              {solver.has_key && solver.id !== "audio_speech" && <button type="button" className="ui-btn ghost" onClick={() => void checkBalance()}>Balance</button>}
            </div>
          </>
        )}
      </div>
      <button type="button" role="switch" aria-checked={solver.enabled} aria-label={`Use ${solver.name}`} disabled={busy}
        className={`mini-switch${solver.enabled ? " on" : ""}`}
        onClick={() => void save({ enabled: !solver.enabled }, `${solver.name} ${solver.enabled ? "off" : "on"}`)} />
    </div>
  );
}

function BrowserSolverCard({
  title,
  emptyHint,
  status,
  install,
  busy,
  onInstall,
  onUninstall,
}: {
  title: string;
  emptyHint: string;
  status: ClearcoteStatus | null;
  install: ClearcoteInstall;
  busy: boolean;
  onInstall: () => void;
  onUninstall: () => void;
}) {
  return (
    <div className="cp-card">
      <div className="cp-card-head">
        <span className={`ui-dot ${status === null || install.running ? "busy" : status.installed ? "ok" : ""}`} aria-hidden="true" />
        <div className="grow">
          <div className="cp-item-title">{title}</div>
          <div className="cp-item-sub">
            {install.running ? `${install.percent}% · ${install.message}`
              : install.error ? `Install failed: ${install.error}`
              : status === null ? "Checking…" : status.installed ? `Installed · version ${status.version ?? "?"} · ${status.size_mb} MB`
              : emptyHint}
          </div>
          {install.running && (
            <progress value={install.percent} max={100} style={{ width: "100%", marginTop: 6 }} aria-label={`${title} install progress`} />
          )}
        </div>
        {status && (status.installed
          ? <button type="button" className="ui-btn ghost" disabled={busy} onClick={onUninstall}>Uninstall</button>
          : <button type="button" className="btn-accent ui-primary" disabled={install.running} onClick={onInstall}>{install.running ? "Installing…" : "Install"}</button>)}
      </div>
    </div>
  );
}

export function SolversTab() {
  const [solvers, setSolvers] = useState<CaptchaSolverConfig[] | null>(null);
  const [clearcote, setClearcote] = useState<ClearcoteStatus | null>(() => getCachedClearcoteStatus());
  const [camoufox, setCamoufox] = useState<CamoufoxStatus | null>(() => getCachedCamoufoxStatus());
  const [uninstallingClearcote, setUninstallingClearcote] = useState(false);
  const [uninstallingCamoufox, setUninstallingCamoufox] = useState(false);
  const [flare, setFlare] = useState<{ available: boolean; endpoint: string } | null>(null);
  const [endpoint, setEndpoint] = useState("");
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    try { setSolvers([...(await getCaptchaConfig()).solvers].sort((a, b) => a.priority - b.priority)); }
    catch (e) { setError(`Couldn't read the solver settings: ${message(e)}`); }
  }, []);
  useEffect(() => {
    void load();
    preloadClearcoteStatus({ force: true }).then(setClearcote, (e: unknown) => void emitLog("WARNING", "ui:captchas", "Clearcote status failed", {}, e));
    preloadCamoufoxStatus({ force: true }).then(setCamoufox, (e: unknown) => void emitLog("WARNING", "ui:captchas", "Camoufox status failed", {}, e));
    // A network probe with its own timeout, off the page-switch path.
    checkFlareSolverrHealth().then((r) => { setFlare(r); setEndpoint(r.endpoint); },
      (e: unknown) => void emitLog("WARNING", "ui:captchas", "FlareSolverr probe failed", {}, e));
  }, [load]);

  const { install: clearcoteInstall, start: startClearcote } = useClearcoteInstall((done) => {
    if (done.status) {
      setCachedClearcoteStatus(done.status);
      setClearcote(done.status);
    }
  });
  const { install: camoufoxInstall, start: startCamoufox } = useCamoufoxInstall((done) => {
    if (done.status) {
      setCachedCamoufoxStatus(done.status);
      setCamoufox(done.status);
    }
  });

  const handleUninstallClearcote = async () => {
    setUninstallingClearcote(true);
    try {
      await uninstallClearcote();
      setClearcote(await preloadClearcoteStatus({ force: true }));
    } catch (e) { toast(`Clearcote: ${message(e)}`, { tone: "danger" }); }
    finally { setUninstallingClearcote(false); }
  };
  const handleUninstallCamoufox = async () => {
    setUninstallingCamoufox(true);
    try {
      await uninstallCamoufox();
      setCamoufox(await preloadCamoufoxStatus({ force: true }));
    } catch (e) { toast(`Camoufox: ${message(e)}`, { tone: "danger" }); }
    finally { setUninstallingCamoufox(false); }
  };
  const { batch, start: startBatch } = useStealthBrowsersInstall((state) => {
    if (state.items.clearcote.status) setClearcote(state.items.clearcote.status);
    if (state.items.camoufox.status) setCamoufox(state.items.camoufox.status);
  });

  const effectiveClearcoteInstall = batch.running || batch.items.clearcote.error ? batch.items.clearcote : clearcoteInstall;
  const effectiveCamoufoxInstall = batch.running || batch.items.camoufox.error ? batch.items.camoufox : camoufoxInstall;

  const installBoth = () => {
    if (!batch.running) void startBatch(["node", "clearcote", "camoufox"]);
  };
  const saveEndpoint = async () => {
    try { setFlare(await configureFlareSolverr(endpoint.trim())); }
    catch (e) { toast(`FlareSolverr: ${message(e)}`, { tone: "danger" }); }
  };

  const canInstallBoth = Boolean(clearcote && camoufox && (!clearcote.installed || !camoufox.installed));
  const anyInstalling = batch.running || clearcoteInstall.running || camoufoxInstall.running;

  return (
    <div className="cp-body">
      <section className="cp-section">
        <h3>Solvers</h3>
        <p className="cp-sub">Tried top to bottom until one answers; the last ones ask you.</p>
        {error && <div role="alert" className="cp-error">{error}</div>}
        {solvers && (
          <div className="cp-solvers">
            {solvers.map((s, i) => <SolverRow key={s.id} solver={s} rank={i + 1} onChanged={() => void load()} />)}
          </div>
        )}
      </section>

      <section className="cp-section">
        <div className="cp-card-head" style={{ marginBottom: 8 }}>
          <h3 className="grow" style={{ margin: 0 }}>Stealth browser solvers</h3>
          {canInstallBoth && (
            <button type="button" className="btn-accent ui-primary" disabled={anyInstalling} onClick={installBoth}>
              {anyInstalling ? "Installing…" : "Install stealth browsers for captchas"}
            </button>
          )}
        </div>
        <BrowserSolverCard
          title="Clearcote (Chromium)"
          emptyHint="Primary anti-bot Chromium runtime (~210 MB slim download; skips unused locales)."
          status={clearcote}
          install={effectiveClearcoteInstall}
          busy={uninstallingClearcote}
          onInstall={() => void startClearcote()}
          onUninstall={() => void handleUninstallClearcote()}
        />
        <BrowserSolverCard
          title="Camoufox (Slim Gecko)"
          emptyHint="Secondary anti-bot Firefox/Gecko fallback when Chromium checks stay gated (~170 MB slim download)."
          status={camoufox}
          install={effectiveCamoufoxInstall}
          busy={uninstallingCamoufox}
          onInstall={() => void startCamoufox()}
          onUninstall={() => void handleUninstallCamoufox()}
        />
        <div className="cp-card">
          <div className="cp-card-head">
            <span className={`ui-dot ${flare === null ? "busy" : flare.available ? "ok" : ""}`} aria-hidden="true" />
            <div className="grow">
              <div className="cp-item-title">FlareSolverr</div>
              <div className="cp-item-sub">{flare === null ? "Checking…" : flare.available ? "Reachable" : "Not running at this address"}</div>
            </div>
          </div>
          <div className="ui-inline">
            <input className="ui-input mono" value={endpoint} onChange={(e) => setEndpoint(e.target.value)} placeholder="http://127.0.0.1:8191" aria-label="FlareSolverr address" />
            <button type="button" className="ui-btn" disabled={!endpoint.trim()} onClick={() => void saveEndpoint()}><Icon d={ic.refreshCw} size={11} /> Save &amp; test</button>
          </div>
        </div>
      </section>
    </div>
  );
}
