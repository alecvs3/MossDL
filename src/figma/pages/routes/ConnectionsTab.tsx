// Left: your connections and every supported provider. Right: the selected
// provider's locations, or its setup guide when nothing is imported yet.
import React, { useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { openPath, type RouteProfile } from "../../../api";
import { Icon, ic } from "../../icons";
import { ActionMenu, isMenuKey, menuAnchor, type MenuEntry } from "../../ui/ActionMenu";
import { toast } from "../../ui/Toasts";
import { PROVIDERS, providerById, providerOfRoute, type Provider } from "./providers";
import { ProviderLogo } from "./ProviderLogo";
import { ProviderSetup } from "./ProviderSetup";
import { ProviderLocations } from "./ProviderLocations";
import type { AuthKind } from "./AccountSignIn";
import type { useConnections } from "./useConnections";
import type { RouteSettings } from "./ConnectionsSettings";

type Data = ReturnType<typeof useConnections>;
type Entry = { id: string; name: string; sub: string; provider?: Provider; kind?: "direct" | "custom"; routes: RouteProfile[] };

/** Tier A & 1-conf-seed WireGuard providers wired natively inside Transfer. */
const ACCOUNT_PROVIDERS: Record<string, AuthKind> = {
  mullvad: "account_number",
  ivpn: "account_id",
  nordvpn: "access_token",
  pia: "credentials",
  cyberghost: "credentials",
  ipvanish: "credentials",
  warp: "one_click",
  ovpn: "credentials",
  airvpn: "conf_seed",
  surfshark: "conf_seed",
  windscribe: "conf_seed",
};

export function ConnectionsTab({ data, activeId, onUse, onActivated, settings, onSettingChange }: {
  data: Data; activeId: string; onUse: (r: RouteProfile) => void; onActivated: (id: string) => void;
  settings: RouteSettings; onSettingChange: (key: keyof RouteSettings, value: string | boolean) => void;
}) {
  const { t } = useTranslation();
  const [selected, setSelected] = useState<string>(() => {
    const active = data.routes.find((r) => r.id === activeId);
    return (active && providerOfRoute(active)) || "direct";
  });
  const [query, setQuery] = useState("");
  const [menu, setMenu] = useState<{ x: number; y: number; items: MenuEntry[]; label: string } | null>(null);
  const [showGuide, setShowGuide] = useState(false);
  const listRef = useRef<HTMLDivElement | null>(null);

  const entries = useMemo(() => {
    const byProvider = new Map<string, RouteProfile[]>();
    for (const r of data.routes) {
      const p = providerOfRoute(r);
      if (p) byProvider.set(p, [...(byProvider.get(p) ?? []), r]);
    }
    const direct: Entry = { id: "direct", name: t("routesExt.direct"), sub: t("routesExt.directSubtitle"), kind: "direct", routes: byProvider.get("direct") ?? [] };
    const mine: Entry[] = [];
    const rest: Entry[] = [];
    for (const provider of PROVIDERS) {
      const routes = byProvider.get(provider.id) ?? [];
      const e: Entry = {
        id: provider.id,
        name: provider.name,
        provider,
        routes,
        sub: routes.length ? (routes.length === 1 ? t("routesExt.locationCountOne", { count: routes.length }) : t("routesExt.locationCountOther", { count: routes.length })) : provider.badge,
      };
      (routes.length ? mine : rest).push(e);
    }
    const custom = byProvider.get("custom") ?? [];
    if (custom.length) mine.push({ id: "custom", name: t("routesExt.otherWireGuard"), sub: t("routesExt.countImported", { count: custom.length }), kind: "custom", routes: custom });
    const q = query.trim().toLowerCase();
    const match = (e: Entry) => !q || e.name.toLowerCase().includes(q);
    return { mine: [direct, ...mine].filter(match), rest: rest.filter(match) };
  }, [data.routes, query, t]);
  const flat = [...entries.mine, ...entries.rest];
  const emptyCustomEntry: Entry = {
    id: "custom",
    name: t("routesExt.otherWireGuard"),
    sub: t("routesExt.anyProvider"),
    kind: "custom",
    routes: [],
  };
  const current = selected === "custom"
    ? (flat.find((e) => e.id === "custom") ?? emptyCustomEntry)
    : (flat.find((e) => e.id === selected) ?? entries.mine[0]);

  const select = (id: string, focus = false) => {
    setSelected(id);
    setShowGuide(false);
    if (focus) requestAnimationFrame(() => listRef.current?.querySelector<HTMLElement>(`[data-entry="${id}"]`)?.focus());
  };

  const entryMenu = (e: Entry): MenuEntry[] => {
    if (e.kind === "direct") {
      const route = e.routes[0];
      return [
        { label: t("routesExt.useForDownloads"), checked: activeId === route?.id || activeId === "auto", onSelect: () => route && onUse(route) },
        { label: t("routesExt.checkConnection"), icon: ic.refreshCw, onSelect: () => route && void data.check(route) },
      ];
    }
    if (!e.routes.length && e.provider) return [
      { label: t("routesExt.setUpProvider", { name: e.name }), icon: ic.plus, kbd: "Enter", onSelect: () => select(e.id) },
      ...(e.provider.guideUrl ? [{ label: t("routesExt.openSetupPage"), icon: ic.externalLink, onSelect: () => void openPath(e.provider!.guideUrl!).catch((err) => toast(String(err), { tone: "danger" })) }] : []),
      ...(e.provider.githubToolUrl ? [{ label: t("routesExt.openTool", { name: e.provider.githubToolLabel ?? t("routesExt.communityToolLower") }), icon: ic.externalLink, onSelect: () => void openPath(e.provider!.githubToolUrl!).catch((err) => toast(String(err), { tone: "danger" })) }] : []),
    ];
    return [
      { label: t("routesExt.checkEveryLocation"), icon: ic.refreshCw, onSelect: () => void data.checkMany(e.routes) },
      { label: t("routesExt.useNextHealthyConnection"), icon: ic.swap, onSelect: async () => {
        const next = await data.nextBest(activeId);
        if (next) { onActivated(next.id); toast(t("routesExt.downloadsNowUse", { name: next.region || next.id }), { tone: "ok" }); }
        else toast(t("routesExt.noOtherHealthyConnection"));
      } },
      "-",
      { label: t("routesExt.importMoreLocations"), icon: ic.upload, onSelect: () => { select(e.id); setShowGuide(true); } },
      ...(e.provider ? [{ label: t("routesExt.showSetupGuide"), icon: ic.book, onSelect: () => { select(e.id); setShowGuide(true); } }] : []),
      "-",
      { label: t("routesExt.removeAllLocations", { count: e.routes.length }), icon: ic.trash, danger: true, onSelect: () => data.remove(e.routes, e.name) },
    ];
  };

  const onListKey = (ev: React.KeyboardEvent) => {
    const i = flat.findIndex((x) => x.id === current?.id);
    const go = (to: number) => { ev.preventDefault(); select(flat[Math.max(0, Math.min(flat.length - 1, to))].id, true); };
    if (ev.key === "ArrowDown") go(i + 1);
    else if (ev.key === "ArrowUp") go(i - 1);
    else if (ev.key === "Home") go(0);
    else if (ev.key === "End") go(flat.length - 1);
    else if (isMenuKey(ev) && current) {
      ev.preventDefault();
      const el = listRef.current?.querySelector(`[data-entry="${current.id}"]`);
      if (el) { const at = menuAnchor(el); setMenu({ ...at, items: entryMenu(current), label: t("routesExt.actionsFor", { name: current.name }) }); }
    }
  };

  const item = (e: Entry) => {
    const isActive = e.routes.some((r) => r.id === activeId) || (e.kind === "direct" && (activeId === "auto" || activeId === "direct"));
    return (
      <div
        key={e.id}
        data-entry={e.id}
        role="option"
        aria-selected={current?.id === e.id}
        tabIndex={current?.id === e.id ? 0 : -1}
        className={`cx-conn${current?.id === e.id ? " on" : ""}${e.routes.length || e.kind ? "" : " off"}`}
        onClick={() => select(e.id)}
        onContextMenu={(ev) => { ev.preventDefault(); select(e.id); setMenu({ x: ev.clientX, y: ev.clientY, items: entryMenu(e), label: t("routesExt.actionsFor", { name: e.name }) }); }}
      >
        <ProviderLogo provider={e.provider} kind={e.kind} size={30} />
        <span className="cx-conn-text">
          <span className="cx-conn-name">{e.name}</span>
          <span className="cx-conn-sub">{e.sub}</span>
        </span>
        {isActive && <span className="ui-dot ok" title={t("routesExt.usedForDownloads")} aria-label={t("routesExt.usedForDownloads")} />}
      </div>
    );
  };

  return (
    <div className="cx-split">
      <aside className="cx-list" aria-label={t("routesExt.providers")}>
        <label className="cx-search">
          <Icon d={ic.search} size={12} />
          <input value={query} onChange={(e) => setQuery(e.target.value)} placeholder={t("routesExt.findProvider")} aria-label={t("routesExt.findProvider")} />
        </label>
        <div role="listbox" aria-label={t("routesExt.connections")} ref={listRef} onKeyDown={onListKey} className="cx-listbox">
          {entries.mine.length > 0 && <div className="cx-sec" role="presentation">{t("routesExt.yourConnections")}</div>}
          {entries.mine.map(item)}
          {entries.rest.length > 0 && <div className="cx-sec" role="presentation">{t("routesExt.allProvidersCount", { count: entries.rest.length })}</div>}
          {entries.rest.map(item)}
          {!flat.length && <p className="ui-empty">{t("routesExt.noProviderMatches")}</p>}
        </div>
        <button type="button" className="cx-conn cx-import" onClick={() => { select("custom"); setShowGuide(true); }}>
          <ProviderLogo kind="import" size={30} />
          <span className="cx-conn-text"><span className="cx-conn-name">{t("routesExt.importWireGuardConf")}</span><span className="cx-conn-sub">{t("routesExt.anyProvider")}</span></span>
        </button>
      </aside>

      <div className="cx-detail">
        {current && (current.routes.length && !showGuide ? (
          <ProviderLocations
            entry={current}
            provider={current.provider}
            data={data}
            activeId={activeId}
            settings={settings}
            onUse={onUse}
            onActivated={onActivated}
            onSettingChange={onSettingChange}
            onImportMore={() => setShowGuide(true)}
            onMenu={(x, y, items, label) => setMenu({ x, y, items, label })}
          />
        ) : (
          <ProviderSetup
            key={current.id}
            provider={current.provider ?? providerById(current.id)}
            custom={current.id === "custom" || current.kind === "custom"}
            onImport={async (conf, location) => {
              const route = await data.importWireguard(current.provider?.id ?? "custom", conf, location);
              setShowGuide(false);
              toast(t("routesExt.importedLocation", { location }), { tone: "ok" });
              if (route) void data.check(route);
            }}
            onAddSystemVpn={async (label) => {
              const route = await data.addSystemVpn(current.provider?.id ?? "system", label);
              setShowGuide(false);
              toast(t("routesExt.addedSystemVpn", { label }), { tone: "ok" });
              if (route) void data.check(route);
            }}
            onAddTor={async (port, label) => {
              const route = await data.addTorRoute(port, label);
              setShowGuide(false);
              toast(t("routesExt.addedRoute", { label }), { tone: "ok" });
              if (route) void data.check(route);
            }}
            onBack={current.routes.length ? () => setShowGuide(false) : undefined}
            account={ACCOUNT_PROVIDERS[current.id] ? {
              authKind: ACCOUNT_PROVIDERS[current.id],
              locations: current.routes.filter((r) => r.peer_public_key).length,
              onSignIn: async (payload) => { await data.account("signIn", current.id, payload); setShowGuide(false); toast(t("routesExt.signedInToProvider", { name: current.name }), { tone: "ok" }); },
              onRefresh: async () => { await data.account("refresh", current.id); toast(t("routesExt.serverListUpdated"), { tone: "ok" }); },
              onSignOut: async () => { await data.account("signOut", current.id); toast(t("routesExt.signedOutOfProvider", { name: current.name })); },
            } : undefined}
          />
        ))}
      </div>

      {menu && <ActionMenu x={menu.x} y={menu.y} items={menu.items} label={menu.label} onClose={() => setMenu(null)} />}
    </div>
  );
}
