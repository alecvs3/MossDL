import { invoke } from "@tauri-apps/api/core";

export interface InteractionSample {
  id: string;
  target: string;
  eventType: string;
  inpMs: number;
  at: number;
  slow: boolean;
}

export interface LiveWireVitals {
  enabled: boolean;
  lastInpMs: number | null;
  fps: number;
  errorCount: number;
  slowCount: number;
  lastBundlePath: string | null;
  lastBundleAt: number | null;
  recent: InteractionSample[];
}

const INTERACTION_TTL_MS = 600;
const AUTO_BUNDLE_COOLDOWN_MS = 5000;
const REDUNDANT_IPC_WINDOW_MS = 150;

let initialized = false;
let ixSeq = 0;
let activeIxId: string | null = null;
let activeIxAt = 0;
let lastAutoBundleAt = 0;

const recentIpc = new Map<string, number>();
const listeners = new Set<(v: LiveWireVitals) => void>();

let vitals: LiveWireVitals = {
  enabled: false,
  lastInpMs: null,
  fps: 60,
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

function describeElement(el: EventTarget | null): string {
  if (!(el instanceof Element)) return "window";
  if (el.closest("[data-livewire-hud='true']")) return "__hud__";
  const interactive = el.closest("button, a, [role='tab'], [role='menuitem'], [role='button'], input, select, [data-testid]") ?? el;
  const testId = interactive.getAttribute("data-testid");
  if (testId) return `[data-testid=${testId}]`;
  const aria = interactive.getAttribute("aria-label") || interactive.getAttribute("title");
  if (aria) return `${interactive.tagName.toLowerCase()}[${aria.slice(0, 40)}]`;
  const text = (interactive.textContent || "").trim().replace(/\s+/g, " ").slice(0, 36);
  if (text) return `${interactive.tagName.toLowerCase()}("${text}")`;
  return interactive.tagName.toLowerCase();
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

export function collectUiStateSnapshot(): Record<string, unknown> {
  const active = document.activeElement;
  const openDialogs = Array.from(document.querySelectorAll("[role='dialog'], dialog[open]")).length;
  const activeTab = document.querySelector("[role='tab'][aria-selected='true']")?.textContent?.trim() ?? null;
  return {
    url: window.location.pathname + window.location.hash,
    viewport: { width: window.innerWidth, height: window.innerHeight, dpr: window.devicePixelRatio },
    active_tab: activeTab,
    open_dialogs: openDialogs,
    focused_element: active ? describeElement(active) : null,
    vitals: {
      last_inp_ms: vitals.lastInpMs,
      fps: vitals.fps,
      error_count: vitals.errorCount,
      slow_count: vitals.slowCount,
    },
    recent_interactions: vitals.recent.slice(-8),
  };
}

export async function captureFlightBundle(
  trigger: "manual" | "error" | "freeze",
  note = "",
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
        ui_state: collectUiStateSnapshot(),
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

export function noteLiveWireIpc(
  method: string,
  params: Record<string, unknown>,
  durationMs: number,
  ok: boolean,
  interactionId?: string,
): void {
  if (!import.meta.env.DEV) return;
  if (!ok) {
    vitals.errorCount += 1;
    notify();
    void captureFlightBundle("error", `IPC failure on ${method}`);
    return;
  }
  if (!interactionId || method === "log_event" || method === "ui_snapshot") return;
  let key = `${interactionId}|${method}`;
  try {
    key += `|${JSON.stringify(params).slice(0, 120)}`;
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

export function initLiveWireTracker(): void {
  if (!import.meta.env.DEV || initialized) return;
  initialized = true;
  vitals.enabled = true;

  const onGesture = (eventType: "click" | "key", target: EventTarget | null, extra?: string) => {
    const label = describeElement(target);
    if (label === "__hud__") return;
    const id = `ix-${++ixSeq}`;
    const start = performance.now();
    activeIxId = id;
    activeIxAt = start;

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
  window.addEventListener("keydown", (e) => {
    if (e.ctrlKey && e.shiftKey && (e.key.toLowerCase() === "l" || e.key.toLowerCase() === "m")) return;
    if (e.key.length === 1 && !e.ctrlKey && !e.metaKey && !e.altKey) return; // skip normal typing
    onGesture("key", e.target, e.key);
  }, { capture: true, passive: true });

  // Observe Long Animation Frames / Long Tasks (>50ms)
  if (typeof PerformanceObserver !== "undefined") {
    for (const entryType of ["long-animation-frame", "longtask"]) {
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
              `${entryType} ${dur}ms [${culprit}]`,
              getActiveInteractionId(),
              dur,
              {
                entry_type: entryType,
                duration_ms: dur,
                blocking_ms: loaf.blockingDuration ? Math.round(loaf.blockingDuration) : undefined,
                culprit,
                bucket: topScript && (topScript.duration ?? 0) > dur * 0.5 ? "REACT_RENDER_STORM" : "LAYOUT_OR_GLASS_JANK",
              },
            );
          }
        });
        obs.observe({ type: entryType, buffered: false });
        break;
      } catch {
        // unsupported entryType in this WebView
      }
    }
  }

  // Lightweight 1-second FPS sampler
  let frames = 0;
  let lastSample = performance.now();
  const tickFps = (now: number) => {
    frames += 1;
    if (now - lastSample >= 1000) {
      vitals.fps = Math.round((frames * 1000) / (now - lastSample));
      frames = 0;
      lastSample = now;
      notify();
    }
    requestAnimationFrame(tickFps);
  };
  requestAnimationFrame(tickFps);
}
