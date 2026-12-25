import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import {
  addTask,
  clearHistory,
  deleteTasks,
  tutorialDemoStart,
  tutorialDemoStop,
  type TutorialDemoSession,
} from "../../api";
import { emitLog } from "../../lib/telemetry";
import type { Download, Page } from "../types";
import {
  ALL_TOURS,
  APP_VERSION,
  findPendingReleaseTour,
  getLatestReleaseTour,
} from "./registry";
import type { TourDefinition, TourDemoAction, TourDemoState } from "./types";

const LS_TUTORIAL_DONE = "mossdl_tutorial_completed";
const LS_LAST_SEEN_VERSION = "mossdl_last_seen_tour_version";
const LS_COMPLETED_IDS = "mossdl_completed_tours";

function readCompletedIds(): string[] {
  try {
    const raw = localStorage.getItem(LS_COMPLETED_IDS);
    const parsed = raw ? JSON.parse(raw) : [];
    return Array.isArray(parsed) ? parsed.filter((x): x is string => typeof x === "string") : [];
  } catch {
    return [];
  }
}

function writeCompletedIds(ids: string[]) {
  try {
    localStorage.setItem(LS_COMPLETED_IDS, JSON.stringify(Array.from(new Set(ids))));
  } catch {}
}

function isDemoDownloadUrl(url: string): boolean {
  return (
    url.includes("/files/MossDL-Showcase-Pack.") ||
    url.includes("/media/MossDL-4K-Tour-Clip.mp4")
  );
}

export interface UseTourControllerArgs {
  downloads: Download[];
  onboardingCompleted: boolean;
  tutorialCompletedSetting?: boolean;
  lastSeenTourVersionSetting?: string;
  onPageChange: (page: Page) => void;
  onSetExploreUrl: (url: string | null, forceReload?: boolean) => void;
  onPersistTutorialState: (patch: { tutorialCompleted?: boolean; lastSeenTourVersion?: string }) => void;
  onRefresh?: () => void;
}

export function useTourController({
  downloads,
  onboardingCompleted,
  tutorialCompletedSetting,
  lastSeenTourVersionSetting,
  onPageChange,
  onSetExploreUrl,
  onPersistTutorialState,
  onRefresh,
}: UseTourControllerArgs) {
  const { t } = useTranslation();
  const [activeTourId, setActiveTourId] = useState<string | null>(null);
  const [stepIndex, setStepIndex] = useState(0);
  const [completedIds, setCompletedIds] = useState<string[]>(() => readCompletedIds());
  const [bannerDismissed, setBannerDismissed] = useState(false);
  const [demoState, setDemoState] = useState<TourDemoState>({
    busy: false,
    ranActions: {},
    statusText: null,
    error: null,
  });

  // Keep volatile callbacks & lists in refs so live download ticks never re-trigger
  // step navigation or restart auto-run demos.
  const downloadsRef = useRef(downloads);
  const onPageChangeRef = useRef(onPageChange);
  const onSetExploreUrlRef = useRef(onSetExploreUrl);
  const onRefreshRef = useRef(onRefresh);
  const tRef = useRef(t);
  downloadsRef.current = downloads;
  onPageChangeRef.current = onPageChange;
  onSetExploreUrlRef.current = onSetExploreUrl;
  onRefreshRef.current = onRefresh;
  tRef.current = t;

  const demoSessionRef = useRef<TutorialDemoSession | null>(null);
  const demoTaskIdsRef = useRef<Set<string>>(new Set());
  const demoEpochRef = useRef(0);
  const autoRanStepRef = useRef<string | null>(null);
  const lastNavigatedStepRef = useRef<string | null>(null);
  const ranActionsRef = useRef<Record<string, boolean>>({});

  const activeTour: TourDefinition | null = activeTourId ? ALL_TOURS[activeTourId] ?? null : null;

  const effectiveLastSeenVersion = useMemo(() => {
    const fromSetting = (lastSeenTourVersionSetting || "").trim();
    if (fromSetting) return fromSetting;
    try {
      return (localStorage.getItem(LS_LAST_SEEN_VERSION) || "").trim();
    } catch {
      return "";
    }
  }, [lastSeenTourVersionSetting]);

  const effectiveTutorialCompleted = useMemo(() => {
    if (tutorialCompletedSetting) return true;
    try {
      return localStorage.getItem(LS_TUTORIAL_DONE) === "true";
    } catch {
      return false;
    }
  }, [tutorialCompletedSetting]);

  // Show the "What's New in 0.4.0" banner only for existing users who already
  // finished onboarding, aren't currently in a tour, and haven't seen this release yet.
  const pendingReleaseTour = useMemo(() => {
    if (!onboardingCompleted || activeTourId || bannerDismissed) return null;
    return findPendingReleaseTour(APP_VERSION, effectiveLastSeenVersion, completedIds);
  }, [onboardingCompleted, activeTourId, bannerDismissed, effectiveLastSeenVersion, completedIds]);

  const removeDemoTasks = useCallback(async () => {
    const ids = new Set<string>(demoTaskIdsRef.current);
    for (const d of downloadsRef.current) {
      if (isDemoDownloadUrl(d.url)) {
        ids.add(d.id);
      }
    }
    const idList = Array.from(ids);
    demoTaskIdsRef.current.clear();
    if (idList.length === 0) return;
    try {
      await deleteTasks(idList, true);
    } catch (err) {
      void emitLog("WARNING", "ui:tour", "Failed to delete demo tasks", { count: idList.length }, err);
    }
    try {
      await clearHistory(idList);
    } catch (err) {
      void emitLog("WARNING", "ui:tour", "Failed to clear demo history", { count: idList.length }, err);
    }
  }, []);

  const cleanupDemo = useCallback(async () => {
    demoSessionRef.current = null;
    onSetExploreUrlRef.current(null);
    await removeDemoTasks();
    try {
      await tutorialDemoStop();
    } catch (err) {
      void emitLog("WARNING", "ui:tour", "Failed to stop tutorial demo server", {}, err);
    }
    onRefreshRef.current?.();
  }, [removeDemoTasks]);

  // Ensure demo server and temp files are cleaned up on unmount.
  useEffect(() => {
    return () => {
      demoEpochRef.current += 1;
      if (demoSessionRef.current?.running || demoTaskIdsRef.current.size > 0) {
        void tutorialDemoStop().catch((err) => console.warn("[Tour] demo stop on unmount failed", err));
      }
    };
  }, []);

  const ensureDemoSession = useCallback(async (): Promise<TutorialDemoSession> => {
    if (demoSessionRef.current?.running && demoSessionRef.current.base_url) {
      return demoSessionRef.current;
    }
    const session = await tutorialDemoStart();
    demoSessionRef.current = session;
    return session;
  }, []);

  const runDemoAction = useCallback(
    async (action: TourDemoAction) => {
      const epoch = demoEpochRef.current;
      setDemoState((prev) => ({ ...prev, busy: true, error: null }));
      try {
        const session = await ensureDemoSession();
        if (epoch !== demoEpochRef.current) {
          void tutorialDemoStop().catch((err) => console.warn("[Tour] aborted demo stop failed", err));
          return;
        }
        if (action === "start-multipart-demo") {
          // Clear any previous demo package first so Replay stays clean instead of duplicating.
          await removeDemoTasks();
          if (epoch !== demoEpochRef.current) return;

          const urls = session.multipart_urls ?? [];
          const dest = session.demo_dir || "";
          setDemoState((prev) => ({
            ...prev,
            statusText: tRef.current("tours.onboarding.multipart.statusRunning"),
          }));
          onPageChangeRef.current("downloads");
          for (const url of urls) {
            if (epoch !== demoEpochRef.current) break;
            const task = await addTask(url, dest, undefined, undefined, undefined, false, { addAnyway: true });
            if (epoch !== demoEpochRef.current) {
              if (task?.id) {
                void deleteTasks([task.id], true).catch((err) =>
                  console.warn("[Tour] cleanup aborted task failed", err),
                );
              }
              return;
            }
            if (task?.id) demoTaskIdsRef.current.add(task.id);
          }
          if (epoch !== demoEpochRef.current) return;
          onRefreshRef.current?.();
          ranActionsRef.current = { ...ranActionsRef.current, [action]: true };
          setDemoState({
            busy: false,
            ranActions: ranActionsRef.current,
            statusText: tRef.current("tours.onboarding.multipart.statusDone"),
            error: null,
          });
          return;
        }

        if (action === "explore-demo-page") {
          if (!session.explore_url) throw new Error("Demo explore URL unavailable");
          if (epoch !== demoEpochRef.current) return;
          const isReplay = Boolean(ranActionsRef.current[action]);
          onPageChangeRef.current("explore");
          onSetExploreUrlRef.current(session.explore_url, isReplay);
          ranActionsRef.current = { ...ranActionsRef.current, [action]: true };
          setDemoState({
            busy: false,
            ranActions: ranActionsRef.current,
            statusText: tRef.current("tours.onboarding.explore.statusDone"),
            error: null,
          });
          return;
        }

        if (action === "download-demo-video") {
          if (!session.video_url) throw new Error("Demo video URL unavailable");
          onPageChangeRef.current("downloads");
          const task = await addTask(session.video_url, session.demo_dir || "", undefined, undefined, undefined, false, { addAnyway: true });
          if (epoch !== demoEpochRef.current) {
            if (task?.id) {
              void deleteTasks([task.id], true).catch((err) =>
                console.warn("[Tour] cleanup aborted video task failed", err),
              );
            }
            return;
          }
          if (task?.id) demoTaskIdsRef.current.add(task.id);
          onRefreshRef.current?.();
          ranActionsRef.current = { ...ranActionsRef.current, [action]: true };
          setDemoState({
            busy: false,
            ranActions: ranActionsRef.current,
            statusText: tRef.current("tours.onboarding.multipart.statusDone"),
            error: null,
          });
        }
      } catch (err) {
        if (epoch !== demoEpochRef.current) return;
        const msg = err instanceof Error ? err.message : String(err);
        void emitLog("WARNING", "ui:tour", "Tutorial demo action failed", { action }, err);
        setDemoState((prev) => ({
          ...prev,
          busy: false,
          error: msg,
        }));
      }
    },
    [ensureDemoSession, removeDemoTasks],
  );

  // Navigate to the step's route and trigger autoRun strictly once per step transition.
  useEffect(() => {
    if (!activeTourId) {
      lastNavigatedStepRef.current = null;
      return;
    }
    const tour = ALL_TOURS[activeTourId];
    const step = tour?.steps[stepIndex];
    if (!tour || !step) return;

    const stepKey = `${tour.id}:${step.id}`;
    if (lastNavigatedStepRef.current === stepKey) return;
    lastNavigatedStepRef.current = stepKey;

    setDemoState((prev) => (prev.statusText || prev.error ? { ...prev, statusText: null, error: null } : prev));
    if (step.route) {
      onPageChangeRef.current(step.route);
    }
    if (step.autoRun && autoRanStepRef.current !== stepKey && !ranActionsRef.current[step.autoRun]) {
      autoRanStepRef.current = stepKey;
      void runDemoAction(step.autoRun);
    }
  }, [activeTourId, stepIndex, runDemoAction]);

  const markTourFinished = useCallback(
    (tour: TourDefinition) => {
      const nextCompleted = Array.from(new Set([...completedIds, tour.id]));
      setCompletedIds(nextCompleted);
      writeCompletedIds(nextCompleted);

      const patch: { tutorialCompleted?: boolean; lastSeenTourVersion?: string } = {};
      if (tour.kind === "onboarding") {
        patch.tutorialCompleted = true;
        // Mark current version as seen so fresh installs aren't immediately hit with What's New.
        patch.lastSeenTourVersion = APP_VERSION;
        try {
          localStorage.setItem(LS_TUTORIAL_DONE, "true");
          localStorage.setItem(LS_LAST_SEEN_VERSION, APP_VERSION);
        } catch {}
      } else if (tour.kind === "release") {
        const ver = tour.version || APP_VERSION;
        patch.lastSeenTourVersion = ver;
        try {
          localStorage.setItem(LS_LAST_SEEN_VERSION, ver);
        } catch {}
      }
      if (Object.keys(patch).length > 0) {
        onPersistTutorialState(patch);
      }
    },
    [completedIds, onPersistTutorialState],
  );

  const startTour = useCallback((tourId: string) => {
    const def = ALL_TOURS[tourId];
    if (!def) return;
    autoRanStepRef.current = null;
    lastNavigatedStepRef.current = null;
    ranActionsRef.current = {};
    setDemoState({ busy: false, ranActions: {}, statusText: null, error: null });
    setStepIndex(0);
    setActiveTourId(def.id);
    if (def.steps[0]?.route) {
      lastNavigatedStepRef.current = `${def.id}:${def.steps[0].id}`;
      onPageChangeRef.current(def.steps[0].route);
    }
  }, []);

  const closeTour = useCallback(
    async (chainToTourId?: string) => {
      demoEpochRef.current += 1;
      const current = activeTour;
      setActiveTourId(null);
      setStepIndex(0);
      autoRanStepRef.current = null;
      lastNavigatedStepRef.current = null;
      ranActionsRef.current = {};
      setDemoState({ busy: false, ranActions: {}, statusText: null, error: null });

      if (current) {
        markTourFinished(current);
        if (current.usesDemoServer || demoSessionRef.current?.running || demoTaskIdsRef.current.size > 0) {
          await cleanupDemo();
        }
      }

      if (chainToTourId) {
        startTour(chainToTourId);
      }
    },
    [activeTour, cleanupDemo, markTourFinished, startTour],
  );

  const dismissReleaseBanner = useCallback(() => {
    setBannerDismissed(true);
    const ver = pendingReleaseTour?.version || APP_VERSION;
    if (pendingReleaseTour) {
      const nextCompleted = Array.from(new Set([...completedIds, pendingReleaseTour.id]));
      setCompletedIds(nextCompleted);
      writeCompletedIds(nextCompleted);
    }
    try {
      localStorage.setItem(LS_LAST_SEEN_VERSION, ver);
    } catch {}
    onPersistTutorialState({ lastSeenTourVersion: ver });
  }, [completedIds, onPersistTutorialState, pendingReleaseTour]);

  const startLatestReleaseTour = useCallback(() => {
    const latest = getLatestReleaseTour();
    if (latest) startTour(latest.id);
  }, [startTour]);

  const nextStep = useCallback(() => {
    if (!activeTour) return;
    if (stepIndex < activeTour.steps.length - 1) {
      setStepIndex((i) => i + 1);
    } else {
      void closeTour();
    }
  }, [activeTour, closeTour, stepIndex]);

  const prevStep = useCallback(() => {
    setStepIndex((i) => Math.max(0, i - 1));
  }, []);

  return {
    activeTour,
    stepIndex,
    demoState,
    pendingReleaseTour,
    effectiveTutorialCompleted,
    startTour,
    startLatestReleaseTour,
    nextStep,
    prevStep,
    skipTour: () => void closeTour(),
    finishTour: () => void closeTour(),
    startSecondaryTour: (tourId: string) => void closeTour(tourId),
    runDemoAction,
    dismissReleaseBanner,
  };
}
