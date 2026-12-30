import React, { useCallback, useEffect, useRef, useState, useMemo } from "react";
import { useTranslation } from "react-i18next";
import { archiveTargets } from "../archiveTargets";
import { InnerArchivesDialog, InnerArchivesPrompt } from "../components/InnerArchivesDialog";
import { innerArchiveEntry } from "../innerArchives";
import { previewTasks } from "../archivePreview";
import { ArchivePreviewDialog, type PreviewRequest } from "../components/ArchivePreviewDialog";
import { ArchivePrompt, ArchivePasswordDialog, type PasswordRequest } from "../components/ArchivePasswordDialog";
import { type DownloadWithHistory, type Page, type SettingsTarget } from "../types";
import {
  captchaBannerCopy,
  captchaTypeLabel,
  collectPendingChallenges,
  downloadBucket,
  packageBucket,
} from "../types";
import { ColumnHeader, TableScroll, useColumnLayout } from "../ui/ColumnHeader";
import { DOWNLOAD_COLUMNS, DOWNLOAD_COLUMNS_KEY } from "../ui/downloadColumns";
import { selectRange, toggleSelection } from "../../lib/rangeSelection";
import {
  buildVisualRows,
  buildVisualTaskOrder,
  computePackageSelection,
  findActiveRowIndex,
} from "../../lib/downloadSelection";
import {
  openDownloadFolder,
  openDownloadedFile,
  openDownloadedFileWith,
  revealDownloadedFile, openDownloadPage } from "../fileActions";
import { extractRemoteZipSelected, previewArchiveTasks, renameTask, retryArchiveJob, type CaptchaChallenge } from "../../api";
import { Icon, ic } from "../icons";
import { GroupHeader } from "../ui/GroupHeader";
import { ActionMenu } from "../ui/ActionMenu";
import { copyText } from "../ui/copyText";
import { downloadMenu, type DownloadMenuAction } from "../components/downloadMenu";
import { isFailedPart, isPausablePart, isRunningPart } from "../packageActions";
import { DownloadSheet } from "../components/DownloadSheet";
import { MultiSelectionInspector } from "../components/MultiSelectionInspector";
import {
  NonResumablePauseGuard,
  findNonResumableAtRisk,
  type PauseGuardRequest,
} from "../components/NonResumablePauseGuard";
import { DownloadPackageRow } from "../components/DownloadPackageRow";
import { DownloadRow } from "../components/DownloadRow";
import { DownloadsStatusBar } from "../components/DownloadsStatusBar";
import { DownloadsFind } from "../components/DownloadsFind";
import { partitionMultiPartItems } from "../../lib/multipart";

const nameCollator = new Intl.Collator(undefined, { sensitivity: "accent", numeric: true });

export function DownloadsPage({
  rowSize = "medium",
  showSpeeds = true,
  defaultSavePath,
  downloads = [],
  sheetId = null,
  setSheetId,
  focusedId = null,
  onFocusChange,
  selectedIds = [],
  onSelectionChange,
  onTaskAction,
  onBulkAction,
  onRequestDelete,
  onAddUrl,
  onOpenSettings,
  onPrioritize,
  onPickDirectory,
  onOpenFolder,
  onNavigate,
  onOpenAdd,
  captchaPending = [],
  autoExtractMultipartDefault = true,
  packageSubfolder = true,
  captchaAutoSolve = false,
  onCaptchaAutoSolveChange,
  onCaptchaSolve,
}: {
  rowSize?: "small" | "medium" | "large";
  defaultSavePath: string;
  showSpeeds?: boolean;
  downloads?: DownloadWithHistory[];
  sheetId?: string | null;
  setSheetId: React.Dispatch<React.SetStateAction<string | null>>;
  focusedId?: string | null;
  onFocusChange?: (id: string | null) => void;
  selectedIds?: string[];
  onSelectionChange?: (ids: string[]) => void;
  onOpenSettings?: (target?: Omit<SettingsTarget, "nonce">) => void;
  onPrioritize?: (id: string) => void;
  onPickDirectory?: () => Promise<string | null>;
  onOpenFolder?: (path: string) => void;
  onNavigate?: (page: Page) => void;
  onTaskAction?: (task: DownloadWithHistory, action: "pause" | "resume" | "stop" | "restart") => void;
  onBulkAction?: (action: "pause" | "resume" | "stop" | "restart", ids: string[]) => void;
  onRequestDelete?: (ids: string[]) => void;
  onAddUrl?: (
    url: string,
    destination?: string,
    selectedItemIds?: string[],
    duplicateStrategy?: "skip" | "overwrite" | "rename" | "prompt",
    displayName?: string,
    autoExtract?: boolean
  ) => void;
  onOpenAdd?: () => void;
  captchaPending?: CaptchaChallenge[];
  autoExtractMultipartDefault?: boolean;
  packageSubfolder?: boolean;
  captchaAutoSolve?: boolean;
  onCaptchaAutoSolveChange?: (enabled: boolean) => void;
  onCaptchaSolve?: (id: string, solution: Record<string, unknown>, generation?: number) => Promise<void>;
}) {
  const { t } = useTranslation();
  const [search, setSearch] = useState("");
  const [solvingChallenged, setSolvingChallenged] = useState(false);
  const [selectionAnchor, setSelectionAnchor] = useState<string | null>(null);
  const [collapsed, setCollapsed] = useState<Record<string, boolean>>({});
  // Package expansion lives here, not in the row. A package moves between the
  // status groups as its parts progress, which remounts the row and would
  // otherwise snap an open package shut every time a status changed.
  const [pkgCollapsed, setPkgCollapsed] = useState<Record<string, boolean>>({});
  const togglePkgCollapsed = (key: string) =>
    setPkgCollapsed((prev) => ({ ...prev, [key]: !(prev[key] ?? true) }));
  const [passwordRequest, setPasswordRequest] = useState<PasswordRequest | null>(null);
  const [archiveError, setArchiveError] = useState(false);
  const [previewing, setPreviewing] = useState<PreviewRequest | null>(null);
  const [packedTask, setPackedTask] = useState<DownloadWithHistory | null>(null);
  const [ctxMenu, setCtxMenu] = useState<{ x: number; y: number; d: DownloadWithHistory; packageTaskIds?: string[] } | null>(null);
  const [renameState, setRenameState] = useState<{ id: string; value: string } | null>(null);
  const [pauseGuard, setPauseGuard] = useState<PauseGuardRequest | null>(null);
  const [multiInspectorOpen, setMultiInspectorOpen] = useState(false);

  // Two-phase selection: `selectedIds` updates at 60fps during marquee drag while
  // `committedSelectedIds` only updates on drag end / discrete selection so
  // MultiSelectionInspector never thrashes Rust/store queries mid-drag.
  const [committedSelectedIds, setCommittedSelectedIds] = useState<string[]>(selectedIds);
  const isMarqueeDraggingRef = useRef(false);
  const marqueeRafRef = useRef<number | null>(null);
  const marqueeOriginRef = useRef<{ x: number; y: number } | null>(null);
  const marqueeSelectedRef = useRef<string[]>(selectedIds);
  const tableWrapRef = useRef<HTMLDivElement | null>(null);
  const [marqueeRect, setMarqueeRect] = useState<{ left: number; top: number; width: number; height: number } | null>(null);

  useEffect(() => {
    if (!isMarqueeDraggingRef.current) {
      setCommittedSelectedIds(selectedIds);
    }
    if (selectedIds.length < 2) {
      setMultiInspectorOpen(false);
    }
  }, [selectedIds]);

  const sheet = sheetId && committedSelectedIds.length < 2 ? downloads.find((x) => x.id === sheetId) ?? null : null;

  const latestRef = useRef({
    selectedIds,
    focusedId,
    selectionAnchor,
    visualTaskOrder: [] as string[],
    viewDownloads: downloads,
    defaultSavePath,
    onSelectionChange,
    onFocusChange,
    onTaskAction,
    onBulkAction,
    onRequestDelete,
  });

  const focusRow = useCallback((id: string, detail = 1) => {
    const cur = latestRef.current;
    setSelectionAnchor(id);
    if (cur.selectedIds.length > 0) {
      cur.onSelectionChange?.([]);
      cur.onFocusChange?.(id);
      setSheetId(null);
      return;
    }
    if (cur.focusedId === id && detail === 1) setSheetId(id);
    else {
      cur.onFocusChange?.(id);
      setSheetId(null);
    }
  }, [setSheetId]);
  const openSheet = useCallback((id: string) => {
    setSelectionAnchor(id);
    latestRef.current.onFocusChange?.(id);
    setSheetId(id);
  }, [setSheetId]);
  const handleOpenFile = useCallback((task: DownloadWithHistory) => {
    setSheetId(null);
    void openDownloadedFile(task, latestRef.current.defaultSavePath);
  }, [setSheetId]);
  // Resizing, reordering, hiding and auto-fitting all live in the shared
  // column system; the header, rows and package parts share one template.
  const columns = useColumnLayout(DOWNLOAD_COLUMNS_KEY, DOWNLOAD_COLUMNS);
  const [sortKey, setSortKey] = useState<"name" | "size" | "speed" | null>(null);
  const [sortDir, setSortDir] = useState<"asc" | "desc">("asc");
  // Dual-order live sorting: when sorting by live `speed` and the pointer is over
  // the list, freeze the display order so rows never jump under the cursor.
  const [pinnedSpeedOrder, setPinnedSpeedOrder] = useState<string[] | null>(null);
  const [listHovered, setListHovered] = useState(false);
  const toggleSort = (k: "name" | "size" | "speed") => {
    setPinnedSpeedOrder(null);
    if (sortKey === k) setSortDir((d) => (d === "asc" ? "desc" : "asc"));
    else {
      setSortKey(k);
      setSortDir(k === "speed" ? "desc" : "asc");
    }
  };

  const viewDownloads = useMemo(() => {
    if (selectedIds.length === 0 && downloads.every((d) => !d.selected)) {
      return downloads;
    }
    const selectedSet = new Set(selectedIds);
    if (downloads.every((d) => Boolean(d.selected) === selectedSet.has(d.id))) {
      return downloads;
    }
    return downloads.map((d) => ({ ...d, selected: selectedSet.has(d.id) }));
  }, [downloads, selectedIds]);
  const anySelected = selectedIds.length > 0;
  const selectedCount = selectedIds.length;

  const taskById = (id: string) => viewDownloads.find((d) => d.id === id);
  // A package menu acts on its parts; a menu on a selected row acts on the selection.
  const ctxIds = !ctxMenu ? []
    : ctxMenu.packageTaskIds?.length ? ctxMenu.packageTaskIds
    : selectedIds.length > 1 && selectedIds.includes(ctxMenu.d.id) ? selectedIds
    : [ctxMenu.d.id];
  const ctxTargets = ctxIds.flatMap((id) => taskById(id) ?? []);

  const ctxJobs = ctxMenu ? archiveTargets(ctxTargets, downloads) : [];
  const needsUserTasks = useMemo(
    () => viewDownloads.filter((d) => d.status === "needs_user" || d.rawState === "needs_user"),
    [viewDownloads]
  );
  // Engine truth only: real pending challenges, deduped so shared package
  // challenges are not counted once per sibling part.
  const pendingChallenges = useMemo(
    // A picture to click has its own dialog (ClickPictureDialog); a solver cannot answer it.
    () => collectPendingChallenges(captchaPending, viewDownloads).filter((c) => c.captcha_type !== "positional_click"),
    [captchaPending, viewDownloads]
  );
  const bannerChallenge = pendingChallenges[0] ?? null;
  const verificationCount = pendingChallenges.length;
  // Derive solving state from task challenge metadata (engine is source of truth)
  const solvingEngine = useMemo(() => {
    for (const task of needsUserTasks) {
      if (task.id !== bannerChallenge?.task_id) continue;
      const challenge = (task.user_challenge || {}) as Record<string, unknown>;
      if (challenge.solver_active) return (challenge.solver_engine as string) || "Automated Solver";
      if (challenge.solution_received) return "__solved__";
    }
    return null;
  }, [needsUserTasks, bannerChallenge?.task_id]);
  // The single CAPTCHA action: the button and the auto-solve checkbox both land
  // here, routed through the shell's onCaptchaSolve so engine state stays authoritative.
  const solveBannerChallenge = () => {
    if (bannerChallenge && !solvingEngine) void onCaptchaSolve?.(bannerChallenge.id, {});
  };
  // Guard every pause entry point against accidental loss on Accept-Ranges: none downloads.
  const guardedPauseTasks = useCallback((targets: DownloadWithHistory[]) => {
    const pausable = targets.filter(isPausablePart);
    if (pausable.length === 0) return;
    const atRisk = findNonResumableAtRisk(pausable);
    if (atRisk.length > 0) {
      const atRiskSet = new Set(atRisk.map((t) => t.id));
      setPauseGuard({
        allTasks: pausable,
        nonResumableTasks: atRisk,
        safeTasks: pausable.filter((t) => !atRiskSet.has(t.id)),
      });
      return;
    }
    const cur = latestRef.current;
    if (pausable.length === 1 && cur.onTaskAction) cur.onTaskAction(pausable[0], "pause");
    else cur.onBulkAction?.("pause", pausable.map((t) => t.id));
  }, []);

  const toggleDl = useCallback((id: string) => {
    const cur = latestRef.current;
    const task = cur.viewDownloads.find((d) => d.id === id);
    if (!task) return;
    if (task.status === "downloading") {
      guardedPauseTasks([task]);
      return;
    }
    const action =
      task.status === "paused"
        ? "resume"
        : task.status === "error" || task.status === "cancelled"
        ? "restart"
        : "resume";
    cur.onTaskAction?.(task, action);
  }, [guardedPauseTasks]);
  const promptDelete = useCallback((ids: string[]) => latestRef.current.onRequestDelete?.(ids), []);

  const removeDl = useCallback((id: string) => {
    latestRef.current.onRequestDelete?.([id]);
  }, []);
  const selectedTasks = () => selectedIds.flatMap((id) => taskById(id) ?? []);
  const committedTasks = useMemo(
    () => committedSelectedIds.flatMap((id) => viewDownloads.find((d) => d.id === id) ?? []),
    [committedSelectedIds, viewDownloads]
  );
  const bulkPause = () => guardedPauseTasks(selectedTasks());
  const selectedFailedCount = selectedTasks().filter(isFailedPart).length;
  const bulkRetryFailed = () => onBulkAction?.("restart", selectedTasks().filter(isFailedPart).map((t) => t.id));
  const bulkResume = () => onBulkAction?.("resume", selectedIds);
  const bulkRemove = () => {
    promptDelete(selectedIds);
  };
  const clearSelect = () => {
    onSelectionChange?.([]);
    onFocusChange?.(null);
    setSelectionAnchor(null);
  };
  const toggleCollapse = (g: string) => setCollapsed((p) => ({ ...p, [g]: !p[g] }));

  const handleCtxAction = (action: DownloadMenuAction, id: string, targetIds: string[]) => {
    switch (action) {
      case "browser":
        if (ctxTargets[0]) void openDownloadPage(ctxTargets[0]);
        break;
      case "open-file": {
        const d = downloads.find((item) => item.id === id);
        if (d) handleOpenFile(d);
        break;
      }
      case "open-with": {
        const d = downloads.find((item) => item.id === id);
        if (d) void openDownloadedFileWith(d, defaultSavePath);
        break;
      }
      case "open":
        openSheet(id);
        break;
      case "copy": {
        const urls = targetIds
          .map((tid) => downloads.find((x) => x.id === tid)?.url)
          .filter(Boolean);
        if (urls.length > 0) copyText(urls.join("\n"), urls.length > 1 ? "addresses" : "address");
        break;
      }
      case "prioritize":
        targetIds.forEach((tid) => onPrioritize?.(tid));
        break;
      case "directory":
        onOpenSettings?.({ tab: "general", anchor: "Default save location" });
        break;
      case "folder": {
        const d = ctxTargets.find(item => item.extractedDirectory) ?? downloads.find((item) => item.id === id);
        if (!d) break;
        if (targetIds.length === 1 && d.status === "completed") {
          void revealDownloadedFile(d, defaultSavePath);
        } else {
          void openDownloadFolder(d, defaultSavePath);
        }
        break;
      }
      case "toggle":
        if (targetIds.length > 1) {
          const targets = targetIds.flatMap((tid) => taskById(tid) ?? []);
          if (targets.some(isRunningPart)) guardedPauseTasks(targets);
          else onBulkAction?.("resume", targetIds);
        } else {
          // Same rule as the menu's label, so "Pause" never resumes.
          const task = taskById(id);
          if (task && isRunningPart(task)) guardedPauseTasks([task]);
          else toggleDl(id);
        }
        break;
      case "retry": {
        // One download retries as asked; several only restart those that failed.
        const targets = targetIds.flatMap((tid) => taskById(tid) ?? []);
        const retry = targets.length > 1 ? targets.filter(isFailedPart) : targets;
        if (retry.length > 1 && onBulkAction) onBulkAction("restart", retry.map((t) => t.id));
        else retry.forEach((task) => onTaskAction?.(task, "restart"));
        break;
      }
      case "rename": {
        const d = downloads.find((x) => x.id === id);
        if (d) setRenameState({ id, value: d.name });
        break;
      }
      case "remove":
        promptDelete(targetIds);
        break;
      case "preview": {
        const parts = previewTasks(ctxTargets, downloads);
        if (parts) {
          const single = parts.length === 1 ? parts[0] : undefined;
          const isRemoteZip = Boolean(single && /\.zip$/i.test(single.name) && /^https?:\/\//i.test(single.url ?? "") && onPickDirectory);
          setPreviewing({
            name: parts[0].name,
            load: () => previewArchiveTasks(parts.map((d) => d.id)),
            ...(isRemoteZip && single
              ? {
                  extractSelected: async (paths: string[]) => {
                    const targetDir = await onPickDirectory?.();
                    if (!targetDir) return null;
                    return extractRemoteZipSelected(single.url!, targetDir, paths, single.id);
                  },
                }
              : {}),
          });
        }
        break;
      }
      case "inner-archives":
        setPackedTask(innerArchiveEntry(ctxTargets)?.task ?? null);
        break;
      case "archive-password":
      case "retry-extract":
      case "extract-elsewhere": {
        const retry = async () => {
          const directory = action === "extract-elsewhere" ? await onPickDirectory?.() : undefined;
          if (action === "extract-elsewhere" && !directory) return;
          const jobs = ctxJobs.filter(job => job.password);
          if (jobs.length) setPasswordRequest({ jobs, directory: directory || undefined });
          if (action !== "archive-password") {
            await Promise.all(ctxJobs.filter(job => !job.password)
              .map(job => retryArchiveJob(job.jobId, directory || undefined)));
          }
        };
        void retry().catch(() => setArchiveError(true));
        break;
      }
      default:
        break;
    }
  };

  /** Commit an in-progress rename to the engine. */
  const commitRename = async (id: string, newName: string) => {
    const trimmed = newName.trim();
    const task = downloads.find((x) => x.id === id);
    if (!trimmed || !task) { setRenameState(null); return; }
    try {
      await renameTask(id, trimmed, (task as { revision?: number }).revision ?? undefined);
    } catch {
      // Engine error shown in console; rename reverts visually on next snapshot
    } finally {
      setRenameState(null);
    }
  };

  const filtered = useMemo(() => {
    const q = search.trim().toLowerCase();
    if (!q) return viewDownloads;
    return viewDownloads.filter((d) => d.name.toLowerCase().includes(q));
  }, [viewDownloads, search]);

  const sortItemsLive = useCallback((items: DownloadWithHistory[]) => {
    if (!sortKey) return items;
    return [...items].sort((a, b) => {
      const av = sortKey === "name" ? a.name : sortKey === "size" ? a.size : a.speed;
      const bv = sortKey === "name" ? b.name : sortKey === "size" ? b.size : b.speed;
      const cmp =
        typeof av === "string" && typeof bv === "string"
          ? sortDir === "asc" ? nameCollator.compare(av, bv) : nameCollator.compare(bv, av)
          : sortDir === "asc" ? (av as number) - (bv as number) : (bv as number) - (av as number);
      if (cmp !== 0) return cmp;
      // Deterministic secondary tie-breaker so 0 B/s rows never jitter.
      return nameCollator.compare(a.name, b.name) || a.id.localeCompare(b.id);
    });
  }, [sortKey, sortDir]);

  const liveVisibleOrder = useMemo(() => sortItemsLive(filtered), [filtered, sortItemsLive]);
  const liveOrderIds = useMemo(() => liveVisibleOrder.map((d) => d.id), [liveVisibleOrder]);

  // Pin display order while hovering during a live speed sort; clear pin on mouse leave.
  useEffect(() => {
    if (sortKey !== "speed" || !listHovered) {
      if (pinnedSpeedOrder !== null) setPinnedSpeedOrder(null);
      return;
    }
    if (pinnedSpeedOrder === null && liveOrderIds.length > 0) {
      setPinnedSpeedOrder(liveOrderIds);
    }
  }, [sortKey, listHovered, pinnedSpeedOrder, liveOrderIds]);

  const sortItems = useCallback((items: DownloadWithHistory[]) => {
    const liveSorted = sortItemsLive(items);
    if (sortKey !== "speed" || !pinnedSpeedOrder) return liveSorted;
    const rank = new Map(pinnedSpeedOrder.map((id, idx) => [id, idx]));
    return [...liveSorted].sort((a, b) => {
      const ra = rank.get(a.id);
      const rb = rank.get(b.id);
      if (ra !== undefined && rb !== undefined) return ra - rb;
      if (ra !== undefined) return -1;
      if (rb !== undefined) return 1;
      return 0;
    });
  }, [sortItemsLive, sortKey, pinnedSpeedOrder]);

  const sortOrderDrifted = useMemo(() => {
    if (sortKey !== "speed" || !pinnedSpeedOrder) return false;
    const pinnedSet = new Set(pinnedSpeedOrder);
    const pinnedPresent = pinnedSpeedOrder.filter((id) => liveOrderIds.includes(id));
    const livePresent = liveOrderIds.filter((id) => pinnedSet.has(id));
    if (pinnedPresent.length !== livePresent.length) return false;
    return pinnedPresent.some((id, idx) => id !== livePresent[idx]);
  }, [sortKey, pinnedSpeedOrder, liveOrderIds]);

  const visibleOrder = useMemo(() => sortItems(filtered), [filtered, sortItems]);

  // Partition all filtered downloads into unified multi-part packages and standalone downloads
  const { multiPackagesMap, standaloneMap } = useMemo(() => {
    const { packages, standalone } = partitionMultiPartItems(filtered, sortItems, {
      groupRelatedFiles: packageSubfolder,
    });

    const pkgGroups: Record<string, typeof packages> = { transferring: [], waiting: [], completed: [], failed: [] };
    const stGroups: Record<string, typeof standalone> = { transferring: [], waiting: [], completed: [], failed: [] };

    for (const pkg of packages) {
      pkgGroups[packageBucket(pkg.items)].push(pkg);
    }

    for (const item of standalone) {
      stGroups[downloadBucket(item)].push(item);
    }

    return { multiPackagesMap: pkgGroups, standaloneMap: stGroups };
  }, [filtered, sortItems, packageSubfolder]);

  const groups = useMemo(() => {
    const groupDefs = [
      { key: "transferring", label: "Transferring", icon: ic.zap },
      { key: "waiting", label: "Waiting", icon: ic.pause },
      { key: "completed", label: "Completed", icon: ic.check },
      { key: "failed", label: "Failed", icon: ic.alertTriangle },
    ];

    return groupDefs.map((def) => {
      const pkgs = (multiPackagesMap[def.key] || []).map((pkg) => ({
        key: pkg.key,
        name: pkg.name,
        kind: pkg.kind,
        subtype: pkg.subtype,
        tasks: pkg.items,
      }));
      const standalone = sortItems(standaloneMap[def.key] || []);
      const totalCount = pkgs.reduce((sum, p) => sum + p.tasks.length, 0) + standalone.length;

      let speed = 0;
      if (def.key === "transferring") {
        for (const p of pkgs) {
          for (const t of p.tasks) {
            if (t.status === "downloading") speed += t.speed;
          }
        }
        for (const t of standalone) {
          if (t.status === "downloading") speed += t.speed;
        }
      }

      return {
        key: def.key,
        label: def.label,
        icon: def.icon,
        packages: pkgs,
        standaloneItems: standalone,
        totalCount,
        groupSpeed: speed,
      };
    }).filter((g) => g.totalCount > 0);
  }, [multiPackagesMap, standaloneMap, sortKey, sortDir]);

  const visualRows = useMemo(
    () => buildVisualRows(groups, collapsed, pkgCollapsed),
    [groups, collapsed, pkgCollapsed]
  );
  const visualTaskOrder = useMemo(
    () => buildVisualTaskOrder(groups, collapsed),
    [groups, collapsed]
  );

  latestRef.current = {
    selectedIds,
    focusedId,
    selectionAnchor,
    visualTaskOrder,
    viewDownloads,
    defaultSavePath,
    onSelectionChange,
    onFocusChange,
    onTaskAction,
    onBulkAction,
    onRequestDelete,
  };

  const selectRow = useCallback((event: React.MouseEvent, id: string) => {
    const cur = latestRef.current;
    if (event.shiftKey && cur.selectionAnchor) {
      cur.onSelectionChange?.(selectRange(cur.visualTaskOrder, cur.selectionAnchor, id));
    } else {
      cur.onSelectionChange?.(toggleSelection(cur.selectedIds, id));
    }
    setSelectionAnchor(id);
  }, []);

  const selectPackageRow = useCallback((event: React.MouseEvent, tasks: DownloadWithHistory[]) => {
    const cur = latestRef.current;
    setSheetId(null);
    const next = computePackageSelection({
      packageTaskIds: tasks.map((t) => t.id),
      selectedIds: cur.selectedIds,
      visualTaskOrder: cur.visualTaskOrder,
      anchorId: cur.selectionAnchor,
      ctrlOrMeta: event.ctrlKey || event.metaKey,
      shift: event.shiftKey,
    });
    cur.onSelectionChange?.(next.selectedIds);
    cur.onFocusChange?.(next.focusedId);
    setSelectionAnchor(next.anchorId);
  }, [setSheetId]);

  const handleRowTaskAction = useCallback(
    (task: DownloadWithHistory, action: "pause" | "resume" | "stop" | "restart") => {
      if (action === "pause") {
        guardedPauseTasks([task]);
        return;
      }
      latestRef.current.onTaskAction?.(task, action);
    },
    [guardedPauseTasks]
  );
  const handleRowBulkAction = useCallback(
    (action: "pause" | "resume" | "stop" | "restart", ids: string[]) => {
      if (action === "pause") {
        const targets = ids.flatMap((id) => latestRef.current.viewDownloads.find((d) => d.id === id) ?? []);
        guardedPauseTasks(targets);
        return;
      }
      latestRef.current.onBulkAction?.(action, ids);
    },
    [guardedPauseTasks]
  );

  // Two-phase marquee drag selection: updates `selectedIds` via rAF at 60fps
  // and commits `committedSelectedIds` only on pointerup.
  const handleMarqueePointerDown = useCallback((e: React.PointerEvent<HTMLDivElement>) => {
    if (e.button !== 0) return;
    const target = e.target as HTMLElement | null;
    if (target?.closest("button, input, a, [role='columnheader'], .dl-select-bar")) return;
    const wrap = tableWrapRef.current;
    if (!wrap) return;
    marqueeOriginRef.current = { x: e.clientX, y: e.clientY };

    const onMove = (ev: PointerEvent) => {
      const origin = marqueeOriginRef.current;
      if (!origin) return;
      const dx = ev.clientX - origin.x;
      const dy = ev.clientY - origin.y;
      if (!isMarqueeDraggingRef.current && Math.hypot(dx, dy) < 8) return;
      isMarqueeDraggingRef.current = true;

      if (marqueeRafRef.current !== null) cancelAnimationFrame(marqueeRafRef.current);
      marqueeRafRef.current = requestAnimationFrame(() => {
        const rect = wrap.getBoundingClientRect();
        const left = Math.min(origin.x, ev.clientX);
        const right = Math.max(origin.x, ev.clientX);
        const top = Math.min(origin.y, ev.clientY);
        const bottom = Math.max(origin.y, ev.clientY);
        setMarqueeRect({
          left: left - rect.left,
          top: top - rect.top,
          width: right - left,
          height: bottom - top,
        });
        const hitIds: string[] = [];
        wrap.querySelectorAll<HTMLElement>("[data-task-id]").forEach((el) => {
          const r = el.getBoundingClientRect();
          if (r.right >= left && r.left <= right && r.bottom >= top && r.top <= bottom) {
            const id = el.dataset.taskId;
            if (id) hitIds.push(id);
          }
        });
        marqueeSelectedRef.current = hitIds;
        latestRef.current.onSelectionChange?.(hitIds);
      });
    };

    const onUp = () => {
      window.removeEventListener("pointermove", onMove);
      window.removeEventListener("pointerup", onUp);
      if (marqueeRafRef.current !== null) {
        cancelAnimationFrame(marqueeRafRef.current);
        marqueeRafRef.current = null;
      }
      marqueeOriginRef.current = null;
      if (isMarqueeDraggingRef.current) {
        isMarqueeDraggingRef.current = false;
        setMarqueeRect(null);
        setCommittedSelectedIds(marqueeSelectedRef.current);
      }
    };

    window.addEventListener("pointermove", onMove);
    window.addEventListener("pointerup", onUp);
  }, []);
  const handleSelectAllPackage = useCallback((tasks: DownloadWithHistory[], select: boolean) => {
    const cur = latestRef.current;
    const pkgIds = tasks.map((t) => t.id);
    if (select) {
      cur.onSelectionChange?.(Array.from(new Set([...cur.selectedIds, ...pkgIds])));
    } else {
      cur.onSelectionChange?.(cur.selectedIds.filter((id) => !pkgIds.includes(id)));
    }
  }, []);
  const handleOpenPackageFolder = useCallback((tasks: DownloadWithHistory[]) => {
    const folder = tasks.find(item => item.extractedDirectory) ?? tasks[0];
    if (folder) void openDownloadFolder(folder, latestRef.current.defaultSavePath);
  }, []);



  return (
    <ArchivePrompt.Provider value={setPasswordRequest}>
    <InnerArchivesPrompt.Provider value={setPackedTask}>
      {previewing && <ArchivePreviewDialog request={previewing} close={() => setPreviewing(null)} />}
      {packedTask && <InnerArchivesDialog task={packedTask} close={() => setPackedTask(null)} />}
      {passwordRequest && <ArchivePasswordDialog request={passwordRequest} close={() => setPasswordRequest(null)} />}
      <NonResumablePauseGuard
        request={pauseGuard}
        onCancel={() => setPauseGuard(null)}
        onPauseSafeOnly={(safeIds) => {
          setPauseGuard(null);
          if (safeIds.length > 0) onBulkAction?.("pause", safeIds);
        }}
        onPauseAllAnyway={(allIds) => {
          setPauseGuard(null);
          if (allIds.length === 1 && onTaskAction) {
            const task = viewDownloads.find((d) => d.id === allIds[0]);
            if (task) onTaskAction(task, "pause");
          } else if (allIds.length > 0) {
            onBulkAction?.("pause", allIds);
          }
        }}
      />
      {archiveError && <button role="alert" className="dlg-button" onClick={() => setArchiveError(false)}>
        Could not restart extraction. Check the job status. Dismiss
      </button>}
      {ctxMenu && (
        <ActionMenu
          x={ctxMenu.x}
          y={ctxMenu.y}
          label={ctxTargets.length > 1 ? `Actions for ${ctxTargets.length} downloads` : `Actions for ${ctxMenu.d.name}`}
          onClose={() => setCtxMenu(null)}
          items={downloadMenu(
            ctxTargets,
            Boolean(ctxMenu.packageTaskIds && ctxMenu.packageTaskIds.length > 1),
            (action) => handleCtxAction(action, ctxMenu.d.id, ctxTargets.map((d) => d.id)),
            defaultSavePath,
            ctxJobs,
            downloads
          )}
        />
      )}
      <div className="flex flex-col h-full min-h-0">
        {/* ── Captcha / Turnstile Action Required Banner ───────── */}
        {bannerChallenge && (
          <div
            className="mx-3 mt-2 mb-1 p-3 rounded-lg flex items-center justify-between gap-3 shrink-0"
            style={{
              background: "rgba(245, 158, 11, 0.12)",
              border: "1px solid rgba(245, 158, 11, 0.3)",
              boxShadow: "0 2px 10px rgba(0,0,0,0.2)",
            }}
          >
            <div className="flex items-center gap-2.5 min-w-0">
              <div
                className="w-7 h-7 rounded-md flex items-center justify-center shrink-0"
                style={{ background: "rgba(245, 158, 11, 0.2)", color: "var(--warning)" }}
              >
                <Icon d={ic.shield} size={15} />
              </div>
              <div className="min-w-0">
                <div className="flex items-center gap-2">
                  <span style={{ fontSize: "11.5px", fontWeight: 700, color: "var(--warning)" }}>
                    {t("shellExt.verificationRequiredPending", { count: verificationCount })}
                  </span>
                  <span
                    className="px-1.5 py-0.2 rounded uppercase"
                    style={{
                      fontSize: "9px",
                      fontFamily: "var(--font-mono)",
                      background: "rgba(245, 158, 11, 0.22)",
                      color: "var(--text-primary)",
                    }}
                  >
                    {bannerChallenge.captcha_type || t("shellExt.verificationFallbackBadge")}
                  </span>
                </div>
                <p
                  style={{
                    fontSize: "10.5px",
                    color: "var(--ink-70)",
                    margin: 0,
                    overflow: "hidden",
                    textOverflow: "ellipsis",
                    whiteSpace: "nowrap",
                  }}
                  title={captchaTypeLabel(bannerChallenge.captcha_type)}
                >
                  {captchaBannerCopy(bannerChallenge.captcha_type)}
                </p>
                {solvingEngine === "__solved__" && (
                  <p
                    style={{
                      fontSize: "10.5px",
                      color: "var(--success)",
                      margin: 0,
                      fontWeight: 600,
                    }}
                  >
                    {t("shellExt.captchaSolvedResuming")}
                  </p>
                )}
                {solvingEngine && solvingEngine !== "__solved__" && (
                  <p
                    className="ui-pulse-slow"
                    style={{
                      fontSize: "10.5px",
                      color: "#60a5fa",
                      margin: 0,
                      fontWeight: 600,
                    }}
                  >
                    {t("shellExt.captchaSolvingWith", { engine: solvingEngine })}
                  </p>
                )}
              </div>
            </div>

            <div className="flex items-center gap-2 shrink-0">
              <button
                type="button"
                disabled={!!solvingEngine || !onCaptchaSolve}
                onClick={solveBannerChallenge}
                className="flex items-center gap-1.5 px-3 py-1.5 rounded text-xs font-semibold transition-colors"
                style={{
                  background: solvingEngine ? "rgba(37,99,235,0.4)" : "#2563eb",
                  color: solvingEngine ? "rgba(255,255,255,0.45)" : "#ffffff",
                  cursor: solvingEngine || !onCaptchaSolve ? "not-allowed" : "pointer",
                }}
                title={solvingEngine ? t("shellExt.captchaSolvingInProgressTitle") : t("shellExt.captchaTriggerSolverTitle")}
              >
                <Icon d={ic.shield} size={12} />
                <span>{solvingEngine ? t("shellExt.captchaSolvingButton") : t("shellExt.captchaSolveButton")}</span>
              </button>
              {onCaptchaAutoSolveChange && (
                <label
                  className="flex items-center gap-1.5 px-2 py-1.5 rounded text-[10.5px] font-medium cursor-pointer select-none"
                  style={{ color: captchaAutoSolve ? "var(--warning)" : "var(--ink-70)" }}
                  title={t("shellExt.captchaAutoSolveTitle")}
                >
                  <input
                    type="checkbox"
                    checked={captchaAutoSolve}
                    onChange={(e) => {
                      const enabled = e.target.checked;
                      onCaptchaAutoSolveChange(enabled);
                      // Ticking the box shouldn't leave this challenge waiting for a click.
                      if (enabled) solveBannerChallenge();
                    }}
                    style={{ accentColor: "var(--warning)", width: 12, height: 12 }}
                  />
                  <span>{t("shellExt.captchaAutoSolveLabel")}</span>
                </label>
              )}
              <button
                type="button"
                onClick={() => onNavigate?.("captchas")}
                className="flex items-center gap-1.5 px-3 py-1.5 rounded text-xs font-semibold transition-colors"
                style={{ background: "var(--surface-10)", color: "var(--ink-85)" }}
                onMouseEnter={(e) => (e.currentTarget.style.background = "var(--surface-20)")}
                onMouseLeave={(e) => (e.currentTarget.style.background = "var(--surface-10)")}
              >
                <span>{t("shellExt.viewCaptchasCount", { count: verificationCount })}</span>
              </button>
            </div>
          </div>
        )}

        {/* ── List: header pinned inside the one scroll container ── */}
        <div
          ref={tableWrapRef}
          className="dl-table-wrap relative"
          onPointerDown={handleMarqueePointerDown}
          onMouseEnter={() => setListHovered(true)}
          onMouseLeave={() => setListHovered(false)}
        >
        {marqueeRect && (
          <div
            className="pointer-events-none absolute z-30 rounded-sm"
            style={{
              left: marqueeRect.left,
              top: marqueeRect.top,
              width: marqueeRect.width,
              height: marqueeRect.height,
              background: "rgba(59,130,246,0.14)",
              border: "1px solid rgba(96,165,250,0.65)",
            }}
          />
        )}
        {sortOrderDrifted && (
          <button
            type="button"
            onClick={() => setPinnedSpeedOrder(liveOrderIds)}
            className="absolute right-4 top-10 z-20 flex items-center gap-1.5 px-2.5 py-1 rounded-full text-[10px] font-semibold shadow-md cursor-pointer"
            style={{
              background: "rgba(59,130,246,0.22)",
              color: "var(--accent-light)",
              border: "1px solid rgba(59,130,246,0.4)",
              backdropFilter: "blur(6px)",
            }}
            title="Live speed order pinned while hovering — click to re-sort now"
          >
            <Icon d={ic.refreshCw} size={9} />
            Order paused · Re-sort
          </button>
        )}
        <DownloadsFind value={search} onChange={setSearch} />
        <TableScroll
          layout={columns}
          className="px-3 pb-2"
          role="grid"
          tabIndex={0}
          aria-label={t("shellExt.downloadsAria")}
          aria-multiselectable="true"
          style={{ paddingBottom: anySelected ? "58px" : "8px" }}
          header={
            <ColumnHeader
              layout={columns}
              sortKey={sortKey}
              sortDir={sortDir}
              onSort={(key) => toggleSort(key as "name" | "size" | "speed")}
              dataTour="downloads-header"
            />
          }
          onKeyDown={(e) => {
            if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "a") {
              e.preventDefault();
              onSelectionChange?.(visibleOrder.map((item) => item.id));
              return;
            }
            if (e.key === "Escape") {
              if (sheetId || selectedIds.length > 0 || focusedId) {
                e.preventDefault();
                setSheetId(null);
                clearSelect();
              }
              return;
            }
            if (visualRows.length === 0) return;
            const currentIdx = findActiveRowIndex(visualRows, focusedId, selectedIds);

            if (e.key === "ArrowDown" || e.key === "ArrowUp") {
              e.preventDefault();
              const delta = e.key === "ArrowDown" ? 1 : -1;
              const nextIdx =
                currentIdx < 0
                  ? delta > 0 ? 0 : visualRows.length - 1
                  : Math.max(0, Math.min(visualRows.length - 1, currentIdx + delta));
              const nextRow = visualRows[nextIdx];
              setSheetId(null);
              if (nextRow.kind === "package") {
                const firstId = nextRow.taskIds[0] ?? null;
                onSelectionChange?.(nextRow.taskIds);
                onFocusChange?.(firstId);
                setSelectionAnchor(firstId);
              } else {
                onSelectionChange?.([]);
                onFocusChange?.(nextRow.id);
                setSelectionAnchor(nextRow.id);
              }
              return;
            }

            if (currentIdx < 0) return;
            const activeRow = visualRows[currentIdx];

            if (e.key === "ArrowRight" && activeRow.kind === "package") {
              e.preventDefault();
              if (activeRow.collapsed) {
                togglePkgCollapsed(activeRow.key);
              } else if (activeRow.taskIds[0]) {
                onSelectionChange?.([]);
                onFocusChange?.(activeRow.taskIds[0]);
                setSelectionAnchor(activeRow.taskIds[0]);
              }
              return;
            }

            if (e.key === "ArrowLeft") {
              if (activeRow.kind === "package" && !activeRow.collapsed) {
                e.preventDefault();
                togglePkgCollapsed(activeRow.key);
              } else if (activeRow.kind === "task" && activeRow.packageKey) {
                e.preventDefault();
                const parent = visualRows.find((r) => r.kind === "package" && r.key === activeRow.packageKey);
                if (parent && parent.kind === "package") {
                  onSelectionChange?.(parent.taskIds);
                  onFocusChange?.(parent.taskIds[0] ?? null);
                  setSelectionAnchor(parent.taskIds[0] ?? null);
                }
              }
              return;
            }

            if (e.key === "Enter") {
              e.preventDefault();
              if (activeRow.kind === "package") {
                togglePkgCollapsed(activeRow.key);
              } else if (activeRow.task.status === "completed") {
                handleOpenFile(activeRow.task);
              } else {
                openSheet(activeRow.id);
              }
            }
          }}
          onClick={() => {
            setSheetId(null);
            clearSelect();
          }}
        >
          {filtered.length === 0 && (
            <div
              className="flex flex-col items-center justify-center gap-3"
              style={{ color: "var(--ink-30)", minHeight: "160px", height: "100%" }}
            >
              <Icon d={downloads.length > 0 ? ic.search : ic.download} size={32} />
              <p style={{ fontSize: "12px", fontWeight: 500 }}>
                {downloads.length > 0 ? t("shellExt.noDownloadsMatchFilter") : t("shellExt.noDownloadsYet")}
              </p>
              {downloads.length === 0 && (
                <button
                  type="button"
                  onClick={() => onOpenAdd?.()}
                  className="btn-accent px-4 py-1.5 rounded-md mt-1"
                  style={{ fontSize: "11px", fontWeight: 600 }}
                >
                  {t("shellExt.toolbarAddUrl")}
                </button>
              )}
            </div>
          )}

          {groups.map((g) => {
            const isCollapsed = collapsed[g.key] ?? false;

            return (
              <div key={g.key} className="mb-2" role="rowgroup" aria-label={g.label}>
                <GroupHeader
                  icon={g.icon}
                  label={g.label}
                  count={g.totalCount}
                  speed={showSpeeds ? g.groupSpeed : 0}
                  collapsed={isCollapsed}
                  onToggle={() => toggleCollapse(g.key)}
                />
                {!isCollapsed && (
                  <div className="space-y-0.5 mt-0.5">
                    {/* Multi-part packages */}
                    {g.packages.map((pkg) => (
                      <DownloadPackageRow
                        key={pkg.key}
                        packageName={pkg.name}
                        packageKind={pkg.kind}
                        collectionSubtype={pkg.subtype}
                        tasks={pkg.tasks}
                        collapsed={pkgCollapsed[pkg.key] ?? true}
                        onToggleCollapsed={() => togglePkgCollapsed(pkg.key)}

                        selectedIds={selectedIds}
                        focusedId={focusedId}
                        onSelectRow={(e, id) => selectRow(e, id)}
                        onSelectPackage={(e, tasks) => selectPackageRow(e, tasks)}
                        onFocusRow={(id, detail) => focusRow(id, detail)}
                        onOpenSheet={(id) => openSheet(id)}
                        onOpenFile={(task) => handleOpenFile(task)}
                        onOpenPackageFolder={handleOpenPackageFolder}
                        onTaskAction={handleRowTaskAction}
                        onBulkAction={handleRowBulkAction}
                        onRemoveTask={removeDl}
                        onRemovePackage={(tasks) => promptDelete(tasks.map((t) => t.id))}
                        onSelectAllPackage={handleSelectAllPackage}
                        onContextMenu={(e, task, pkgIds) => {
                          e.preventDefault();
                          e.stopPropagation();
                          setCtxMenu({ x: e.clientX, y: e.clientY, d: task, packageTaskIds: pkgIds });
                        }}
                        showSpeeds={showSpeeds}
                        columns={columns}
                      />
                    ))}

                    {/* Standalone rows */}
                    {g.standaloneItems.map((d) => (
                      <DownloadRow
                        key={d.id}
                        d={d}
                        size={rowSize}
                        columns={columns}
                        showSpeeds={showSpeeds}
                        focused={focusedId === d.id}
                        rename={
                          renameState?.id === d.id
                            ? {
                                value: renameState.value,
                                onChange: (value) => setRenameState({ id: d.id, value }),
                                onCommit: () => void commitRename(d.id, renameState.value),
                                onCancel: () => setRenameState(null),
                              }
                            : null
                        }
                        onClick={(e) => {
                          e.stopPropagation();
                          e.ctrlKey || e.metaKey || e.shiftKey ? selectRow(e, d.id) : focusRow(d.id, e.detail);
                        }}
                        onDoubleClick={(e) => {
                          e.stopPropagation();
                          if (d.status === "completed") handleOpenFile(d);
                          else openSheet(d.id);
                        }}
                        onContextMenu={(e) => {
                          e.preventDefault();
                          e.stopPropagation();
                          setCtxMenu({ x: e.clientX, y: e.clientY, d });
                        }}
                        onSelect={(e) => selectRow(e, d.id)}
                        onToggle={() => toggleDl(d.id)}
                        onRestart={() => handleRowTaskAction(d, "restart")}
                        onOpenFile={() => handleOpenFile(d)}
                        onRevealFolder={() => void revealDownloadedFile(d, latestRef.current.defaultSavePath)}
                        onRemove={() => removeDl(d.id)}
                      />
                    ))}
                  </div>
                )}
              </div>
            );
          })}
        </TableScroll>

        {/* ── Batch action bar (inside table wrap so it floats above DownloadsStatusBar) ── */}
        {anySelected && (
          <div className="dl-select-bar">
            <span
              style={{
                fontSize: "10.5px",
                fontWeight: 600,
                color: "var(--ink-70)",
                fontVariantNumeric: "tabular-nums",
                marginRight: "2px",
              }}
            >
              {t("shellExt.selectedCount", { count: selectedCount })}
            </span>
            <div style={{ width: "1px", height: "14px", background: "var(--surface-10)", margin: "0 4px" }} />
            {[
              {
                label: t("shellExt.toolbarPause"),
                icon: ic.pause,
                onClick: bulkPause,
                color: "var(--ink-60)",
                bg: "var(--surface-08)",
              },
              {
                label: t("shellExt.toolbarResume"),
                icon: ic.play,
                onClick: bulkResume,
                color: "var(--ink-60)",
                bg: "var(--surface-08)",
              },
              ...(selectedFailedCount > 0 ? [{
                label: t("shellExt.retryFailedCount", { count: selectedFailedCount }),
                icon: ic.refreshCw,
                onClick: bulkRetryFailed,
                color: "var(--ink-60)",
                bg: "var(--surface-08)",
              }] : []),
              ...(selectedCount > 1 ? [{
                label: "Inspect",
                icon: ic.layers,
                onClick: () => {
                  setSheetId(null);
                  setMultiInspectorOpen((v) => !v);
                },
                color: multiInspectorOpen ? "var(--accent-light)" : "var(--ink-60)",
                bg: multiInspectorOpen ? "rgba(59,130,246,0.18)" : "var(--surface-08)",
              }] : []),
            ].map((b) => (
              <button
                key={b.label}
                onClick={b.onClick}
                className="flex items-center gap-1.5 px-2.5 py-1.5 rounded transition-colors"
                style={{ fontSize: "10.5px", color: b.color, background: b.bg }}
                onMouseEnter={(e) => (e.currentTarget.style.background = "var(--surface-12)")}
                onMouseLeave={(e) => (e.currentTarget.style.background = b.bg)}
              >
                <Icon d={b.icon} size={10} />
                {b.label}
              </button>
            ))}
            <button
              onClick={bulkRemove}
              className="flex items-center gap-1.5 px-2.5 py-1.5 rounded transition-colors"
              style={{ fontSize: "10.5px", color: "var(--danger)", background: "rgba(239,68,68,0.1)" }}
              onMouseEnter={(e) => (e.currentTarget.style.background = "rgba(239,68,68,0.22)")}
              onMouseLeave={(e) => (e.currentTarget.style.background = "rgba(239,68,68,0.1)")}
            >
              <Icon d={ic.trash} size={10} />
              {t("shellExt.remove")}
            </button>
            <button
              onClick={clearSelect}
              style={{ color: "var(--ink-25)", marginLeft: "4px", fontSize: "14px", lineHeight: 1 }}
            >
              ×
            </button>
          </div>
        )}
        </div>
        <DownloadsStatusBar downloads={downloads} selectedCount={selectedIds.length} />

        {/* ── Detail sheet (single item) or Aggregate Inspector (multi-selection) ── */}
        {committedSelectedIds.length > 1 && multiInspectorOpen ? (
          <MultiSelectionInspector
            committedIds={committedSelectedIds}
            tasks={committedTasks}
            open={multiInspectorOpen}
            onClose={() => setMultiInspectorOpen(false)}
            onPause={bulkPause}
            onResume={bulkResume}
            onRetryFailed={bulkRetryFailed}
            onRemove={bulkRemove}
          />
        ) : (
          <DownloadSheet
            d={sheet}
            defaultSavePath={defaultSavePath}
            onClose={() => setSheetId(null)}
            onOpenFolder={onOpenFolder}
            onOpenSettings={onOpenSettings}
            onNavigate={onNavigate}
          />
        )}
      </div>
    </InnerArchivesPrompt.Provider>
    </ArchivePrompt.Provider>
  );
}
