// Stealth browser downloads (Clearcote Chromium + slim Camoufox Gecko) as the
// engine reports them: start them, then read real progress while they run.
// Shared by the Welcome Wizard, Captchas > Solvers, and Explore's gated banner.
import { useCallback, useEffect, useRef, useState } from "react";
import {
  checkCamoufoxStatus,
  checkClearcoteStatus,
  getCamoufoxInstall,
  getClearcoteInstall,
  startCamoufoxInstall,
  startClearcoteInstall,
  type CamoufoxInstall,
  type CamoufoxStatus,
  type ClearcoteInstall,
  type ClearcoteStatus,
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
