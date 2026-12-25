// Sending Explore rows to Downloads, each through the engine path that owns it:
// pasted links via the link grabber, browser captures via capture import
// (which refuses duplicates and says so), everything else via add_task.
import { useCallback } from "react";
import type { CaptureImportResult, FileCategory, MatrixElement, Task } from "../../../api";
import type { ArchiveDownloadOptions } from "../../types";
import { asOneAction, noteDuplicate } from "../../duplicateNotice";
import { toast } from "../../ui/Toasts";
import type { ExploreNode } from "./exploreModel";
import { isDownloadable, isFollowableTarget } from "./exploreView";
import { isPackage, partRows } from "./followedParts";

export interface FollowOutcome {
  url: string;
  filename?: string;
  referer?: string;
}

export interface DownloadDeps {
  defaultSavePath: string;
  onAddUrl?: (
    url: string,
    destination?: string,
    selectedItemIds?: string[],
    duplicateStrategy?: "skip" | "overwrite" | "rename" | "prompt",
    displayName?: string,
    autoExtract?: boolean,
    shouldRefresh?: boolean,
    archiveOptions?: ArchiveDownloadOptions,
  ) => Promise<unknown> | void;
  onCaptureImport?: (params: { batchId: string; candidateId?: string; candidateIndex: number; destination: string; category?: FileCategory; queueId: string; addAnyway?: boolean }) => Promise<CaptureImportResult>;
  onLinkEnqueue?: (ids: string[], destination?: string) => Promise<number | void>;
  onPickDirectory?: () => Promise<string | null>;
  onShowDownloads?: () => void;
  getCrawlForId?: (crawlId: string) => { url: string; response?: { url?: string; password_hints?: string[] } } | undefined;
}

const plural = (n: number, word: string) => `${n} ${word}${n === 1 ? "" : "s"}`;

export function useExploreDownload(deps: DownloadDeps, followControl: (node: ExploreNode) => Promise<FollowOutcome | string | MatrixElement[] | undefined>) {
  const add = useCallback(async (nodes: ExploreNode[], opts: { pickFolder?: boolean; addAnyway?: boolean; includeLinks?: boolean } = {}): Promise<void> => {
    const files = nodes.filter((n) => isDownloadable(n) || (opts.includeLinks && isFollowableTarget(n)));
    if (!files.length) return;
    const destination = opts.pickFolder ? await deps.onPickDirectory?.() : undefined;
    if (opts.pickFolder && !destination) return;
    let added = 0;

    // Route LinkGrabber/CNL entries through linkgrabber_enqueue even when pickFolder=true
    // so package folders, passwords, referrers, and queued state are never dropped.
    const entryIds = !deps.onLinkEnqueue ? [] : files.flatMap((f) => (f.origin.kind === "entry" ? [f.origin.entry.id] : []));
    if (entryIds.length) { added += (await deps.onLinkEnqueue!(entryIds, destination ?? undefined)) ?? entryIds.length; }

    // Sort multi-part items in ascending part order so Part 1 always lands first for leader election.
    const queue = [...files].sort((a, b) => {
      const pa = a.origin.kind === "matrix" ? (a.origin.element.multipart_part ?? Number.MAX_SAFE_INTEGER) : Number.MAX_SAFE_INTEGER;
      const pb = b.origin.kind === "matrix" ? (b.origin.element.multipart_part ?? Number.MAX_SAFE_INTEGER) : Number.MAX_SAFE_INTEGER;
      return pa - pb;
    });
    const pendingAdds: Array<{
      url: string;
      destination?: string;
      selectedItemIds?: string[];
      displayName?: string;
      archiveOptions?: ArchiveDownloadOptions;
    }> = [];

    for (const f of queue) {
      if (f.origin.kind === "entry" && entryIds.includes(f.origin.entry.id)) continue;
      if (f.origin.kind === "capture" && deps.onCaptureImport) {
        const result = await deps.onCaptureImport({ batchId: f.origin.batchId, candidateId: f.origin.candidate.candidate_id, candidateIndex: f.origin.index,
          destination: destination ?? deps.defaultSavePath, queueId: "default", addAnyway: opts.addAnyway });
        if (result.status === "duplicate" && result.task) noteDuplicate(result.task, () => add([f], { ...opts, addAnyway: true })); else added++;
      } else {
        const matrixEl = f.origin.kind === "matrix" ? f.origin.element : undefined;
        const alreadyResolved = Boolean(matrixEl && f.children.some((c) => c.id.endsWith("/final")) && f.url && f.url !== matrixEl.target_url);
        const needsFollow = Boolean(matrixEl && f.type === "button" && !alreadyResolved);
        const followed = needsFollow ? await followControl(f) : f.url;
        if (!followed) continue;
        if (Array.isArray(followed)) {
          if (f.origin.kind === "matrix" && isPackage(followed)) queue.push(...partRows(f.id, f.origin.element, f.origin.crawlId, followed, f.match));
          else toast(`“${f.label}” leads to ${followed.length} separate links. Choose the ones you want in Explore`);
          continue;
        }
        const targetUrl = typeof followed === "string" ? followed : followed.url;
        const followedFilename = typeof followed === "string" ? undefined : followed.filename;
        const followedReferer = typeof followed === "string" ? undefined : followed.referer;
        if (!targetUrl) continue;
        let displayName = followedFilename || f.label;
        const archiveOptions: import("../../types").ArchiveDownloadOptions = {};
        if (f.origin.kind === "matrix") {
          const crawl = deps.getCrawlForId?.(f.origin.crawlId);
          const pageUrl = matrixEl?.found_on || crawl?.response?.url || crawl?.url;
          if (pageUrl) {
            archiveOptions.pageUrl = pageUrl;
            archiveOptions.referrer = followedReferer || pageUrl;
          } else if (followedReferer) {
            archiveOptions.referrer = followedReferer;
          }
          if (crawl?.response?.password_hints?.length) {
            archiveOptions.passwordHints = crawl.response.password_hints;
          }
        }
        const mirrors = (matrixEl?.mirrors ?? []).flatMap((m) =>
          m.url && m.url !== targetUrl
            ? [{ url: m.url, ...(m.host ? { host: m.host } : {}), ...((m as { found_on?: string }).found_on ? { found_on: (m as { found_on?: string }).found_on } : {}) }]
            : []
        );
        if (mirrors.length) archiveOptions.alternateUrls = mirrors;
        if (typeof f.size === "number" && Number.isFinite(f.size) && f.size > 0) {
          archiveOptions.size = f.size;
        }
        if (matrixEl?.media_options) {
          archiveOptions.mediaOptions = matrixEl.media_options;
        }
        if (matrixEl?.is_multipart && (matrixEl.package_name || matrixEl.multipart_base)) {
          const pkgName = (matrixEl.package_name || matrixEl.multipart_base)!;
          const mirror = (matrixEl.mirror_host || matrixEl.host || "").toLowerCase();
          const groupScope = mirror || matrixEl.logical_group_id || "explore";
          archiveOptions.packageKey = `${groupScope}:${pkgName.toLowerCase()}`;
          archiveOptions.packageName = (f.hostName && f.release) || pkgName;
          archiveOptions.packagePartNumber = matrixEl.multipart_part ?? undefined;
          archiveOptions.packagePartCount = matrixEl.multipart_total ?? undefined;
          archiveOptions.packageKind = "archive";
          if (mirror) archiveOptions.mirrorHost = mirror;
          if (
            matrixEl.multipart_part &&
            !/\.(rar|7z|zip|r\d{2}|z\d{2}|\d{3})$/i.test(displayName) &&
            !displayName.toLowerCase().includes(pkgName.toLowerCase())
          ) {
            displayName = `${pkgName} - Part ${matrixEl.multipart_part}`;
          } else if (f.linkText && !followedFilename) {
            archiveOptions.nameIsLinkText = true;
          }
        } else if (
          matrixEl?.group_path?.length ||
          matrixEl?.collection_subtype ||
          (matrixEl?.media_options as { trackMetadata?: Record<string, unknown> } | undefined)?.trackMetadata
        ) {
          const tm = (matrixEl?.media_options as { trackMetadata?: Record<string, unknown> } | undefined)?.trackMetadata;
          const collectionTitle =
            (typeof tm?.album === "string" && tm.album.trim()) ||
            matrixEl?.package_name ||
            matrixEl?.group_path?.[0] ||
            "";
          if (collectionTitle) {
            archiveOptions.packageName = collectionTitle;
            archiveOptions.packagePartNumber = matrixEl?.track_number ?? matrixEl?.multipart_part ?? undefined;
            archiveOptions.packagePartCount = matrixEl?.multipart_total ?? undefined;
            archiveOptions.packageKind = "collection";
            const inferredSubtype =
              matrixEl?.collection_subtype ||
              (typeof tm?.album === "string" && tm.album.trim() ? "album" : "collection");
            archiveOptions.collectionSubtype = inferredSubtype as import("../../types").CollectionSubtype;
          }
        } else if ((f.linkText || (matrixEl && f.type !== "file")) && !followedFilename) {
          archiveOptions.nameIsLinkText = true;
        }
        if (f.release && !f.hostName) archiveOptions.releaseName = f.release;
        if (opts.addAnyway) archiveOptions.addAnyway = true;
        const hasArchiveOpts = Object.keys(archiveOptions).length > 0;
        const selectedItemIds = matrixEl?.item_id ? [matrixEl.item_id] : undefined;
        pendingAdds.push({
          url: targetUrl,
          destination: destination ?? undefined,
          selectedItemIds,
          displayName: needsFollow && !matrixEl?.is_multipart && !followedFilename ? undefined : displayName,
          archiveOptions: hasArchiveOpts ? archiveOptions : undefined,
        });
      }
    }

    // Enqueue sequentially in part order with a single trailing snapshot refresh
    // so multi-part packages do not flood 48 concurrent add_task + ui_snapshot calls.
    for (let i = 0; i < pendingAdds.length; i++) {
      const item = pendingAdds[i];
      const isLast = i === pendingAdds.length - 1;
      try {
        const res = await deps.onAddUrl?.(
          item.url,
          item.destination,
          item.selectedItemIds,
          undefined,
          item.displayName,
          undefined,
          isLast,
          item.archiveOptions,
        );
        if (!(res as Task | undefined)?.duplicate) added++;
      } catch {
        // Individual addUrl error handling already notifies the user.
      }
    }

    if (added) {
      toast(`Added ${added === 1 && files.length === 1 ? `“${files[0].label}”` : plural(added, "file")} to Downloads`, {
        tone: "ok", action: deps.onShowDownloads ? { label: "Show", run: deps.onShowDownloads } : undefined,
      });
    }
  }, [deps, followControl]);
  return useCallback((...args: Parameters<typeof add>) => asOneAction(() => add(...args)), [add]);
}
