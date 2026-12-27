// The engine's solver cascade, in the order it tries them, with what can be
// set for each: on/off, API keys (saved to the engine, shown masked) and
// balances; plus the Clearcote browser and a FlareSolverr endpoint.
import React, { useCallback, useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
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
  const { t } = useTranslation();
  const [key, setKey] = useState("");
  const [balance, setBalance] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const save = async (patch: Partial<CaptchaSolverConfig>, done: string) => {
    setBusy(true);
    try { await saveCaptchaConfig({ solvers: [{ id: solver.id, ...patch }] }); toast(done, { tone: "ok" }); setKey(""); onChanged(); }
    catch (e) { toast(t("routesExt.couldNotSaveSolver", { name: solver.name, error: message(e) }), { tone: "danger" }); }
    finally { setBusy(false); }
  };
  const checkBalance = async () => {
    setBalance(t("routesExt.checking"));
    try { setBalance(`$${(await checkCaptchaBalance(solver.id)).balance.toFixed(2)}`); }
    catch (e) { setBalance(t("routesExt.couldNotCheck", { error: message(e) })); }
  };
  return (
    <div className="cp-solver">
      <span className="cp-rank" title={t("routesExt.triedInThisOrder")}>{rank}</span>
      <div style={{ minWidth: 0 }}>
        <div className="n">{solver.name}</div>
        {KEYED.has(solver.id) && (
          <>
            <div className="d">{solver.has_key ? t("routesExt.keySavedMasked", { key: solver.masked_key }) : t("routesExt.noKeySaved")}{balance ? t("routesExt.balanceSuffix", { balance }) : ""}</div>
            <div className="ui-inline">
              <input className="ui-input mono" type="password" value={key} onChange={(e) => setKey(e.target.value)}
                placeholder={solver.has_key ? t("routesExt.replaceKeyPlaceholder") : t("routesExt.apiKeyPlaceholder")} aria-label={t("routesExt.solverApiKeyAria", { name: solver.name })} autoComplete="off" />
              <button type="button" className="ui-btn" disabled={!key.trim() || busy} onClick={() => void save({ api_key: key.trim() }, t("routesExt.keySaved"))}>{t("routesExt.saveKey")}</button>
              {solver.has_key && solver.id !== "audio_speech" && <button type="button" className="ui-btn ghost" onClick={() => void checkBalance()}>{t("routesExt.balance")}</button>}
            </div>
          </>
        )}
      </div>
      <button type="button" role="switch" aria-checked={solver.enabled} aria-label={t("routesExt.useItem", { name: solver.name })} disabled={busy}
        className={`mini-switch${solver.enabled ? " on" : ""}`}
        onClick={() => void save({ enabled: !solver.enabled }, solver.enabled ? t("routesExt.solverTurnedOff", { name: solver.name }) : t("routesExt.solverTurnedOn", { name: solver.name }))} />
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
  const { t } = useTranslation();
  return (
    <div className="cp-card">
      <div className="cp-card-head">
        <span className={`ui-dot ${status === null || install.running ? "busy" : status.installed ? "ok" : ""}`} aria-hidden="true" />
        <div className="grow">
          <div className="cp-item-title">{title}</div>
          <div className="cp-item-sub">
            {install.running ? `${install.percent}% · ${install.message}`
              : install.error ? t("routesExt.installFailed", { error: install.error })
              : status === null ? t("routesExt.checking") : status.installed ? t("routesExt.installedVersionSize", { version: status.version ?? "?", sizeMb: status.size_mb })
              : emptyHint}
          </div>
          {install.running && (
            <div className="dl-progress-bar active" style={{ marginTop: 6 }} role="progressbar" aria-valuenow={install.percent} aria-valuemin={0} aria-valuemax={100} aria-label={t("routesExt.installProgressAria", { title })}>
              <span style={{ width: `${install.percent}%` }} />
            </div>
          )}
        </div>
        {status && (status.installed
          ? <button type="button" className="ui-btn ghost" disabled={busy} onClick={onUninstall}>{t("routesExt.uninstall")}</button>
          : <button type="button" className="btn-accent ui-primary" disabled={install.running} onClick={onInstall}>{install.running ? t("routesExt.installing") : t("routesExt.install")}</button>)}
      </div>
    </div>
  );
}

export function SolversTab() {
  const { t } = useTranslation();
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
    catch (e) { setError(t("routesExt.couldNotReadSolverSettings", { error: message(e) })); }
  }, [t]);
  useEffect(() => {
    void load();
    preloadClearcoteStatus({ force: true }).then(
      setClearcote,
      (e: unknown) => {
        void emitLog("WARNING", "ui:captchas", "Clearcote status failed", {}, e);
        setClearcote((prev) => prev ?? ({ installed: false, path: null, version: null, verified: false, error: message(e) } as unknown as ClearcoteStatus));
      },
    );
    preloadCamoufoxStatus({ force: true }).then(
      setCamoufox,
      (e: unknown) => {
        void emitLog("WARNING", "ui:captchas", "Camoufox status failed", {}, e);
        setCamoufox((prev) => prev ?? ({ installed: false, path: null, version: null, verified: false, error: message(e) } as unknown as CamoufoxStatus));
      },
    );
    // A network probe with its own timeout, off the page-switch path.
    checkFlareSolverrHealth().then(
      (r) => { setFlare(r); setEndpoint(r.endpoint); },
      (e: unknown) => {
        void emitLog("WARNING", "ui:captchas", "FlareSolverr probe failed", {}, e);
        setFlare((prev) => prev ?? { available: false, endpoint: "http://127.0.0.1:8191" });
      },
    );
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

  const effectiveClearcoteInstall =
    batch.running || (!clearcoteInstall.running && !clearcoteInstall.error && batch.items.clearcote.error)
      ? batch.items.clearcote
      : clearcoteInstall;
  const effectiveCamoufoxInstall =
    batch.running || (!camoufoxInstall.running && !camoufoxInstall.error && batch.items.camoufox.error)
      ? batch.items.camoufox
      : camoufoxInstall;

  const clearcoteSupported = clearcote?.supported !== false;
  const installBoth = () => {
    if (!batch.running) {
      const targets: Array<"node" | "clearcote" | "camoufox"> = clearcoteSupported
        ? ["node", "clearcote", "camoufox"]
        : ["node", "camoufox"];
      void startBatch(targets);
    }
  };
  const saveEndpoint = async () => {
    try { setFlare(await configureFlareSolverr(endpoint.trim())); }
    catch (e) { toast(`FlareSolverr: ${message(e)}`, { tone: "danger" }); }
  };

  const canInstallBoth = Boolean(
    camoufox && ((!camoufox.installed) || (clearcoteSupported && clearcote && !clearcote.installed)),
  );
  const anyInstalling = batch.running || clearcoteInstall.running || camoufoxInstall.running;

  return (
    <div className="cp-body">
      <section className="cp-section">
        <h3>{t("routesExt.solvers")}</h3>
        <p className="cp-sub">{t("routesExt.solversSubtitle")}</p>
        {error && <div role="alert" className="cp-error">{error}</div>}
        {solvers && (
          <div className="cp-solvers">
            {solvers.map((s, i) => <SolverRow key={s.id} solver={s} rank={i + 1} onChanged={() => void load()} />)}
          </div>
        )}
      </section>

      <section className="cp-section">
        <div className="cp-card-head" style={{ marginBottom: 8 }}>
          <h3 className="grow" style={{ margin: 0 }}>{t("routesExt.stealthBrowserSolvers")}</h3>
          {canInstallBoth && (
            <button type="button" className="btn-accent ui-primary" disabled={anyInstalling} onClick={installBoth}>
              {anyInstalling ? t("routesExt.installing") : t("routesExt.installStealthBrowsers")}
            </button>
          )}
        </div>
        {(clearcoteSupported || clearcote?.installed) && (
          <BrowserSolverCard
            title={t("routesExt.clearcoteTitle")}
            emptyHint={t("routesExt.clearcoteHint")}
            status={clearcote}
            install={effectiveClearcoteInstall}
            busy={uninstallingClearcote}
            onInstall={() => void startClearcote()}
            onUninstall={() => void handleUninstallClearcote()}
          />
        )}
        <BrowserSolverCard
          title={t("routesExt.camoufoxTitle")}
          emptyHint={t("routesExt.camoufoxHint")}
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
              <div className="cp-item-title">{"FlareSolverr"}</div>
              <div className="cp-item-sub">{flare === null ? t("routesExt.checking") : flare.available ? t("routesExt.reachable") : t("routesExt.notRunningAtAddress")}</div>
            </div>
          </div>
          <div className="ui-inline">
            <input className="ui-input mono" value={endpoint} onChange={(e) => setEndpoint(e.target.value)} placeholder="http://127.0.0.1:8191" aria-label={t("routesExt.flareSolverrAddress")} />
            <button type="button" className="ui-btn" disabled={!endpoint.trim()} onClick={() => void saveEndpoint()}><Icon d={ic.refreshCw} size={11} /> {t("routesExt.saveAndTest")}</button>
          </div>
        </div>
      </section>
    </div>
  );
}
