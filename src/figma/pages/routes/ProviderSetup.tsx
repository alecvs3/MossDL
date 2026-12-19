// Setup guide for a provider (the app's existing written guides) plus the
// import box. Configs are validated by the engine's parser before saving.
import React, { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import {
  detectSystemVpns, detectTorInstances, getTailscaleStatus, importWireguardConfig, setTailscaleExitNode,
  type TailscaleStatus, type TorInstance,
} from "../../../api";
import { Icon, ic } from "../../icons";
import { MODE_TEXT, type Provider } from "./providers";
import { AccountSignIn } from "./AccountSignIn";
import { ExpressVpnPanel } from "./ExpressVpnPanel";
import { ProviderLogo } from "./ProviderLogo";

/** A location name from a file name such as "mullvad-se-sto-wg-001.conf" or "SE-12.conf". */
const locationFromFile = (name: string) => name.replace(/\.conf$/i, "").replace(/[_]+/g, " ").trim();

export function ProviderSetup({ provider, custom, onImport, onAddSystemVpn, onAddTor, onBack, account }: {
  provider?: Provider;
  custom: boolean;
  onImport: (conf: string, location: string) => Promise<void>;
  onAddSystemVpn?: (label: string) => Promise<void>;
  onAddTor?: (port: number, label: string) => Promise<void>;
  onBack?: () => void;
  /** Providers that sign in with an account number instead of config files. */
  account?: Omit<React.ComponentProps<typeof AccountSignIn>, "providerName">;
}) {
  const { t } = useTranslation();
  const [conf, setConf] = useState("");
  const [location, setLocation] = useState("");
  const [check, setCheck] = useState<{ ok: boolean; text: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const [over, setOver] = useState(false);
  const [adapters, setAdapters] = useState<Array<{ name: string; description: string; status: string }> | null>(null);
  const [scanning, setScanning] = useState(false);
  const [tsStatus, setTsStatus] = useState<TailscaleStatus | null>(null);
  const [torInstances, setTorInstances] = useState<TorInstance[] | null>(null);
  const fileRef = useRef<HTMLInputElement | null>(null);
  const name = provider?.name ?? t("routesExt.otherWireGuard");
  const wireguard = !provider || ["any", "configs", "single"].includes(provider.mode);

  const refreshTailscale = async () => {
    setScanning(true);
    try { setTsStatus(await getTailscaleStatus()); }
    catch (e) { setCheck({ ok: false, text: e instanceof Error ? e.message : String(e) }); }
    finally { setScanning(false); }
  };

  const refreshTor = async () => {
    setScanning(true);
    try { setTorInstances((await detectTorInstances()).instances ?? []); }
    catch (e) { setCheck({ ok: false, text: e instanceof Error ? e.message : String(e) }); }
    finally { setScanning(false); }
  };

  useEffect(() => {
    if (provider?.mode === "exit") void refreshTailscale();
    else if (provider?.mode === "tor") void refreshTor();
  }, [provider?.mode]);

  const scanAdapters = async () => {
    setScanning(true);
    try {
      const res = await detectSystemVpns(true);
      setAdapters(res.adapters ?? []);
    } catch (e) {
      setCheck({ ok: false, text: e instanceof Error ? e.message : String(e) });
      setAdapters([]);
    } finally {
      setScanning(false);
    }
  };

  // Ask the engine's parser as the user types, so the verdict matches import
  // exactly. Only the newest request may update the verdict.
  const latest = useRef(0);
  const timer = useRef<number | undefined>(undefined);
  const validate = (text: string) => {
    setConf(text);
    window.clearTimeout(timer.current);
    const id = ++latest.current;
    if (!text.trim()) { setCheck(null); return; }
    timer.current = window.setTimeout(async () => {
      try {
        const parsed = await importWireguardConfig(text);
        if (id !== latest.current) return;
        setCheck({ ok: true, text: t("routesExt.confLooksGood", { endpoint: parsed.endpoint }) });
        setLocation((current) => current || parsed.endpoint.replace(/:\d+$/, ""));
      } catch (e) {
        if (id === latest.current) setCheck({ ok: false, text: e instanceof Error ? e.message : String(e) });
      }
    }, 250);
  };

  const importFiles = async (files: FileList | null) => {
    if (!files?.length) return;
    setBusy(true);
    try {
      for (const file of [...files]) await onImport(await file.text(), locationFromFile(file.name));
    } catch (e) {
      setCheck({ ok: false, text: e instanceof Error ? e.message : String(e) });
    } finally {
      setBusy(false);
    }
  };

  const links = provider ? [
    provider.guideUrl && { url: provider.guideUrl, label: t("routesExt.providerSetupPage", { name: provider.name }) },
    provider.openSourceGuideUrl && { url: provider.openSourceGuideUrl, label: t("routesExt.openSourceGuide") },
    provider.githubToolUrl && { url: provider.githubToolUrl, label: provider.githubToolLabel ?? t("routesExt.communityTool") },
  ].filter(Boolean) as { url: string; label: string }[] : [];

  return (
    <div className="cx-setup">
      <div className="cx-detail-top">
        <ProviderLogo provider={provider} kind={custom ? "custom" : undefined} size={44} />
        <div className="cx-detail-title">
          <h2>{name}</h2>
          <div className="ui-chips">
            {provider && <span className="ui-chip">{provider.badge}</span>}
            {provider && <span className={`ui-chip${provider.mode === "any" ? " ok" : ""}`}>{MODE_TEXT[provider.mode]}</span>}
          </div>
        </div>
        {onBack && <button type="button" className="ui-btn" onClick={onBack}>{t("routesExt.backToLocations")}</button>}
      </div>

      <div className="cx-guide page-scroll">
        <section aria-labelledby="cx-steps">
          <h3 id="cx-steps">{t("routesExt.setUp")}</h3>
          {provider?.setupSteps?.length ? (
            <ol className="cx-steps">{provider.setupSteps.map((step) => <li key={step}>{step}</li>)}</ol>
          ) : (
            <ol className="cx-steps">
              <li>{t("routesExt.genericWgStep1")}</li>
              <li>{t("routesExt.genericWgStep2")}</li>
            </ol>
          )}
          {provider?.configNotes && <p className="ui-note"><Icon d={ic.shield} size={13} /><span>{provider.configNotes}</span></p>}
          {links.length > 0 && (
            <div className="ui-links">
              {links.map((l) => (
                <a key={l.url} href={l.url} target="_blank" rel="noreferrer noopener" className="ui-link">
                  {l.label} <Icon d={ic.externalLink} size={11} />
                </a>
              ))}
            </div>
          )}
        </section>

        <section aria-labelledby="cx-add">
          <h3 id="cx-add">{t("routesExt.addProvider", { name })}</h3>
          {account && <AccountSignIn providerName={name} {...account} />}
          {account && account.locations === 0 && <p className="ui-label">{t("routesExt.orImportConfigFiles")}</p>}
          {account && account.locations > 0 ? null : !wireguard ? (
            <div className="cx-nonwg">
              {provider?.mode === "tor" && (
                <>
                  <p className="ui-note">
                    <Icon d={ic.info} size={13} />
                    <span>{t("routesExt.torDescription")}</span>
                  </p>
                  <div className="ui-inline wrap" style={{ marginTop: 8 }}>
                    <button type="button" className="ui-btn" disabled={scanning} onClick={() => void refreshTor()}>
                      <Icon d={ic.refreshCw} size={12} /> {scanning ? t("routesExt.detecting") : t("routesExt.detectLocalTor")}
                    </button>
                    {(torInstances ?? [
                      { port: 9050, label: t("routesExt.torDaemonLabel"), endpoint: "socks5://127.0.0.1:9050", running: false },
                      { port: 9150, label: t("routesExt.torBrowserLabel"), endpoint: "socks5://127.0.0.1:9150", running: false },
                    ]).map((inst) => (
                      <button key={inst.port} type="button" className={inst.running ? "btn-accent ui-primary" : "ui-btn"}
                        disabled={busy || !onAddTor}
                        onClick={async () => { if (!onAddTor) return; setBusy(true); try { await onAddTor(inst.port, inst.label); } finally { setBusy(false); } }}>
                        <span className={`ui-dot ${inst.running ? "ok" : "muted"}`} aria-hidden="true" />
                        {inst.running ? t("routesExt.addTorRunning", { label: inst.label }) : t("routesExt.addTor", { label: inst.label })}
                      </button>
                    ))}
                  </div>
                </>
              )}
              {provider?.mode === "exit" && (
                <>
                  <p className="ui-note">
                    <Icon d={ic.info} size={13} />
                    <span>{t("routesExt.tailscaleDescription")}</span>
                  </p>
                  <div className="ui-inline wrap" style={{ marginTop: 8 }}>
                    <button type="button" className="ui-btn" disabled={scanning} onClick={() => void refreshTailscale()}>
                      <Icon d={ic.refreshCw} size={12} /> {scanning ? t("routesExt.checkingTailscale") : t("routesExt.refreshExitNodes")}
                    </button>
                    <button type="button" className="ui-btn" disabled={busy || !onAddSystemVpn}
                      onClick={async () => { if (!onAddSystemVpn) return; setBusy(true); try { await onAddSystemVpn(t("routesExt.tailscaleExitNode")); } finally { setBusy(false); } }}>
                      <Icon d={ic.plus} size={12} /> {t("routesExt.addTailscaleRoute")}
                    </button>
                  </div>
                  {tsStatus && (
                    <div style={{ marginTop: 10, display: "flex", flexDirection: "column", gap: 6 }}>
                      {!tsStatus.installed && <p className="ui-note"><Icon d={ic.alertTriangle} size={13} /><span>{t("routesExt.tailscaleCliNotFound")}</span></p>}
                      {tsStatus.installed && !tsStatus.running && <p className="ui-note"><Icon d={ic.alertTriangle} size={13} /><span>{tsStatus.error || t("routesExt.tailscaleDaemonNotRunning")}</span></p>}
                      {tsStatus.running && tsStatus.exit_nodes.length === 0 && (
                        <p className="ui-note"><Icon d={ic.info} size={13} /><span>{t("routesExt.tailscaleNoExitNodes")}</span></p>
                      )}
                      {tsStatus.exit_nodes.slice(0, 12).map((node) => (
                        <div key={node.id || node.name} className="cx-detect-row">
                          <span className="truncate" style={{ display: "inline-flex", alignItems: "center", gap: 6, minWidth: 0 }}>
                            <span className={`ui-dot ${node.online ? "ok" : "muted"}`} aria-hidden="true" />
                            <b className="truncate" title={node.country && node.city ? `${node.country} · ${node.city}` : node.name}>{node.country && node.city ? `${node.country} · ${node.city}` : node.name}</b>
                            {node.is_mullvad && <span className="ui-chip">{"Mullvad"}</span>}
                            {node.active && <span className="ui-chip ok">{t("routesExt.active")}</span>}
                          </span>
                          <button type="button" className={node.active ? "ui-btn" : "btn-accent ui-primary"} disabled={busy || !node.online}
                            onClick={async () => {
                              setBusy(true);
                              try {
                                const updated = await setTailscaleExitNode(node.active ? null : (node.ip || node.name));
                                setTsStatus(updated);
                                if (!node.active && onAddSystemVpn) {
                                  await onAddSystemVpn(`Tailscale · ${node.city || node.name}`);
                                }
                              } catch (e) {
                                setCheck({ ok: false, text: e instanceof Error ? e.message : String(e) });
                              } finally { setBusy(false); }
                            }}>
                            {node.active ? t("routesExt.disable") : t("routesExt.useExitNode")}
                          </button>
                        </div>
                      ))}
                    </div>
                  )}
                </>
              )}
              {provider?.mode === "adapter" && provider.id === "expressvpn" && (
                <ExpressVpnPanel onAddSystemVpn={onAddSystemVpn} />
              )}
              {provider?.mode === "adapter" && provider.id !== "expressvpn" && (
                <>
                  <p className="ui-note">
                    <Icon d={ic.info} size={13} />
                    <span>
                      {t("routesExt.systemVpnDescription", { name })}
                    </span>
                  </p>
                  <div className="ui-inline wrap" style={{ marginTop: 8 }}>
                    <button type="button" className="btn-accent ui-primary" disabled={scanning} onClick={() => void scanAdapters()}>
                      <Icon d={ic.refreshCw} size={12} /> {scanning ? t("routesExt.scanning") : t("routesExt.scanSystemVpnAdapters")}
                    </button>
                    <button type="button" className="ui-btn" disabled={busy || !onAddSystemVpn}
                      onClick={async () => {
                        if (!onAddSystemVpn) return;
                        setBusy(true);
                        try { await onAddSystemVpn(`${name} (System VPN)`); }
                        catch (e) { setCheck({ ok: false, text: e instanceof Error ? e.message : String(e) }); }
                        finally { setBusy(false); }
                      }}>
                      <Icon d={ic.plus} size={12} /> {t("routesExt.addProviderSystemVpn", { name })}
                    </button>
                  </div>
                  {adapters !== null && (
                    <div style={{ marginTop: 10 }}>
                      {adapters.length === 0 ? (
                        <p className="ui-note"><Icon d={ic.alertTriangle} size={13} /><span>{t("routesExt.noActiveVpnAdapters", { name })}</span></p>
                      ) : (
                        <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
                          {adapters.map((a) => (
                            <div key={a.name} className="cx-detect-row">
                              <span className="truncate" title={`${a.name}${a.description ? ` — ${a.description}` : ""}`} style={{ minWidth: 0 }}>
                                <b>{a.name}</b> <span style={{ opacity: 0.65, fontSize: 11 }}>{a.description}</span>
                              </span>
                              <button type="button" className="ui-btn" disabled={busy || !onAddSystemVpn}
                                onClick={async () => {
                                  if (!onAddSystemVpn) return;
                                  setBusy(true);
                                  try { await onAddSystemVpn(a.name); }
                                  catch (e) { setCheck({ ok: false, text: e instanceof Error ? e.message : String(e) }); }
                                  finally { setBusy(false); }
                                }}>
                                {t("routesExt.useAdapter")}
                              </button>
                            </div>
                          ))}
                        </div>
                      )}
                    </div>
                  )}
                </>
              )}
            </div>
          ) : (
            <>
              <div
                className={`cx-drop${over ? " over" : ""}`}
                role="button"
                tabIndex={0}
                aria-describedby="cx-drop-help"
                onClick={() => fileRef.current?.click()}
                onKeyDown={(e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); fileRef.current?.click(); } }}
                onDragOver={(e) => { e.preventDefault(); setOver(true); }}
                onDragLeave={() => setOver(false)}
                onDrop={(e) => { e.preventDefault(); setOver(false); void importFiles(e.dataTransfer.files); }}
              >
                <Icon d={ic.upload} size={20} />
                <div><b>{busy ? t("routesExt.importing") : t("routesExt.dropConfFilesHere")}</b> {t("routesExt.or")} <span className="ui-link">{t("routesExt.browse")}</span></div>
                <div id="cx-drop-help" className="cx-drop-help">{t("routesExt.dropConfHelp")}</div>
                <input ref={fileRef} type="file" accept=".conf,text/plain" multiple hidden onChange={(e) => void importFiles(e.target.files)} />
              </div>
              <label className="ui-label" htmlFor="cx-conf">{t("routesExt.orPasteOne")}</label>
              <textarea
                id="cx-conf"
                className="cx-textarea"
                spellCheck={false}
                value={conf}
                onChange={(e) => validate(e.target.value)}
                placeholder={"[Interface]\nPrivateKey = …\n\n[Peer]\nEndpoint = …"}
              />
              <div className="ui-inline">
                <input className="ui-input" value={location} onChange={(e) => setLocation(e.target.value)} placeholder={t("routesExt.locationNamePlaceholder")} aria-label={t("routesExt.locationName")} />
                <button type="button" className="btn-accent ui-primary" disabled={!check?.ok || !location.trim() || busy}
                  onClick={async () => {
                    setBusy(true);
                    try { await onImport(conf, location.trim()); setConf(""); setLocation(""); setCheck(null); }
                    catch (e) { setCheck({ ok: false, text: e instanceof Error ? e.message : String(e) }); }
                    finally { setBusy(false); }
                  }}>
                  {t("routesExt.import")}
                </button>
              </div>
            </>
          )}
          {check && (
            <div role="status" aria-live="polite" className={`ui-verdict ${check.ok ? "ok" : "bad"}`}>{check.text}</div>
          )}
        </section>
      </div>
    </div>
  );
}
