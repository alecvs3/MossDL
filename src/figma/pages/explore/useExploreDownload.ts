// Sending Explore rows to Downloads, each through the engine path that owns it:
// pasted links via the link grabber, browser captures via capture import
// (which refuses duplicates and says so), everything else via add_task.
import { useCallback } from "react";
import type { CaptureImportResult, FileCategory } from "../../../api";
import type { ArchiveDownloadOptions } from "../../types";
import { toast } from "../../ui/Toasts";
import type { ExploreNode } from "./exploreModel";
import { isDownloadable, isFollowableTarget } from "./exploreView";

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
  ) => void;
  onCaptureImport?: (params: { batchId: string; candidateId?: string; candidateIndex: number; destination: string; category?: FileCategory; queueId: string; addAnyway?: boolean }) => Promise<CaptureImportResult>;
  onLinkEnqueue?: (ids: string[]) => Promise<void>;
  onPickDirectory?: () => Promise<string | null>;
  onShowDownloads?: () => void;
  getCrawlForId?: (crawlId: string) => { url: string; response?: { url?: string; password_hints?: string[] } } | undefined;
}

const plural = (n: number, word: string) => `${n} ${word}${n === 1 ? "" : "s"}`;

export function useExploreDownload(deps: DownloadDeps, followControl: (node: ExploreNode) => Promise<string | undefined>) {
  const download = useCallback(async (nodes: ExploreNode[], opts: { pickFolder?: boolean; addAnyway?: boolean; includeLinks?: boolean } = {}): Promise<void> => {
    const files = nodes.filter((n) => isDownloadable(n) || (opts.includeLinks && isFollowableTarget(n)));
    if (!files.length) return;
    const destination = opts.pickFolder ? await deps.onPickDirectory?.() : undefined;
    if (opts.pickFolder && !destination) return;
    const duplicates: ExploreNode[] = [];
    let added = 0;

    const entryIds = opts.pickFolder || !deps.onLinkEnqueue ? [] : files.flatMap((f) => (f.origin.kind === "entry" ? [f.origin.entry.id] : []));
    if (entryIds.length) { await deps.onLinkEnqueue!(entryIds); added += entryIds.length; }

    for (const f of files) {
      if (f.origin.kind === "entry" && entryIds.includes(f.origin.entry.id)) continue;
      if (f.origin.kind === "capture" && deps.onCaptureImport) {
        const result = await deps.onCaptureImport({ batchId: f.origin.batchId, candidateId: f.origin.candidate.candidate_id, candidateIndex: f.origin.index,
          destination: destination ?? deps.defaultSavePath, queueId: "default", addAnyway: opts.addAnyway });
        if (result.status === "duplicate") duplicates.push(f); else added++;
      } else {
        const matrixEl = f.origin.kind === "matrix" ? f.origin.element : undefined;
        const alreadyResolved = Boolean(matrixEl && f.children.some((c) => c.id.endsWith("/final")) && f.url && f.url !== matrixEl.target_url);
        const needsFollow = Boolean(matrixEl && f.type === "button" && !alreadyResolved);
        const targetUrl = needsFollow ? await followControl(f) : f.url;
        if (!targetUrl) continue;
        let displayName = f.label;
        const archiveOptions: import("../../types").ArchiveDownloadOptions = {};
        if (f.origin.kind === "matrix") {
          const crawl = deps.getCrawlForId?.(f.origin.crawlId);
          const pageUrl = crawl?.response?.url || crawl?.url;
          if (pageUrl) {
            archiveOptions.pageUrl = pageUrl;
            archiveOptions.referrer = pageUrl;
          }
          if (crawl?.response?.password_hints?.length) {
            archiveOptions.passwordHints = crawl.response.password_hints;
          }
        }
        const mirrors = (matrixEl?.mirrors ?? []).flatMap((m) => (m.url ? [m.url] : []));
        if (mirrors.length && targetUrl === matrixEl?.target_url) archiveOptions.alternateUrls = mirrors;
        if (matrixEl?.media_options) {
          archiveOptions.mediaOptions = matrixEl.media_options;
        }
        if (matrixEl?.is_multipart && (matrixEl.package_name || matrixEl.multipart_base)) {
          const pkgName = (matrixEl.package_name || matrixEl.multipart_base)!;
          const mirror = (matrixEl.mirror_host || matrixEl.host || "").toLowerCase();
          const groupScope = mirror || matrixEl.logical_group_id || "explore";
          archiveOptions.packageKey = `${groupScope}:${pkgName.toLowerCase()}`;
          archiveOptions.packageName = pkgName;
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
          }
        } else if (matrixEl?.group_path?.length || (matrixEl?.media_options as { trackMetadata?: Record<string, unknown> } | undefined)?.trackMetadata) {
          const tm = (matrixEl?.media_options as { trackMetadata?: Record<string, unknown> } | undefined)?.trackMetadata;
          const album =
            (typeof tm?.album === "string" && tm.album.trim()) ||
            matrixEl?.package_name ||
            matrixEl?.group_path?.[matrixEl.group_path.length - 1] ||
            "";
          const albumArtist = typeof tm?.album_artist === "string" ? tm.album_artist.trim() : "";
          if (album) {
            archiveOptions.packageKey = `collection:${(albumArtist ? `${albumArtist}::${album}` : album).toLowerCase()}`;
            archiveOptions.packageName = album;
            archiveOptions.packagePartNumber = matrixEl?.track_number ?? matrixEl?.multipart_part ?? undefined;
            archiveOptions.packagePartCount = matrixEl?.multipart_total ?? undefined;
            archiveOptions.packageKind = "collection";
          }
        }
        const hasArchiveOpts = Object.keys(archiveOptions).length > 0;
        const selectedItemIds = matrixEl?.item_id ? [matrixEl.item_id] : undefined;
        deps.onAddUrl?.(
          targetUrl,
          destination ?? undefined,
          selectedItemIds,
          undefined,
          needsFollow && !matrixEl?.is_multipart ? undefined : displayName,
          undefined,
          undefined,
          hasArchiveOpts ? archiveOptions : undefined,
        );
        added++;
      }
    }

    if (added) {
      toast(`Added ${added === 1 && files.length === 1 ? `“${files[0].label}”` : plural(added, "file")} to Downloads`, {
        tone: "ok", action: deps.onShowDownloads ? { label: "Show", run: deps.onShowDownloads } : undefined,
      });
    }
    if (duplicates.length) {
      toast(`${duplicates.length === 1 ? `“${duplicates[0].label}” is` : `${plural(duplicates.length, "file")} are`} already in Downloads`, {
        action: { label: "Add anyway", run: () => void download(duplicates, { addAnyway: true }) },
      });
    }
  }, [deps, followControl]);
  return download;
}
