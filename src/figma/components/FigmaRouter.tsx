import { loadOnVisit } from "./loadOnVisit";
import React, { Profiler, Suspense, useEffect, useMemo, useState } from "react";
import type { ExplorePageProps } from "../pages/explore/ExplorePage";
import { DownloadsPage } from "../pages/DownloadsPage";
import type { FigmaAppProps, DownloadWithHistory, Page, SettingsTab, SettingsTarget } from "../types";
import { noteLiveWireProfilerCommit } from "../../lib/livewire/tracker";

const ExplorePage = loadOnVisit(() =>
  import("../pages/explore/ExplorePage").then((m) => ({ default: m.ExplorePage }))
);
const CollectionPlanReview = loadOnVisit(() => import("../../components/CollectionPlanReview"));
const HistoryPage = loadOnVisit(() =>
  import("../pages/HistoryPage").then((m) => ({ default: m.HistoryPage }))
);
const SettingsPage = loadOnVisit(() =>
  import("../pages/SettingsPage").then((m) => ({ default: m.SettingsPage }))
);
const CaptchasPage = loadOnVisit(() =>
  import("../pages/CaptchasPage").then((m) => ({ default: m.CaptchasPage }))
);
const ConnectionsPage = loadOnVisit(() =>
  import("../pages/routes/ConnectionsPage").then((m) => ({ default: m.ConnectionsPage }))
);

const PAGE_PRELOADERS: Partial<Record<Page, () => Promise<void>>> = {
  explore: ExplorePage.preload,
  collections: CollectionPlanReview.preload,
  history: HistoryPage.preload,
  settings: SettingsPage.preload,
  captchas: CaptchasPage.preload,
  routes: ConnectionsPage.preload,
};

const IDLE_PRELOAD_ORDER: Page[] = [
  "explore",
  "settings",
  "history",
  "captchas",
  "routes",
  "collections",
];

/** Warm a lazy page chunk without mounting it so the next tab switch renders immediately. */
export function preloadPage(target: Page): void {
  const preload = PAGE_PRELOADERS[target];
  if (!preload) return;
  void preload().catch((err) => {
    console.debug(`Could not preload page "${target}"`, err);
  });
}

// Keep only Downloads (default landing) and Explore (active crawl state) alive
// across tab switches; secondary pages unmount when inactive so their timers
// and DOM subtrees don't linger in the background.
const KEEP_ALIVE_PAGES = new Set<Page>(["downloads", "explore"]);

/**
 * Keep-alive wrapper that skips reconciling hidden page subtrees on every
 * 500ms download tick, while immediately re-rendering with fresh props the
 * moment a tab becomes active (or transitions to hidden).
 */
const FrozenPane = React.memo(
  function FrozenPane({ active, children }: { active: boolean; children: React.ReactNode }) {
    return (
      <div className="router-page" hidden={!active} aria-hidden={!active}>
        {children}
      </div>
    );
  },
  (prev, next) => !prev.active && !next.active
);

export interface FigmaRouterProps extends FigmaAppProps {
  downloadViews: DownloadWithHistory[];
  selectedDownloadIds: string[];
  setSelectedDownloadIds: React.Dispatch<React.SetStateAction<string[]>>;
  sheetId: string | null;
  setSheetId: React.Dispatch<React.SetStateAction<string | null>>;
  focusedDownloadId: string | null;
  setFocusedDownloadId: React.Dispatch<React.SetStateAction<string | null>>;
  openAddWindow: () => void;
  handleQueueAssets: (assets: { name: string; url: string; size: number; type: string }[]) => void | Promise<void>;
  selectedHistoryIds: string[];
  setSelectedHistoryIds: React.Dispatch<React.SetStateAction<string[]>>;
  changeSetting: (tab: SettingsTab, key: string, value: string | boolean) => void;
  onRequestDelete: (ids: string[]) => void;
  openSettings: (target?: Omit<SettingsTarget, "nonce">) => void;
  settingsTarget?: SettingsTarget | null;
  /** A page URL handed to Explore from elsewhere (e.g. the Add URL window). */
  exploreUrl?: string | null;
  exploreUrlNonce?: number;
}

export function FigmaRouter(props: FigmaRouterProps) {
  const {
    page,
    onPageChange,
    settings,
    defaultSavePath,
    downloadViews,
    selectedDownloadIds,
    setSelectedDownloadIds,
    sheetId,
    setSheetId,
    focusedDownloadId,
    setFocusedDownloadId,
    onTaskAction,
    onBulkAction,
    onRemoveTask,
    onRequestDelete,
    onAddUrl,
    openSettings,
    onPrioritizeTask,
    onPickDirectory,
    onOpenFolder,
    openAddWindow,
    linkEntries,
    onLinkAdd,
    captureBatches,
    onCaptureImport,
    onMediaImport,
    onMediaPlan,
    captchaPending,
    onCaptchaSolve,
    onCaptchaSkip,
    routes,
    collectionPlans,
    activeCollection,
    onCollectionOpen,
    onCollectionSelect,
    onCollectionEnqueue,
    onCollectionCancel,
    onCollectionContinue,
    history,
    selectedHistoryIds,
    setSelectedHistoryIds,
    onHistoryRetry,
    onHistoryClear,
    changeSetting,
    onSaveSecret,
  } = props;

  const [visited, setVisited] = useState<Set<Page>>(() => new Set([page]));
  useEffect(() => {
    if (!KEEP_ALIVE_PAGES.has(page)) return;
    setVisited((prev) => (prev.has(page) ? prev : new Set([...prev, page])));
  }, [page]);

  // Quietly warm page chunks one per idle slice after first paint (no mounting, no RPCs).
  useEffect(() => {
    if (typeof window === "undefined" || typeof window.requestIdleCallback !== "function") return;
    let cancelled = false;
    let handle = 0;
    let index = 0;

    const scheduleNext = () => {
      if (cancelled || index >= IDLE_PRELOAD_ORDER.length) return;
      const target = IDLE_PRELOAD_ORDER[index++];
      handle = window.requestIdleCallback(() => {
        if (cancelled) return;
        const preload = PAGE_PRELOADERS[target];
        if (!preload) {
          scheduleNext();
          return;
        }
        void preload()
          .catch((err) => console.debug(`Could not idle-preload page "${target}"`, err))
          .finally(() => scheduleNext());
      }, { timeout: 2000 });
    };

    scheduleNext();
    return () => {
      cancelled = true;
      window.cancelIdleCallback(handle);
    };
  }, []);

  const shouldRender = (target: Page) =>
    page === target || (KEEP_ALIVE_PAGES.has(target) && visited.has(target));
  const onProfilerRender: React.ProfilerOnRenderCallback = (id, phase, actualDuration, baseDuration) => {
    if (import.meta.env.DEV) {
      noteLiveWireProfilerCommit(id, phase, actualDuration, baseDuration);
    }
  };
  const pane = (target: Page, node: React.ReactNode) => (
    <FrozenPane key={target} active={page === target}>
      <Suspense fallback={null}>
        {import.meta.env.DEV && (target === "downloads" || target === "explore" || target === "settings") ? (
          <Profiler id={`page:${target}`} onRender={onProfilerRender}>
            {node}
          </Profiler>
        ) : (
          node
        )}
      </Suspense>
    </FrozenPane>
  );

  const captchaSolverProgress = useMemo(() => {
    if (page !== "captchas") return new Map<string, string>();
    return new Map(
      downloadViews.flatMap((d) =>
        d.detailedStatus && (d.stage === "captcha_solving" || d.user_challenge?.solver_active)
          ? [[d.id, d.detailedStatus] as const]
          : []
      )
    );
  }, [page, downloadViews]);

  return (
    <>
      {shouldRender("downloads") && pane("downloads", (
        <DownloadsPage
          rowSize={settings.rowSize}
          showSpeeds={settings.showSpeeds}
          defaultSavePath={defaultSavePath}
          downloads={downloadViews}
          selectedIds={selectedDownloadIds}
          onSelectionChange={setSelectedDownloadIds}
          sheetId={sheetId}
          setSheetId={setSheetId}
          focusedId={focusedDownloadId}
          onFocusChange={setFocusedDownloadId}
          onTaskAction={onTaskAction as any}
          onBulkAction={onBulkAction as any}
          onRequestDelete={onRequestDelete}
          onAddUrl={onAddUrl as any}
          onOpenSettings={openSettings}
          onPrioritize={onPrioritizeTask}
          onPickDirectory={onPickDirectory}
          onOpenFolder={onOpenFolder}
          onNavigate={onPageChange}
          onOpenAdd={openAddWindow}
          captchaPending={captchaPending}
          packageSubfolder={settings.packageSubfolder ?? true}
          captchaAutoSolve={settings.captchaAutoSolve ?? false}
          onCaptchaAutoSolveChange={(enabled) => changeSetting("captcha", "captchaAutoSolve", enabled)}
          onCaptchaSolve={onCaptchaSolve}
        />
      ))}

      {shouldRender("explore") && pane("explore", (
        <ExplorePage
          isActive={page === "explore"}
          downloads={downloadViews}
          captureBatches={captureBatches ?? []}
          linkEntries={linkEntries ?? []}
          defaultSavePath={defaultSavePath}
          initialUrl={props.exploreUrl}
          initialUrlNonce={props.exploreUrlNonce}
          onAddUrl={onAddUrl as ExplorePageProps["onAddUrl"]}
          onCaptureImport={onCaptureImport}
          onDismissCaptureBatch={props.onDismissCaptureBatch}
          onLinkAdd={onLinkAdd}
          onLinkBulkDelete={props.onLinkBulkDelete}
          onLinkEnqueue={props.onLinkEnqueue}
          onPickDirectory={onPickDirectory}
          onShowDownloads={() => onPageChange("downloads")}
          onMediaPlan={onMediaPlan}
          onMediaImport={onMediaImport}
        />
      ))}

      {shouldRender("captchas") && pane("captchas", (
        <CaptchasPage
          isActive={page === "captchas"}
          solverProgress={captchaSolverProgress}
          captchaPending={captchaPending as any}
          onCaptchaSolve={onCaptchaSolve as any}
          onCaptchaSkip={onCaptchaSkip as any}
          onAddUrl={onAddUrl as any}
          autoSolve={settings.captchaAutoSolve ?? false}
          onAutoSolveChange={(enabled) => changeSetting("captcha", "captchaAutoSolve", enabled)}
        />
      ))}

      {shouldRender("routes") && pane("routes", (
        <ConnectionsPage
          routes={routes ?? []}
          settings={{
            activeLocation: settings.activeLocation,
            autoSwitchOnQuota: settings.autoSwitchOnQuota,
            switchIncludesProxies: settings.switchIncludesProxies,
            allowDirectFallback: settings.allowDirectFallback,
          }}
          onSettingChange={(key, value) => changeSetting("routes", key, value)}
        />
      ))}

      {shouldRender("collections") && pane("collections", (
        <CollectionPlanReview
          plans={collectionPlans as any}
          activePlan={activeCollection as any}
          defaultDestination={defaultSavePath}
          onOpen={
            (onCollectionOpen as any) ??
            (async () => {
              throw new Error("Collection review is unavailable");
            })
          }
          onSelect={
            (onCollectionSelect as any) ??
            (async () => {
              throw new Error("Collection selection is unavailable");
            })
          }
          onEnqueue={
            (onCollectionEnqueue as any) ??
            (async () => {
              throw new Error("Collection enqueue is unavailable");
            })
          }
          onCancel={
            (onCollectionCancel as any) ??
            (async () => {
              throw new Error("Collection cancellation is unavailable");
            })
          }
          onContinue={
            (onCollectionContinue as any) ??
            (async () => {
              throw new Error("Collection continuation is unavailable");
            })
          }
        />
      ))}

      {shouldRender("history") && pane("history", (
        <HistoryPage
          items={history}
          selectedIds={selectedHistoryIds}
          onSelectionChange={setSelectedHistoryIds}
          onRemove={onRemoveTask}
          onRetry={(item) => onHistoryRetry?.(item.id)}
          onBulkAction={onBulkAction}
          onClear={onHistoryClear}
          packageSubfolder={settings.packageSubfolder ?? true}
        />
      ))}

      {shouldRender("settings") && pane("settings", (
        <SettingsPage
          settings={settings}
          routes={routes as any}
          captchaPending={captchaPending as any}
          onSettingChange={changeSetting as any}
          onPickDirectory={onPickDirectory}
          onSaveSecret={onSaveSecret as any}
          onCaptchaSolve={onCaptchaSolve as any}
          onCaptchaSkip={onCaptchaSkip as any}
          onNavigate={onPageChange}
          target={props.settingsTarget}
        />
      ))}
    </>
  );
}
