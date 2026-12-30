import { lazy, Suspense, useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  dismissCaptureBatches,
  acknowledgeEvent,
  addLinkGrabber,
  addTask,
  browserImportCandidate,
  bulkTransferAction,
  clearCompletedTasks,
  clearLinkGrabber,
  deleteTask,
  deleteTasks,
  deleteLinkGrabber,
  deleteLinkGrabberMany,
  bulkUpdateLinks,
  enqueueArchiveExtract,
  enqueueLinkGrabber,
  getDownloadDirectory,
  getEventsSince,
  getUiSnapshot,
  importCaptureCandidate,
  listCaptureBatches,
  listCollectionPlans,
  getCollection,
  selectCollectionItems,
  enqueueCollection,
  cancelCollection,
  continueCollection,
  inspectLink,
  pickDirectory,
  putSecret,
  planMedia,
  retryLinkGrabber,
  setBandwidthRate,
  setAppAutostart,
  setClipboardWatcher,
  setTaskOptions,
  startTask,
  saveCaptchaConfig,
  configureFlareSolverr,
  openPath,
  solveCaptcha,
  skipCaptcha,
  updateLinkGrabber,
  updateUiSettings,
  type AppPage,
  type LinkGrabberEntry,
  type SettingsTab,
  type RouteProfile,
  type Task,
  type TaskAction,
  type UiSettings,
  type ProviderMetadata,
  type CaptchaChallenge,
  type CaptureBatch,
  type CaptureCandidate,
  type CaptureImportResult,
  type FileCategory,
  type CollectionPlan,
  emitLog,
  clearHistory,
  getHistory,
  windowAction,
  enterStealthSandbox,
  exitStealthSandbox,
  getStealthSandboxStatus,
} from "./api";
import { performTaskAction } from "./lib/transferActions";
import { applyEngineEvents, extractArchiveChoices, type ArchiveChoice } from "./lib/engineEvents";
import { isActiveStage, type HistoryItem } from "./figma/types";
import FigmaAppSurface, { type AppSettings as FigmaAppSettings } from "./figma/FigmaApp";
import { useLegacyOutputs } from "./lib/useLegacyOutputs";
import { tasksToFigmaDownloads, tasksToFigmaHistory, resolveDestinationWithPackage } from "./figma/liveAdapters";
import { useSpeedBands, useSpeedHistory } from "./hooks/useSpeedHistory";
import { settingDefinition, validateSetting } from "./figma/settingsSchema";
import { useTranslation } from "react-i18next";
import i18next from "./i18n";
import { preloadCamoufoxStatus, preloadClearcoteStatus } from "./figma/ui/useClearcoteInstall";
import { checkPythonEnvironment } from "./api";
import { cacheAppearance, cachedAppearance, THEMES } from "./figma/themes";
import { toast } from "./figma/ui/Toasts";
import { asOneAction, beginAdding, noteDuplicate, suggestSameFile } from "./figma/duplicateNotice";

const PythonSetupModal = lazy(() =>
  import("./figma/components/PythonSetupModal").then((m) => ({ default: m.PythonSetupModal }))
);
const WelcomeWizard = lazy(() =>
  import("./figma/components/WelcomeWizard").then((m) => ({ default: m.WelcomeWizard }))
);
const ArchiveChoicePrompt = lazy(() =>
  import("./components/ArchiveChoicePrompt").then((m) => ({ default: m.ArchiveChoicePrompt }))
);
const DevLogConsole = lazy(() =>
  import("./components/DevLogConsole").then((m) => ({ default: m.DevLogConsole }))
);

const EMPTY_HISTORY: HistoryItem[] = [];

const isDevLogsMode = typeof window !== "undefined" && new URLSearchParams(window.location.search).get("mode") === "dev-logs";

const emptySettings: UiSettings = {
  general: {}, media: {}, network: {}, appearance: {}, notifications: {}, captcha: {}, routes: {}, accounts: {},
};

const APP_SNAPSHOT_SECTIONS = [
  "tasks",
  "linkgrabber",
  "routes",
  "providers",
  "captcha_pending",
  "settings",
];

const HISTORY_INVALIDATING_EVENTS = new Set([
  "TaskCompleted",
  "TaskFailed",
  "TaskCanceled",
  "TaskDeleted",
  "HistoryCleared",
]);

// Until the engine answers, render with the appearance saved at the last launch.
const launchSettings = (): UiSettings => ({ ...emptySettings, appearance: cachedAppearance() });

function readSetting(settings: UiSettings, section: keyof UiSettings, key: string, fallback: unknown): unknown {
  return (settings?.[section] as Record<string, unknown> | undefined)?.[key] ?? fallback;
}

function captureBatchesSignature(batches: CaptureBatch[]): string {
  if (batches.length === 0) return "";
  return batches
    .map((b) => `${b.batch_id}:${b.state}:${b.acknowledged ? 1 : 0}:${b.updated_at}:${b.candidates?.length ?? 0}:${b.imported_task_ids?.length ?? 0}`)
    .join("|");
}

function taskActionMessage(action: TaskAction): string {
  return action === "stop" ? "Transfer stopped" : action === "restart" ? "Transfer restarted" : action === "pause" ? "Transfer paused" : "Transfer resumed";
}

export default function App() {
  if (isDevLogsMode) {
    return (
      <div style={{ height: "100vh", width: "100vw", overflow: "hidden", backgroundColor: "#090d16" }}>
        <Suspense fallback={null}>
          <DevLogConsole standalone={true} />
        </Suspense>
      </div>
    );
  }

  const [page, setPage] = useState<AppPage>("downloads");
  const [tasks, setTasks] = useState<Task[]>([]);
  // Engine-recorded history: survives removing downloads and relaunches.
  const [historyRecords, setHistoryRecords] = useState<Task[]>([]);
  const [linkEntries, setLinkEntries] = useState<LinkGrabberEntry[]>([]);
  const [routes, setRoutes] = useState<RouteProfile[]>([]);
  const [providers, setProviders] = useState<ProviderMetadata[]>([]);
  const [captchaPending, setCaptchaPending] = useState<CaptchaChallenge[]>([]);
  const [captureBatches, setCaptureBatches] = useState<CaptureBatch[]>([]);
  const [collectionPlans, setCollectionPlans] = useState<CollectionPlan[]>([]);
  const [activeCollection, setActiveCollection] = useState<CollectionPlan | null>(null);
  const [uiSettings, setUiSettings] = useState<UiSettings>(launchSettings);
  const [destination, setDestination] = useState("downloads");
  const [message, setMessage] = useState("Connecting to transfer engine…");
  const [busy, setBusy] = useState(false);
  const [pythonSetupRequired, setPythonSetupRequired] = useState(false);
  const [replayingWizard, setReplayingWizard] = useState(false);
  const [onboardingOpen, setOnboardingOpen] = useState(false);
  const [autoStartTourId, setAutoStartTourId] = useState<string | null>(null);
  const [sandboxWizard, setSandboxWizard] = useState<{ open: boolean; dir: string | null; coldBoot: boolean }>({
    open: false,
    dir: null,
    coldBoot: false,
  });
  const [archiveChoices, setArchiveChoices] = useState<ArchiveChoice[]>([]);

  const openFreshSandboxWizard = useCallback(async () => {
    try {
      const res = await enterStealthSandbox();
      setOnboardingOpen(false);
      setSandboxWizard({ open: true, dir: res.sandbox_dir, coldBoot: false });
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "Could not enter fresh-install sandbox");
    }
  }, []);

  const dismissFreshSandboxWizard = useCallback(() => {
    const wasColdBoot = sandboxWizard.coldBoot;
    const closingDir = sandboxWizard.dir;
    setSandboxWizard({ open: false, dir: null, coldBoot: false });
    if (!wasColdBoot) {
      void exitStealthSandbox(closingDir)
        .then(() => {
          void preloadClearcoteStatus({ force: true }).catch((error) => {
            void emitLog("WARNING", "ui:wizard", "Could not refresh Clearcote status after sandbox", {}, error);
          });
          void preloadCamoufoxStatus({ force: true }).catch((error) => {
            void emitLog("WARNING", "ui:wizard", "Could not refresh Camoufox status after sandbox", {}, error);
          });
        })
        .catch((error) => {
          void emitLog("WARNING", "ui:wizard", "Could not clean up fresh-install sandbox", {}, error);
        });
    }
  }, [sandboxWizard.coldBoot, sandboxWizard.dir]);

  useEffect(() => {
    if (!import.meta.env.DEV) return;
    let active = true;
    void getStealthSandboxStatus()
      .then((st) => {
        if (active && st.active) {
          setOnboardingOpen(false);
          setSandboxWizard({ open: true, dir: st.sandbox_dir, coldBoot: true });
        }
      })
      .catch((error) => {
        void emitLog("WARNING", "ui:wizard", "Could not inspect stealth sandbox status", {}, error);
      });

    const onOpenSandbox = () => { void openFreshSandboxWizard(); };
    window.addEventListener("mossdl:open-fresh-sandbox-wizard", onOpenSandbox);
    (window as Window & { __mossdlTestFreshWizard?: () => Promise<void> }).__mossdlTestFreshWizard = openFreshSandboxWizard;
    return () => {
      active = false;
      window.removeEventListener("mossdl:open-fresh-sandbox-wizard", onOpenSandbox);
      delete (window as Window & { __mossdlTestFreshWizard?: () => Promise<void> }).__mossdlTestFreshWizard;
    };
  }, [openFreshSandboxWizard]);
  const speedHistory = useSpeedHistory(tasks);
  const speedBands = useSpeedBands(tasks);

  const lastEventIdRef = useRef<number>(0);
  const lastCnlFocusRef = useRef(0);
  const destinationLoadedRef = useRef(false);
  const lastRefreshRef = useRef(0);
  const autoOpenedCaptchaIdsRef = useRef<Set<string>>(new Set());
  const isRefreshingRef = useRef(false);
  const pendingRefreshRef = useRef(false);
  const shownRef = useRef(false);
  const snapshotRevisionsRef = useRef<Record<string, string | number>>({});
  const captureBatchesSigRef = useRef<string>("");
  const historyLoadedRef = useRef(false);
  const pageRef = useRef<AppPage>(page);
  pageRef.current = page;
  const uiSettingsRef = useRef<UiSettings>(uiSettings);
  uiSettingsRef.current = uiSettings;
  const onboardingOpenRef = useRef(onboardingOpen);
  onboardingOpenRef.current = onboardingOpen;
  const tasksCountRef = useRef(0);
  const settingUpdateQueueRef = useRef<Promise<void>>(Promise.resolve());

  // Reveal the native window immediately after first React paint using the cached
  // appearance, rather than blocking visibility on Python engine boot & hydration.
  useEffect(() => {
    if (shownRef.current) return;
    let cancelled = false;
    const rafId = window.requestAnimationFrame(() => {
      if (cancelled || shownRef.current) return;
      shownRef.current = true;
      void windowAction("show").catch((error) => {
        console.error("[App] Could not reveal main window", error);
      });
    });
    return () => {
      cancelled = true;
      window.cancelAnimationFrame(rafId);
    };
  }, []);

  const refreshHistory = useCallback(async () => {
    try {
      const records = await getHistory();
      historyLoadedRef.current = true;
      setHistoryRecords(records);
    } catch (error: unknown) {
      console.warn("[App] History unavailable:", error);
    }
  }, []);

  // Load History only when the History tab is opened (zero off-tab polling).
  useEffect(() => {
    if (page === "history") {
      void refreshHistory();
    }
  }, [page, refreshHistory]);

  const refresh = useCallback(async () => {
    if (isRefreshingRef.current) {
      pendingRefreshRef.current = true;
      return;
    }
    isRefreshingRef.current = true;
    try {
      do {
        pendingRefreshRef.current = false;
        const [snapshot, events, batches] = await Promise.all([
          getUiSnapshot(APP_SNAPSHOT_SECTIONS, snapshotRevisionsRef.current),
          getEventsSince(lastEventIdRef.current, 50).catch((eventsError) => {
            console.warn("[App] Engine event fetch failed; relying on snapshot resync:", eventsError);
            return [];
          }),
          listCaptureBatches(50).catch((batchesError) => {
            console.warn("[App] Capture batch fetch failed; preserving previous batches:", batchesError);
            return null;
          }),
        ]);
        if (snapshot.section_revisions) {
          const prevRevs = snapshotRevisionsRef.current;
          const nextRevs = snapshot.section_revisions;
          const counterRegressed = Object.entries(nextRevs).some(([key, nextVal]) => {
            const prevVal = prevRevs[key];
            if (typeof prevVal !== "string" || typeof nextVal !== "string") return false;
            const prevParts = prevVal.split(":");
            const nextParts = nextVal.split(":");
            if (prevParts.length !== nextParts.length) return false;
            if (!prevParts.every((p) => /^\d+$/.test(p)) || !nextParts.every((p) => /^\d+$/.test(p))) return false;
            return nextParts.some((p, i) => Number(p) < Number(prevParts[i]));
          });
          if (counterRegressed) {
            snapshotRevisionsRef.current = {};
            pendingRefreshRef.current = true;
          } else {
            snapshotRevisionsRef.current = {
              ...prevRevs,
              ...nextRevs,
            };
          }
        }
        if (snapshot.tasks !== undefined && events.length > 0) {
          // Apply durable deltas on top of the snapshot in a single state update;
          // stale payloads are revision-guarded inside applyEngineEvents and the
          // next snapshot remains the resync authority.
          const nextTasks = applyEngineEvents(snapshot.tasks, events);
          tasksCountRef.current = nextTasks.length;
          setTasks(nextTasks);
        } else if (snapshot.tasks !== undefined) {
          tasksCountRef.current = snapshot.tasks.length;
          setTasks(snapshot.tasks);
        } else if (events.length > 0) {
          setTasks((prev) => {
            const nextTasks = applyEngineEvents(prev, events);
            tasksCountRef.current = nextTasks.length;
            return nextTasks;
          });
        }
        if (events.length > 0) {
          const maxId = Math.max(...events.map((e) => e.id));
          lastEventIdRef.current = Math.max(lastEventIdRef.current, maxId);
          const choices = extractArchiveChoices(events);
          if (choices.length > 0) {
            setArchiveChoices((prev) => {
              const seen = new Set(prev.map((choice) => `${choice.taskId}|${choice.packageKey}`));
              const fresh = choices.filter((choice) => !seen.has(`${choice.taskId}|${choice.packageKey}`));
              return fresh.length > 0 ? [...prev, ...fresh] : prev;
            });
          }
          if (
            (pageRef.current === "history" || historyLoadedRef.current) &&
            events.some((e) => HISTORY_INVALIDATING_EVENTS.has(e.event_type))
          ) {
            void refreshHistory();
          }
          for (const event of events) {
            if (event.event_type === "ExploreSolverProgress") {
              window.dispatchEvent(new CustomEvent("mossdl:explore-solver", { detail: event.payload }));
            } else if (event.event_type === "ExploreFileDetails") {
              window.dispatchEvent(new CustomEvent("mossdl:explore-file-details", { detail: event.payload }));
            }
          }
          // Events seen in an earlier run come back after a restart; say each thing once.
          const unseen = events.filter((e) => e.published_at == null);
          if (unseen.some((e) => e.event_type === "DatabaseRescued")) {
            toast(i18next.t("notices.databaseRescued"), { tone: "danger", duration: 20000 });
          }
          const vpnOff = unseen.find((e) => e.event_type === "VpnOffUsingDirect");
          if (vpnOff) {
            const vpn = String((vpnOff.payload as Record<string, unknown> | undefined)?.vpn || "VPN");
            toast(i18next.t("notices.vpnOffUsingDirect", { vpn }), { duration: 6000 });
          }
          const cnlEvents = unseen.filter((e) => e.event_type === "CnlBatchReceived");
          if (cnlEvents.length > 0) {
            const totalCount = cnlEvents.reduce((sum, e) => sum + Number((e.payload as Record<string, unknown> | undefined)?.count || 0), 0);
            const lastPayload = (cnlEvents[cnlEvents.length - 1].payload || {}) as Record<string, unknown>;
            const pkg = typeof lastPayload.package === "string" && lastPayload.package ? ` (${lastPayload.package})` : "";
            const label = totalCount === 1 ? "1 link" : `${totalCount} links`;
            toast(`Click'N'Load captured ${label}${pkg} into LinkGrabber`, {
              tone: "ok",
              duration: 6000,
              action: { label: "View", run: () => setPage("explore") },
            });
            // A page can send links again and again; come to the front for the first of them only.
            if (Date.now() - lastCnlFocusRef.current > 60_000) {
              setPage("explore");
              void windowAction("show").catch((err) => {
                console.warn("[App] Failed to surface window on Click'N'Load batch:", err);
              });
            }
            lastCnlFocusRef.current = Date.now();
          }
          const captureEvents = unseen.filter((e) => e.event_type === "CaptureBatchReceived");
          if (captureEvents.length > 0) {
            const totalCaptured = captureEvents.reduce(
              (sum, e) => sum + Number((e.payload as Record<string, unknown> | undefined)?.candidate_count || 0),
              0,
            );
            const label = totalCaptured === 1 ? "1 link" : `${totalCaptured} links`;
            toast(`Captured ${label} from browser`, {
              tone: "ok",
              duration: 5000,
              action: { label: "View", run: () => setPage("explore") },
            });
            if (totalCaptured > 1) {
              setPage("explore");
            }
            void windowAction("show").catch((err) => {
              console.warn("[App] Failed to surface window on browser capture:", err);
            });
          }
          const sessionEvents = unseen.filter((e) => e.event_type === "BrowserSessionSynced");
          for (const ev of sessionEvents) {
            const payload = (ev.payload || {}) as Record<string, unknown>;
            const domain = String(payload.domain || "").trim();
            const count = Number(payload.cookie_count || 0);
            if (domain) {
              toast(`Shared ${count} login cookie${count === 1 ? "" : "s"} for ${domain}`, {
                tone: "ok",
                duration: 4500,
              });
            }
          }
          const eventIdsToAck = events.map((e) => e.id);
          void acknowledgeEvent(eventIdsToAck).catch((err) => {
            console.warn("[App] Failed to acknowledge engine events; they will replay on next refresh:", err);
          });
        }
        if (snapshot.linkgrabber !== undefined) setLinkEntries(snapshot.linkgrabber);
        if (snapshot.routes !== undefined) setRoutes(snapshot.routes);
        if (snapshot.providers !== undefined) setProviders(snapshot.providers);
        if (snapshot.captcha_pending !== undefined) {
          const pendingCaptchas = snapshot.captcha_pending;
          setCaptchaPending(pendingCaptchas);

          // Auto-open helper in default browser ONLY if explicitly enabled by user
          const settingsForCaptcha = snapshot.settings ?? uiSettingsRef.current;
          const autoOpenManual = Boolean(readSetting(settingsForCaptcha, "captcha", "captchaAutoOpenManual", false));
          if (autoOpenManual) {
            for (const c of pendingCaptchas) {
              // Open page_url if Turnstile (Cloudflare requires origin domain for widget rendering)
              const targetUrl = (c.captcha_type === "turnstile" && (c.params?.page_url || c.params?.url))
                ? (c.params?.page_url || c.params?.url)
                : (c.loopback_url || c.params?.page_url || c.params?.url);

              if (targetUrl && !autoOpenedCaptchaIdsRef.current.has(c.id)) {
                autoOpenedCaptchaIdsRef.current.add(c.id);
                void openPath(targetUrl).catch((err) => {
                  console.warn(`[App] Failed to auto-open captcha URL ${targetUrl}:`, err);
                });
              }
            }
          }
          const activeIds = new Set(pendingCaptchas.map((c) => c.id));
          for (const id of Array.from(autoOpenedCaptchaIdsRef.current)) {
            if (!activeIds.has(id)) {
              autoOpenedCaptchaIdsRef.current.delete(id);
            }
          }
        }
        if (batches !== null) {
          const nextBatchesSig = captureBatchesSignature(batches);
          if (nextBatchesSig !== captureBatchesSigRef.current) {
            captureBatchesSigRef.current = nextBatchesSig;
            setCaptureBatches(batches);
          }
        }

        if (snapshot.settings !== undefined) {
          setUiSettings(snapshot.settings);
          cacheAppearance(snapshot.settings.appearance);

          // Trigger first-run guide if not previously dismissed
          const onboardingDone = Boolean(readSetting(snapshot.settings, "general", "onboardingCompleted", false));
          if (!onboardingDone && !onboardingOpenRef.current && typeof window !== "undefined" && !localStorage.getItem("onboarding_dismissed")) {
            setOnboardingOpen(true);
          }
        }
        setPythonSetupRequired(false);

        // The save folder only changes through Settings, which updates it directly.
        if (!destinationLoadedRef.current) {
          destinationLoadedRef.current = true;
          const saved = await getDownloadDirectory().catch(() => null);
          if (saved) setDestination(saved);
        }
        setMessage(`${tasksCountRef.current} transfer${tasksCountRef.current === 1 ? "" : "s"} loaded`);

      } while (pendingRefreshRef.current);
    } catch (error) {
      snapshotRevisionsRef.current = {};
      const errMsg = error instanceof Error ? error.message : String(error);
      setMessage(errMsg || "Transfer engine unavailable");
      // Check if failure is due to Python missing on host
      void checkPythonEnvironment()
        .then((status) => {
          if (!status.installed && !status.sidecar_available) {
            setPythonSetupRequired(true);
          }
        })
        .catch((checkError) => {
          console.warn("[App] Python environment check failed:", checkError);
        });
    } finally {
      isRefreshingRef.current = false;
    }
  }, [refreshHistory]);

  async function openCollection(id: string): Promise<CollectionPlan> {
    const result = await getCollection(id);
    setActiveCollection(result);
    return result;
  }

  async function enqueueCollectionItems(id: string, itemIds: string[], target: string) {
    const result = await enqueueCollection(id, itemIds, target);
    await refresh();
    setActiveCollection(await getCollection(id));
    setMessage(`${result.queued.length} collection item${result.queued.length === 1 ? "" : "s"} queued`);
    return result;
  }

  const hasActiveTransfers = useMemo(() => {
    const inactiveStates = new Set(["paused", "needs_user", "completed", "failed", "canceled", "cancelled"]);
    return tasks.some((t) => {
      if (["downloading", "resolving", "preflight", "verifying", "postprocessing"].includes(t.state)) {
        return true;
      }
      if (inactiveStates.has(t.state)) return false;
      return isActiveStage(t.stage);
    });
  }, [tasks]);

  useEffect(() => {
    if (!onboardingOpen && page !== "settings" && page !== "explore") return;
    void preloadClearcoteStatus().catch((error: unknown) => {
      void emitLog("WARNING", "ui:startup", "Clearcote preload unavailable", {}, error);
    });
    void preloadCamoufoxStatus().catch((error: unknown) => {
      void emitLog("WARNING", "ui:startup", "Camoufox preload unavailable", {}, error);
    });
  }, [onboardingOpen, page]);

  useEffect(() => {
    let disposed = false;
    let timerId: number | undefined;
    const schedule = () => {
      if (disposed) return;
      if (document.hidden && !hasActiveTransfers) {
        timerId = undefined;
        return;
      }
      const delay = document.hidden ? 5000 : hasActiveTransfers ? 500 : 3000;
      timerId = window.setTimeout(() => {
        if (disposed) return;
        lastRefreshRef.current = Date.now();
        void refresh();
        schedule();
      }, delay);
    };
    if (Date.now() - lastRefreshRef.current >= 250) {
      lastRefreshRef.current = Date.now();
      void refresh();
    }
    schedule();
    const onVisible = () => {
      if (timerId !== undefined) {
        window.clearTimeout(timerId);
        timerId = undefined;
      }
      if (!document.hidden) {
        lastRefreshRef.current = Date.now();
        void refresh();
      }
      schedule();
    };
    document.addEventListener("visibilitychange", onVisible);
    return () => {
      disposed = true;
      if (timerId !== undefined) window.clearTimeout(timerId);
      document.removeEventListener("visibilitychange", onVisible);
    };
  }, [refresh, hasActiveTransfers]);

  const { i18n, t } = useTranslation();
  const legacyOutputs = useLegacyOutputs(tasks, historyRecords);
  const figmaDownloads = useMemo(
    () => tasksToFigmaDownloads(tasks, speedHistory, legacyOutputs, speedBands),
    [tasks, speedHistory, legacyOutputs, speedBands, i18n.language]
  );
  // Live finished tasks (fresh) over the recorded history (lasting), one row per download.
  // Skip recomputing on every 500ms tasks tick while the History tab is inactive.
  const figmaHistory = useMemo(() => {
    if (page !== "history") return EMPTY_HISTORY;
    const live = new Map(tasks.map((t) => [t.id, t]));
    const merged = [...tasks, ...historyRecords.filter((h) => !live.has(h.id))];
    return tasksToFigmaHistory(merged, legacyOutputs);
  }, [page, tasks, historyRecords, legacyOutputs, i18n.language]);
  const figmaSettings = useMemo<FigmaAppSettings>(() => ({
    autoStart: Boolean(readSetting(uiSettings, "general", "autoStart", true)),
    systemTray: Boolean(readSetting(uiSettings, "general", "systemTray", true)),
    startWithWindows: Boolean(readSetting(uiSettings, "general", "startWithWindows", false)),
    clearOnExit: Boolean(readSetting(uiSettings, "general", "clearOnExit", false)),
    clearOnStartup: Boolean(readSetting(uiSettings, "general", "clearOnStartup", false)),
    confirmClear: Boolean(readSetting(uiSettings, "general", "confirmClear", true)),
    hotkeys: String(readSetting(uiSettings, "general", "hotkeys", "")),
    clipboardWatcher: Boolean(readSetting(uiSettings, "general", "clipboardWatcher", false)),
    clickNLoad: Boolean(readSetting(uiSettings, "general", "clickNLoad", false)),
    maxConcurrent: String(readSetting(uiSettings, "general", "maxConcurrent", "3")),
    speedLimit: Boolean(readSetting(uiSettings, "network", "speedLimit", false)),
    speedLimitVal: String(readSetting(uiSettings, "network", "speedLimitVal", "0")),
    proxy: Boolean(readSetting(uiSettings, "network", "proxy", false)),
    proxyAddr: String(readSetting(uiSettings, "network", "proxyAddr", "")),
    retryFailed: Boolean(readSetting(uiSettings, "general", "retryFailed", true)),
    retryCount: String(readSetting(uiSettings, "general", "retryCount", "3")),
    autoExtractArchives: Boolean(readSetting(uiSettings, "general", "autoExtractArchives", true)),
    packageSubfolder: Boolean(readSetting(uiSettings, "general", "packageSubfolder", true)),
    deleteArchivesAfterExtract: Boolean(readSetting(uiSettings, "general", "deleteArchivesAfterExtract", true)),
    hostControl: String(readSetting(uiSettings, "general", "hostControl", "rust")) as "python" | "shadow" | "rust",
    acrylic: Boolean(readSetting(uiSettings, "appearance", "acrylic", false)),
    rowSize: (String(readSetting(uiSettings, "appearance", "rowSize", "medium")) as "small" | "medium" | "large"),
    showSpeeds: Boolean(readSetting(uiSettings, "appearance", "showSpeeds", true)),
    colorAccent: String(readSetting(uiSettings, "appearance", "colorAccent", "var(--accent)")),
    notifComplete: Boolean(readSetting(uiSettings, "notifications", "notifComplete", true)),
    notifFailed: Boolean(readSetting(uiSettings, "notifications", "notifFailed", true)),
    notifPause: Boolean(readSetting(uiSettings, "notifications", "notifPause", false)),
    notifSound: Boolean(readSetting(uiSettings, "notifications", "notifSound", true)),
    savePath: destination,
    captchaAcknowledged: Boolean(readSetting(uiSettings, "captcha", "captchaAcknowledged", false)),
    captchaMaster: Boolean(readSetting(uiSettings, "captcha", "captchaMaster", false)),
    captcha2captcha: Boolean(readSetting(uiSettings, "captcha", "captcha2captcha", false)),
    captcha2captchaKey: "",
    captchaFlare: Boolean(readSetting(uiSettings, "captcha", "captchaFlare", false)),
    captchaFlareEndpoint: String(readSetting(uiSettings, "captcha", "captchaFlareEndpoint", "http://127.0.0.1:8191")),
    captchaAudio: Boolean(readSetting(uiSettings, "captcha", "captchaAudio", true)),
    captchaHcaptcha: Boolean(readSetting(uiSettings, "captcha", "captchaHcaptcha", true)),
    captchaRecaptcha: Boolean(readSetting(uiSettings, "captcha", "captchaRecaptcha", true)),
    captchaPositional: Boolean(readSetting(uiSettings, "captcha", "captchaPositional", false)),
    captchaAutoSkip: Boolean(readSetting(uiSettings, "captcha", "captchaAutoSkip", true)),
    captchaAutoSkipSecs: String(readSetting(uiSettings, "captcha", "captchaAutoSkipSecs", "30")),
    captchaAutoOpenManual: Boolean(readSetting(uiSettings, "captcha", "captchaAutoOpenManual", false)),
    captchaAutoSolve: Boolean(readSetting(uiSettings, "captcha", "captchaAutoSolve", false)),
    captchaAutoSolveExplore: Boolean(readSetting(uiSettings, "captcha", "captchaAutoSolveExplore", true)),
    captchaSound: Boolean(readSetting(uiSettings, "captcha", "captchaSound", false)),
    routeType: String(readSetting(uiSettings, "routes", "routeType", "Direct")),
    activeLocation: String(readSetting(uiSettings, "routes", "activeLocation", "auto")),
    autoSwitchOnQuota: Boolean(readSetting(uiSettings, "routes", "autoSwitchOnQuota", true)),
    switchIncludesProxies: Boolean(readSetting(uiSettings, "routes", "switchIncludesProxies", true)),
    allowDirectFallback: Boolean(readSetting(uiSettings, "routes", "allowDirectFallback", true)),
    connectionsPerFile: String(readSetting(uiSettings, "network", "connectionsPerFile", "8")),
    timeoutSeconds: String(readSetting(uiSettings, "network", "timeoutSeconds", "30")),
    adblock: Boolean(readSetting(uiSettings, "network", "adblock", true)),
    adblockFullLists: Boolean(readSetting(uiSettings, "network", "adblockFullLists", true)),
    colorMode: String(readSetting(uiSettings, "appearance", "colorMode", "Dark")),
    language: String(readSetting(uiSettings, "appearance", "language", "auto")),
    soundPreset: String(readSetting(uiSettings, "notifications", "soundPreset", "Windows Notify")),
    themeName: String(readSetting(uiSettings, "appearance", "themeName", "midnight")),
    uiScale: String(readSetting(uiSettings, "appearance", "uiScale", "Auto")),
    autoFullscreenScale: Boolean(readSetting(uiSettings, "appearance", "autoFullscreenScale", true)),
    fontFamily: String(readSetting(uiSettings, "appearance", "fontFamily", "system-ui")),
    mediaMode: String(readSetting(uiSettings, "media", "mediaMode", "video_audio")) as "video_audio" | "audio_only" | "video_only",
    mediaMaxResolution: String(readSetting(uiSettings, "media", "mediaMaxResolution", "best")) as "best" | "2160" | "1440" | "1080" | "720" | "480" | "360",
    mediaContainer: String(readSetting(uiSettings, "media", "mediaContainer", "auto")) as "auto" | "mp4" | "mkv" | "webm",
    mediaAudioFormat: String(readSetting(uiSettings, "media", "mediaAudioFormat", "best")) as "best" | "mp3" | "m4a" | "flac" | "opus",
    mediaAudioBitrate: String(readSetting(uiSettings, "media", "mediaAudioBitrate", "192")) as "320" | "192" | "128",
    mediaSubtitles: String(readSetting(uiSettings, "media", "mediaSubtitles", "off")) as "off" | "embed" | "sidecar",
    mediaSubtitleLang: String(readSetting(uiSettings, "media", "mediaSubtitleLang", "en")),
    mediaEmbedMetadata: Boolean(readSetting(uiSettings, "media", "mediaEmbedMetadata", true)),
    mediaSkipSponsors: Boolean(readSetting(uiSettings, "media", "mediaSkipSponsors", false)),
    mediaPlaylist: String(readSetting(uiSettings, "media", "mediaPlaylist", "single")) as "single" | "all",
    mediaFfmpegPath: String(readSetting(uiSettings, "media", "mediaFfmpegPath", "")),
    mediaCookiesBrowser: String(readSetting(uiSettings, "media", "mediaCookiesBrowser", "")),
  }), [destination, uiSettings]);

  function reportError(fallback: string, error: unknown) {
    const text = error instanceof Error && error.message ? error.message : fallback;
    setMessage(text);
    toast(text, { tone: "danger" });
    void emitLog("WARNING", "ui:action", text, {}, error);
  }

  async function addUrl(
    url: string,
    overrideDestination = destination,
    selectedItemIds?: string[],
    duplicateStrategy?: "skip" | "overwrite" | "rename" | "prompt",
    displayName?: string,
    autoExtract?: boolean,
    shouldRefresh = true,
    archiveOptions?: import("./figma/types").ArchiveDownloadOptions
  ): Promise<Task> {
    setBusy(true);
    const done = beginAdding();
    try {
      const useAutoExtract = autoExtract ?? (figmaSettings.autoExtractArchives ?? true);
      const useSubfolder = archiveOptions?.packageSubfolder ?? (figmaSettings.packageSubfolder ?? true);
      const deleteAfterExtract = archiveOptions?.deleteArchivesAfterExtract ?? (figmaSettings.deleteArchivesAfterExtract ?? true);
      const effectiveDest =
        archiveOptions?.packageKind === "collection" || archiveOptions?.packageKey
          ? overrideDestination
          : resolveDestinationWithPackage(overrideDestination, url, displayName, useSubfolder);
      const task = await addTask(
        url,
        effectiveDest,
        selectedItemIds,
        duplicateStrategy,
        displayName,
        useAutoExtract,
        {
          packageSubfolder: useSubfolder,
          deleteArchivesAfterExtract: deleteAfterExtract,
          subfolderApplied: archiveOptions?.subfolderApplied,
          captureBatchId: archiveOptions?.captureBatchId,
          mediaOptions: archiveOptions?.mediaOptions,
          packageKey: archiveOptions?.packageKey,
          packageName: archiveOptions?.packageName,
          packagePartNumber: archiveOptions?.packagePartNumber,
          packagePartCount: archiveOptions?.packagePartCount,
          packageKind: archiveOptions?.packageKind,
          collectionSubtype: archiveOptions?.collectionSubtype,
          mirrorHost: archiveOptions?.mirrorHost,
          referrer: archiveOptions?.referrer,
          pageUrl: archiveOptions?.pageUrl,
          passwordHints: archiveOptions?.passwordHints,
          alternateUrls: archiveOptions?.alternateUrls,
          nameIsLinkText: archiveOptions?.nameIsLinkText,
          releaseName: archiveOptions?.releaseName,
          addAnyway: archiveOptions?.addAnyway,
          requestHeaders: archiveOptions?.requestHeaders,
          proxyUrl: archiveOptions?.proxyUrl,
        }
      );
      if (task.duplicate) {
        noteDuplicate(task, () => addUrl(url, overrideDestination, selectedItemIds, undefined, displayName, autoExtract, true,
          { ...archiveOptions, addAnyway: true }));
      } else {
        await startTask(task);
        setMessage("Transfer added");
        suggestSameFile(task);
      }
      if (shouldRefresh) await refresh();
      return task;
    } catch (error) {
      reportError("Could not add transfer", error);
      throw error;
    } finally {
      done();
      setBusy(false);
    }
  }

  async function importBrowserCapture(params: {
    batchId: string;
    candidateId?: string;
    candidateIndex: number;
    destination: string;
    category?: FileCategory;
    queueId: string;
    addAnyway?: boolean;
  }): Promise<CaptureImportResult> {
    try {
      const result = await importCaptureCandidate(params);
      setMessage(result.status === "duplicate" ? "Duplicate capture suppressed" : "Browser capture added");
      await refresh();
      return result;
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "Could not import browser capture");
      throw error;
    }
  }

  async function importMediaCapture(candidate: CaptureCandidate, url: string): Promise<CaptureImportResult | Task> {
    try {
      // Planning is performed before task creation. The task then enters the
      // normal engine path, where media_assemble owns I/O and progress.
      await planMedia(url);
      const task = await browserImportCandidate({
        url,
        destination,
        displayName: candidate.filename,
        headers: candidate.headers,
        referrer: candidate.referrer,
        pageContext: { page_url: candidate.page_url, page_origin: candidate.page_origin, session_ref: candidate.session_ref },
      });
      await refresh();
      setMessage("Media capture added");
      return task;
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "Could not import media capture");
      throw error;
    }
  }

  async function taskAction(viewTask: { id: string }, action: TaskAction, shouldRefresh: boolean = true) {
    const task = tasks.find((item) => item.id === viewTask.id);
    if (!task) return;
    try {
      await performTaskAction(task, action);
      setMessage(taskActionMessage(action));
      if (shouldRefresh) await refresh();
    } catch (error) {
      reportError(`Could not ${action} transfer`, error);
      if (shouldRefresh) await refresh();
    }
  }

  async function bulkAction(action: TaskAction, ids: string[]) {
    if (!ids.length) return;
    setBusy(true);
    try {
      if (ids.length > 1 && ids.length === tasks.length && action !== "restart") await bulkTransferAction(action);
      else {
        await Promise.all(ids.map((id) => {
          if (tasks.some((item) => item.id === id)) return taskAction({ id }, action, false);
          if (action === "restart") {
            const record = historyRecords.find((h) => h.id === id);
            if (record) return addUrl(record.source_url, record.destination, undefined, undefined, undefined, undefined, false).then(() => undefined);
          }
          return Promise.resolve();
        }));
      }
      setMessage(`${action} requested for ${ids.length} transfer${ids.length === 1 ? "" : "s"}`);
      await refresh();
    } catch (error) {
      reportError(`Could not ${action} transfers`, error);
    } finally {
      setBusy(false);
    }
  }

  async function updateSetting(tab: SettingsTab, key: string, value: string | boolean) {
    const run = settingUpdateQueueRef.current.then(async () => {
      const definition = settingDefinition(tab, key);
      const normalized = definition?.type === "number" ? Number(value) : value;
      if (definition) {
        const validation = validateSetting(definition, normalized);
        if (!validation.ok) throw new Error(`${key}: ${validation.reason}`);
      }
      const patch: Record<string, unknown> = { [key]: normalized };
      // Keep Appearance Color mode coordinated with themeName so Dark/Light/System always works.
      if (tab === "appearance" && key === "colorMode" && typeof normalized === "string") {
        const mode = normalized.toLowerCase();
        patch.themeName = mode === "light" ? "daylight" : mode === "system" ? "system" : "midnight";
      }
      // Keep themeName and its matching accent in one atomic update so they never race.
      if (tab === "appearance" && key === "themeName" && typeof normalized === "string") {
        const matchedTheme = THEMES.find((theme) => theme.id === normalized.toLowerCase());
        if (matchedTheme) patch.colorAccent = matchedTheme.accent;
      }
      // Disabling CAPTCHA acknowledgement must disable the master switch in the same patch.
      if (tab === "captcha" && key === "captchaAcknowledged" && normalized === false) {
        patch.captchaMaster = false;
      }
      // An address is only entered while the proxy is switched on; saving both together
      // means the switch can never look on without the proxy being applied.
      if (tab === "network" && key === "proxyAddr") patch.proxy = true;
      const saved = await updateUiSettings({ [tab]: patch });
      setUiSettings(saved.settings);
      cacheAppearance(saved.settings.appearance);
      if (tab === "general" && key === "savePath" && typeof value === "string") setDestination(value);
      if (tab === "network" && (key === "speedLimit" || key === "speedLimitVal")) {
        const enabled = Boolean(key === "speedLimit" ? value : saved.settings.network.speedLimit);
        const limit = Number(key === "speedLimitVal" ? value : saved.settings.network.speedLimitVal) || 0;
        await setBandwidthRate(enabled ? Math.round(limit * 1024 * 1024) : 0);
      }
      if (tab === "general" && key === "clipboardWatcher") await setClipboardWatcher(Boolean(normalized));
      if (tab === "general" && key === "startWithWindows") await setAppAutostart(Boolean(normalized));
      if (tab === "captcha") {
        const solverId = key === "captchaAudio" ? "audio_speech" : key === "captchaFlare" ? "flaresolverr" : key === "captcha2captcha" ? "twocaptcha" : null;
        if (solverId) await saveCaptchaConfig({ solvers: [{ id: solverId, enabled: Boolean(normalized) }] });
        if (key === "captchaSound") await saveCaptchaConfig({ sound_enabled: Boolean(normalized) });
        if (key === "captchaAutoSkip") await saveCaptchaConfig({ auto_skip_timeout: Boolean(normalized) });
        if (key === "captchaFlareEndpoint" && typeof normalized === "string") await configureFlareSolverr(normalized);
      }
      setMessage("Setting saved");
    });
    settingUpdateQueueRef.current = run.catch(() => undefined);
    try {
      await run;
    } catch (error) {
      reportError("Could not save setting", error);
      throw error;
    }
  }

  async function removeTask(id: string, shouldRefresh: boolean = true, deleteFiles: boolean = false) {
    const inLiveTasks = tasks.some((t) => t.id === id);
    const inHistory = historyRecords.some((h) => h.id === id);
    setTasks((prev) => prev.filter((t) => t.id !== id));
    if (inHistory) setHistoryRecords((prev) => prev.filter((h) => h.id !== id));
    try {
      if (inLiveTasks) await deleteTask(id, deleteFiles);
      if (inHistory) await clearHistory([id]);
      if (shouldRefresh) await refresh();
      setMessage("Transfer removed");
    } catch (error) {
      reportError("Could not remove transfer", error);
      if (shouldRefresh) await refresh();
    }
  }

  async function removeTasks(ids: string[], deleteFiles: boolean = false) {
    if (!ids.length) return;
    const idSet = new Set(ids);
    const liveIds = ids.filter((id) => tasks.some((t) => t.id === id));
    const histIds = ids.filter((id) => historyRecords.some((h) => h.id === id));
    setTasks((prev) => prev.filter((t) => !idSet.has(t.id)));
    if (histIds.length) setHistoryRecords((prev) => prev.filter((h) => !idSet.has(h.id)));
    try {
      if (liveIds.length) await deleteTasks(liveIds, deleteFiles);
      if (histIds.length) await clearHistory(histIds);
      await refresh();
      setMessage(`${ids.length} transfer${ids.length === 1 ? "" : "s"} removed`);
    } catch (error) {
      reportError("Could not remove transfers", error);
      await refresh();
    }
  }

  async function clearCompleted() {
    try { await clearCompletedTasks(); await refresh(); setMessage("Completed transfers cleared"); }
    catch (error) { setMessage(error instanceof Error ? error.message : "Could not clear completed transfers"); }
  }

  async function addLinks(text: string) {
    try { await addLinkGrabber(text); await refresh(); setMessage("Links captured"); }
    catch (error) { setMessage(error instanceof Error ? error.message : "Could not capture links"); }
  }

  async function updateLink(id: string, selected: boolean) {
    try { await updateLinkGrabber(id, { selected }); await refresh(); }
    catch (error) { setMessage(error instanceof Error ? error.message : "Could not update link"); }
  }

  async function bulkUpdateLinksHandler(ids: string[], selected: boolean) {
    try { await bulkUpdateLinks(ids, { selected }); await refresh(); }
    catch (error) { setMessage(error instanceof Error ? error.message : "Could not update links"); }
  }

  async function deleteLink(id: string) {
    try { await deleteLinkGrabber(id); await refresh(); }
    catch (error) { setMessage(error instanceof Error ? error.message : "Could not delete link"); }
  }

  async function bulkDeleteLinksHandler(ids: string[]) {
    try { await deleteLinkGrabberMany(ids); await refresh(); }
    catch (error) { setMessage(error instanceof Error ? error.message : "Could not delete links"); }
  }

  async function retryLinks(ids: string[]) {
    try { await retryLinkGrabber(ids); await refresh(); setMessage("Retrying captured links"); }
    catch (error) { setMessage(error instanceof Error ? error.message : "Could not retry links"); }
  }

  async function inspectCapturedLink(id: string, resolve: boolean) {
    try { const result = await inspectLink(id, resolve); await refresh(); setMessage(resolve ? "Link resolved" : "Link inspected"); return result; }
    catch (error) { const result = { error: error instanceof Error ? error.message : "Could not inspect link" }; setMessage(result.error); return result; }
  }

  async function enqueueLinks(ids: string[], overrideDestination?: string) {
    try {
      const added = await enqueueLinkGrabber(ids, overrideDestination ?? destination);
      await asOneAction(async () => added.forEach((task) => noteDuplicate(task, () => addUrl(task.source_url, undefined, undefined, undefined, undefined, undefined, true, { addAnyway: true }))));
      await refresh(); setPage("downloads"); setMessage("Captured links queued");
      return added.filter((task) => !task.duplicate).length;
    }
    catch (error) { setMessage(error instanceof Error ? error.message : "Could not queue links"); }
  }

  async function clearLinks() {
    try { await clearLinkGrabber(); await refresh(); setMessage("Captured links cleared"); }
    catch (error) { setMessage(error instanceof Error ? error.message : "Could not clear links"); }
  }

  async function saveSecret(name: string, value: string) {
    try {
      await putSecret(name, value, "captcha");
      setMessage("Credential saved securely");
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "Could not save credential");
    }
  }

  function dismissArchiveChoice(choice: ArchiveChoice) {
    setArchiveChoices((prev) =>
      prev.filter((entry) => !(entry.taskId === choice.taskId && entry.packageKey === choice.packageKey))
    );
  }

  async function extractArchiveChoice(choice: ArchiveChoice) {
    try {
      await enqueueArchiveExtract(choice.inputPath, choice.taskId, choice.outputDirectory || undefined);
      dismissArchiveChoice(choice);
      setMessage("Archive extraction queued");
      await refresh();
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "Could not start archive extraction");
      throw error;
    }
  }

  async function prioritizeTask(id: string) {
    const task = tasks.find((item) => item.id === id);
    if (!task) return;
    try {
      await setTaskOptions(task, { priority: 100 });
      setMessage("Transfer moved to the top");
      await refresh();
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "Could not prioritize transfer");
    }
  }

  const handlePageChange = useCallback((newPage: AppPage) => {
    emitLog("INFO", "ui:navigation", `Navigated to tab: ${newPage}`, { page: newPage });
    setPage(newPage);
  }, []);

  const handleRefreshEngine = useCallback(() => {
    void refresh();
  }, [refresh]);

  return <div className="app-root" data-engine-message={message} data-engine-busy={busy ? "true" : "false"}>
    <FigmaAppSurface
      page={page}
      onPageChange={handlePageChange}
      downloads={figmaDownloads}
      history={figmaHistory}
      settings={figmaSettings}
      routes={routes}
      providers={providers}
      captureBatches={captureBatches}
      collectionPlans={collectionPlans}
      activeCollection={activeCollection}
      onCollectionOpen={openCollection}
      onCollectionSelect={selectCollectionItems}
      onCollectionEnqueue={enqueueCollectionItems}
      onCollectionCancel={async (id) => { const result = await cancelCollection(id); setActiveCollection(result); await refresh(); return result; }}
      onCollectionContinue={async (id) => { const result = await continueCollection(id); setActiveCollection(result); await refresh(); return result; }}
      captchaPending={captchaPending}
      linkEntries={linkEntries}
      defaultSavePath={destination}
      onAddUrl={addUrl}
      onTaskAction={(task, action) => void taskAction(task, action)}
      onBulkAction={(action, ids) => void bulkAction(action, ids)}
      onRemoveTask={(id, deleteFiles) => {
        if (Array.isArray(id)) void removeTasks(id, deleteFiles);
        else void removeTask(id, true, deleteFiles);
      }}
      onClearCompleted={() => void clearCompleted()}
      onOpenFolder={(path) => void openPath(path).catch((error) => reportError("Could not open folder", error))}
      onCaptchaSolve={async (id, solution, generation) => { await solveCaptcha(id, solution, generation); await refresh(); }}
      onCaptchaSkip={async (id, generation) => { await skipCaptcha(id, "single", generation); await refresh(); }}
      onCaptureImport={importBrowserCapture}
      onMediaImport={importMediaCapture}
      onMediaPlan={planMedia}
      onSettingChange={(tab, key, value) => updateSetting(tab, key, value).catch(() => undefined)}
      onLinkAdd={addLinks}
      onLinkUpdate={updateLink}
      onLinkBulkUpdate={bulkUpdateLinksHandler}
      onLinkDelete={deleteLink}
      onLinkBulkDelete={bulkDeleteLinksHandler}
      onDismissCaptureBatch={async (batchId) => {
        try { await dismissCaptureBatches([batchId]); await refresh(); }
        catch (error) { reportError("Could not dismiss the capture", error); }
      }}
      onLinkInspect={inspectCapturedLink}
      onLinkRetry={retryLinks}
      onLinkEnqueue={enqueueLinks}
      onLinkClear={clearLinks}
      onPickDirectory={() => pickDirectory(t("common.chooseDownloadDir"))}
      onSaveSecret={saveSecret}
      onPrioritizeTask={(id) => void prioritizeTask(id)}
      onHistoryRetry={(id) => {
        // A download removed from the list lives on in History: retrying adds it again.
        if (tasks.some((t) => t.id === id)) { void taskAction({ id }, "restart"); return; }
        const record = historyRecords.find((h) => h.id === id);
        if (record) void addUrl(record.source_url, record.destination).catch(() => undefined);
      }}
      onHistoryClear={() => {
        const completedHistIds = historyRecords
          .filter((h) => h.state === "completed")
          .map((h) => h.id);
        const clearPromise = completedHistIds.length
          ? clearHistory(completedHistIds).then(() => {
              const idSet = new Set(completedHistIds);
              setHistoryRecords((prev) => prev.filter((h) => !idSet.has(h.id)));
            })
          : clearHistory().then(() => setHistoryRecords([]));
        void clearPromise
          .then(() => {
            setMessage("History cleared");
            toast(t("shellExt.clearCompleted", { defaultValue: "History cleared" }), { tone: "ok" });
          })
          .catch((error: unknown) => reportError("Could not clear history", error));
      }}
      onOpenSetupWizard={() => { setReplayingWizard(true); setOnboardingOpen(true); }}
      onboardingCompleted={Boolean(readSetting(uiSettings, "general", "onboardingCompleted", false)) || (() => { try { return localStorage.getItem("onboarding_dismissed") === "true"; } catch { return false; } })()}
      tutorialCompleted={Boolean(readSetting(uiSettings, "general", "tutorialCompleted", false))}
      lastSeenTourVersion={String(readSetting(uiSettings, "general", "lastSeenTourVersion", "") || "")}
      autoStartTourId={autoStartTourId}
      onAutoStartTourConsumed={() => setAutoStartTourId(null)}
      onPersistTutorialState={(patch) => {
        setUiSettings((prev) => ({ ...prev, general: { ...(prev.general ?? {}), ...patch } }));
        void updateUiSettings({ general: patch }).catch((error: unknown) =>
          void emitLog("WARNING", "ui:tour", "Could not persist tutorial state", { patch }, error),
        );
      }}
      onRefreshEngine={handleRefreshEngine}
    />
    <Suspense fallback={null}>
      {pythonSetupRequired && (
        <PythonSetupModal
          onDismiss={() => setPythonSetupRequired(false)}
          onSuccess={() => {
            setPythonSetupRequired(false);
            void refresh();
          }}
        />
      )}
      {sandboxWizard.open && (
        <WelcomeWizard
          sandboxMode
          sandboxDir={sandboxWizard.dir}
          onDismiss={dismissFreshSandboxWizard}
          downloadFolder={destination}
          onPickDirectory={() => pickDirectory(t("common.chooseDownloadDir"))}
          onSaveDownloadFolder={(folder) => updateSetting("general", "savePath", folder)}
          onSettingChange={(tab, key, value) => void updateSetting(tab, key, value)}
          currentTheme={String(readSetting(uiSettings, "appearance", "themeName", "midnight"))}
          currentLanguage={String(readSetting(uiSettings, "appearance", "language", "auto"))}
          acrylic={Boolean(readSetting(uiSettings, "appearance", "acrylic", false))}
        />
      )}
      {onboardingOpen && !sandboxWizard.open && (
        <WelcomeWizard
          downloadFolder={destination}
          onPickDirectory={() => pickDirectory(t("common.chooseDownloadDir"))}
          onSaveDownloadFolder={(folder) => updateSetting("general", "savePath", folder)}
          currentAdblockLists={replayingWizard ? figmaSettings.adblockFullLists : undefined}
          currentAutoSolve={replayingWizard ? Boolean(figmaSettings.captchaMaster && figmaSettings.captchaAutoSolve) : undefined}
          onSaveAutoSolve={async (enabled) => {
            const saved = await updateUiSettings({
              captcha: enabled
                ? { captchaAcknowledged: true, captchaMaster: true, captchaAutoSolve: true }
                : { captchaAutoSolve: false },
            });
            setUiSettings(saved.settings);
          }}
          onDismiss={() => {
            setReplayingWizard(false);
            setOnboardingOpen(false);
            const alreadyCompletedTour =
              Boolean(readSetting(uiSettings, "general", "tutorialCompleted", false)) ||
              (() => {
                try {
                  return localStorage.getItem("mossdl_tutorial_completed") === "true";
                } catch {
                  return false;
                }
              })();
            try {
              localStorage.setItem("onboarding_dismissed", "true");
            } catch (storageErr) {
              console.warn("[Wizard] localStorage write failed", storageErr);
            }
            void updateUiSettings({ general: { onboardingCompleted: true } }).catch((error: unknown) =>
              void emitLog("WARNING", "ui:wizard", "Could not persist onboardingCompleted", {}, error),
            );
            if (!alreadyCompletedTour) {
              setAutoStartTourId("onboarding");
            }
          }}
          onSettingChange={(tab, key, value) => void updateSetting(tab, key, value)}
          currentTheme={String(readSetting(uiSettings, "appearance", "themeName", "midnight"))}
          currentLanguage={String(readSetting(uiSettings, "appearance", "language", "auto"))}
          acrylic={Boolean(readSetting(uiSettings, "appearance", "acrylic", false))}
        />
      )}
      {archiveChoices[0] && (
        <ArchiveChoicePrompt
          choice={archiveChoices[0]}
          onExtract={() => extractArchiveChoice(archiveChoices[0])}
          onKeep={() => dismissArchiveChoice(archiveChoices[0])}
        />
      )}
    </Suspense>
  </div>;
}
