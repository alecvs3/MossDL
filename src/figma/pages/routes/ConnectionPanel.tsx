// Right-hand panel of a provider's locations: act on the picked server, see
// what the engine measured for it, and the switching rules. Only values the
// engine reports are shown; nothing here is estimated.
import React from "react";
import { useTranslation } from "react-i18next";
import type { TFunction } from "i18next";
import type { RouteProfile } from "../../../api";
import { formatBytes } from "../../../lib/format";
import { Icon, ic } from "../../icons";
import type { RouteSettings } from "./ConnectionsSettings";
import type { Health } from "./useConnections";

const ago = (t: TFunction, ms?: number) => {
  if (!ms) return t("routesExt.never");
  const s = Math.round((Date.now() - ms) / 1000);
  return s < 60 ? t("routesExt.justNow") : s < 3600 ? t("routesExt.minAgo", { count: Math.round(s / 60) }) : t("routesExt.hoursAgo", { count: Math.round(s / 3600) });
};
/** Where a WireGuard location's tunnel runs: inside MossDL when its keys were imported. */
const runsIn = (t: TFunction, r: RouteProfile) =>
  r.credential_ref && r.tunnel !== "system" ? t("routesExt.runsInMossdl") : t("routesExt.runsInWireguardApp");

export const latencyClass = (ms?: number | null) => (ms == null ? "" : ms < 80 ? "good" : ms < 200 ? "fair" : "slow");
export const healthDot = (h?: Health) => (h?.checking ? "busy" : !h ? "muted" : h.healthy ? "ok" : "bad");
export const statusText = (h: Health | undefined, direct: boolean, t?: TFunction) => {
  if (h?.checking) return t ? t("routesExt.checking") : "Checking…";
  if (!h) return t ? t("routesExt.notChecked") : "Not checked";
  if (h.healthy) return direct ? (t ? t("routesExt.online") : "Online") : (t ? t("routesExt.tunnelUp") : "Tunnel up");
  return t ? t("routesExt.down") : "Down";
};

function Toggle({ on, label, hint, onChange }: { on: boolean; label: string; hint?: string; onChange: (v: boolean) => void }) {
  return (
    <button type="button" role="switch" aria-checked={on} className="cx-panel-toggle" title={hint} onClick={() => onChange(!on)}>
      <span>{label}</span>
      <span className={`mini-switch${on ? " on" : ""}`} aria-hidden="true" />
    </button>
  );
}

export function ConnectionPanel({ picked, pickedHealth, active, activeHealth, inUse, canDisconnect, settings,
  onConnect, onDisconnect, onNextBest, onCheckAll, onCheckPicked, onSettingChange }: {
  picked?: RouteProfile;
  pickedHealth?: Health;
  active?: RouteProfile;
  activeHealth?: Health;
  inUse: boolean;
  canDisconnect: boolean;
  settings: RouteSettings;
  onConnect: () => void;
  onDisconnect: () => void;
  onNextBest: () => void;
  onCheckAll: () => void;
  onCheckPicked: () => void;
  onSettingChange: (key: keyof RouteSettings, value: string | boolean) => void;
}) {
  const { t } = useTranslation();
  const direct = picked?.kind === "direct";
  const name = (r?: RouteProfile) => (r ? r.region || (r.kind === "direct" ? t("routesExt.direct") : r.id) : "—");
  return (
    <aside className="cx-side" aria-label={t("routesExt.connection")}>
      <section>
        <div className="cx-side-head">
          <h3>{t("routesExt.connection")}</h3>
          <span className="cx-side-state">
            <span className={`ui-dot ${active ? healthDot(activeHealth) : "muted"}`} aria-hidden="true" />
            {active ? `${name(active)} · ${statusText(activeHealth, active.kind === "direct", t)}` : t("routesExt.direct")}
          </span>
        </div>
        <button type="button" className="btn-accent cx-side-primary" disabled={!picked || inUse || pickedHealth?.checking} onClick={onConnect}
          title={inUse ? t("routesExt.currentlyInUse") : t("routesExt.sendDownloadsThrough", { name: name(picked) })}>
          <Icon d={pickedHealth?.checking ? ic.refreshCw : ic.play} size={12} /> <span className="truncate" title={inUse ? t("routesExt.inUse") : pickedHealth?.checking ? t("routesExt.connecting") : t("routesExt.connectTo", { name: name(picked) })}>{inUse ? t("routesExt.inUse") : pickedHealth?.checking ? t("routesExt.connecting") : t("routesExt.connectTo", { name: name(picked) })}</span>
        </button>
        <div className="cx-side-row">
          <button type="button" className="ui-btn" disabled={!canDisconnect} onClick={onDisconnect} title={t("routesExt.disconnectTitle")}>
            <Icon d={ic.power} size={12} /> {t("routesExt.disconnect")}
          </button>
          <button type="button" className="ui-btn" onClick={onNextBest} title={t("routesExt.nextBestTitle")}>
            <Icon d={ic.swap} size={12} /> {t("routesExt.nextBest")}
          </button>
        </div>
        <button type="button" className="ui-btn cx-side-wide" onClick={onCheckAll}><Icon d={ic.refreshCw} size={12} /> {t("routesExt.checkAllServers")}</button>
      </section>

      <section aria-labelledby="cx-side-sel">
        <div className="cx-side-head"><h3 id="cx-side-sel">{t("routesExt.selectedServer")}</h3>
          <button type="button" className="ui-link" disabled={!picked} onClick={onCheckPicked}>{t("routesExt.checkNow")}</button></div>
        {picked ? (
          <dl className="cx-facts">
            <dt>{t("routesExt.location")}</dt><dd title={name(picked)}>{name(picked)}</dd>
            {picked.endpoint && <><dt>{t("routesExt.server")}</dt><dd className="mono" title={picked.endpoint}>{picked.endpoint}</dd></>}
            <dt>{t("routesExt.status")}</dt><dd title={statusText(pickedHealth, direct, t)}><span className={`ui-dot ${healthDot(pickedHealth)}`} aria-hidden="true" /> {statusText(pickedHealth, direct, t)}</dd>
            <dt>{t("routesExt.exitIp")}</dt><dd className="mono" title={pickedHealth?.ip ?? undefined}>{pickedHealth?.ip ?? "—"}</dd>
            <dt>{t("routesExt.latency")}</dt><dd className={latencyClass(pickedHealth?.latencyMs)} title={pickedHealth?.latencyMs != null ? `${pickedHealth.latencyMs} ms` : undefined}>{pickedHealth?.latencyMs != null ? `${pickedHealth.latencyMs} ms` : "—"}</dd>
            <dt>{t("routesExt.checked")}</dt><dd title={ago(t, pickedHealth?.checkedAt)}>{ago(t, pickedHealth?.checkedAt)}</dd>
            {picked.kind === "wireguard" && <><dt>{t("routesExt.runsIn")}</dt><dd className="cx-wrap">{runsIn(t, picked)}</dd></>}
            {pickedHealth?.tunnel && <>
              <dt>{t("routesExt.handshake")}</dt><dd>{pickedHealth.tunnel.handshake_age != null ? t("routesExt.secondsAgo", { count: Math.round(pickedHealth.tunnel.handshake_age) }) : "—"}</dd>
              <dt>{t("routesExt.traffic")}</dt><dd title={`↓ ${formatBytes(pickedHealth.tunnel.rx_bytes ?? 0)} · ↑ ${formatBytes(pickedHealth.tunnel.tx_bytes ?? 0)}`}>↓ {formatBytes(pickedHealth.tunnel.rx_bytes ?? 0)} · ↑ {formatBytes(pickedHealth.tunnel.tx_bytes ?? 0)}</dd>
            </>}
            {pickedHealth?.error && !pickedHealth.healthy && <><dt>{t("routesExt.problem")}</dt><dd className="cx-err">{pickedHealth.error}</dd></>}
          </dl>
        ) : <p className="cx-set-note">{t("routesExt.pickServerInList")}</p>}
      </section>

      <section aria-labelledby="cx-side-sw">
        <div className="cx-side-head"><h3 id="cx-side-sw">{t("routesExt.switching")}</h3></div>
        <Toggle on={settings.autoSwitchOnQuota} label={t("routesExt.autoSwitchOnQuota")} hint={t("routesExt.autoSwitchOnQuotaHint")}
          onChange={(v) => onSettingChange("autoSwitchOnQuota", v)} />
        <Toggle on={settings.switchIncludesProxies} label={t("routesExt.includeProxies")} onChange={(v) => onSettingChange("switchIncludesProxies", v)} />
        <Toggle on={settings.allowDirectFallback} label={t("routesExt.allowDirectFallback")} hint={t("routesExt.allowDirectFallbackHint")}
          onChange={(v) => onSettingChange("allowDirectFallback", v)} />
      </section>
    </aside>
  );
}
