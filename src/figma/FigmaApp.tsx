import { setExploreDoor } from "./exploreDoor";
import React, { lazy, Suspense, useCallback, useState, useEffect, useMemo, useRef } from "react";
import { closeCapture, type CapturedIntake } from "./captureIntake";
import type { SettingsTarget } from "./types";
import { useTranslation } from "react-i18next";
import { ToastHost } from "./ui/Toasts";
import { UpdateBanner } from "./ui/UpdateBanner";
import { hostOfUrl } from "./ui/SiteIcon";
import { formatBytes } from "../lib/format";
import { AddUrlWindow } from "./components/AddUrlWindow";
import { ConfirmDialog } from "./components/ConfirmDialog";
import { LowStorageDialog, isLowStorageTask } from "./components/LowStorageDialog";
import { Icon, ic } from "./icons";
import { useHotkeys } from "./hooks/useHotkeys";
import { useTrayCommands } from "./hooks/useTrayCommands";
import { isTypingTarget, parseHotkeyMap } from "../lib/hotkeys";
import { splitPastedLinks } from "../lib/pageLinks";
import { setWindowMaterial, setWindowThemeDark } from "../api";
import { pruneSelection, resolveTargetIds } from "../lib/rangeSelection";
import { nextZoom, DEFAULT_ZOOM } from "../lib/zoom";
import { windowAction } from "../api";
import { ProviderPresentationContext } from "./icons";
import { TitleBar } from "./components/TitleBar";
import { MenuBar } from "./components/MenuBar";
import { GlobalToolbar } from "./components/GlobalToolbar";
import { Sidebar } from "./components/Sidebar";
import { NowPlayingBar } from "./components/NowPlayingBar";
import { FigmaRouter } from "./components/FigmaRouter";
import { desktopMenu } from "./components/desktopMenu";
import { DeleteConfirmModal } from "./components/DeleteConfirmModal";
import { ClickPictureDialog } from "./pages/captchas/ClickPicture";
import { ActionMenu, OVERLAY_ID } from "./ui/ActionMenu";
import { useFigmaShellState } from "./hooks/useFigmaShellState";
import { isPausablePart } from "./packageActions";
import { useTourController } from "./tours/useTourController";
import { WhatsNewBanner } from "./tours/WhatsNewBanner";

const DevLogDrawer = lazy(() =>
  import("./components/DevLogDrawer").then((m) => ({ default: m.DevLogDrawer }))
);
const TourOverlay = lazy(() =>
  import("./tours/TourOverlay").then((m) => ({ default: m.TourOverlay }))
);
import { asOneAction, setShowDownloads } from "./duplicateNotice";
import { DuplicateCleanup, type DuplicateCleanupHandle } from "./components/DuplicateCleanup";
import { collectPendingChallenges } from "./types";
import type {
  Download,
  DownloadWithHistory,
  HistoryItem,
  Candidate,
  ModalData,
  AppSettings,
  FigmaAppProps,
  DownloadStatus,
  HistoryStatus,
  Page,
  SettingsTab,
  Provider,
} from "./types";

export type {
  Download,
  DownloadWithHistory,
  HistoryItem,
  Candidate,
  ModalData,
  AppSettings,
  FigmaAppProps,
  DownloadStatus,
  HistoryStatus,
  Page,
  SettingsTab,
  Provider,
};
export { fmtBytes, pct } from "./types";
export { Icon, ic, ProviderIcon, detectProvider, providerLabel, ProviderPresentationContext } from "./icons";

/** Text fields and selected text keep the system menu, for Cut, Copy and Paste. */
function usesNativeMenu(target: HTMLElement | null): boolean {
  if (!target) return false;
  const field = target.closest("input, textarea, [contenteditable='true']");
  if (field && isTypingTarget(field)) return !["checkbox", "radio", "button", "range", "color"].includes((field as HTMLInputElement).type);
  const selection = window.getSelection();
  return Boolean(selection && !selection.isCollapsed && selection.containsNode(target, true));
}

export default function FigmaApp(props: FigmaAppProps) {
  const {
    page,
    onPageChange,
    downloads,
    history = [],
    settings,
    defaultSavePath,
    onAddUrl,
    onTaskAction,
    onBulkAction,
    onRemoveTask,
    onClearCompleted,
    onSettingChange,
    onPrioritizeTask,
    onOpenFolder,
    providers = [],
    captureBatches = [],
    onDismissCaptureBatch,
    onOpenSetupWizard,
    onboardingCompleted = false,
    tutorialCompleted,
    lastSeenTourVersion,
    autoStartTourId,
    onAutoStartTourConsumed,
    onPersistTutorialState,
    onRefreshEngine,
  } = props;
  const { t } = useTranslation();
  const {
    localSettings,
    setLocalSettings,
    devLogOpen,
    setDevLogOpen,
    devLogInitialLevel,
    handleToggleDevLogs,
    setZoom,
    effectiveZoom,
    theme,
    themeStyle,
  } = useFigmaShellState(settings);

  const [sheetId, setSheetId] = useState<string | null>(null);
  const [focusedDownloadId, setFocusedDownloadId] = useState<string | null>(null);
  const [addWindowOpen, setAddWindowOpen] = useState(false);
  const [selectedDownloadIds, setSelectedDownloadIds] = useState<string[]>([]);
  const [selectedHistoryIds, setSelectedHistoryIds] = useState<string[]>([]);
  const [desktopCtxMenu, setDesktopCtxMenu] = useState<{ x: number; y: number } | null>(null);
  const [dismissedCaptureBatches, setDismissedCaptureBatches] = useState<Set<string>>(() => new Set());
  const [exploreUrl, setExploreUrl] = useState<string | null>(null);
  const [exploreUrlNonce, setExploreUrlNonce] = useState(0);
  const [settingsTarget, setSettingsTarget] = useState<SettingsTarget | null>(null);
  const openSettings = (target?: Omit<SettingsTarget, "nonce">) => {
    if (target) setSettingsTarget({ ...target, nonce: Date.now() });
    onPageChange("settings");
  };
  useEffect(() => {
    setExploreDoor((url) => { setExploreUrl(url); setExploreUrlNonce((n) => n + 1); onPageChange("explore"); });
    return () => setExploreDoor(null);
  }, [onPageChange]);
  const [capturedIntake, setCapturedIntake] = useState<CapturedIntake | null>(null);
  const autoOpenedBatchesRef = useRef<Set<string>>(new Set());

  const tour = useTourController({
    downloads,
    onboardingCompleted,
    tutorialCompletedSetting: tutorialCompleted,
    lastSeenTourVersionSetting: lastSeenTourVersion,
    onPageChange,
    onSetExploreUrl: (url, forceReload) => {
      setExploreUrl(url);
      if (forceReload) setExploreUrlNonce((n) => n + 1);
    },
    onPersistTutorialState: (patch) => onPersistTutorialState?.(patch),
    onRefresh: onRefreshEngine,
  });

  useEffect(() => {
    if (autoStartTourId) {
      tour.startTour(autoStartTourId);
      onAutoStartTourConsumed?.();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [autoStartTourId]);

  // One right-click opens one menu. A row, header or list that opened its own has
  // already called preventDefault; only a click nothing claimed gets the page menu.
  const handleMainContextMenu = (e: React.MouseEvent) => {
    const claimed = e.defaultPrevented;
    const target = e.target as HTMLElement;
    if (usesNativeMenu(target)) {
      setDesktopCtxMenu(null);
      return;
    }
    e.preventDefault();
    if (claimed || target.closest("button, a, select, [role='button'], [role='row'], [role='option'], [data-no-desktop-ctx]")) {
      setDesktopCtxMenu(null);
      return;
    }
    setDesktopCtxMenu({ x: e.clientX, y: e.clientY });
  };

  const handleSuppressContextMenu = (e: React.MouseEvent) => {
    if (!usesNativeMenu(e.target as HTMLElement)) e.preventDefault();
    setDesktopCtxMenu(null);
  };

  // Dialogs sit outside the shell; the webview's own menu (Reload, Print) does
  // not belong there either.
  useEffect(() => {
    const suppress = (event: MouseEvent) => {
      if (!event.defaultPrevented && !usesNativeMenu(event.target as HTMLElement | null)) event.preventDefault();
    };
    window.addEventListener("contextmenu", suppress);
    return () => window.removeEventListener("contextmenu", suppress);
  }, []);

  // Gate infinite CSS animations when unfocused/hidden so WebView2 stops burning
  // GPU compositor frames over transparent/blurred surfaces while idle.
  useEffect(() => {
    const syncActive = () => {
      const active = !document.hidden && document.hasFocus();
      document.documentElement.dataset.windowActive = active ? "true" : "false";
    };
    syncActive();
    window.addEventListener("focus", syncActive);
    window.addEventListener("blur", syncActive);
    document.addEventListener("visibilitychange", syncActive);
    return () => {
      window.removeEventListener("focus", syncActive);
      window.removeEventListener("blur", syncActive);
      document.removeEventListener("visibilitychange", syncActive);
      delete document.documentElement.dataset.windowActive;
    };
  }, []);

  // The window reports "used" and then closes in the same turn, before `capturedIntake` is cleared.
  const usedCaptureRef = useRef<string | null>(null);
  const finishCapturedIntake = useCallback((target: CapturedIntake, used: boolean) => {
    const { hide, dismiss } = closeCapture(captureBatches ?? [], target, used);
    setDismissedCaptureBatches((prev) => new Set([...prev, ...hide]));
    for (const id of dismiss) onDismissCaptureBatch?.(id);
    setCapturedIntake(null);
  }, [captureBatches, onDismissCaptureBatch]);

  const pendingCaptureBatch = useMemo(() => {
    return (captureBatches ?? []).find(
      (b) => b.state === "pending" && !dismissedCaptureBatches.has(b.batch_id) && b.candidates && b.candidates.length > 0
    );
  }, [captureBatches, dismissedCaptureBatches]);

  useEffect(() => {
    if (pendingCaptureBatch && pendingCaptureBatch.candidates?.length === 1 && pendingCaptureBatch.candidates[0]?.url) {
      const bId = pendingCaptureBatch.batch_id;
      if (!autoOpenedBatchesRef.current.has(bId)) {
        autoOpenedBatchesRef.current.add(bId);
        setCapturedIntake({
          url: pendingCaptureBatch.candidates[0].url,
          batchId: bId,
        });
      }
    }
  }, [pendingCaptureBatch]);

  useEffect(
    () => setSelectedDownloadIds((ids) => pruneSelection(ids, downloads.map((item) => item.id))),
    [downloads]
  );
  useEffect(() => {
    setFocusedDownloadId((id) => (id && downloads.some((item) => item.id === id) ? id : null));
  }, [downloads]);
  useEffect(
    () => setSelectedHistoryIds((ids) => pruneSelection(ids, history.map((item) => item.id))),
    [history]
  );

  const handleOpenSheet = useCallback((id: string) => {
    onPageChange("downloads");
    setFocusedDownloadId(id);
    setSheetId(id);
  }, [onPageChange]);

  // Windows paints the backdrop; the UI only tints it. "window-glass" is set
  // once a material really applied, so an opaque fallback never goes see-through.
  useEffect(() => {
    let cancelled = false;
    setWindowMaterial(localSettings.acrylic ? "acrylic" : "mica")
      .then((applied) => {
        if (!cancelled) document.documentElement.classList.toggle("window-glass", applied !== "none");
      })
      .catch((error) => {
        console.warn("[FigmaApp] setWindowMaterial failed", error);
        if (!cancelled) document.documentElement.classList.remove("window-glass");
      });
    return () => { cancelled = true; };
  }, [localSettings.acrylic]);

  // Keep Windows DWM backdrop tinting and native tray/context menus matched to the active palette.
  useEffect(() => {
    void setWindowThemeDark(theme !== "daylight");
  }, [theme]);

  // "Clear" removes finished downloads from the list; the files stay on disk.
  // It asks first unless the user turned the warning off.
  const [clearPrompt, setClearPrompt] = useState(false);
  const finishedCount = downloads.filter((download) => download.status === "completed").length;
  const requestClearCompleted = () => {
    if (!finishedCount) return;
    if (localSettings.confirmClear === false) {
      onClearCompleted?.();
      return;
    }
    setClearPrompt(true);
  };

  // Every way to remove downloads (Delete key, toolbar, row button, menu) asks the
  // same question once.
  const activeDownloadIds = resolveTargetIds(
    selectedDownloadIds,
    focusedDownloadId,
    downloads.map((d) => d.id)
  );
  const [deletePrompt, setDeletePrompt] = useState<string[] | null>(null);
  const requestDelete = (ids: string[]) => { if (ids.length) setDeletePrompt(ids); };
  const deleteNames = (deletePrompt ?? []).flatMap((id) => downloads.find((d) => d.id === id)?.name ?? []);
  const confirmDelete = (deleteFiles: boolean) => {
    const ids = (deletePrompt ?? []).filter((id) => downloads.some((d) => d.id === id));
    setDeletePrompt(null);
    if (!ids.length) return;
    onRemoveTask?.(ids.length === 1 ? ids[0] : ids, deleteFiles);
    setSelectedDownloadIds((current) => current.filter((id) => !ids.includes(id)));
    setFocusedDownloadId((current) => (current && ids.includes(current) ? null : current));
  };

  // The Add window opens over whatever page is showing.
  const requestAddUrl = () => {
    setCapturedIntake(null);
    setAddWindowOpen(true);
  };

  const addFromClipboard = () => {
    if (!navigator.clipboard?.readText) {
      requestAddUrl();
      return;
    }
    void navigator.clipboard
      .readText()
      .then(async (text) => {
        const links = splitPastedLinks(text || "");
        if (!links.length) {
          requestAddUrl();
          return;
        }
        await asOneAction(async () => {
          for (let i = 0; i < links.length; i += 1) {
            try {
              await onAddUrl?.(links[i], undefined, undefined, undefined, undefined, undefined, i === links.length - 1);
            } catch (error) {
              console.warn("[FigmaApp] clipboard add failed", error);
            }
          }
        });
      })
      // Without clipboard access the Add window is where a link gets pasted.
      .catch(() => requestAddUrl());
  };

  // Every shortcut in the app resolves through one map, so rebinding in
  // Settings takes effect everywhere at once.
  const hotkeyMap = useMemo(() => parseHotkeyMap(localSettings.hotkeys), [localSettings.hotkeys]);
  useTrayCommands({
    "add-url": requestAddUrl,
    "open-folder": () => onOpenFolder?.(defaultSavePath),
    "go-grabber": () => onPageChange("explore"),
    "go-history": () => onPageChange("history"),
    settings: () => onPageChange("settings"),
  });
  useHotkeys(hotkeyMap, {
    "add-url": requestAddUrl,
    "add-from-clipboard": addFromClipboard,
    "focus-search": () => {
      const candidates = document.querySelectorAll<HTMLInputElement>(
        'input[data-search-input], input[placeholder^="Filter"], input[placeholder^="Search"]'
      );
      const search = Array.from(candidates).find((el) => !el.closest("[hidden]") && el.offsetParent !== null);
      search?.focus();
      search?.select();
    },
    settings: () => onPageChange("settings"),
    "pause-all": () => onBulkAction?.("pause", downloads.filter(isPausablePart).map((d) => d.id)),
    "resume-all": () => onBulkAction?.("resume", downloads.filter((d) => d.status === "paused").map((d) => d.id)),
    "clear-finished": requestClearCompleted,
    // Downloads and History own Delete here; Explore and Connections handle it in their own lists.
    "delete-selected":
      page === "downloads"
        ? () => requestDelete(activeDownloadIds)
        : page === "history"
        ? () => {
            if (!selectedHistoryIds.length) return;
            onRemoveTask?.(selectedHistoryIds.length === 1 ? selectedHistoryIds[0] : selectedHistoryIds);
            setSelectedHistoryIds([]);
          }
        : undefined,
    "go-downloads": () => onPageChange("downloads"),
    "go-grabber": () => onPageChange("explore"),
    "go-captchas": () => onPageChange("captchas"),
    "go-routes": () => onPageChange("routes"),
    "go-history": () => onPageChange("history"),
    "zoom-in": () => setZoom((value: number) => nextZoom(value, 10)),
    "zoom-out": () => setZoom((value: number) => nextZoom(value, -10)),
    "zoom-reset": () => setZoom(DEFAULT_ZOOM),
    "dev-logs": () => handleToggleDevLogs(),
  });

  const cleanupRef = useRef<DuplicateCleanupHandle>(null);
  useEffect(() => setShowDownloads((ids) => { onPageChange("downloads"); setSelectedDownloadIds(ids); }), [onPageChange]);

  const handleQueueAssets = async (assets: { name: string; url: string; size: number; type: string }[]) => {
    onPageChange("downloads");
    await asOneAction(async () => {
      for (const asset of assets) await onAddUrl?.(asset.url, undefined, undefined, undefined, asset.name, true);
    });
  };

  const changeSetting = (tab: SettingsTab, key: string, value: string | boolean) => {
    setLocalSettings((current: AppSettings) => ({ ...current, [key]: value }));
    onSettingChange?.(tab, key, value);
  };
  const menuProps = {
    setPage: onPageChange,
    onAddUrl: requestAddUrl,
    onPauseAll: () =>
      onBulkAction?.(
        "pause",
        downloads.filter(isPausablePart).map((d) => d.id)
      ),
    onResumeAll: () =>
      onBulkAction?.(
        "resume",
        downloads.filter((d) => d.status === "paused").map((d) => d.id)
      ),
    pauseAllEnabled: downloads.some(isPausablePart),
    resumeAllEnabled: downloads.some((d) => d.status === "paused"),
    onClearCompleted: finishedCount ? requestClearCompleted : undefined,
    onToggleClipboard: () => changeSetting("general", "clipboardWatcher", !localSettings.clipboardWatcher),
    clipboardWatcherEnabled: localSettings.clipboardWatcher,
    onZoomIn: () => setZoom((value: number) => nextZoom(value, 10)),
    onZoomOut: () => setZoom((value: number) => nextZoom(value, -10)),
    onZoomReset: () => setZoom(DEFAULT_ZOOM),
    onToggleDevLogs: () => handleToggleDevLogs(),
    onOpenSetupWizard: onOpenSetupWizard,
    onStartTour: tour.startTour,
    onStartWhatsNew: tour.startLatestReleaseTour,
    onQuit: () =>
      void windowAction("destroy").catch((error) =>
        console.error("Could not quit the application", error)
      ),
  };
  const downloadViews = useMemo(() => {
    if (selectedDownloadIds.length === 0 && downloads.every((item) => !item.selected)) {
      return downloads;
    }
    const selectedSet = new Set(selectedDownloadIds);
    return downloads.map((item) => ({ ...item, selected: selectedSet.has(item.id) }));
  }, [downloads, selectedDownloadIds]);

  const [dismissedLowStorageIds, setDismissedLowStorageIds] = useState<Set<string>>(() => new Set());
  const lowStorageTasks = useMemo(
    () => downloads.filter(isLowStorageTask),
    [downloads]
  );
  const visibleLowStorageTasks = useMemo(
    () => lowStorageTasks.filter((t) => !dismissedLowStorageIds.has(t.id)),
    [lowStorageTasks, dismissedLowStorageIds]
  );
  useEffect(() => {
    if (dismissedLowStorageIds.size === 0) return;
    const activeIds = new Set(lowStorageTasks.map((t) => t.id));
    let changed = false;
    const next = new Set<string>();
    for (const id of dismissedLowStorageIds) {
      if (activeIds.has(id)) next.add(id);
      else changed = true;
    }
    if (changed) setDismissedLowStorageIds(next);
  }, [lowStorageTasks, dismissedLowStorageIds]);

  // Only the ones that need the user; a check the engine is solving is not one of them.
  const waitingCaptchas = useMemo(
    () => collectPendingChallenges(props.captchaPending, downloads).length, [props.captchaPending, downloads]);

  // Derive whether a captcha solve is in progress — engine is source of truth
  const solvingCaptcha = useMemo(() => {
    const needsUserTask = downloads.find(
      (d) => d.status === "needs_user" || (d as any).rawState === "needs_user"
    );
    if (!needsUserTask) return false;
    const challenge = (needsUserTask as any).user_challenge;
    return !!(challenge?.solver_active);
  }, [downloads]);

  return (
    <ProviderPresentationContext.Provider value={providers}>
      <div
        className={`figma-shell flex flex-col h-full min-h-0 overflow-hidden${
          localSettings.acrylic ? " acrylic-enabled" : ""
        }`}
        data-theme={theme}
        style={themeStyle}
      >
        {/* Smooth 8-bit grayscale micro-dither breaks up glass banding without runtime SVG filters. */}
        <div className="shell-grain absolute inset-0 pointer-events-none" aria-hidden="true" />
        {/* The title bar's menus drop down over everything below, so its wrapper sits above them. */}
        <div className="shell-chrome-top" onContextMenu={handleSuppressContextMenu}>
          <TitleBar
            systemTray={localSettings.systemTray}
            onToggleDevLogs={handleToggleDevLogs}
            isDevLogsOpen={devLogOpen}
          >
            <MenuBar {...menuProps} />
          </TitleBar>
        </div>
        <UpdateBanner />
        <WhatsNewBanner
          tour={tour.pendingReleaseTour}
          onStartTour={() => tour.pendingReleaseTour && tour.startTour(tour.pendingReleaseTour.id)}
          onDismiss={tour.dismissReleaseBanner}
        />
        <div className="shell-chrome-toolbar" data-tour="global-toolbar" onContextMenu={handleSuppressContextMenu}>
          <GlobalToolbar
            downloads={downloadViews}
            selectedIds={selectedDownloadIds}
            focusedId={focusedDownloadId}
            onTaskAction={onTaskAction}
            onBulkAction={onBulkAction}
            onRequestDelete={requestDelete}
            onClearCompleted={requestClearCompleted}
            onAddUrl={requestAddUrl}
            onOpenFolder={onOpenFolder}
            onDeduplicate={() => cleanupRef.current?.ask()}
          />
        </div>
        <div className="flex flex-1 min-h-0 relative">
          <div onContextMenu={handleSuppressContextMenu} className="shrink-0 flex">
            <Sidebar
              page={page}
              setPage={onPageChange}
              captchaCount={waitingCaptchas}
              captureCount={(captureBatches ?? []).filter((b) => b.state === "pending" && !dismissedCaptureBatches.has(b.batch_id)).length}
            />
          </div>
          <main
            className="flex-1 min-w-0 min-h-0 flex flex-col overflow-hidden"
            data-tour="downloads-main"
            onContextMenu={handleMainContextMenu}
          >
            {pendingCaptureBatch && !capturedIntake && page !== "explore" && (
              <div className="shell-banner">
                <div className="flex items-center gap-2 min-w-0">
                  <Icon d={ic.sparkles} size={14} style={{ color: "var(--accent-light)", flexShrink: 0 }} />
                  <span className="truncate">
                    {t("shellExt.capturedFromBrowser")} <strong>{pendingCaptureBatch.candidates?.[0]?.filename || pendingCaptureBatch.candidates?.[0]?.url}</strong>
                    <span style={{ color: "var(--ink-50)" }}>
                      {pendingCaptureBatch.candidates?.[0]?.size ? ` · ${formatBytes(pendingCaptureBatch.candidates[0].size)}` : ""}
                      {hostOfUrl(pendingCaptureBatch.page_url || pendingCaptureBatch.page_origin) ? ` · ${t("shellExt.capturedFromHost", { host: hostOfUrl(pendingCaptureBatch.page_url || pendingCaptureBatch.page_origin) })}` : ""}
                      {pendingCaptureBatch.candidates.length > 1 ? ` · ${t("shellExt.capturedMoreCount", { count: pendingCaptureBatch.candidates.length - 1 })}` : ""}
                    </span>
                  </span>
                </div>
                <div className="flex items-center gap-2 shrink-0">
                  <button
                    type="button"
                    className="ui-primary"
                    style={{ height: 24, fontSize: 11 }}
                    onClick={() =>
                      pendingCaptureBatch.candidates?.[0]?.url &&
                      setCapturedIntake({
                        url: pendingCaptureBatch.candidates[0].url,
                        batchId: pendingCaptureBatch.batch_id,
                      })
                    }
                  >
                    {t("shellExt.reviewAndDownload")}
                  </button>
                  <button
                    type="button"
                    className="ui-btn sm"
                    onClick={() => onPageChange("explore")}
                    title={t("shellExt.openInExploreCaptureTitle")}
                  >
                    {t("shellExt.openInExplore")}
                  </button>
                  <button
                    type="button"
                    className="ui-btn ghost sm"
                    onClick={() => {
                      setDismissedCaptureBatches((prev) => new Set([...prev, pendingCaptureBatch.batch_id]));
                      onDismissCaptureBatch?.(pendingCaptureBatch.batch_id);
                    }}
                  >
                    {t("shellExt.dismiss")}
                  </button>
                </div>
              </div>
            )}
            <div className="flex-1 min-h-0 overflow-hidden flex flex-col" style={{ zoom: effectiveZoom / 100 }}>
              <FigmaRouter
                {...props}
                page={page}
                onPageChange={onPageChange}
                settings={localSettings}
                defaultSavePath={defaultSavePath}
                downloadViews={downloadViews}
                selectedDownloadIds={selectedDownloadIds}
                setSelectedDownloadIds={setSelectedDownloadIds}
                sheetId={sheetId}
                setSheetId={setSheetId}
                focusedDownloadId={focusedDownloadId}
                setFocusedDownloadId={setFocusedDownloadId}
                openAddWindow={requestAddUrl}
                handleQueueAssets={handleQueueAssets}
                selectedHistoryIds={selectedHistoryIds}
                setSelectedHistoryIds={setSelectedHistoryIds}
                changeSetting={changeSetting}
                onRequestDelete={requestDelete}
                openSettings={openSettings}
                settingsTarget={settingsTarget}
                exploreUrl={exploreUrl}
                exploreUrlNonce={exploreUrlNonce}
              />
            </div>
            {devLogOpen && (
              <Suspense fallback={null}>
                <DevLogDrawer
                  isOpen={devLogOpen}
                  onClose={() => setDevLogOpen(false)}
                  initialLevel={devLogInitialLevel}
                />
              </Suspense>
            )}
            {/* The detail sheet occupies the same strip; showing both stacks
                two bars over each other. The sheet wins while it is open. */}
            {!sheetId && (
              <NowPlayingBar
                downloads={downloads}
                onTaskAction={onTaskAction}
                onBulkAction={onBulkAction}
                onOpenSheet={handleOpenSheet}
                statusText={solvingCaptcha ? t("shellExt.solvingCaptchas") : undefined}
              />
            )}
            {desktopCtxMenu && (
              <ActionMenu
                x={desktopCtxMenu.x}
                y={desktopCtxMenu.y}
                label={t("shellExt.pageActions")}
                onClose={() => setDesktopCtxMenu(null)}
                items={desktopMenu({
                  page,
                  hotkeys: hotkeyMap,
                  addUrl: requestAddUrl,
                  pasteUrl: addFromClipboard,
                  openFolder: onOpenFolder ? () => onOpenFolder(defaultSavePath) : undefined,
                  goTo: onPageChange,
                  selectAll:
                    page === "downloads"
                      ? () => setSelectedDownloadIds(downloadViews.map((d) => d.id))
                      : page === "history"
                      ? () => setSelectedHistoryIds(history.map((h: HistoryItem) => h.id))
                      : undefined,
                  clearFinished: page === "downloads" && finishedCount > 0 ? requestClearCompleted : undefined,
                })}
              />
            )}
          </main>
        </div>
        {/* Menus portal here: themed by the shell, outside the zoomed page. */}
        <div id={OVERLAY_ID} style={{ display: "contents" }} />
      </div>
      {/* Mounted per question, so "delete files and cache" starts ticked. */}
      {deleteNames.length > 0 && (
        <DeleteConfirmModal
          isOpen
          itemNames={deleteNames}
          onConfirm={confirmDelete}
          onCancel={() => setDeletePrompt(null)}
        />
      )}
      <ClickPictureDialog pending={props.captchaPending} onSolve={props.onCaptchaSolve} onSkip={props.onCaptchaSkip} />
      <LowStorageDialog
        tasks={visibleLowStorageTasks}
        onKeepPaused={() => {
          setDismissedLowStorageIds((prev) => {
            const next = new Set(prev);
            for (const task of visibleLowStorageTasks) next.add(task.id);
            return next;
          });
        }}
        onOpenFolder={onOpenFolder}
        onRetry={(ids) => {
          setDismissedLowStorageIds((prev) => {
            const next = new Set(prev);
            for (const id of ids) next.delete(id);
            return next;
          });
          if (ids.length === 1) {
            const task = downloads.find((d) => d.id === ids[0]);
            if (task) onTaskAction?.(task, "resume");
          } else if (ids.length > 1) {
            onBulkAction?.("resume", ids);
          }
        }}
      />
      <ConfirmDialog
        open={clearPrompt}
        title={finishedCount === 1 ? t("shellExt.clearFinishedTitleOne") : t("shellExt.clearFinishedTitleMany", { count: finishedCount })}
        body={
          <>
            {t("shellExt.clearFinishedBody")}
          </>
        }
        confirmLabel={t("shellExt.clearList")}
        confirmIcon={ic.clearDone}
        rememberLabel={t("shellExt.dontAskAgain")}
        onCancel={() => setClearPrompt(false)}
        onConfirm={(remember) => {
          if (remember) changeSetting("general", "confirmClear", false);
          setClearPrompt(false);
          onClearCompleted?.();
        }}
      />
      <DuplicateCleanup ref={cleanupRef} onDone={onRefreshEngine} />
      <AddUrlWindow
        open={addWindowOpen || !!capturedIntake}
        onClose={() => {
          setAddWindowOpen(false);
          if (capturedIntake && usedCaptureRef.current !== capturedIntake.batchId) finishCapturedIntake(capturedIntake, false);
          else setCapturedIntake(null);
          usedCaptureRef.current = null;
        }}
        initialUrl={capturedIntake?.url}
        lockedUrl={!!capturedIntake}
        captureBatchId={capturedIntake?.batchId}
        onDismissCaptured={() => {
          if (capturedIntake) {
            usedCaptureRef.current = capturedIntake.batchId;
            finishCapturedIntake(capturedIntake, true);
          }
        }}
        onAdd={(url, destination, selectedItemIds, duplicateStrategy, displayName, autoExtract, shouldRefresh, archiveOptions) =>
          onAddUrl?.(url, destination, selectedItemIds, duplicateStrategy, displayName, autoExtract, shouldRefresh, archiveOptions)
        }
        onAdded={() => onPageChange("downloads")}
        onExplore={(url) => {
          // Going on in Explore is not a cancel: the capture stays listed there.
          usedCaptureRef.current = capturedIntake?.batchId ?? null;
          setExploreUrl(url);
          onPageChange("explore");
        }}
        defaultSavePath={defaultSavePath}
        onPickDirectory={props.onPickDirectory}
        autoExtractDefault={props.settings.autoExtractArchives ?? props.autoExtractMultipartDefault ?? true}
        packageSubfolderDefault={props.settings.packageSubfolder ?? true}
        deleteArchivesAfterExtractDefault={props.settings.deleteArchivesAfterExtract ?? true}
        mediaDefaults={{
          mediaMode: props.settings.mediaMode,
          mediaMaxResolution: props.settings.mediaMaxResolution,
          mediaContainer: props.settings.mediaContainer,
          mediaAudioFormat: props.settings.mediaAudioFormat,
          mediaAudioBitrate: props.settings.mediaAudioBitrate,
          mediaSubtitles: props.settings.mediaSubtitles,
          mediaSubtitleLang: props.settings.mediaSubtitleLang,
          mediaEmbedMetadata: props.settings.mediaEmbedMetadata,
          mediaSkipSponsors: props.settings.mediaSkipSponsors,
          mediaPlaylist: props.settings.mediaPlaylist,
          mediaFfmpegPath: props.settings.mediaFfmpegPath,
          mediaCookiesBrowser: props.settings.mediaCookiesBrowser,
        }}
        onSaveMediaDefaults={(opts) => {
          for (const [key, value] of Object.entries(opts)) {
            if (typeof value === "string" || typeof value === "boolean") {
              changeSetting("media", key, value);
            }
          }
        }}
        onOpenMediaSettings={() => {
          setAddWindowOpen(false);
          setCapturedIntake(null);
          openSettings({ tab: "media", anchor: "Default media mode" });
        }}
      />
      <ToastHost />
      {tour.activeTour && (
        <Suspense fallback={null}>
          <TourOverlay
            tour={tour.activeTour}
            stepIndex={tour.stepIndex}
            demoState={tour.demoState}
            onNext={tour.nextStep}
            onPrev={tour.prevStep}
            onSkip={tour.skipTour}
            onFinish={tour.finishTour}
            onRunAction={(action) => void tour.runDemoAction(action)}
            onStartSecondaryTour={tour.startSecondaryTour}
          />
        </Suspense>
      )}
    </ProviderPresentationContext.Provider>
  );
}
