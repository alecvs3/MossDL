// Stealth browser downloads (Clearcote Chromium + slim Camoufox Gecko) as the
// engine reports them: start them, then read real progress while they run.
// Shared by the Welcome Wizard, Captchas > Solvers, and Explore's gated banner.
import { useCallback, useEffect, useRef, useState } from "react";
import {
  checkCamoufoxStatus,
  checkClearcoteStatus,
  getCamoufoxInstall,
  getClearcoteInstall,
  getStealthBrowsersInstall,
  startCamoufoxInstall,
  startClearcoteInstall,
  startStealthBrowsersInstall,
  type CamoufoxInstall,
  type CamoufoxStatus,
  type ClearcoteInstall,
  type ClearcoteStatus,
  type StealthBrowsersInstall,
} from "../../api";
import { emitLog } from "../../lib/telemetry";

const IDLE: ClearcoteInstall = { running: false, percent: 0, message: "", error: null, status: null };

interface StatusCache<S> {
  get: () => S | null;
  set: (status: S | null) => void;
  preload: (options?: { force?: boolean }) => Promise<S>;
}

function createStatusCache<S>(fetchStatus: () => Promise<S>): StatusCache<S> {
  let cached: S | null = null;
  let inflight: Promise<S> | null = null;
  return {
    get: () => cached,
    set: (status) => { cached = status; },
    preload: (options) => {
      if (!options?.force && cached) return Promise.resolve(cached);
      if (!options?.force && inflight) return inflight;
      const req = fetchStatus().then(
        (status) => {
          cached = status;
          if (inflight === req) inflight = null;
          return status;
        },
        (error) => {
          if (inflight === req) inflight = null;
          throw error;
        },
      );
      inflight = req;
      return req;
    },
  };
}

function useBrowserInstall(
  subsystem: string,
  getProgress: () => Promise<ClearcoteInstall>,
  startInstall: () => Promise<ClearcoteInstall>,
  cache: StatusCache<ClearcoteStatus>,
  onInstalled?: (install: ClearcoteInstall) => void,
) {
  const [install, setInstall] = useState<ClearcoteInstall>(IDLE);
  const done = useRef(onInstalled);
  done.current = onInstalled;

  useEffect(() => {
    getProgress().then(
      (state) => { if (state.running) setInstall(state); },
      (e: unknown) => void emitLog("WARNING", subsystem, "Install state unavailable", {}, e),
    );
  }, [getProgress, subsystem]);

  useEffect(() => {
    if (!install.running) return;
    const timer = window.setInterval(() => {
      getProgress().then((state) => {
        setInstall(state);
        if (!state.running && state.status) {
          cache.set(state.status);
          done.current?.(state);
        }
      }, (e: unknown) => {
        void emitLog("WARNING", subsystem, "Install progress unavailable", {}, e);
        setInstall((s) => ({ ...s, running: false, error: e instanceof Error ? e.message : String(e) }));
      });
    }, 500);
    return () => window.clearInterval(timer);
  }, [install.running, getProgress, subsystem, cache]);

  const start = useCallback(async () => {
    try {
      const next = await startInstall();
      setInstall(next);
      if (!next.running && next.status) {
        cache.set(next.status);
        done.current?.(next);
      }
    } catch (e) {
      setInstall({ ...IDLE, error: e instanceof Error ? e.message : String(e) });
    }
  }, [startInstall, cache]);

  return { install, start };
}

const clearcoteCache = createStatusCache<ClearcoteStatus>(checkClearcoteStatus);
const camoufoxCache = createStatusCache<CamoufoxStatus>(checkCamoufoxStatus);

export const getCachedClearcoteStatus = clearcoteCache.get;
export const setCachedClearcoteStatus = clearcoteCache.set;
export const preloadClearcoteStatus = clearcoteCache.preload;

export const getCachedCamoufoxStatus = camoufoxCache.get;
export const setCachedCamoufoxStatus = camoufoxCache.set;
export const preloadCamoufoxStatus = camoufoxCache.preload;

export function useClearcoteInstall(onInstalled?: (install: ClearcoteInstall) => void) {
  return useBrowserInstall("ui:clearcote", getClearcoteInstall, startClearcoteInstall, clearcoteCache, onInstalled);
}

export function useCamoufoxInstall(onInstalled?: (install: CamoufoxInstall) => void) {
  return useBrowserInstall("ui:camoufox", getCamoufoxInstall, startCamoufoxInstall, camoufoxCache, onInstalled);
}

const IDLE_ITEM = { running: false, installed: false, percent: 0, message: "", error: null, status: null };
const IDLE_BATCH: StealthBrowsersInstall = {
  running: false,
  overall_percent: 0,
  items: { node: IDLE_ITEM, clearcote: IDLE_ITEM, camoufox: IDLE_ITEM },
};

export function useStealthBrowsersInstall(
  onProgress?: (state: StealthBrowsersInstall) => void,
  options?: { skipCacheSync?: boolean },
) {
  const [batch, setBatch] = useState<StealthBrowsersInstall>(IDLE_BATCH);
  const cb = useRef(onProgress);
  cb.current = onProgress;
  const skipCacheSync = Boolean(options?.skipCacheSync);

  const syncCaches = useCallback((state: StealthBrowsersInstall) => {
    if (!skipCacheSync) {
      if (state.items.clearcote.status) clearcoteCache.set(state.items.clearcote.status);
      if (state.items.camoufox.status) camoufoxCache.set(state.items.camoufox.status);
    }
    cb.current?.(state);
  }, [skipCacheSync]);

  useEffect(() => {
    getStealthBrowsersInstall().then(
      (state) => {
        if (state.running) {
          setBatch(state);
          syncCaches(state);
        }
      },
      (e: unknown) => void emitLog("WARNING", "ui:stealth", "Stealth batch state unavailable", {}, e),
    );
  }, [syncCaches]);

  useEffect(() => {
    if (!batch.running) return;
    const timer = window.setInterval(() => {
      getStealthBrowsersInstall().then(
        (state) => {
          setBatch(state);
          syncCaches(state);
        },
        (e: unknown) => {
          void emitLog("WARNING", "ui:stealth", "Stealth batch progress unavailable", {}, e);
          setBatch((prev) => ({ ...prev, running: false }));
        },
      );
    }, 500);
    return () => window.clearInterval(timer);
  }, [batch.running, syncCaches]);

  const start = useCallback(async (targets?: Array<"node" | "clearcote" | "camoufox">, sandboxDir?: string | null) => {
    try {
      const next = await startStealthBrowsersInstall(targets, sandboxDir);
      setBatch(next);
      syncCaches(next);
    } catch (e) {
      const errMsg = e instanceof Error ? e.message : String(e);
      const failed = targets?.find((key) => key !== "node") ?? "clearcote";
      setBatch((prev) => ({
        ...prev,
        running: false,
        items: {
          ...prev.items,
          [failed]: { ...prev.items[failed], error: errMsg },
        },
      }));
    }
  }, [syncCaches]);

  return { batch, start };
}
