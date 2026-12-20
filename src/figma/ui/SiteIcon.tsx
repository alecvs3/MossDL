// A site's icon anywhere a download, link or host is shown. Order: the app's
// bundled provider logo, then the favicon the engine cached for that host,
// then a letter tile. Lookups from one render pass go to the engine together.
import React, { useEffect, useState } from "react";
import { getFaviconsBatch } from "../../api";
import { emitLog } from "../../lib/telemetry";
import { ProviderIcon, detectProvider, getBundledProviderIcon } from "../icons";

const FAVICON_CACHE_KEY = "mossdl.favicons.v1";
const POSITIVE_TTL_MS = 24 * 60 * 60 * 1000;
const NEGATIVE_TTL_MS = 60 * 60 * 1000;
const FAILURE_BACKOFF_MS = 60 * 1000;
const PENDING_RETRY_MS = 4 * 1000;
const MAX_PENDING_RETRIES = 2;
const MAX_PERSISTED_HOSTS = 120;
const MAX_PERSISTED_ICON_CHARS = 12_288;
const IPV4_RE = /^\d{1,3}(?:\.\d{1,3}){3}$/;

interface PersistedFaviconEntry {
  icon: string | null;
  at: number;
}

const known = new Map<string, string | null>();
const waiting = new Map<string, Set<(icon: string | null) => void>>();
const inFlight = new Set<string>();
const failedUntil = new Map<string, number>();
const pendingRetries = new Map<string, number>();
let persistedCache: Record<string, PersistedFaviconEntry> | null = null;
let timer: number | undefined;
let retryTimer: number | undefined;

function isValidFaviconHost(host: string): boolean {
  if (!host || !host.includes(".") || host.includes(":")) return false;
  if (IPV4_RE.test(host)) return false;
  return true;
}

function loadPersistedCache(): Record<string, PersistedFaviconEntry> {
  if (persistedCache) return persistedCache;
  persistedCache = {};
  if (typeof window === "undefined") return persistedCache;
  try {
    const raw = window.localStorage.getItem(FAVICON_CACHE_KEY);
    if (!raw) return persistedCache;
    const parsed = JSON.parse(raw) as unknown;
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) return persistedCache;
    const now = Date.now();
    for (const [host, entry] of Object.entries(parsed as Record<string, unknown>)) {
      if (!isValidFaviconHost(host) || !entry || typeof entry !== "object") continue;
      const rec = entry as Record<string, unknown>;
      if (typeof rec.at !== "number" || !Number.isFinite(rec.at)) continue;
      if (rec.icon !== null && typeof rec.icon !== "string") continue;
      const ttl = rec.icon === null ? NEGATIVE_TTL_MS : POSITIVE_TTL_MS;
      if (now - rec.at > ttl) continue;
      persistedCache[host] = { icon: rec.icon, at: rec.at };
      known.set(host, rec.icon);
    }
  } catch {
    persistedCache = {}; // Unreadable or blocked storage falls back to in-memory only
  }
  return persistedCache;
}

function persistIcon(host: string, icon: string | null): void {
  if (typeof window === "undefined") return;
  if (icon !== null && icon.length > MAX_PERSISTED_ICON_CHARS) return;
  const cache = loadPersistedCache();
  cache[host] = { icon, at: Date.now() };
  const keys = Object.keys(cache);
  if (keys.length > MAX_PERSISTED_HOSTS) {
    keys.sort((a, b) => cache[a].at - cache[b].at);
    for (const stale of keys.slice(0, keys.length - MAX_PERSISTED_HOSTS)) {
      delete cache[stale];
    }
  }
  try {
    window.localStorage.setItem(FAVICON_CACHE_KEY, JSON.stringify(cache));
  } catch {
    // Quota or blocked storage must never break icon rendering
  }
}

function lookupKnown(host: string): string | null | undefined {
  if (known.has(host)) return known.get(host);
  const cache = loadPersistedCache();
  if (host in cache) return cache[host].icon;
  return undefined;
}

function settleHost(host: string, icon: string | null, persist = true): void {
  known.set(host, icon);
  if (persist) persistIcon(host, icon);
  failedUntil.delete(host);
  pendingRetries.delete(host);
  inFlight.delete(host);
  waiting.get(host)?.forEach((cb) => cb(icon));
  waiting.delete(host);
}

function schedulePendingRetry(delayMs: number): void {
  if (retryTimer !== undefined) return;
  retryTimer = window.setTimeout(() => {
    retryTimer = undefined;
    flush();
  }, delayMs);
}

function flush() {
  timer = undefined;
  const now = Date.now();
  const hosts = [...waiting.keys()]
    .filter((h) => {
      if (known.has(h) || inFlight.has(h) || (waiting.get(h)?.size ?? 0) === 0) return false;
      const retryAt = failedUntil.get(h);
      return retryAt === undefined || now >= retryAt;
    })
    .sort();
  if (!hosts.length) return;
  hosts.forEach((h) => inFlight.add(h));
  getFaviconsBatch(hosts).then(
    ({ icons, pending }) => {
      const pendingSet = new Set(pending.map((h) => h.trim().toLowerCase()));
      let earliestPendingRetry: number | null = null;
      for (const h of hosts) {
        if (pendingSet.has(h) && !icons[h]) {
          inFlight.delete(h);
          const attempts = (pendingRetries.get(h) ?? 0) + 1;
          const hasWaiters = (waiting.get(h)?.size ?? 0) > 0;
          if (!hasWaiters) {
            waiting.delete(h);
            pendingRetries.delete(h);
          } else if (attempts <= MAX_PENDING_RETRIES) {
            pendingRetries.set(h, attempts);
            const retryAt = Date.now() + PENDING_RETRY_MS;
            failedUntil.set(h, retryAt);
            earliestPendingRetry = earliestPendingRetry === null ? retryAt : Math.min(earliestPendingRetry, retryAt);
          } else {
            // Exhausted retries: avoid poisoning localStorage with a transient miss.
            settleHost(h, null, false);
          }
          continue;
        }
        settleHost(h, icons[h] ?? null);
      }
      if (earliestPendingRetry !== null) {
        schedulePendingRetry(Math.max(100, earliestPendingRetry - Date.now()));
      }
    },
    (error: unknown) => {
      void emitLog("WARNING", "ui:favicons", "Favicon lookup failed", { hosts }, error);
      const retryAt = Date.now() + FAILURE_BACKOFF_MS;
      for (const h of hosts) {
        inFlight.delete(h);
        failedUntil.set(h, retryAt);
        waiting.delete(h);
      }
    },
  );
}

function request(host: string, cb: (icon: string | null) => void) {
  const retryAt = failedUntil.get(host);
  if (retryAt !== undefined && Date.now() < retryAt) return () => {};
  if (!waiting.has(host)) waiting.set(host, new Set());
  waiting.get(host)!.add(cb);
  if (!inFlight.has(host) && timer === undefined) timer = window.setTimeout(flush, 30);
  return () => { waiting.get(host)?.delete(cb); };
}

export const hostOfUrl = (url?: string | null): string => {
  if (!url) return "";
  try { return new URL(url.includes("://") ? url : `https://${url}`).hostname.replace(/^www\./, "").toLowerCase(); } catch { return ""; }
};

export function SiteIcon({ url, host, size = 16 }: { url?: string | null; host?: string | null; size?: number }) {
  const h = (host || hostOfUrl(url)).replace(/^www\./, "").toLowerCase();
  const fetchable = isValidFaviconHost(h);
  const provider = h ? detectProvider(`https://${h}`) : "direct";
  const bundled = provider !== "direct" && Boolean(getBundledProviderIcon(provider));
  const [icon, setIcon] = useState<string | null | undefined>(() => (fetchable ? lookupKnown(h) : null));
  const [broken, setBroken] = useState(false);

  useEffect(() => {
    setBroken(false);
    if (!h || bundled || !fetchable) return;
    const cached = lookupKnown(h);
    if (cached !== undefined) { setIcon(cached); return; }
    setIcon(undefined);
    return request(h, setIcon);
  }, [h, bundled, fetchable]);

  if (bundled) return <ProviderIcon provider={provider} size={size} />;
  if (icon && !broken) {
    return (
      <img
        src={icon}
        alt=""
        width={size}
        height={size}
        draggable={false}
        onError={() => {
          setBroken(true);
          if (fetchable) settleHost(h, null);
        }}
        className="site-icon"
        style={{ width: size, height: size }}
      />
    );
  }
  return (
    <span className="site-letter" style={{ width: size, height: size, fontSize: Math.max(8, size * 0.56) }} aria-hidden="true">
      {h ? h[0].toUpperCase() : "?"}
    </span>
  );
}
