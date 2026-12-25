// Engine state and actions behind Connections. Route profiles, health checks
// and proxy tests all come from the engine; nothing here invents a status.
import { useCallback, useEffect, useRef, useState } from "react";
import {
  checkRouteHealth, deleteRouteProfile, getDefaultVpn, getTunnelStatus, listRouteProfiles, nextHealthyRoute, putSecret,
  providerAccountRefresh, providerAccountSignIn, providerAccountSignOut, rotateTorCircuit, saveRouteProfile, saveWireguardRoute,
  setDefaultVpn, testProxyDownload, vpnConnect, vpnDisconnect, type ProviderSignInPayload, type RouteProfile, type TunnelStatus,
} from "../../../api";
import { emitLog } from "../../../lib/telemetry";
import { toast, toastUndo } from "../../ui/Toasts";
import { proxyEndpoint, proxyRouteId, type ParsedProxy } from "./proxyParse";
import { wireguardRouteId } from "./providers";

export interface Health {
  healthy: boolean; checkedAt: number; ip?: string | null; error?: string | null; latencyMs?: number | null; checking?: boolean;
  /** A WireGuard route's tunnel in the core, as the core reports it. */
  tunnel?: TunnelStatus | null;
}

const message = (e: unknown) => (e instanceof Error ? e.message : String(e));

export function useConnections(initial: RouteProfile[]) {
  const [routes, setRoutes] = useState<RouteProfile[]>(initial);
  const [health, setHealth] = useState<Record<string, Health>>({});
  const [defaultVpnId, setDefaultVpnId] = useState<string>("");

  const reload = useCallback(async () => {
    try {
      const [list, def] = await Promise.all([listRouteProfiles(), getDefaultVpn().catch(() => ({ default_route_id: "" }))]);
      setRoutes(list);
      setDefaultVpnId(def.default_route_id || "");
    }
    catch (e) { void emitLog("WARNING", "ui:connections", "Could not list routes", {}, e); toast(`Couldn't load connections: ${message(e)}`, { tone: "danger" }); }
  }, []);
  useEffect(() => { void reload(); }, [reload]);
  useEffect(() => { if (initial.length) setRoutes(initial); }, [initial]);

  const mark = (id: string, patch: Partial<Health>) =>
    setHealth((all) => ({ ...all, [id]: { ...(all[id] ?? { healthy: false, checkedAt: 0 }), ...patch } }));

  /** WireGuard/VPN/direct routes: the engine's route health check. */
  const check = useCallback(async (route: RouteProfile) => {
    mark(route.id, { checking: true });
    try {
      if (["http_proxy", "socks5", "docker_socks5"].includes(route.kind)) {
        const r = await testProxyDownload(route.endpoint ?? "", route.kind === "http_proxy" ? "http_proxy" : "socks5", route.credential_ref);
        mark(route.id, { checking: false, healthy: r.ok, checkedAt: Date.now(), ip: r.egress_ip, latencyMs: r.latency_ms, error: r.ok ? null : r.error });
      } else {
        const r = await checkRouteHealth(route.id);
        const tunnel = route.kind === "wireguard" && route.tunnel !== "system" ? (await getTunnelStatus())[route.id] ?? null : null;
        mark(route.id, { checking: false, healthy: r.healthy, checkedAt: r.checked_at ? r.checked_at * 1000 : Date.now(),
          ip: r.public_ip, error: r.error, latencyMs: (r as { latency_ms?: number }).latency_ms ?? null, tunnel });
      }
    } catch (e) {
      void emitLog("WARNING", "ui:connections", "Route check failed", { route: route.id }, e);
      mark(route.id, { checking: false, healthy: false, checkedAt: Date.now(), error: message(e) });
    }
  }, []);

  const checkMany = useCallback(async (list: RouteProfile[]) => {
    // A few at a time: checks are network probes, not free.
    const queue = [...list];
    const worker = async () => { for (let r = queue.shift(); r; r = queue.shift()) await check(r); };
    await Promise.all([worker(), worker(), worker(), worker()]);
  }, [check]);

  const setEnabled = useCallback(async (route: RouteProfile, enabled: boolean) => {
    await saveRouteProfile({ ...route, enabled });
    await reload();
  }, [reload]);

  /** Hides the routes now and deletes them (and their stored keys) once the
   *  Undo window closes; Undo just shows them again. */
  const remove = useCallback((list: RouteProfile[], label: string) => {
    const ids = new Set(list.map((r) => r.id));
    setRoutes((all) => all.filter((r) => !ids.has(r.id)));
    toastUndo(`Removed ${label}`, () => {
      void (async () => {
        for (const r of list) {
          try { await deleteRouteProfile(r.id); }
          catch (e) { void emitLog("WARNING", "ui:connections", "Route delete failed", { route: r.id }, e); toast(`Couldn't remove ${r.region || r.id}: ${message(e)}`, { tone: "danger" }); }
        }
        await reload();
      })();
    }, () => void reload());
  }, [reload]);

  /** The whole .conf goes to the engine, which keeps the keys in the secret
   *  store; the tunnel then runs inside the app, no WireGuard app needed. */
  const importWireguard = useCallback(async (providerId: string, conf: string, location: string) => {
    const id = wireguardRouteId(providerId, location);
    await saveWireguardRoute(id, conf, location);
    const fresh = await listRouteProfiles();
    setRoutes(fresh);
    return fresh.find((r) => r.id === id) ?? null;
  }, []);

  /** Saves pasted proxies; logins go to the secret store, never into the route. */
  const importProxies = useCallback(async (list: ParsedProxy[]) => {
    const ids: string[] = [];
    for (const p of list) {
      const id = proxyRouteId(p);
      const credential_ref = p.username ? (await putSecret(`proxy/${id}`, `${p.username}:${p.password ?? ""}`, "proxy")).credential_ref : null;
      await saveRouteProfile({ id, kind: p.kind, endpoint: proxyEndpoint(p), region: null, enabled: true, credential_ref });
      ids.push(id);
    }
    const fresh = await listRouteProfiles();
    setRoutes(fresh);
    return fresh.filter((r) => ids.includes(r.id));
  }, []);

  /** Account sign-in / refresh / sign-out; each reloads the locations the engine made. */
  const account = useCallback(async (action: "signIn" | "refresh" | "signOut", provider: string, payload: string | ProviderSignInPayload = {}) => {
    if (action === "signIn") await providerAccountSignIn(provider, payload);
    else if (action === "refresh") await providerAccountRefresh(provider);
    else await providerAccountSignOut(provider);
    await reload();
  }, [reload]);

  const rotateTor = useCallback(async (route: RouteProfile) => {
    mark(route.id, { checking: true });
    try {
      const res = await rotateTorCircuit(route.id);
      mark(route.id, {
        checking: false,
        healthy: res.health?.healthy ?? false,
        checkedAt: res.health?.checked_at ? res.health.checked_at * 1000 : Date.now(),
        ip: res.health?.public_ip ?? null,
        error: res.health?.healthy ? null : (res.health?.error ?? "Circuit rotation failed"),
      });
      toast(res.health?.public_ip ? `New Tor circuit · ${res.health.public_ip}` : "Requested new Tor circuit", { tone: "ok" });
    } catch (e) {
      const msg = message(e);
      mark(route.id, { checking: false, healthy: false, checkedAt: Date.now(), error: msg });
      toast(`Tor circuit rotation failed: ${msg}`, { tone: "danger" });
    }
  }, []);

  const nextBest = useCallback(async (current: string | null) => {
    const res = await nextHealthyRoute(current);
    await reload();
    if (res.route && res.health) {
      mark(res.route.id, {
        checking: false,
        healthy: res.health.healthy,
        checkedAt: res.health.checked_at ? res.health.checked_at * 1000 : Date.now(),
        ip: res.health.public_ip ?? res.new_ip ?? null,
        error: res.health.healthy ? null : (res.health.error ?? null),
      });
    }
    return res.route;
  }, [reload]);

  const switching = useRef(false);
  /** Publish the route the engine selected, including when its health probe fails. */
  const connect = useCallback(async (route: RouteProfile, onActive: (id: string) => void) => {
    if (switching.current) return false;
    switching.current = true;
    mark(route.id, { checking: true });
    try {
      if (route.kind === "direct") {
        const res = await vpnDisconnect();
        onActive(res.active_route_id);
        if (res.previous_route_id !== res.active_route_id) {
          setHealth((all) => {
            const next = { ...all };
            delete next[res.previous_route_id];
            return next;
          });
        }
        await check(route);
        return true;
      }
      const res = await vpnConnect(route.id);
      onActive(res.active_route_id);
      mark(route.id, {
        checking: false,
        healthy: res.connected,
        checkedAt: res.health?.checked_at ? res.health.checked_at * 1000 : Date.now(),
        ip: res.health?.public_ip ?? null,
        error: res.connected ? null : (res.health?.error ?? "Connection failed"),
        tunnel: res.tunnel ?? null,
      });
      if (!res.connected && res.health?.error) {
        // The engine keeps the choice even when its check fails, so do not say nothing changed.
        toast(`${route.region || route.id} is selected, but its check failed: ${res.health.error}`, { tone: "danger" });
      } else if (res.connected) {
        const ip = res.health?.public_ip ? ` · ${res.health.public_ip}` : "";
        const label = route.region || route.id;
        toast(res.already_connected ? `Already connected to ${label}${ip}` : `Switched to ${label}${ip}`, { tone: "ok" });
      }
      return res.connected;
    } catch (e) {
      const msg = message(e);
      const direct = route.kind === "direct";
      void emitLog("WARNING", "ui:connections", direct ? "VPN disconnect failed" : "VPN connect failed", { route: route.id }, e);
      mark(route.id, { checking: false, healthy: false, checkedAt: Date.now(), error: msg });
      toast(direct ? `Could not disconnect: ${msg}` : `Could not connect to ${route.region || route.id}: ${msg}`, { tone: "danger" });
      return false;
    } finally {
      switching.current = false;
    }
  }, [check]);

  const disconnect = useCallback(async () => {
    try {
      await vpnDisconnect();
    } catch (e) {
      void emitLog("WARNING", "ui:connections", "VPN disconnect failed", {}, e);
    }
  }, []);

  /** Creates a System VPN route profile linked to a provider (e.g. ExpressVPN, CyberGhost, Tailscale). */
  const addSystemVpn = useCallback(async (providerId: string, label: string) => {
    const slug = label.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "") || "adapter";
    const id = `sys-${providerId}-${slug}`;
    await saveRouteProfile({ id, kind: "system_vpn", region: label, enabled: true });
    const fresh = await listRouteProfiles();
    setRoutes(fresh);
    return fresh.find((r) => r.id === id) ?? null;
  }, []);

  /** Creates a Tor SOCKS5 route profile (9050 system Tor or 9150 Tor Browser). */
  const addTorRoute = useCallback(async (port: number, label: string) => {
    const id = `tor-local-${port}`;
    await saveRouteProfile({ id, kind: "socks5", endpoint: `socks5://127.0.0.1:${port}`, region: label, enabled: true });
    const fresh = await listRouteProfiles();
    setRoutes(fresh);
    return fresh.find((r) => r.id === id) ?? null;
  }, []);

  const setDefault = useCallback(async (route: RouteProfile | null) => {
    const id = route?.id ?? "";
    const res = await setDefaultVpn(id);
    setDefaultVpnId(res.default_route_id || "");
    toast(route ? `Default VPN set to ${route.region || route.id}` : "Default VPN cleared", { tone: "ok" });
  }, []);

  return {
    routes, health, defaultVpnId, reload, check, checkMany, setEnabled, remove,
    importWireguard, importProxies, account, nextBest,
    connect, disconnect, addSystemVpn, addTorRoute, rotateTor, setDefault,
  };
}
