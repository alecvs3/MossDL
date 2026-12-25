// Explore: one place for everything that finds downloads — pages you explore,
// links you paste, and what the browser extension captures — shown as one
// sortable tree. Replaces the separate Grabber and Capture pages.
import React, { useCallback, useDeferredValue, useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import type { CaptureBatch, CaptureCandidate, CaptureImportResult, ExploreAuthPayload, LinkGrabberEntry, LinkProbeOutcome, MediaPlan, Task } from "../../../api";
import { ExploreVerification } from "./ExploreVerification";
import { PageWindowDialog } from "./PageWindowDialog";
import { pageResult, pageToShow, type PageToShow } from "./pageToShow";
import { ExploreAuthPopover } from "./ExploreAuthPopover";
import MediaCaptureOverlay, { isEligibleMediaCandidate } from "../../../components/MediaCaptureOverlay";
import { extractLinks, openPath, previewArchiveLinks, probeExploreLinks } from "../../../api";
import { loadRecentUrls, rememberUrl } from "./recentUrls";
import type { DownloadWithHistory } from "../../types";
import { formatBytes } from "../../../lib/format";
import { emitLog } from "../../../lib/telemetry";
import { Icon, ic, detectProvider } from "../../icons";
import { getCachedCamoufoxStatus, preloadCamoufoxStatus, setCachedCamoufoxStatus, useCamoufoxInstall } from "../../ui/useClearcoteInstall";
import { ColumnHeader, TableScroll, useColumnLayout } from "../../ui/ColumnHeader";
import { EXPLORE_COLUMNS, EXPLORE_COLUMNS_KEY } from "../../ui/downloadColumns";
import { ActionMenu, type MenuEntry } from "../../ui/ActionMenu";
import { toast, toastUndo } from "../../ui/Toasts";
import { copyText } from "../../ui/copyText";
import { buildTree, siteOf, walk, type ExploreNode } from "./exploreModel";
import {
  applySearch, bestTargetsUnder, buildRowOffsets, checkState, clearSearchOpen, computeRowWindow, facetCounts, filesUnder, filtering, followablesUnder, hiddenBest, initialView, isDownloadable, isFollowableTarget, isOpen, openKey, selectedFiles, selectedFollowables, setChecked, summarize, searchCounts, visibleRows,
  type CheckState, type SortKey, type ViewState,
} from "./exploreView";
import { exploreMenu, type MenuActions } from "./exploreMenus";
import { exploreArchive, exploreArchiveName } from "./explorePreview";
import { ArchivePreviewDialog, type PreviewRequest } from "../../components/ArchivePreviewDialog";
import { clearedIds, liveFacets, viewForAddress, withoutCleared } from "./exploreClear";
import { useExploreData } from "./useExploreData";
import { useFileDetails } from "./useFileDetails";
import { refusingWhy } from "./exploreRefusing";
import { useRefusingHosts } from "./useRefusingHosts";
import { ExploreRow } from "./ExploreRow";
import { reasonText } from "./exploreAsks";
import { ExploreFilters } from "./ExploreFilters";
import { ExploreSearchBar } from "./ExploreSearchBar";
import { useExploreKeys } from "./useExploreKeys";
import { isFileName } from "../../../lib/fileKinds";
import { MAX_REQUEST, useExploreRequest } from "./useExploreRequest";
import { useFreshRows } from "./useFreshRows";
import { useExploreDownload, type DownloadDeps } from "./useExploreDownload";
import "./explore.css";

export interface ExplorePageProps extends DownloadDeps {
  isActive?: boolean;
  downloads: DownloadWithHistory[];
  captureBatches: CaptureBatch[];
  linkEntries: LinkGrabberEntry[];
  initialUrl?: string | null;
  initialUrlNonce?: number;
  onDismissCaptureBatch?: (batchId: string) => void;
  onLinkAdd?: (text: string) => Promise<void>;
  onLinkBulkDelete?: (ids: string[]) => Promise<void>;
  onMediaPlan?: (url: string) => Promise<MediaPlan>;
  onMediaImport?: (candidate: CaptureCandidate, url: string) => Promise<CaptureImportResult | Task>;
}

/** A direct file or file-host link rather than a web page: excludes .html/.php/.aspx/versioned slugs. */
const looksLikeFile = (url: string) => {
  let path = "";
  try { path = new URL(url).pathname; } catch { return false; }
  return isFileName(path) || detectProvider(url) !== "direct";
};

const EMPTY_SET = new Set<string>();
const VIRTUALIZE_THRESHOLD = 60;
const VIRTUALIZE_OVERSCAN = 12;

export function ExplorePage(props: ExplorePageProps) {
  const { t } = useTranslation();
  const { downloads, captureBatches, linkEntries, defaultSavePath } = props;
  const data = useExploreData();
  const { details: fileDetails, lookUp } = useFileDetails();
  const columns = useColumnLayout(EXPLORE_COLUMNS_KEY, EXPLORE_COLUMNS);
  const [baseView, setView] = useState<ViewState>(initialView);
  const [selectedIds, setSelectedIds] = useState<Set<string>>(new Set());
  const [focusedId, setFocusedId] = useState<string | null>(null);
  const [anchorId, setAnchorId] = useState<string | null>(null);
  const [url, setUrl] = useState(props.initialUrl ?? "");
  const wanted = useExploreRequest(props.isActive ?? true);
  const [useBrowser, setUseBrowser] = useState(false);
  const [auth, setAuth] = useState<ExploreAuthPayload>({ username: "", password: "", cookies: "", save_for_domain: false, use_saved: true });
  const [camoufoxInstalled, setCamoufoxInstalled] = useState<boolean>(() => Boolean(getCachedCamoufoxStatus()?.installed));
  const retryUrlRef = useRef<string | null>(null);
  const [showFilters, setShowFilters] = useState(true);
  const [probeMap, setProbeMap] = useState<Record<string, LinkProbeOutcome>>({});
  const [probingLinks, setProbingLinks] = useState(false);
  const [previewing, setPreviewing] = useState<PreviewRequest | null>(null);
  const [mediaFor, setMediaFor] = useState<CaptureCandidate | null>(null);
  const [shownPage, setShownPage] = useState<PageToShow | null>(null);
  const [menu, setMenu] = useState<{ x: number; y: number; items: MenuEntry[]; label: string } | null>(null);
  const urlRef = useRef<HTMLInputElement | null>(null);
  const queryRef = useRef<HTMLInputElement | null>(null);

  const fullTree = useMemo(() => buildTree({
    crawls: data.crawls, progress: data.progress, resolutions: data.resolutions, resolveErrors: data.resolveErrors, resolving: data.resolving,
    terminalNodes: data.terminalNodes, fileDetails, batches: captureBatches, entries: linkEntries,
  }), [data.crawls, data.progress, data.resolutions, data.resolveErrors, data.resolving, data.terminalNodes, fileDetails, captureBatches, linkEntries]);
  useEffect(() => lookUp(fullTree, data.crawls), [lookUp, fullTree, data.crawls]);
  const { size, groupBy, showLow, sort, open, removed } = baseView;
  // Everything below works on what is not cleared; only exploring a page again looks behind it.
  const tree = useMemo(() => withoutCleared(fullTree, removed), [fullTree, removed]);
  const counts = useMemo(() => facetCounts(tree, { removed, showLow, groupBy }), [tree, removed, showLow, groupBy]);
  const { kind, hosts } = useMemo(() => liveFacets({ kind: baseView.kind, hosts: baseView.hosts }, counts), [baseView.kind, baseView.hosts, counts]);
  const fresh = useFreshRows(tree);
  const refusing = useRefusingHosts(tree, downloads, props.isActive ?? true);
  // "In Downloads" is the engine's task list, not a flag we keep ourselves.
  const queuedByUrl = useMemo(() => {
    const map = new Map<string, typeof downloads>();
    for (const d of downloads) {
      const list = map.get(d.url);
      if (list) list.push(d);
      else map.set(d.url, [d]);
    }
    return map;
  }, [downloads]);
  const importedCaptures = useMemo(() => new Set(captureBatches.flatMap((b) => (b.state === "imported" ? [b.batch_id] : []))), [captureBatches]);
  const queued = useCallback((n: ExploreNode) => {
    if (n.origin.kind === "capture" && importedCaptures.has(n.origin.batchId)) return true;
    if (!n.url) return false;
    const matches = queuedByUrl.get(n.url);
    if (!matches?.length) return false;
    const itemId = n.origin.kind === "matrix" ? n.origin.element.item_id : null;
    if (itemId) {
      return matches.some((d) => !d.selectedItemIds?.length || d.selectedItemIds.includes(itemId));
    }
    return true;
  }, [queuedByUrl, importedCaptures]);
  // The box shows each key at once; the tree is searched when React has time.
  const query = useDeferredValue(baseView.query);
  const unsearched = useMemo<ViewState>(
    () => ({ kind, hosts, size, groupBy, showLow, sort, open, removed, query: "" }),
    [kind, hosts, size, groupBy, showLow, sort, open, removed],
  );
  const queryLower = query.toLowerCase();
  const needsSelectedProbe = queryLower.includes("is:selected");
  const needsQueuedProbe = queryLower.includes("is:queued");
  const needsFreshProbe = queryLower.includes("is:new");
  const probeSelected = needsSelectedProbe ? selectedIds : EMPTY_SET;
  const probeQueued = needsQueuedProbe ? queued : undefined;
  const probeFreshCount = needsFreshProbe ? fresh.count : 0;
  const view = useMemo(() => applySearch(tree, {
    ...unsearched,
    query,
    probe: {
      queued: probeQueued,
      fresh: probeFreshCount ? (n) => fresh.isNew(n.id) : undefined,
      selected: probeSelected.size ? (n) => (isDownloadable(n) || isFollowableTarget(n)) && probeSelected.has(n.id) : undefined,
    },
    // `fresh` is new on every render; its count is what changes the answer.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }), [tree, unsearched, query, probeQueued, probeSelected, probeFreshCount]);
  const rows = useMemo(() => visibleRows(tree, view), [tree, view]);
  const selection = useMemo(() => selectedFiles(tree, selectedIds, view), [tree, selectedIds, view]);
  const followSelection = useMemo(() => selectedFollowables(tree, selectedIds, view), [tree, selectedIds, view]);
  const combinedSelection = useMemo(() => [...selection, ...followSelection], [selection, followSelection]);
  const byId = useMemo(() => { const m = new Map<string, ExploreNode>(); walk(tree, (n) => m.set(n.id, n)); rows.forEach((r) => m.set(r.node.id, r.node)); return m; }, [tree, rows]);
  const rowOffsets = useMemo(() => (rows.length > VIRTUALIZE_THRESHOLD ? buildRowOffsets(rows) : null), [rows]);
  const [scrollState, setScrollState] = useState({ scrollTop: 0, viewportHeight: 720 });
  const rowWindow = useMemo(
    () => (rowOffsets ? computeRowWindow(rowOffsets, scrollState.scrollTop, scrollState.viewportHeight, VIRTUALIZE_OVERSCAN) : null),
    [rowOffsets, scrollState.scrollTop, scrollState.viewportHeight],
  );
  const renderedRows = useMemo(
    () => (rowWindow ? rows.slice(rowWindow.start, rowWindow.end) : rows),
    [rows, rowWindow],
  );
  const scrollStateRef = useRef(scrollState);
  scrollStateRef.current = scrollState;
  const rowOffsetsRef = useRef(rowOffsets);
  rowOffsetsRef.current = rowOffsets;
  const rowWindowRef = useRef(rowWindow);
  rowWindowRef.current = rowWindow;

  const handleTableScroll = useCallback((e: React.UIEvent<HTMLDivElement>) => {
    const offsets = rowOffsetsRef.current;
    if (!offsets) return;
    const el = e.currentTarget;
    const nextTop = el.scrollTop;
    const nextHeight = el.clientHeight || scrollStateRef.current.viewportHeight;
    const nextWin = computeRowWindow(offsets, nextTop, nextHeight, VIRTUALIZE_OVERSCAN);
    const curWin = rowWindowRef.current;
    if (!curWin || curWin.start !== nextWin.start || curWin.end !== nextWin.end) {
      setScrollState({ scrollTop: nextTop, viewportHeight: nextHeight });
    }
  }, []);

  useEffect(() => {
    const measure = () => {
      const el = document.querySelector<HTMLElement>(".xp-table");
      if (!el || !el.clientHeight) return;
      setScrollState((prev) => (prev.viewportHeight === el.clientHeight ? prev : { ...prev, viewportHeight: el.clientHeight }));
    };
    measure();
    window.addEventListener("resize", measure);
    return () => window.removeEventListener("resize", measure);
  }, []);

  const scrollToRow = useCallback((id: string) => {
    const el = document.getElementById(`xr-${id}`);
    if (el) {
      el.scrollIntoView({ block: "nearest" });
      return;
    }
    const offsets = rowOffsetsRef.current;
    const table = document.querySelector<HTMLElement>(".xp-table");
    if (!offsets || !table) return;
    const idx = rows.findIndex((r) => r.node.id === id);
    if (idx < 0) return;
    const rowTop = offsets[idx];
    const rowBottom = offsets[idx + 1];
    const headerOffset = 34;
    if (rowTop < table.scrollTop) table.scrollTop = Math.max(0, rowTop - headerOffset);
    else if (rowBottom > table.scrollTop + table.clientHeight) table.scrollTop = Math.max(0, rowBottom - table.clientHeight + headerOffset);
  }, [rows]);

  useEffect(() => {
    void preloadCamoufoxStatus().then(
      (status) => setCamoufoxInstalled(status.installed),
      (error: unknown) => void emitLog("WARNING", "ui:explore", "Camoufox status unavailable", {}, error),
    );
  }, []);

  const { install: camoufoxInstall, start: startCamoufoxInstall } = useCamoufoxInstall((done) => {
    if (done.status?.installed) {
      setCachedCamoufoxStatus(done.status);
      setCamoufoxInstalled(true);
      toast(t("exploreExt.exploreCamoufoxInstalledToast"), { tone: "ok" });
      const retryUrl = retryUrlRef.current;
      retryUrlRef.current = null;
      if (retryUrl && data.banner?.verificationUrl === retryUrl) void data.retryVerification();
    }
  });

  const lastInitialUrlRef = useRef<string | null>(null);
  const lastInitialKeyRef = useRef<string | null>(null);
  // A URL handed over from the Add URL window explores immediately.
  // When a local tutorial demo URL is cleared back to null, remove its crawl so Explore stays clean.
  useEffect(() => {
    const requestKey = props.initialUrl ? `${props.initialUrl}#${props.initialUrlNonce ?? 0}` : "";
    if (props.initialUrl && requestKey !== lastInitialKeyRef.current) {
      lastInitialUrlRef.current = props.initialUrl;
      lastInitialKeyRef.current = requestKey;
      setUrl(props.initialUrl);
      exploreUrl(props.initialUrl);
    } else if (!props.initialUrl && lastInitialUrlRef.current?.includes("127.0.0.1:") && lastInitialUrlRef.current.endsWith("/explore")) {
      const demoUrl = lastInitialUrlRef.current;
      lastInitialUrlRef.current = null;
      lastInitialKeyRef.current = null;
      setUrl((cur) => (cur === demoUrl ? "" : cur));
      for (const c of data.crawls) {
        if (c.url === demoUrl || (c.url.includes("127.0.0.1:") && c.url.endsWith("/explore"))) {
          data.removeCrawl(c.id);
        }
      }
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [props.initialUrl, props.initialUrlNonce]);

  /* ── actions (all engine work goes through props / useExploreData) ── */

  const copy = copyText;

  const toggleOpen = useCallback((n: ExploreNode, open?: boolean) =>
    setView((v) => ({ ...v, open: { ...v.open, [openKey(n, v)]: open ?? !isOpen(n, v) } })), []);
  const openAll = useCallback((n: ExploreNode, open: boolean) =>
    setView((v) => { const next = { ...v.open }; walk([n], (x) => { if (x.children.length) next[openKey(x, v)] = open; }); return { ...v, open: next }; }), []);

  // Drops rows for good: crawls from memory, captures dismissed, pasted links deleted.
  const discard = useCallback((nodes: ExploreNode[]) => {
    const entryIds: string[] = [];
    const collect = (list: ExploreNode[]) => {
      for (const n of list) {
        if (n.origin.kind === "crawl") data.removeCrawl(n.origin.crawlId);
        else if (n.batchIds) n.batchIds.forEach((id) => props.onDismissCaptureBatch?.(id));
        else if (n.origin.kind === "entry") entryIds.push(n.origin.entry.id);
        if (n.children.length) collect(n.children);
      }
    };
    collect(nodes);
    if (entryIds.length) void props.onLinkBulkDelete?.(entryIds);
  }, [data, props]);

  // Removal hides rows at once; the engine side (dismissing captures, deleting
  // pasted links, dropping crawls) is committed when the Undo window closes.
  const remove = useCallback((picked: ExploreNode[]) => {
    // A site header stands for all of its pages.
    const nodes = picked.flatMap((n) => (n.type === "site" ? n.children : [n]));
    const ids = new Set(clearedIds(nodes));
    const commit = () => discard(nodes);
    setView((v) => ({ ...v, removed: new Set([...v.removed, ...ids]) }));
    setSelectedIds((s) => setChecked(s, nodes, false, view));
    toastUndo(
      nodes.length === 1
        ? t("exploreExt.exploreRemovedItem", { label: nodes[0].label })
        : t("exploreExt.exploreRemovedRows", { count: nodes.length }),
      commit,
      () => setView((v) => ({ ...v, removed: new Set([...v.removed].filter((id) => !ids.has(id))) })),
    );
  }, [data, props, t, view]);

  const activeAuth = useMemo<ExploreAuthPayload | undefined>(() => {
    const has = Boolean(auth.username?.trim() || auth.password || auth.cookies?.trim() || auth.save_for_domain);
    return has ? auth : undefined;
  }, [auth]);

  const download = useExploreDownload(
    { ...props, getCrawlForId: (id) => data.crawls.find((c) => c.id === id) },
    (n) => data.follow(n, false, activeAuth, false),
  );

  const followMany = useCallback(async (nodes: ExploreNode[], headless = false) => {
    const queue = nodes.filter(isFollowableTarget);
    if (!queue.length) return;
    if (headless) {
      for (const item of queue) await data.follow(item, true, activeAuth);
      return;
    }
    const width = 3;
    for (let i = 0; i < queue.length; i += width) {
      await Promise.all(queue.slice(i, i + width).map((item) => data.follow(item, false, activeAuth)));
    }
  }, [activeAuth, data]);

  const showPage = (n: ExploreNode) => {
    const page = pageToShow(n, data.crawls);
    return page ? () => setShownPage(page) : undefined;
  };
  // The user pressed the site's own download button, so what it led to goes straight to Downloads.
  const acceptPage = (page: PageToShow, found: { url: string; page: string }) => {
    setShownPage(null);
    let archiveOpts: import("../../types").ArchiveDownloadOptions = { pageUrl: found.page, referrer: found.page };
    let displayName: string | undefined;
    if (page.nodeId) {
      data.acceptPageResult(page.nodeId, pageResult(found));
      const matched: ExploreNode[] = [];
      walk(tree, (n) => { if (n.id === page.nodeId) matched.push(n); });
      const node = matched[0];
      if (node && node.origin.kind === "matrix") {
        const el = node.origin.element;
        const crawlId = node.origin.crawlId;
        const crawl = data.crawls.find((c) => c.id === crawlId);
        const mirrors = (el.mirrors ?? []).flatMap((m) =>
          m.url && m.url !== found.url ? [{ url: m.url, ...(m.host ? { host: m.host } : {}) }] : []
        );
        archiveOpts = {
          ...archiveOpts,
          ...(crawl?.response?.password_hints?.length ? { passwordHints: crawl.response.password_hints } : {}),
          ...(mirrors.length ? { alternateUrls: mirrors } : {}),
          ...(node.release && !node.hostName ? { releaseName: node.release } : {}),
          ...(typeof node.size === "number" && node.size > 0 ? { size: node.size } : {}),
        };
        if (node.label && !node.linkText) displayName = node.label;
      }
    }
    data.dismissBanner();
    props.onAddUrl?.(found.url, undefined, undefined, undefined, displayName, undefined, undefined, archiveOpts);
    toast(t("exploreExt.pageAdded"), { tone: "ok", action: props.onShowDownloads ? { label: t("routesExt.show"), run: props.onShowDownloads } : undefined });
  };

  const actions: MenuActions = {
    showPage,
    download: (nodes, opts) => void download(nodes, opts),
    follow: (n, headless) => void data.follow(n, headless, activeAuth),
    followMany: (nodes, headless) => void followMany(nodes, headless),
    reexplore: (n, headless) => n.url && void data.explore(n.url, { headless, auth: activeAuth }),
    copy,
    openExternal: (target) => void openPath(target).catch((error: unknown) => toast(t("exploreExt.exploreCouldNotOpen", { error: String(error) }), { tone: "danger" })),
    setChecked: (nodes, on) => setSelectedIds((s) => setChecked(s, nodes, on, view)),
    selectWhere: (pred) => { const hits: ExploreNode[] = []; walk(tree, (x) => { if (isDownloadable(x) && pred(x)) hits.push(x); }); setSelectedIds((s) => setChecked(s, hits, true, view)); },
    filterKind: (kind) => setView((v) => ({ ...v, kind })),
    filterHost: (host) => setView((v) => ({ ...v, hosts: v.hosts.includes(host) ? v.hosts : [...v.hosts, host] })),
    toggleOpen, openAll, remove,
    media: (n) => { if (n.origin.kind === "capture") setMediaFor(n.origin.candidate); },
    preview: (parts) => setPreviewing({
      name: exploreArchiveName(parts[0]),
      load: () => previewArchiveLinks(parts.map((p) => {
        const id = p.origin.kind === "matrix" ? p.origin.crawlId : undefined;
        const crawl = id ? data.crawls.find((c) => c.id === id) : undefined;
        return { url: p.url!, referrer: crawl?.response?.url || crawl?.url };
      })),
      download: () => void download(parts, { includeLinks: true }),
    }),
  };
  const mediaEligible = (n: ExploreNode) =>
    Boolean(props.onMediaPlan && props.onMediaImport) && n.origin.kind === "capture" && isEligibleMediaCandidate(n.origin.candidate);

  const primary = (n: ExploreNode) => {
    if (isDownloadable(n)) {
      void download([n]);
    } else if (n.type === "site" || n.type === "source") {
      // "Download best match" downloads the starred package/mirror or best file
      // under this page rather than only toggling collapse.
      const targets = bestTargetsUnder(n, view);
      if (targets.length) void download(targets, { includeLinks: true });
      else toggleOpen(n);
    } else if (n.followable) {
      void data.follow(n, false, activeAuth);
    } else if (n.children.length) {
      toggleOpen(n);
    } else if (n.type !== "group") {
      data.showBanner(t("exploreExt.exploreTerminalNotice", {
        label: n.label,
        reason: n.terminalReason ? reasonText(n.terminalReason, t) : t("exploreExt.exploreNoFurtherLinks"),
      }));
    }
  };
  const showMenu = (n: ExploreNode, x: number, y: number) => {
    setFocusedId(n.id);
    setMenu({ x, y, label: t("exploreExt.exploreActionsFor", { label: n.label }), items: exploreMenu(n, {
      actions, open: isOpen(n, view), check: checkState(n, selectedIds, view),
      files: filesUnder(n, view), followables: followablesUnder(n, view),
      selection, followSelection, bestTargets: n.type === "source" || n.type === "site" ? bestTargetsUnder(n, view) : [],
      queued, mediaEligible, archive: (nodes) => exploreArchive(nodes, tree),
    }) });
  };

  const [recent, setRecent] = useState<string[]>(loadRecentUrls);
  // Exploring a new site clears the others from view (Undo brings them back).
  // Only the view changes: browser captures stay in the engine.
  const exploreUrl = (target: string) => {
    setRecent(rememberUrl(target));
    const others = tree.filter((r) => r.url !== target);
    const same = fullTree.filter((r) => r.url === target);
    const again = new Set([...same.map((r) => r.id), ...clearedIds(same)]);
    const hidden = new Set(clearedIds(others));
    // Type and host filters were picked from the cleared sites' rows, so they go too.
    const picked = { kind: baseView.kind, hosts: baseView.hosts, size: baseView.size, query: baseView.query };
    setView((v) => ({
      ...viewForAddress(v, tree, target), ...(others.length ? { kind: "all", hosts: [] } : {}),
      removed: new Set([...[...v.removed].filter((id) => !again.has(id)), ...hidden]),
    }));
    if (others.length) {
      // Only hide prior views (and drop ephemeral crawls after Undo expires); never delete
      // browser captures or LinkGrabber entries just because the user explored a new URL.
      const sites = new Set(others.map((r) => (r.url ? siteOf(r.url) : r.id))).size;
      const crawlOnlyNodes = others
        .flatMap((r) => (r.type === "site" ? r.children : [r]))
        .filter((n) => n.origin.kind === "crawl");
      toastUndo(
        t("exploreExt.exploreClearedSites", { count: sites }),
        () => { if (crawlOnlyNodes.length) discard(crawlOnlyNodes); },
        () => setView((v) => ({
          ...v, kind: v.kind === "all" ? picked.kind : v.kind, hosts: v.hosts.length ? v.hosts : picked.hosts,
          size: v.size === "any" ? picked.size : v.size, query: v.query || picked.query,
          removed: new Set([...v.removed].filter((id) => !hidden.has(id))),
        })),
      );
    }
    void data.explore(target, { headless: useBrowser, auth: activeAuth, request: (wanted.enabled && wanted.request.trim()) || undefined });
  };
  const searching = data.crawls.filter((c) => c.loading && c.request);
  // The engine finds the links (scheme-less ones included); one looks like a
  // page to explore, several or a direct file go in as links.
  const submit = async () => {
    const text = url.trim();
    if (!text) return;
    let urls: string[];
    try {
      urls = await extractLinks(text);
    } catch (error) {
      toast(t("exploreExt.exploreCouldNotRead", { error: error instanceof Error ? error.message : String(error) }), { tone: "danger" });
      return;
    }
    if (!urls.length) { toast(t("exploreExt.exploreNoLinkFound"), { tone: "danger" }); return; }
    if (urls.length > 1 || looksLikeFile(urls[0])) {
      void props.onLinkAdd?.(urls.join("\n"));
      toast(t("exploreExt.exploreAddedLinks", { count: urls.length }));
    } else {
      exploreUrl(urls[0]);
    }
    setUrl("");
  };

  const onKeyDown = useExploreKeys({ rows, byId, view, selectedIds, focusedId, anchorId, setFocusedId, setAnchorId, setSelectedIds, selection: combinedSelection,
    toggleOpen, openAll, primary, download: (n) => void download(n, { includeLinks: true }), remove, copy, showMenu, focusQuery: () => queryRef.current?.select(), scrollToRow });

  const isActive = props.isActive ?? true;
  // Ctrl+L / Ctrl+F reach the two inputs from anywhere on the active Explore page.
  useEffect(() => {
    if (!isActive) return;
    const onKey = (e: KeyboardEvent) => {
      if (!(e.ctrlKey || e.metaKey)) return;
      if (e.key.toLowerCase() === "l") { e.preventDefault(); urlRef.current?.select(); }
      if (e.key.toLowerCase() === "f") { e.preventDefault(); queryRef.current?.select(); }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [isActive]);

  const search = (query: string) => setView((v) => ({ ...v, query, open: clearSearchOpen(v.open) }));
  const enterResults = () => {
    const first = rows.find((r) => view.shown?.has(r.node.id)) ?? rows[0];
    if (!first) return;
    setFocusedId(first.node.id);
    setAnchorId(first.node.id);
    document.querySelector<HTMLElement>(".xp-table")?.focus();
  };
  const matchCount = useMemo(() => (view.query.trim() ? searchCounts(tree, view) : null), [tree, view]);

  const missed = useMemo(() => hiddenBest(tree, view), [tree, view]);
  const showMissed = (n: ExploreNode) => {
    setView((v) => ({ ...v, query: "", kind: "all", hosts: [], size: "any", open: clearSearchOpen(v.open) }));
    setFocusedId(n.id);
    setAnchorId(n.id);
  };

  // Precompute static subtree metadata once per tree/filter change (NOT on selection changes)
  // so clicking/checking rows never walks subtrees or invalidates summary props on React.memo rows.
  const staticRowMeta = useMemo(() => {
    const map = new Map<string, {
      summary?: ReturnType<typeof summarize>;
      folderFiles: ExploreNode[];
      folderFollows: ExploreNode[];
      canDownloadFolder: boolean;
      checkTargetIds: string[] | null;
    }>();
    for (const r of rows) {
      const n = r.node;
      const isContainer = n.children.length > 0;
      const subFiles = isContainer ? filesUnder(n, view) : [];
      const subFollows = isContainer && !subFiles.length ? followablesUnder(n, view) : [];
      const folderFiles = n.type === "folder" ? subFiles : [];
      const folderFollows = n.type === "folder" ? subFollows : [];
      const canDownloadFolder = n.type === "folder"
        ? (folderFiles.length > 0 || folderFollows.length > 0)
        : (n.type === "source" || n.type === "site")
          ? bestTargetsUnder(n, view).length > 0
          : false;
      const checkTargetIds = subFiles.length
        ? subFiles.map((f) => f.id)
        : subFollows.length
          ? subFollows.map((f) => f.id)
          : null;
      map.set(n.id, {
        summary: n.type === "site" || n.type === "source" ? summarize(n, view) : undefined,
        folderFiles,
        folderFollows,
        canDownloadFolder,
        checkTargetIds,
      });
    }
    return map;
  }, [rows, view]);

  // Compute check states without walking subtrees; O(1) when nothing is selected.
  const checkById = useMemo(() => {
    const map = new Map<string, CheckState>();
    if (selectedIds.size === 0) return map;
    for (const r of rows) {
      const n = r.node;
      const targets = staticRowMeta.get(n.id)?.checkTargetIds;
      if (targets && targets.length) {
        let count = 0;
        for (let i = 0; i < targets.length; i++) {
          if (selectedIds.has(targets[i])) count++;
        }
        map.set(n.id, count === 0 ? "off" : count === targets.length ? "on" : "mixed");
      } else if (selectedIds.has(n.id)) {
        map.set(n.id, "on");
      }
    }
    return map;
  }, [rows, selectedIds, staticRowMeta]);

  const rowActionsRef = useRef({ toggleOpen, primary, showMenu, showPage, download: actions.download, rows, anchorId, selectedIds, view, staticRowMeta });
  rowActionsRef.current = { toggleOpen, primary, showMenu, showPage, download: actions.download, rows, anchorId, selectedIds, view, staticRowMeta };

  const handleToggleOpen = useCallback((n: ExploreNode) => { rowActionsRef.current.toggleOpen(n); }, []);
  const handleCheck = useCallback((n: ExploreNode, e: React.MouseEvent) => {
    const cur = rowActionsRef.current;
    const on = checkState(n, cur.selectedIds, cur.view) !== "on";
    if (e.shiftKey && cur.anchorId) {
      const ids = cur.rows.map((r) => r.node.id);
      const [a, b] = [ids.indexOf(cur.anchorId), ids.indexOf(n.id)].sort((x, y) => x - y);
      setSelectedIds((s) => setChecked(s, cur.rows.slice(a, b + 1).map((r) => r.node), on, cur.view));
    } else setSelectedIds((s) => setChecked(s, [n], on, cur.view));
    setAnchorId(n.id);
    setFocusedId(n.id);
  }, []);
  const handlePrimary = useCallback((n: ExploreNode) => {
    const cur = rowActionsRef.current;
    if (n.type === "folder") {
      const meta = cur.staticRowMeta.get(n.id);
      if (meta?.folderFiles.length) cur.download(meta.folderFiles);
      else if (meta?.folderFollows.length) cur.download(meta.folderFollows, { includeLinks: true });
      else cur.primary(n);
    } else {
      cur.primary(n);
    }
  }, []);
  const handleMenu = useCallback((n: ExploreNode, e: React.MouseEvent) => {
    const r = (e.currentTarget as HTMLElement).getBoundingClientRect();
    rowActionsRef.current.showMenu(n, r.left, r.bottom + 2);
  }, []);
  const handleShowPage = useCallback((n: ExploreNode) => { rowActionsRef.current.showPage(n)?.(); }, []);
  const handleRowMouseDown = useCallback((n: ExploreNode, e: React.MouseEvent) => {
    if (e.button !== 0) return;
    const cur = rowActionsRef.current;
    setFocusedId(n.id);
    if (e.shiftKey && cur.anchorId) {
      const ids = cur.rows.map((r) => r.node.id);
      const [a, b] = [ids.indexOf(cur.anchorId), ids.indexOf(n.id)].sort((x, y) => x - y);
      setSelectedIds((s) => setChecked(s, cur.rows.slice(a, b + 1).map((r) => r.node), true, cur.view));
    } else if (e.ctrlKey || e.metaKey) {
      setSelectedIds((s) => setChecked(s, [n], checkState(n, s, cur.view) !== "on", cur.view));
    } else {
      setAnchorId(n.id);
    }
  }, []);
  const handleRowDoubleClick = useCallback((n: ExploreNode, e: React.MouseEvent) => {
    if (!(e.target as HTMLElement).closest("[data-check],button")) rowActionsRef.current.primary(n);
  }, []);
  const handleRowContextMenu = useCallback((n: ExploreNode, e: React.MouseEvent) => {
    e.preventDefault();
    rowActionsRef.current.showMenu(n, e.clientX, e.clientY);
  }, []);


  const visibleFiles = rows.filter((r) => isDownloadable(r.node));
  const visibleTargets = filtering(view)
    ? (visibleFiles.length ? visibleFiles : rows.filter((r) => isFollowableTarget(r.node)))
    : rows;
  const allState = visibleTargets.length && visibleTargets.every((r) => selectedIds.has(r.node.id)) ? "on" : visibleTargets.some((r) => selectedIds.has(r.node.id)) ? "mixed" : "off";
  const selectedSize = selection.reduce((sum, f) => sum + (f.size ?? 0), 0);

  return (
    <div className="xp-page">
      {/* Laid out like File Explorer: address on the left, search on the right,
          the search sitting on top of the filter column it belongs to. */}
      <div className={`xp-head${showFilters ? "" : " no-filters"}`}>
        <form className="xp-address" data-tour="explore-url-bar" onSubmit={(e) => { e.preventDefault(); void submit(); }}>
          <label className="xp-url">
            <Icon d={ic.globe} size={14} />
            <input ref={urlRef} value={url} onChange={(e) => setUrl(e.target.value)} placeholder={t("exploreExt.exploreAddressPlaceholder")}
              aria-label={t("exploreExt.exploreAddressAria")} spellCheck={false} />
            <kbd>{t("exploreExt.exploreShortcutCtrlL")}</kbd>
            <button type="button" className="xp-recent-btn" disabled={!recent.length} title={t("exploreExt.exploreRecentlyExplored")} aria-label={t("exploreExt.exploreRecentlyExploredAria")}
              onClick={(e) => {
                const r = (e.currentTarget.closest(".xp-url") as HTMLElement).getBoundingClientRect();
                setMenu({ x: r.left, y: r.bottom + 4, label: t("exploreExt.exploreRecentlyExplored"), items: [
                  { heading: t("exploreExt.exploreRecentlyExplored") },
                  ...recent.map((u) => ({ label: u.replace(/^https?:\/\//, ""), icon: ic.history, onSelect: () => exploreUrl(u) })),
                ] });
              }}>
              <Icon d={ic.chevronDown} size={12} />
            </button>
          </label>
          {wanted.enabled && (
            <label className="xp-url xp-wanted" title={t("exploreExt.requestTitle")}>
              <input value={wanted.request} onChange={(e) => wanted.setRequest(e.target.value)} maxLength={MAX_REQUEST}
                placeholder={t("exploreExt.requestPlaceholder")} aria-label={t("exploreExt.requestLabel")} />
              {wanted.request && (
                <button type="button" className="xp-recent-btn" title={t("exploreExt.searchBarClearTitle")} aria-label={t("exploreExt.requestClear")}
                  onClick={() => wanted.setRequest("")}>
                  <Icon d={ic.close} size={11} />
                </button>
              )}
            </label>
          )}
          <label className="xp-browser" title={t("exploreExt.exploreUseBrowserTitle")}>
            <input type="checkbox" checked={useBrowser} onChange={(e) => setUseBrowser(e.target.checked)} /> {t("exploreExt.exploreUseBrowser")}
          </label>
          <ExploreAuthPopover value={auth} onChange={setAuth} />
          {searching.length > 0 && (
            <button type="button" className="ui-btn xp-stop" onClick={() => searching.forEach((c) => void data.stopSearch(c.id))}>{t("exploreExt.requestStop")}</button>
          )}
          <button type="submit" className="btn-accent xp-go" disabled={!url.trim()}>{t("exploreExt.exploreButton")}</button>
        </form>
        <div className="xp-search">
          <ExploreSearchBar query={baseView.query} canEnter={rows.length > 0} inputRef={queryRef}
            onChange={search} onExplore={exploreUrl} onEnterResults={enterResults} />
          <button
            type="button"
            className={`xp-icon-btn${probingLinks ? " on" : ""}`}
            disabled={probingLinks || rows.length === 0}
            title="Check live status, file sizes, and trap .exe links in parallel"
            aria-label="Check visible links"
            onClick={() => {
              const urls = Array.from(
                new Set(
                  rows
                    .map((r) => r.node)
                    .filter((n) => (n.type === "file" || n.type === "link") && n.url && /^https?:\/\//i.test(n.url))
                    .map((n) => n.url as string),
                ),
              ).slice(0, 20);
              if (!urls.length) return;
              setProbingLinks(true);
              void probeExploreLinks(urls)
                .then((res) => {
                  const next: Record<string, LinkProbeOutcome> = {};
                  let alive = 0;
                  let dead = 0;
                  let traps = 0;
                  for (const o of res.outcomes ?? []) {
                    next[o.url] = o;
                    if (o.is_trap_exe) traps += 1;
                    else if (o.alive) alive += 1;
                    else dead += 1;
                  }
                  setProbeMap((prev) => ({ ...prev, ...next }));
                  toast(`Checked ${urls.length} links: ${alive} live, ${dead} dead${traps ? `, ${traps} trap` : ""}`, {
                    tone: traps > 0 ? "danger" : "ok",
                  });
                })
                .catch((error: unknown) => {
                  void emitLog("WARNING", "ui:explore", "Parallel link probe failed", {}, error);
                  toast(`Link check failed: ${String(error)}`, { tone: "danger" });
                })
                .finally(() => setProbingLinks(false));
            }}
          >
            <Icon d={ic.check} size={14} />
          </button>
          <button type="button" className={`xp-icon-btn${showFilters ? " on" : ""}`} aria-pressed={showFilters} title={t("exploreExt.exploreFiltersTitle")}
            aria-label={t("exploreExt.exploreShowFiltersAria")} onClick={() => setShowFilters((v) => !v)}>
            <Icon d={ic.sliders} size={14} />
          </button>
        </div>
      </div>

      {data.banner && (
        <div className={`xp-banner ${data.banner.tone}`} role="status">
          <Icon d={ic.info} size={13} />
          <span className="xp-banner-text">
            {camoufoxInstall.running
              ? t("exploreExt.exploreCamoufoxInstallingBanner", {
                  percent: camoufoxInstall.percent,
                  message: camoufoxInstall.message || t("exploreExt.exploreCamoufoxDownloading"),
                })
              : camoufoxInstall.error
                ? t("exploreExt.exploreCamoufoxInstallFailed", { text: data.banner.text, error: camoufoxInstall.error })
                : data.banner.text}
          </span>
          {data.banner.verificationUrl && !["login_gate", "monetized_ad_gate", "countdown_gate"].includes(data.banner.gateType ?? "") && !camoufoxInstalled && (
            <button
              type="button"
              className="ui-btn sm"
              disabled={camoufoxInstall.running}
              onClick={() => {
                retryUrlRef.current = data.banner?.verificationUrl ?? null;
                void startCamoufoxInstall();
              }}
            >
              {camoufoxInstall.running
                ? t("exploreExt.exploreInstallingPercent", { percent: camoufoxInstall.percent })
                : t("exploreExt.exploreInstallCamoufoxFallback")}
            </button>
          )}
          {data.banner.gateType === "adblock_locked" && data.banner.retryFollow && (
            <button type="button" className="ui-btn sm" onClick={() => void data.retryVerification()}>
              Retry without ad blocking
            </button>
          )}
          {data.banner.verificationUrl && /^https?:\/\//i.test(data.banner.verificationUrl) && (
            <>
            {data.banner.gateType !== "login_gate" && (
              <button type="button" className="ui-btn sm" onClick={() => setShownPage({
                url: data.banner!.verificationUrl!, sourceUrl: data.banner!.retry?.sourceUrl, nodeId: data.banner!.retryFollow?.node.id,
              })}>{t("exploreExt.pageShow")}</button>
            )}
            <ExploreVerification key={data.banner.verificationUrl} url={data.banner.verificationUrl}
              gate={data.banner.gateType} open={actions.openExternal} retry={data.retryVerification} />
            </>
          )}
          <button type="button" className="xp-banner-close" onClick={data.dismissBanner} aria-label={t("exploreExt.exploreDismissNoticeAria")}>
            <Icon d={ic.close} size={12} />
          </button>
        </div>
      )}

      <div className={`xp-body${showFilters ? "" : " no-filters"}`}>
        <TableScroll
          layout={columns}
          role="treegrid"
          tabIndex={0}
          aria-label={t("exploreExt.exploreLinksGridAria")}
          aria-multiselectable="true"
          aria-activedescendant={focusedId ? `xr-${focusedId}` : undefined}
          className="xp-table"
          onKeyDown={onKeyDown}
          onScroll={handleTableScroll}
          header={
            <ColumnHeader
              layout={columns}
              sortKey={view.sort?.key ?? null}
              sortDir={view.sort?.dir === 1 ? "asc" : "desc"}
              onSort={(key) => setView((v) => ({ ...v, sort: { key: key as SortKey, dir: v.sort?.key === key ? (v.sort.dir === 1 ? -1 : 1) : key === "name" || key === "host" || key === "kind" ? 1 : -1 } }))}
              leading={{ select: (
                <button type="button" className={`xp-check ${allState}`} role="checkbox" aria-checked={allState === "mixed" ? "mixed" : allState === "on"}
                  aria-label={visibleFiles.length
                    ? t("exploreExt.exploreSelectAllFilesAria", { count: visibleTargets.length })
                    : t("exploreExt.exploreSelectAllLinksAria", { count: visibleTargets.length })}
                  title={t("exploreExt.exploreSelectAllTitle")}
                  onClick={() => setSelectedIds((s) => setChecked(s, visibleTargets.map((r) => r.node), allState !== "on", view))} />
              ) }}
            />
          }
        >
          {rows.length === 0 && (
            <div className="xp-empty">
              {tree.length === 0 ? (
                <>
                  <Icon d={ic.globe} size={28} />
                  <p>{t("exploreExt.exploreEmptyTitle")}</p>
                  <p className="xp-sub">{t("exploreExt.exploreEmptySubtitle")}</p>
                </>
              ) : (
                <p>{view.query ? `${t("exploreExt.exploreNoMatchQuery", { query: view.query })} ` : `${t("exploreExt.exploreNoMatchFilters")} `}
                  <button type="button" className="xp-link" onClick={() => setView((v) => ({ ...v, kind: "all", hosts: [], size: "any", query: "", showLow: true }))}>
                    {view.query && filtering({ ...view, query: "" })
                      ? t("exploreExt.exploreClearSearchAndFilters")
                      : view.query
                        ? t("exploreExt.exploreClearSearch")
                        : t("exploreExt.exploreClearFilters")}
                  </button></p>
              )}
            </div>
          )}
          {rowWindow && rowWindow.topPad > 0 && <div aria-hidden="true" style={{ height: rowWindow.topPad }} />}
          {renderedRows.map((row) => {
            const n = row.node;
            const meta = staticRowMeta.get(n.id)!;
            return (
              <ExploreRow
                key={`${n.id}@${row.parent?.id ?? ""}`}
                row={row}
                columns={columns}
                check={checkById.get(n.id) ?? "off"}
                directlySelected={selectedIds.has(n.id)}
                open={isOpen(n, view)}
                focused={focusedId === n.id}
                fresh={fresh.isNew(n.id)}
                probe={n.url ? probeMap[n.url] : undefined}
                summary={meta.summary}
                canDownloadFolder={meta.canDownloadFolder}
                queued={isDownloadable(n) && queued(n)}
                refusing={refusingWhy(n, refusing)}
                onToggleOpen={handleToggleOpen}
                onCheck={handleCheck}
                onPrimary={handlePrimary}
                onMenu={handleMenu}
                onShowPage={handleShowPage}
                onRowMouseDown={handleRowMouseDown}
                onRowDoubleClick={handleRowDoubleClick}
                onRowContextMenu={handleRowContextMenu}
              />
            );
          })}
          {rowWindow && rowWindow.bottomPad > 0 && <div aria-hidden="true" style={{ height: rowWindow.bottomPad }} />}
        </TableScroll>
        {showFilters && <ExploreFilters view={view} counts={counts} onChange={(patch) => setView((v) => ({ ...v, ...patch }))}
          describe={wanted.enabled}
          onDescribe={(on) => void wanted.toggle(on).catch((error: unknown) => toast(t("exploreExt.requestSwitchFailed", { error: String(error) }), { tone: "danger" }))} />}
      </div>

      <div className="xp-status" role="toolbar" aria-label={t("exploreExt.exploreSelectionToolbarAria")}>
        {combinedSelection.length ? (
          <>
            <span className="xp-status-text"><b>{combinedSelection.length}</b> {t("exploreExt.exploreSelectedLabel")}{selectedSize ? ` · ${formatBytes(selectedSize)}` : ""}</span>
            <button type="button" className="xp-bar-btn" onClick={() => setSelectedIds(new Set())} title={t("exploreExt.exploreClearSelectionTitle")}>{t("exploreExt.exploreClear")}</button>
            <span className="grow" />
            <button type="button" className="xp-bar-btn" onClick={() => copy(combinedSelection.map((s) => s.url).join("\n"), t("exploreExt.exploreCopyAddressesKind"))}><Icon d={ic.copy} size={12} />{t("exploreExt.exploreCopyAddresses")}</button>
            {followSelection.length > 0 && (
              <button type="button" className="xp-bar-btn" onClick={() => void followMany(followSelection)}>
                <Icon d={ic.play} size={12} />{followSelection.length > 1
                  ? t("exploreExt.exploreFollowLinks", { count: followSelection.length })
                  : t("exploreExt.exploreFollowSingleLink")}
              </button>
            )}
            <button type="button" className="xp-bar-btn" onClick={() => void download(combinedSelection, { pickFolder: true, includeLinks: true })}><Icon d={ic.folder} size={12} />{t("exploreExt.exploreDownloadTo")}</button>
            <button type="button" className="btn-accent xp-bar-primary" onClick={() => { void download(combinedSelection, { includeLinks: true }); setSelectedIds(new Set()); }}>
              <Icon d={ic.download} size={12} />{selection.length
                ? t("exploreExt.exploreAddFilesToDownloads", { count: combinedSelection.length })
                : t("exploreExt.exploreAddPartsToDownloads", { count: combinedSelection.length })}
            </button>
          </>
        ) : (
          <>
            <span className="xp-status-text">
              {matchCount && `${t("exploreExt.exploreMatchCount", matchCount)} · `}
              {t("exploreExt.exploreSiteCount", { count: new Set(tree.map((item) => (item.url ? siteOf(item.url) : item.id))).size })} · {t("exploreExt.exploreFileCount", { count: counts.kinds.all })}
              {missed && (
                <button type="button" className="xp-bar-btn" title={t("exploreExt.exploreClearSearchAndFilters")} onClick={() => showMissed(missed)}>
                  <span className="xp-star" aria-hidden="true">★</span>{t("exploreExt.exploreBestHidden", { name: missed.label })}
                </button>
              )}
              {fresh.count > 0 && <span className="xp-new-count"> · {t("exploreExt.exploreNewCount", { count: fresh.count })}</span>}
            </span>
            <span className="grow" />
            <span className="xp-legend" aria-hidden="true">
              <kbd>{t("exploreExt.exploreKeyCtrlA")}</kbd>{t("exploreExt.exploreLegendSelectAll")}{" "}
              <kbd>{t("exploreExt.exploreKeyCtrlD")}</kbd>{t("exploreExt.exploreLegendDeselect")}{" "}
              <kbd>{t("exploreExt.exploreKeyEnter")}</kbd>{t("exploreExt.exploreLegendDownload")}{" "}
              <kbd>{t("exploreExt.exploreKeyShiftF10")}</kbd>{t("exploreExt.exploreLegendMenu")}
            </span>
          </>
        )}
      </div>

      {shownPage && <PageWindowDialog key={shownPage.url} page={shownPage} onFound={(found) => acceptPage(shownPage, found)}
        onClose={() => setShownPage(null)} openExternal={actions.openExternal} />}
      {menu && <ActionMenu x={menu.x} y={menu.y} items={menu.items} label={menu.label} onClose={() => setMenu(null)} />}
      {previewing && <ArchivePreviewDialog request={previewing} close={() => setPreviewing(null)} />}
      {props.onMediaPlan && props.onMediaImport && (
        <MediaCaptureOverlay
          candidate={mediaFor}
          open={Boolean(mediaFor)}
          onClose={() => setMediaFor(null)}
          onPlan={props.onMediaPlan}
          onImport={async (candidate, target) => {
            const result = await props.onMediaImport!(candidate, target);
            setMediaFor(null);
            toast(t("exploreExt.exploreStreamAddedToast"), { tone: "ok" });
            return result as Record<string, unknown>;
          }}
        />
      )}
    </div>
  );
}

