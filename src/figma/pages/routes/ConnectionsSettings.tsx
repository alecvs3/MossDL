// Connections settings. Every option here is read by the engine
// (engine/service.py quota handling and route selection).
import React from "react";
import { useTranslation } from "react-i18next";
import type { RouteProfile } from "../../../api";
import { routeLabel } from "./providers";

export interface RouteSettings {
  activeLocation: string;
  autoSwitchOnQuota: boolean;
  switchIncludesProxies: boolean;
  allowDirectFallback: boolean;
}

function Check({ checked, label, description, onChange, sub, settingId }: {
  checked: boolean; label: string; description?: string; onChange: (v: boolean) => void; sub?: boolean; settingId?: string;
}) {
  const id = `cx-set-${(settingId ?? label).replace(/\W+/g, "-").toLowerCase()}`;
  return (
    <div
      className={`cx-set-row check${sub ? " sub" : ""}`}
      role="checkbox"
      aria-checked={checked}
      aria-labelledby={id}
      aria-describedby={description ? `${id}-d` : undefined}
      tabIndex={0}
      onClick={() => onChange(!checked)}
      onKeyDown={(e) => { if (e.key === " " || e.key === "Enter") { e.preventDefault(); onChange(!checked); } }}
    >
      <span className={`cx-check${checked ? " on" : ""}`} aria-hidden="true" />
      <div className="cx-set-text">
        <div id={id} className="cx-set-label">{label}</div>
        {description && <div id={`${id}-d`} className="cx-set-desc">{description}</div>}
      </div>
    </div>
  );
}

export function ConnectionsSettings({ settings, routes, onChange }: {
  settings: RouteSettings;
  routes: RouteProfile[];
  onChange: (key: keyof RouteSettings, value: string | boolean) => void;
}) {
  const { t } = useTranslation();
  const usable = routes.filter((r) => r.enabled !== false);
  return (
    <div className="cx-settings">
      <section className="cx-set-group" aria-labelledby="cx-set-switch">
        <h3 id="cx-set-switch">{t("routesExt.automaticSwitching")}</h3>
        <div className="cx-set-card">
          <Check
            checked={settings.autoSwitchOnQuota}
            label={t("routesExt.autoSwitchQuotaLabel")}
            description={t("routesExt.autoSwitchQuotaDesc")}
            onChange={(v) => onChange("autoSwitchOnQuota", v)}
          />
          <Check
            sub
            settingId="Include proxies when switching"
            checked={settings.switchIncludesProxies}
            label={t("routesExt.includeProxiesWhenSwitching")}
            onChange={(v) => onChange("switchIncludesProxies", v)}
          />
        </div>
      </section>

      <section className="cx-set-group" aria-labelledby="cx-set-default">
        <h3 id="cx-set-default">{t("routesExt.newDownloads")}</h3>
        <div className="cx-set-card">
          <label className="cx-set-row" data-setting-id="Connection for new downloads">
            <div className="cx-set-text">
              <div className="cx-set-label">{t("routesExt.connectionForNewDownloads")}</div>
              <div className="cx-set-desc">{t("routesExt.connectionForNewDownloadsDesc")}</div>
            </div>
            <select
              className="cx-select"
              value={settings.activeLocation === "auto" && usable.some((r) => r.id === "direct") ? "direct" : settings.activeLocation}
              onChange={(e) => onChange("activeLocation", e.target.value)}
            >
              {settings.activeLocation !== "auto" && !usable.some((r) => r.id === settings.activeLocation) && (
                <option value={settings.activeLocation}>{settings.activeLocation}</option>
              )}
              {usable.map((r) => <option key={r.id} value={r.id}>{routeLabel(r)}</option>)}
            </select>
          </label>
          <Check
            settingId="Continue when the VPN is off"
            checked={settings.allowDirectFallback}
            label={t("routesExt.allowDirectFallbackLabel")}
            description={t("routesExt.allowDirectFallbackDesc")}
            onChange={(v) => onChange("allowDirectFallback", v)}
          />
        </div>
      </section>

      <p className="cx-set-note">
        {t("routesExt.wireguardLocationsNote")}
      </p>
    </div>
  );
}
