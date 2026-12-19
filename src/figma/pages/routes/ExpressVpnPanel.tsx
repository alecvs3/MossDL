// Guided ExpressVPN onboarding + headless `expressvpnctl` controller.
// Checks installation & login state automatically; supports activation-code login,
// Smart Location (fastest), region switching, and leak-checked route creation.
import React, { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import {
  expressVpnConnect, expressVpnDisconnect, expressVpnInstall, expressVpnLogin, expressVpnLogout, getExpressVpnStatus, openPath,
  type ExpressVpnStatus,
} from "../../../api";
import { Icon, ic } from "../../icons";

const prettySlug = (slug: string) =>
  slug
    .replace(/[-_]+/g, " ")
    .replace(/\b([a-zA-Z]+)\b/g, (w) =>
      w.length <= 3 && /^(usa|uk|uae|hk|sg|jp|de|fr|nl|ch|se|au|ca|nz|kr)$/i.test(w)
        ? w.toUpperCase()
        : w.charAt(0).toUpperCase() + w.slice(1)
    );

export function ExpressVpnPanel({ onAddSystemVpn }: { onAddSystemVpn?: (label: string) => Promise<void> }) {
  const { t } = useTranslation();
  const [st, setSt] = useState<ExpressVpnStatus | null>(null);
  const [busy, setBusy] = useState(false);
  const [code, setCode] = useState("");
  const [pickedRegion, setPickedRegion] = useState("smart");
  const [error, setError] = useState<string | null>(null);

  const refresh = async () => {
    setBusy(true);
    setError(null);
    try { setSt(await getExpressVpnStatus()); }
    catch (e) { setError(e instanceof Error ? e.message : String(e)); }
    finally { setBusy(false); }
  };

  useEffect(() => { void refresh(); }, []);
  useEffect(() => {
    if (!st?.regions_loading) return;
    const t = window.setTimeout(() => void refresh(), 3000);
    return () => window.clearTimeout(t);
  }, [st?.regions_loading]);

  const run = async (fn: () => Promise<ExpressVpnStatus>) => {
    setBusy(true);
    setError(null);
    try { setSt(await fn()); }
    catch (e) { setError(e instanceof Error ? e.message : String(e)); }
    finally { setBusy(false); }
  };

  if (!st) {
    if (error) {
      return (
        <div className="cx-account">
          <div role="status" className="ui-verdict bad">{error}</div>
          <div className="ui-inline wrap" style={{ marginTop: 8 }}>
            <button type="button" className="ui-btn" disabled={busy} onClick={() => void refresh()}>
              <Icon d={ic.refreshCw} size={12} /> {t("routesExt.recheckInstallation")}
            </button>
          </div>
        </div>
      );
    }
    return <p className="ui-note"><Icon d={ic.refreshCw} size={13} /><span>{t("routesExt.checkingExpressVpn")}</span></p>;
  }

  if (!st.installed) {
    return (
      <div className="cx-account">
        <p className="ui-note">
          <Icon d={ic.alertTriangle} size={13} />
          <span>{t("routesExt.expressVpnNotFound")}</span>
        </p>
        <div className="ui-inline wrap" style={{ marginTop: 8 }}>
          {st.can_auto_install && (
            <button type="button" className="btn-accent ui-primary" disabled={busy}
              onClick={async () => { setBusy(true); setError(null); try { await expressVpnInstall(); } catch (e) { setError(e instanceof Error ? e.message : String(e)); } finally { setBusy(false); } }}>
              <Icon d={ic.download} size={12} /> {st.install_label || t("routesExt.installExpressVpn")}
            </button>
          )}
          <button
            type="button"
            className={st.can_auto_install ? "ui-btn" : "btn-accent ui-primary"}
            onClick={() => void openPath(st.install_url).catch((e) => setError(e instanceof Error ? e.message : String(e)))}
          >
            <Icon d={ic.externalLink} size={12} /> {t("routesExt.downloadExpressVpnApp")}
          </button>
          <button type="button" className="ui-btn" disabled={busy} onClick={() => void refresh()}>
            <Icon d={ic.refreshCw} size={12} /> {t("routesExt.recheckInstallation")}
          </button>
        </div>
        {error && <div role="status" className="ui-verdict bad">{error}</div>}
      </div>
    );
  }

  if (!st.logged_in) {
    return (
      <div className="cx-account">
        <p className="ui-note">
          <Icon d={ic.shield} size={13} />
          <span>
            {t("routesExt.expressVpnDetectedBefore")}
            <button
              type="button"
              className="ui-link"
              style={{ background: "none", border: 0, padding: 0, cursor: "pointer" }}
              onClick={() => void openPath(st.setup_url).catch((e) => setError(e instanceof Error ? e.message : String(e)))}
            >
              {"expressvpn.com/setup"}
            </button>
            {t("routesExt.expressVpnDetectedAfter")}
          </span>
        </p>
        <div className="ui-inline" style={{ marginTop: 8 }}>
          <input className="ui-input mono" type="password" autoComplete="off" spellCheck={false}
            value={code} onChange={(e) => setCode(e.target.value)} placeholder={t("routesExt.expressVpnActivationCodePlaceholder")}
            onKeyDown={(e) => { if (e.key === "Enter" && code.trim()) void run(() => expressVpnLogin(code.trim())); }} />
          <button type="button" className="btn-accent ui-primary" disabled={!code.trim() || busy}
            onClick={() => void run(async () => { const r = await expressVpnLogin(code.trim()); setCode(""); return r; })}>
            {busy ? t("routesExt.signingIn") : t("routesExt.signIn")}
          </button>
          <button type="button" className="ui-btn" disabled={busy} onClick={() => void refresh()}>
            <Icon d={ic.refreshCw} size={12} /> {t("routesExt.recheck")}
          </button>
        </div>
        {error && <div role="status" className="ui-verdict bad">{error}</div>}
      </div>
    );
  }

  return (
    <div className="cx-account">
      <p className="ui-note">
        <span className={`ui-dot ${st.connected ? "ok" : "muted"}`} aria-hidden="true" />
        <span>
          {st.connected
            ? `${t("routesExt.expressVpnConnectedTo", { region: st.region || "ExpressVPN" })}${st.protocol ? ` · ${st.protocol}` : ""}${st.vpn_ip ? ` · ${st.vpn_ip}` : ""}`
            : `${t("routesExt.expressVpnReady")}${st.smart_location ? ` · ${t("routesExt.expressVpnFastest", { location: st.smart_location })}` : ""}`}
        </span>
      </p>
      {st.split_tunnel?.toLowerCase() === "enabled" && (
        <p className="ui-note" style={{ marginTop: 6 }}>
          <Icon d={ic.alertTriangle} size={13} />
          <span>{t("routesExt.expressVpnSplitTunnelWarning")}</span>
        </p>
      )}
      <div className="ui-inline wrap" style={{ marginTop: 8 }}>
        <select className="cx-select" value={pickedRegion} onChange={(e) => setPickedRegion(e.target.value)} aria-label={t("routesExt.expressVpnRegion")}>
          <option value="smart">
            {st.smart_location
              ? t("routesExt.expressVpnSmartLocationWithName", { location: prettySlug(st.smart_location) })
              : t("routesExt.expressVpnSmartLocation")}
          </option>
          {st.regions.map((r) => <option key={r} value={r}>{prettySlug(r)}</option>)}
        </select>
        {st.regions_loading && <span style={{ fontSize: 11, opacity: 0.7 }}>{t("routesExt.loadingRegions")}</span>}
        <button type="button" className="btn-accent ui-primary" disabled={busy}
          onClick={() => void run(async () => {
            const res = await expressVpnConnect(pickedRegion);
            if (res.connected && onAddSystemVpn) await onAddSystemVpn(`ExpressVPN · ${prettySlug(res.region || pickedRegion)}`);
            return res;
          })}>
          <Icon d={ic.play} size={12} /> {busy ? t("routesExt.connecting") : t("routesExt.connect")}
        </button>
        {st.connected && (
          <button type="button" className="ui-btn" disabled={busy} onClick={() => void run(() => expressVpnDisconnect())}>
            <Icon d={ic.power} size={12} /> {t("routesExt.disconnect")}
          </button>
        )}
        <button type="button" className="ui-btn" disabled={busy} onClick={() => void refresh()}>
          <Icon d={ic.refreshCw} size={12} /> {t("routesExt.refresh")}
        </button>
        <button type="button" className="ui-btn" disabled={busy} onClick={() => void run(() => expressVpnLogout())}>
          {t("routesExt.signOut")}
        </button>
      </div>
      {error && <div role="status" className="ui-verdict bad">{error}</div>}
    </div>
  );
}
