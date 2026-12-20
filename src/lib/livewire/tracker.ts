import { invoke } from "@tauri-apps/api/core";
import { getRecentConsoleRecords, installConsoleHook } from "./consoleHook";
import { describeElement, type InspectedElementRef } from "./xray";

export interface InteractionSample {
  id: string;
  target: string;
  eventType: string;
  inpMs: number;
  at: number;
  slow: boolean;
}

export interface IpcSample {
  method: string;
  duration_ms: number;
  ok: boolean;
  req_bytes: number;
  res_bytes: number;
  interaction_id?: string;
  at: number;
}

export interface LiveWireVitals {
  enabled: boolean;
  lastInpMs: number | null;
  fps: number;
  cls: number;
  errorCount: number;
  slowCount: number;
  lastBundlePath: string | null;
  lastBundleAt: number | null;
  recent: InteractionSample[];
}

const INTERACTION_TTL_MS = 2000;
const AUTO_BUNDLE_COOLDOWN_MS = 5000;
const REDUNDANT_IPC_WINDOW_MS = 150;
const FAT_IPC_BYTES = 256 * 1024;
const PROFILER_SLOW_MS = 16;

let initialized = false;
let ixSeq = 0;
let activeIxId: string | null = null;
let activeIxAt = 0;
let lastPointerIxId: string | null = null;
let lastPointerIxAt = 0;
let lastAutoBundleAt = 0;
let pinnedElement: InspectedElementRef | null = null;
let xrayPickActive = false;
let fpsSamplingEnabled = true;
let fpsRafId: number | null = null;
let fpsFrames = 0;
let fpsLastSample = 0;
let lastProfilerLogAt = 0;

const recentIpc = new Map<string, number>();
const recentIpcRing: IpcSample[] = [];
const listeners = new Set<(v: LiveWireVitals) => void>();

let vitals: LiveWireVitals = {
  enabled: false,
  lastInpMs: null,
  fps: 60,
  cls: 0,
  errorCount: 0,
  slowCount: 0,
  lastBundlePath: null,
  lastBundleAt: null,
  recent: [],
};

function notify(): void {
  const snap = { ...vitals, recent: [...vitals.recent] };
  for (const cb of listeners) cb(snap);
}

export function subscribeLiveWireVitals(cb: (v: LiveWireVitals) => void): () => void {
  listeners.add(cb);
  cb({ ...vitals, recent: [...vitals.recent] });
  return () => {
    listeners.delete(cb);
  };
}

export function getActiveInteractionId(): string | undefined {
  if (!import.meta.env.DEV || !activeIxId) return undefined;
  if (performance.now() - activeIxAt > INTERACTION_TTL_MS) {
    activeIxId = null;
    return undefined;
  }
  return activeIxId;
}

export function setPinnedInspectedElement(ref: InspectedElementRef | null): void {
  pinnedElement = ref;
}

export function setXRayPickActive(active: boolean): void {
  xrayPickActive = active;
}

function sendPerfEvent(
  level: string,
  subsystem: string,
  message: string,
  interactionId: string | undefined,
  durationMs: number | undefined,
  context: Record<string, unknown>,
): void {
  if (!import.meta.env.DEV) return;
  void invoke("engine_request", {
    method: "log_event",
    params: {
      level,
      tier: "ui",
      subsystem,
      message,
      duration_ms: durationMs ?? null,
      ...(interactionId ? { interaction_id: interactionId } : {}),
      context,
    },
  }).catch(() => {
    // Ignore early-boot IPC failures
  });
}

function readJsHeapMb(): number | undefined {
  const mem = (performance as Performance & { memory?: { usedJSHeapSize?: number } }).memory;
  if (!mem || typeof mem.usedJSHeapSize !== "number") return undefined;
  return Math.round((mem.usedJSHeapSize / (1024 * 1024)) * 10) / 10;
}

export function setFpsSamplingEnabled(enabled: boolean): void {
  fpsSamplingEnabled = enabled;
  if (!import.meta.env.DEV || !initialized) return;
  if (enabled && !document.hidden) {
    startFpsLoop();
  } else {
    stopFpsLoop();
  }
}

function stopFpsLoop(): void {
  if (fpsRafId !== null) {
    cancelAnimationFrame(fpsRafId);
    fpsRafId = null;
  }
  fpsFrames = 0;
  fpsLastSample = 0;
}

function startFpsLoop(): void {
  if (fpsRafId !== null || !fpsSamplingEnabled || document.hidden) return;
  fpsFrames = 0;
  fpsLastSample = performance.now();
  const tickFps = (now: number) => {
    if (!fpsSamplingEnabled || document.hidden) {
      fpsRafId = null;
      return;
    }
    fpsFrames += 1;
    if (now - fpsLastSample >= 1000) {
      vitals.fps = Math.round((fpsFrames * 1000) / (now - fpsLastSample));
      fpsFrames = 0;
      fpsLastSample = now;
      notify();
    }
    fpsRafId = requestAnimationFrame(tickFps);
  };
  fpsRafId = requestAnimationFrame(tickFps);
}

export function collectUiStateSnapshot(
  inspectedElement?: InspectedElementRef | null,
): Record<string, unknown> {
  const active = document.activeElement;
  const openDialogs = Array.from(document.querySelectorAll("[role='dialog'], dialog[open]")).length;
  const activeTab = document.querySelector("[role='tab'][aria-selected='true']")?.textContent?.trim() ?? null;
  const activePage =
    document.querySelector("[data-page]")?.getAttribute("data-page") ??
    document.documentElement.dataset.page ??
    activeTab;
  const selectedNodes = Array.from(
    document.querySelectorAll("[data-task-id][aria-selected='true'], [data-row-selected='true'][data-task-id]"),
  );
  const selectedIds = selectedNodes
    .map((n) => n.getAttribute("data-task-id"))
    .filter((id): id is string => Boolean(id))
    .slice(0, 10);
  const searchEl = document.querySelector(
    'input[type="search"], input[data-role="filter"], input[placeholder*="Search" i]',
  ) as HTMLInputElement | null;
  const filterValue = searchEl && searchEl.type !== "password" ? searchEl.value.slice(0, 60) : null;
  const ds = document.documentElement.dataset;
  const inspected = inspectedElement !== undefined ? inspectedElement : pinnedElement;
  return {
    url: window.location.pathname + window.location.hash,
    viewport: { width: window.innerWidth, height: window.innerHeight, dpr: window.devicePixelRatio },
    page: activePage ?? null,
    active_tab: activeTab,
    open_dialogs: openDialogs,
    selected_count: selectedNodes.length,
    selected_ids: selectedIds,
    filter_value: filterValue || null,
    theme: ds.theme ?? null,
    material: ds.material ?? null,
    hidden: document.hidden,
    focused_element: active ? describeElement(active) : null,
    ...(inspected ? { inspected_element: inspected } : {}),
    js_heap_mb: readJsHeapMb() ?? null,
    cls_score: Math.round(vitals.cls * 1000) / 1000,
    vitals: {
      last_inp_ms: vitals.lastInpMs,
      fps: vitals.fps,
      cls: Math.round(vitals.cls * 1000) / 1000,
      error_count: vitals.errorCount,
      slow_count: vitals.slowCount,
    },
    recent_ipc: recentIpcRing.slice(-10),
    recent_console: getRecentConsoleRecords(10),
    recent_interactions: vitals.recent.slice(-8),
  };
}

export async function captureFlightBundle(
  trigger: "manual" | "error" | "freeze",
  note = "",
  inspectedElement?: InspectedElementRef | null,
): Promise<{ ok: boolean; bundle_path?: string; error?: string }> {
  if (!import.meta.env.DEV) return { ok: false, error: "dev_only" };
  const now = Date.now();
  if (trigger !== "manual" && now - lastAutoBundleAt < AUTO_BUNDLE_COOLDOWN_MS) {
    return { ok: false, error: "cooldown" };
  }
  if (trigger !== "manual") lastAutoBundleAt = now;

  try {
    const res = await invoke<{ ok?: boolean; bundle_path?: string; error?: string }>("engine_request", {
      method: "livewire_save_bundle",
      params: {
        trigger,
        note,
        interaction_id: getActiveInteractionId() ?? null,
        ui_state: collectUiStateSnapshot(inspectedElement),
        vitals: {
          last_inp_ms: vitals.lastInpMs,
          fps: vitals.fps,
          error_count: vitals.errorCount,
          slow_count: vitals.slowCount,
        },
      },
    });
    if (res?.ok && res.bundle_path) {
      vitals.lastBundlePath = res.bundle_path;
      vitals.lastBundleAt = Date.now();
      notify();
    }
    return { ok: Boolean(res?.ok), bundle_path: res?.bundle_path, error: res?.error };
  } catch (err) {
    return { ok: false, error: String(err) };
  }
}

function hashParams(serialized: string): string {
  // Dual 32-bit hashes + length keep keys compact without truncating long batch payloads.
  let h1 = 0x811c9dc5;
  let h2 = 5381;
  for (let i = 0; i < serialized.length; i++) {
    const c = serialized.charCodeAt(i);
    h1 ^= c;
    h1 = Math.imul(h1, 0x01000193);
    h2 = Math.imul(h2, 33) ^ c;
  }
  return `${serialized.length}:${(h1 >>> 0).toString(16)}:${(h2 >>> 0).toString(16)}`;
}

export function noteLiveWireProfilerCommit(
  id: string,
  phase: "mount" | "update" | "nested-update",
  actualDuration: number,
  baseDuration: number,
): void {
  if (!import.meta.env.DEV || actualDuration < PROFILER_SLOW_MS) return;
  const now = performance.now();
  if (now - lastProfilerLogAt < 120) return;
  lastProfilerLogAt = now;
  const dur = Math.round(actualDuration * 10) / 10;
  sendPerfEvent(
    dur >= 50 ? "WARN" : "INFO",
    "ui:react_commit",
    `React ${phase} ${id} (${dur}ms)`,
    getActiveInteractionId(),
    dur,
    {
      profiler_id: id,
      phase,
      actual_ms: dur,
      base_ms: Math.round(baseDuration * 10) / 10,
      bucket: "REACT_RENDER_STORM",
    },
  );
}

export function noteLiveWireIpc(
  method: string,
  params: Record<string, unknown>,
  durationMs: number,
  ok: boolean,
  interactionId?: string,
  reqBytes = 0,
  resBytes = 0,
): void {
  if (!import.meta.env.DEV) return;
  if (method !== "log_event" && method !== "livewire_save_bundle" && method !== "logs_query") {
    recentIpcRing.push({
      method,
      duration_ms: Math.round(durationMs * 10) / 10,
      ok,
      req_bytes: reqBytes,
      res_bytes: resBytes,
      ...(interactionId ? { interaction_id: interactionId } : {}),
      at: Date.now(),
    });
    if (recentIpcRing.length > 20) recentIpcRing.shift();
  }
  if (!ok) {
    vitals.errorCount += 1;
    notify();
    void captureFlightBundle("error", `IPC failure on ${method}`);
    return;
  }
  if (method === "log_event" || method === "livewire_save_bundle" || method === "logs_query") return;
  const totalBytes = reqBytes + resBytes;
  if (totalBytes >= FAT_IPC_BYTES) {
    sendPerfEvent(
      "WARN",
      "ui:ipc_fat",
      `Large IPC payload on '${method}' (${Math.round(totalBytes / 1024)} KiB)`,
      interactionId,
      Math.round(durationMs * 10) / 10,
      { method, req_bytes: reqBytes, res_bytes: resBytes, total_bytes: totalBytes, bucket: "IPC_REDUNDANT_OR_FAT" },
    );
  }
  if (!interactionId || method === "ui_snapshot") return;
  let key = `${interactionId}|${method}`;
  try {
    key += `|${hashParams(JSON.stringify(params))}`;
  } catch {
    // ignore unserializable
  }
  const now = performance.now();
  const prev = recentIpc.get(key);
  recentIpc.set(key, now);
  if (recentIpc.size > 100) {
    for (const [k, ts] of recentIpc) {
      if (now - ts > 2000) recentIpc.delete(k);
    }
  }
  if (prev !== undefined && now - prev < REDUNDANT_IPC_WINDOW_MS) {
    sendPerfEvent(
      "WARN",
      "ui:ipc_redundant",
      `Duplicate IPC '${method}' fired ${Math.round(now - prev)}ms apart in ${interactionId}`,
      interactionId,
      durationMs,
      { method, delta_ms: Math.round(now - prev), bucket: "IPC_REDUNDANT_OR_FAT" },
    );
  }
}

export function noteLiveWireError(message: string): void {
  if (!import.meta.env.DEV) return;
  vitals.errorCount += 1;
  notify();
  void captureFlightBundle("error", message.slice(0, 140));
}

function emitStartupFingerprint(): void {
  const nav = navigator as Navigator & { deviceMemory?: number };
  sendPerfEvent("INFO", "env:ui_startup", "UI telemetry session initialized", undefined, undefined, {
    user_agent: nav.userAgent.slice(0, 180),
    language: nav.language,
    hardware_concurrency: nav.hardwareConcurrency ?? null,
    device_memory_gb: nav.deviceMemory ?? null,
    viewport: { width: window.innerWidth, height: window.innerHeight, dpr: window.devicePixelRatio },
    color_scheme: window.matchMedia?.("(prefers-color-scheme: dark)").matches ? "dark" : "light",
    reduced_motion: Boolean(window.matchMedia?.("(prefers-reduced-motion: reduce)").matches),
  });
}

function observeWebVitals(): void {
  if (typeof PerformanceObserver === "undefined") return;
  const supported = Array.isArray(PerformanceObserver.supportedEntryTypes)
    ? PerformanceObserver.supportedEntryTypes
    : [];

  // 1. Long Animation Frames (preferred) or Long Tasks (>50ms)
  const jankType = supported.includes("long-animation-frame")
    ? "long-animation-frame"
    : supported.includes("longtask")
      ? "longtask"
      : null;
  if (jankType) {
    try {
      const obs = new PerformanceObserver((list) => {
        for (const entry of list.getEntries()) {
          if (entry.duration < 50) continue;
          const dur = Math.round(entry.duration * 10) / 10;
          const loaf = entry as PerformanceEntry & {
            blockingDuration?: number;
            renderStart?: number;
            styleAndLayoutStart?: number;
            scripts?: Array<{ invoker?: string; sourceURL?: string; sourceFunctionName?: string; duration?: number }>;
          };
          const topScript = loaf.scripts?.slice().sort((a, b) => (b.duration ?? 0) - (a.duration ?? 0))[0];
          const culprit = topScript
            ? `${topScript.invoker || topScript.sourceFunctionName || "script"}@${(topScript.sourceURL || "").split("/").pop() || "inline"} (${Math.round(topScript.duration ?? 0)}ms)`
            : "layout/paint";
          sendPerfEvent(
            dur >= 150 ? "WARN" : "INFO",
            "ui:jank",
            `${jankType} ${dur}ms [${culprit}]`,
            getActiveInteractionId(),
            dur,
            {
              entry_type: jankType,
              duration_ms: dur,
              blocking_ms: loaf.blockingDuration ? Math.round(loaf.blockingDuration) : undefined,
              culprit,
              bucket: topScript && (topScript.duration ?? 0) > dur * 0.5 ? "REACT_RENDER_STORM" : "LAYOUT_OR_GLASS_JANK",
            },
          );
        }
      });
      obs.observe({ type: jankType, buffered: false });
    } catch {
      // Unsupported in this WebView
    }
  }

  // 2. Event Timing API for accurate click / key INP (captures full onClick handler + paint)
  if (supported.includes("event")) {
    try {
      const obs = new PerformanceObserver((list) => {
        for (const entry of list.getEntries()) {
          const ev = entry as PerformanceEntry & { interactionId?: number; processingStart?: number; processingEnd?: number };
          if (!ev.interactionId || ev.duration < 40) continue;
          const dur = Math.round(ev.duration * 10) / 10;
          const procMs = ev.processingStart != null && ev.processingEnd != null
            ? Math.round((ev.processingEnd - ev.processingStart) * 10) / 10
            : undefined;
          sendPerfEvent(
            dur >= 150 ? "WARN" : "INFO",
            "ui:event_timing",
            `event:${ev.name} ${dur}ms${procMs != null ? ` (js ${procMs}ms)` : ""}`,
            getActiveInteractionId(),
            dur,
            { event_name: ev.name, inp_ms: dur, processing_ms: procMs, bucket: procMs != null && procMs > dur * 0.6 ? "REACT_RENDER_STORM" : "LAYOUT_OR_GLASS_JANK" },
          );
        }
      });
      (obs as { observe: (opts: Record<string, unknown>) => void }).observe({
        type: "event",
        durationThreshold: 40,
        buffered: false,
      });
    } catch {
      // Unsupported in this WebView
    }
  }

  // 3. Layout Shift (CLS)
  if (supported.includes("layout-shift")) {
    try {
      const obs = new PerformanceObserver((list) => {
        for (const entry of list.getEntries()) {
          const ls = entry as PerformanceEntry & { value?: number; hadRecentInput?: boolean };
          if (ls.hadRecentInput || !ls.value || ls.value < 0.01) continue;
          vitals.cls = Math.round((vitals.cls + ls.value) * 1000) / 1000;
          if (ls.value >= 0.05) {
            sendPerfEvent("WARN", "ui:cls", `Layout shift ${ls.value.toFixed(3)} (total ${vitals.cls.toFixed(3)})`, getActiveInteractionId(), undefined, {
              shift_value: Math.round(ls.value * 1000) / 1000,
              cls_total: vitals.cls,
              bucket: "LAYOUT_OR_GLASS_JANK",
            });
          }
        }
      });
      obs.observe({ type: "layout-shift", buffered: false });
    } catch {
      // Unsupported in this WebView
    }
  }
}

export function initLiveWireTracker(): void {
  if (!import.meta.env.DEV || initialized) return;
  initialized = true;
  vitals.enabled = true;

  emitStartupFingerprint();
  installConsoleHook((level, message) => {
    if (level === "ERROR") {
      vitals.errorCount += 1;
      notify();
    }
    sendPerfEvent(level, "ui:console", message, getActiveInteractionId(), undefined, { source: "console" });
  });

  const onGesture = (eventType: "click" | "key", target: EventTarget | null, extra?: string, reuseId?: string) => {
    if (xrayPickActive) return;
    const label = describeElement(target);
    if (label === "__hud__") return;
    const id = reuseId ?? `ix-${++ixSeq}`;
    const start = performance.now();
    activeIxId = id;
    activeIxAt = start;
    if (eventType === "click" && !reuseId) {
      lastPointerIxId = id;
      lastPointerIxAt = start;
    }

    requestAnimationFrame(() => {
      requestAnimationFrame(() => {
        const inpMs = Math.round((performance.now() - start) * 10) / 10;
        const slow = inpMs >= 50;
        vitals.lastInpMs = inpMs;
        if (slow) vitals.slowCount += 1;
        vitals.recent.push({ id, target: extra ? `${label} (${extra})` : label, eventType, inpMs, at: Date.now(), slow });
        if (vitals.recent.length > 30) vitals.recent.shift();
        notify();

        const level = inpMs >= 150 ? "WARN" : "INFO";
        sendPerfEvent(
          level,
          "ui:interaction",
          `${eventType} ${extra ? `${label} (${extra})` : label}`,
          id,
          inpMs,
          { event_type: eventType, target: label, inp_ms: inpMs, slow },
        );
        if (inpMs >= 250) {
          void captureFlightBundle("freeze", `Slow ${eventType} on ${label} (${inpMs}ms)`);
        }
      });
    });
  };

  window.addEventListener("pointerdown", (e) => onGesture("click", e.target), { capture: true, passive: true });
  // Extend the active interaction window through the subsequent `click` so onClick IPCs keep attribution
  window.addEventListener("click", (e) => {
    if (xrayPickActive) return;
    const now = performance.now();
    if (lastPointerIxId && now - lastPointerIxAt < 1000) {
      activeIxId = lastPointerIxId;
      activeIxAt = now;
    } else {
      onGesture("click", e.target);
    }
  }, { capture: true, passive: true });
  window.addEventListener("keydown", (e) => {
    if (e.ctrlKey && e.shiftKey && (e.key.toLowerCase() === "l" || e.key.toLowerCase() === "m")) return;
    if (e.key.length === 1 && !e.ctrlKey && !e.metaKey && !e.altKey) return; // skip normal typing
    onGesture("key", e.target, e.key);
  }, { capture: true, passive: true });

  observeWebVitals();

  // Pause FPS rAF sampling whenever the window/tab is hidden
  document.addEventListener("visibilitychange", () => {
    if (document.hidden || !fpsSamplingEnabled) {
      stopFpsLoop();
    } else {
      startFpsLoop();
    }
  });
  startFpsLoop();
}
