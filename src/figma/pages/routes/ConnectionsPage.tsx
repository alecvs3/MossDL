// Connections: VPN locations, proxies and switching rules on one page.
// Replaces the old multi-tab Routes/VPN page.
import React, { useEffect, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import type { RouteProfile } from "../../../api";
import { useConnections } from "./useConnections";
import { ConnectionsTab } from "./ConnectionsTab";
import { ProxiesTab } from "./ProxiesTab";
import { ConnectionsSettings, type RouteSettings } from "./ConnectionsSettings";
import { isProxyRoute, routeLabel } from "./providers";
import { PageTabs, type PageTab } from "../../ui/PageTabs";
import "./connections.css";

type Tab = "connections" | "proxies" | "settings";


export function ConnectionsPage({ routes: initialRoutes, settings, onSettingChange }: {
  routes: RouteProfile[];
  settings: RouteSettings;
  onSettingChange: (key: keyof RouteSettings, value: string | boolean) => void;
}) {
  const { t } = useTranslation();
  const data = useConnections(initialRoutes);
  const [tab, setTab] = useState<Tab>("connections");
  const [visited, setVisited] = useState<Set<Tab>>(() => new Set(["connections"]));
  useEffect(() => {
    setVisited((prev) => (prev.has(tab) ? prev : new Set([...prev, tab])));
  }, [tab]);
  const proxies = useMemo(() => data.routes.filter(isProxyRoute), [data.routes]);
  const tabs = useMemo<PageTab<Tab>[]>(() => [
    { id: "connections", label: t("routesExt.connections") },
    { id: "proxies", label: t("routesExt.proxies"), count: proxies.length },
    { id: "settings", label: t("routesExt.settings") },
  ], [t, proxies.length]);
  const active = data.routes.find((r) => r.id === settings.activeLocation);
  const activeHealth = active ? data.health[active.id] : undefined;

  // Check the route in use whenever it changes, so its status is real.
  useEffect(() => { if (active && !data.health[active.id]) void data.check(active); }, [active?.id]); // eslint-disable-line react-hooks/exhaustive-deps




  const useRoute = (route: RouteProfile) => {
    void data.connect(route, (id) => {
      if (id !== settings.activeLocation) onSettingChange("activeLocation", id);
    });
  };

  const defaultRoute = data.routes.find((r) => r.id === data.defaultVpnId);
  const onDirect = !active || active.kind === "direct";
  const direct = data.routes.find((r) => r.kind === "direct");

  return (
    <div className="page-shell">
      <div className="page-head">
        <PageTabs label={t("routesExt.connections")} idPrefix="cx" value={tab} onChange={setTab} tabs={tabs} />
        <span className="grow" />
        {defaultRoute && onDirect && (
          <button type="button" className="ui-primary" style={{ alignSelf: "center", height: 26, fontSize: 11, marginRight: 8 }}
            onClick={() => useRoute(defaultRoute)} title={t("routesExt.connectToDefaultVpnTitle", { name: routeLabel(defaultRoute) })}>
            {t("routesExt.connectRoute", { name: routeLabel(defaultRoute) })}
          </button>
        )}
        <span className="cx-now" title={activeHealth?.error ?? undefined}>
          <span className={`ui-dot ${!active || active.kind === "direct" ? "muted" : activeHealth?.checking ? "busy" : activeHealth?.healthy ? "ok" : activeHealth ? "bad" : "muted"}`} aria-hidden="true" />
          {t("routesExt.downloadsUse")} <b>{routeLabel(active)}</b>
        </span>
        {!onDirect && direct && (
          <button type="button" className="ui-link" onClick={() => useRoute(direct)} title={t("routesExt.disconnectTitle")}>
            {t("routesExt.useDirect")}
          </button>
        )}
        <span className="cx-sep" aria-hidden="true" />
        <button
          type="button"
          role="switch"
          aria-checked={settings.autoSwitchOnQuota}
          className="head-switch"
          title={t("routesExt.autoSwitchOnQuotaHeaderTitle")}
          onClick={() => onSettingChange("autoSwitchOnQuota", !settings.autoSwitchOnQuota)}
        >
          {t("routesExt.autoSwitchOnQuota")} <span className={`mini-switch${settings.autoSwitchOnQuota ? " on" : ""}`} aria-hidden="true" />
        </button>
      </div>

      <section id="cx-panel-connections" role="tabpanel" aria-labelledby="cx-tab-connections" hidden={tab !== "connections"} className="page-panel">
        {(tab === "connections" || visited.has("connections")) && <ConnectionsTab data={data} activeId={settings.activeLocation} onUse={useRoute} onActivated={(id) => onSettingChange("activeLocation", id)} settings={settings} onSettingChange={onSettingChange} />}
      </section>
      <section id="cx-panel-proxies" role="tabpanel" aria-labelledby="cx-tab-proxies" hidden={tab !== "proxies"} className="page-panel">
        {(tab === "proxies" || visited.has("proxies")) && <ProxiesTab data={data} proxies={proxies} activeId={settings.activeLocation} onUse={useRoute} />}
      </section>
      <section id="cx-panel-settings" role="tabpanel" aria-labelledby="cx-tab-settings" hidden={tab !== "settings"} className="page-panel page-scroll">
        {(tab === "settings" || visited.has("settings")) && <ConnectionsSettings settings={settings} routes={data.routes} onChange={onSettingChange} />}
      </section>
    </div>
  );
}
