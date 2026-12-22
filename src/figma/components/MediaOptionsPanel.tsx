import { MediaSetup } from "./MediaSetup";
import React, { useCallback, useEffect, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import {
  getMediaCapabilities,
  getMediaPreview,
  inspectMedia,
  type MediaAudioBitrate,
  type MediaAudioFormat,
  type MediaCapabilities,
  type MediaContainer,
  type MediaInspection,
  type MediaMaxResolution,
  type MediaMode,
  type MediaOptions,
  type MediaPlaylistMode,
  type MediaPreview,
  type MediaSubtitlesMode,
  type ProviderTreeItem,
} from "../../api";
import { allFileIds, buildPickerTree } from "../../treePicker";
import { Icon, ic } from "../icons";
import { ProviderTreePicker } from "./ProviderTreePicker";

export type SelectedPlaylistItem = {
  url: string;
  displayName?: string;
  trackMetadata?: Record<string, unknown>;
};

export const DEFAULT_MEDIA_OPTIONS: Required<
  Pick<
    MediaOptions,
    | "mediaMode"
    | "mediaMaxResolution"
    | "mediaContainer"
    | "mediaAudioFormat"
    | "mediaAudioBitrate"
    | "mediaSubtitles"
    | "mediaEmbedMetadata"
    | "mediaSkipSponsors"
    | "mediaPlaylist"
  >
> = {
  mediaMode: "video_audio",
  mediaMaxResolution: "best",
  mediaContainer: "auto",
  mediaAudioFormat: "best",
  mediaAudioBitrate: "192",
  mediaSubtitles: "off",
  mediaEmbedMetadata: true,
  mediaSkipSponsors: false,
  mediaPlaylist: "single",
};

const RES_OPTIONS: Array<{ value: MediaMaxResolution; label: string; height: number | null }> = [
  { value: "best", label: "Best available", height: null },
  { value: "2160", label: "2160p (4K)", height: 2160 },
  { value: "1440", label: "1440p (2K)", height: 1440 },
  { value: "1080", label: "1080p (Full HD)", height: 1080 },
  { value: "720", label: "720p (HD)", height: 720 },
  { value: "480", label: "480p", height: 480 },
  { value: "360", label: "360p", height: 360 },
];

export function looksLikePlaylistUrl(url: string): boolean {
  const lower = url.toLowerCase();
  return (
    lower.includes("list=") ||
    lower.includes("/playlist") ||
    lower.includes("/sets/") ||
    lower.includes("/album/")
  );
}

function fmtDuration(seconds: number | null | undefined): string {
  if (!seconds || seconds <= 0) return "";
  const total = Math.round(seconds);
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  return h > 0
    ? `${h}:${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`
    : `${m}:${String(s).padStart(2, "0")}`;
}

function hostLabel(url: string): string {
  try {
    return new URL(url).hostname.replace(/^www\./, "");
  } catch {
    return url;
  }
}

function summarizeOptions(opts: MediaOptions, ffOk: boolean, isAudioCollection = false): string {
  const mode = opts.mediaMode ?? "video_audio";
  if (mode === "audio_only" || isAudioCollection) {
    const fmt = (opts.mediaAudioFormat ?? "best").toUpperCase();
    const label = fmt === "BEST" ? "Best audio" : fmt;
    const br = ["MP3", "M4A", "OPUS"].includes(fmt) && ffOk ? ` · ${opts.mediaAudioBitrate ?? "192"}k` : "";
    return `${isAudioCollection && mode !== "audio_only" ? "Audio" : "Audio only"} · ${label}${br}`;
  }
  const res = opts.mediaMaxResolution ?? "best";
  const resLabel = res === "best" ? "Best available" : `${res}p`;
  const cont = opts.mediaContainer ?? "auto";
  const contLabel = cont === "auto" ? "Auto" : cont.toUpperCase();
  const modeLabel = mode === "video_only" ? "Video only" : "Video + Audio";
  return `${resLabel} · ${contLabel} · ${modeLabel}`;
}

function buildSelectedItemsFromTree(
  treeItems: ProviderTreeItem[],
  selectedIds: string[],
  inspection: MediaInspection
): SelectedPlaylistItem[] {
  const selectedSet = new Set(selectedIds);
  const totalFiles = treeItems.filter((item) => item.metadata?.type !== "folder" && !item.drm_protected).length;
  const items: SelectedPlaylistItem[] = [];
  for (const item of treeItems) {
    if (item.metadata?.type === "folder" || item.drm_protected) continue;
    const id = item.item_id || "";
    if (!selectedSet.has(id)) continue;
    const url = item.source_url || String(item.metadata?.source_url || "");
    if (!url) continue;
    items.push({
      url,
      displayName: item.display_name,
      trackMetadata: {
        ...(item.metadata || {}),
        album: item.metadata?.album || inspection.title || undefined,
        album_artist: item.metadata?.album_artist || inspection.uploader || undefined,
        track_number: item.track_number ?? item.metadata?.track_number,
        track_total: item.metadata?.track_total ?? (totalFiles > 1 ? totalFiles : undefined),
        thumbnail: item.thumbnail || inspection.thumbnail || undefined,
      },
    });
  }
  return items;
}

export function MediaOptionsPanel({
  url,
  isAudioOnly = false,
  name,
  onNameChange,
  options,
  onChange,
  saveAsDefault,
  onSaveAsDefaultChange,
  selectedPlaylistUrls,
  onSelectedPlaylistUrlsChange,
  onSelectedPlaylistItemsChange,
  onDiscoveredTitle,
  onOpenMediaSettings,
}: {
  url: string;
  isAudioOnly?: boolean;
  name: string;
  onNameChange: (value: string) => void;
  options: MediaOptions;
  onChange: (next: MediaOptions) => void;
  saveAsDefault: boolean;
  onSaveAsDefaultChange: (value: boolean) => void;
  selectedPlaylistUrls?: string[] | null;
  onSelectedPlaylistUrlsChange?: (urls: string[] | null) => void;
  onSelectedPlaylistItemsChange?: (items: SelectedPlaylistItem[] | null) => void;
  onDiscoveredTitle?: (title: string) => void;
  onOpenMediaSettings?: () => void;
}) {
  const { t } = useTranslation();
  const [expanded, setExpanded] = useState(false);
  const [caps, setCaps] = useState<MediaCapabilities | null>(null);
  const refreshTools = useCallback(async () => {
    setCaps(await getMediaCapabilities(options.mediaFfmpegPath));
  }, [options.mediaFfmpegPath]);
  const [preview, setPreview] = useState<MediaPreview | null>(null);
  const [previewLoading, setPreviewLoading] = useState(false);
  const [inspecting, setInspecting] = useState(false);
  const [inspection, setInspection] = useState<MediaInspection | null>(null);
  const [inspectError, setInspectError] = useState<string | null>(null);
  const [selectedTreeIds, setSelectedTreeIds] = useState<string[]>([]);

  useEffect(() => {
    let alive = true;
    getMediaCapabilities(options.mediaFfmpegPath)
      .then((res) => { if (alive) setCaps(res); })
      .catch(() => { if (alive) setCaps(null); });
    return () => { alive = false; };
  }, [options.mediaFfmpegPath]);

  // Parallel progressive hydration: media_inspect_start runs on a background
  // worker thread so oEmbed preview (~150-350ms) and stream inspection (~500-800ms
  // on YouTube fast-path) race concurrently instead of waiting serially.
  useEffect(() => {
    let alive = true;
    setPreview(null);
    setInspection(null);
    setInspectError(null);
    setPreviewLoading(true);
    setInspecting(true);

    void (async () => {
      try {
        const res = await getMediaPreview(url);
        if (alive && res && (res.title || res.thumbnail_data_url)) {
          setPreview(res);
          if (res.title && onDiscoveredTitle) onDiscoveredTitle(res.title);
        }
      } catch {
        // Site may not have an oEmbed endpoint; yt-dlp inspection will hydrate below.
      } finally {
        if (alive) setPreviewLoading(false);
      }
    })();

    void (async () => {
      try {
        const res = await inspectMedia(url, options);
        if (alive && res) {
          setInspection(res);
          setInspectError(null);
          if (res.title && onDiscoveredTitle) onDiscoveredTitle(res.title);
          if (res.tree_items && res.tree_items.length > 0) {
            const roots = buildPickerTree(res.tree_items);
            const allDownloadable = allFileIds(roots);
            const initialIds = allDownloadable.length <= 50 ? allDownloadable : allDownloadable.slice(0, 20);
            setSelectedTreeIds(initialIds);
            const selectedItems = buildSelectedItemsFromTree(res.tree_items, initialIds, res);
            onSelectedPlaylistItemsChange?.(selectedItems);
            onSelectedPlaylistUrlsChange?.(selectedItems.map((item) => item.url));
          } else if (res.is_playlist && res.entries && res.entries.length > 0) {
            const slice = res.entries.filter((e) => !e.drm_protected).slice(0, res.entries.length <= 30 ? res.entries.length : 10);
            onSelectedPlaylistItemsChange?.(
              slice.map((e, idx) => ({
                url: e.url,
                displayName: e.title,
                trackMetadata: {
                  album: e.album || res.title || undefined,
                  album_artist: e.album_artist || e.artist || res.uploader || undefined,
                  artist: e.artist || undefined,
                  track_number: e.track_number ?? (idx + 1),
                  track_total: slice.length,
                  release_year: e.release_year ?? undefined,
                  genre: e.genre ?? undefined,
                  thumbnail: e.thumbnail || res.thumbnail || undefined,
                },
              }))
            );
            onSelectedPlaylistUrlsChange?.(slice.map((e) => e.url));
          } else {
            setSelectedTreeIds([]);
            onSelectedPlaylistItemsChange?.(null);
            onSelectedPlaylistUrlsChange?.(null);
          }
        }
      } catch (err) {
        if (alive) {
          setInspectError(err instanceof Error ? err.message : String(err || "Stream inspection failed"));
        }
      } finally {
        if (alive) setInspecting(false);
      }
    })();

    return () => { alive = false; };
    // Re-run only when URL changes; Download applies latest options against cached info.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [url]);

  const ffOk = caps?.ffmpeg_available ?? true;
  const mode: MediaMode = options.mediaMode ?? "video_audio";
  const maxRes: MediaMaxResolution = options.mediaMaxResolution ?? "best";
  const container: MediaContainer = options.mediaContainer ?? "auto";
  const audioFmt: MediaAudioFormat = options.mediaAudioFormat ?? "best";
  const audioBitrate: MediaAudioBitrate = options.mediaAudioBitrate ?? "192";
  const subtitles: MediaSubtitlesMode = options.mediaSubtitles ?? "off";
  const embedMeta = options.mediaEmbedMetadata ?? true;
  const playlist: MediaPlaylistMode = options.mediaPlaylist ?? "single";
  const isPlaylistUrl = useMemo(() => looksLikePlaylistUrl(url) || Boolean(inspection?.is_playlist), [url, inspection]);
  const isAudioCollection = Boolean(isAudioOnly || inspection?.is_audio_collection);
  const effectiveMode: MediaMode = isAudioCollection ? "audio_only" : mode;
  const showBitrate = effectiveMode === "audio_only" && ["mp3", "m4a", "opus"].includes(audioFmt) && ffOk;
  const summary = useMemo(() => summarizeOptions(options, ffOk, isAudioCollection), [options, ffOk, isAudioCollection]);

  const handleTreeSelectionChange = (ids: string[]) => {
    setSelectedTreeIds(ids);
    if (!inspection?.tree_items?.length) return;
    const items = buildSelectedItemsFromTree(inspection.tree_items, ids, inspection);
    onSelectedPlaylistItemsChange?.(items);
    onSelectedPlaylistUrlsChange?.(items.map((item) => item.url));
  };

  const patch = (partial: Partial<MediaOptions>) => onChange({ ...options, ...partial });

  const author = inspection?.uploader || preview?.author || "";
  const providerName = preview?.provider_name || hostLabel(url);
  const description = preview?.description || inspection?.description || "";
  const durationLabel = fmtDuration(inspection?.duration ?? preview?.duration);
  const maxAvailableHeight = inspection?.available_heights?.length ? Math.max(...inspection.available_heights) : null;

  return (
    <div
      className="rounded-xl overflow-hidden"
      style={{ background: "var(--surface-03)", border: "1px solid var(--line-07)" }}
    >
      {/* Sleek horizontal ("hotdog") video preview strip */}
      <div className="p-3 flex items-center gap-3.5">
        {/* 16:9 Thumbnail slot */}
        <div
          className="relative shrink-0 rounded-lg overflow-hidden flex items-center justify-center"
          style={{
            width: 136,
            height: 76,
            background: "var(--surface-05)",
            border: "1px solid var(--line-09)",
          }}
        >
          {preview?.thumbnail_data_url ? (
            <img
              src={preview.thumbnail_data_url}
              alt=""
              className="w-full h-full object-cover"
              draggable={false}
            />
          ) : (
            <div className="flex flex-col items-center gap-1" style={{ color: "var(--ink-35)" }}>
              <span className={previewLoading ? "spin" : undefined}>
                <Icon d={previewLoading ? ic.refreshCw : ic.play} size={18} />
              </span>
            </div>
          )}
          {durationLabel && (
            <span
              className="absolute bottom-1 right-1 px-1.5 py-0.5 rounded text-[9.5px] font-semibold tracking-tight"
              style={{
                background: "rgba(0, 0, 0, 0.78)",
                color: "#f8fafc",
                backdropFilter: "blur(4px)",
                lineHeight: 1.1,
              }}
            >
              {durationLabel}
            </span>
          )}
        </div>

        {/* Title, author, site & description */}
        <div className="flex-1 min-w-0 space-y-1">
          <input
            className="win-input w-full"
            value={name}
            onChange={(event) => onNameChange(event.target.value)}
            placeholder={
              previewLoading
                ? (isAudioCollection ? "Fetching track title…" : "Fetching video title…")
                : "Name is picked up automatically when the download starts"
            }
            style={{ fontSize: "12.5px", fontWeight: 600, padding: "4px 8px" }}
            aria-label={isAudioCollection ? "Track title" : "Video title"}
          />
          <div className="flex items-center gap-1.5 min-w-0 flex-wrap" style={{ fontSize: "10.5px", color: "var(--ink-50)" }}>
            {author && (
              <span className="truncate font-medium" style={{ color: "var(--ink-70)", maxWidth: 200 }}>
                {author}
              </span>
            )}
            {author && <span style={{ color: "var(--ink-30)" }}>·</span>}
            <span className="truncate">{providerName}</span>
            {maxAvailableHeight !== null ? (
              <span
                className="px-1.5 py-0.5 rounded text-[9.5px] font-semibold"
                style={{
                  background: "var(--accent-soft)",
                  color: "var(--accent-light)",
                  border: "1px solid var(--accent-line)",
                  lineHeight: 1.1,
                }}
              >
                {t("shellExt.mediaUpToHeight", { height: maxAvailableHeight })}
              </span>
            ) : isAudioCollection && !inspecting ? (
              <span
                className="px-1.5 py-0.5 rounded text-[9.5px] font-semibold"
                style={{
                  background: "var(--accent-soft)",
                  color: "var(--accent-light)",
                  border: "1px solid var(--accent-line)",
                  lineHeight: 1.1,
                }}
              >
                {t("shellExt.mediaAudioOnly")}
              </span>
            ) : inspecting ? (
              <span className="flex items-center gap-1" style={{ fontSize: "10px", color: "var(--ink-40)" }}>
                <span className="spin"><Icon d={ic.refreshCw} size={9} /></span>
                {t("shellExt.mediaCheckingStreams")}
              </span>
            ) : null}
          </div>
          {inspectError && !inspecting && (
            <p className="truncate" style={{ fontSize: "10px", color: "var(--warning)" }} title={inspectError}>
              {/client challenge|captcha|cloudflare|verify you are human/i.test(inspectError)
                ? t("shellExt.mediaAntiBotChallenge")
                : inspectError}
            </p>
          )}
          {description && (
            <p className="truncate" style={{ fontSize: "10px", color: "var(--ink-40)" }} title={description}>
              {description}
            </p>
          )}
        </div>
      </div>

      {/* Unified ProviderTreePicker for albums, playlists, sets, and artist profiles */}
      {inspection?.tree_items && inspection.tree_items.length > 0 ? (
        <div style={{ borderTop: "1px solid var(--line-06)", background: "var(--surface-02)" }}>
          <ProviderTreePicker
            items={inspection.tree_items}
            selectedIds={selectedTreeIds}
            onSelectionChange={handleTreeSelectionChange}
            heading={isAudioCollection ? t("shellExt.mediaAlbumTracks") : t("shellExt.mediaPlaylistItems")}
            itemNoun={isAudioCollection ? t("shellExt.mediaTracksNoun") : t("shellExt.mediaItemsNoun")}
            totalCountHint={inspection.playlist_count}
            embedded
          />
        </div>
      ) : inspection?.is_playlist && inspection.entries && inspection.entries.length > 0 && onSelectedPlaylistUrlsChange ? (
        <div
          className="px-3 py-2 space-y-1.5"
          style={{ borderTop: "1px solid var(--line-06)", background: "var(--surface-02)" }}
        >
          <div className="flex items-center justify-between gap-2">
            <span style={{ fontSize: "10.5px", fontWeight: 600, color: "var(--ink-70)" }}>
              {t("shellExt.mediaPlaylistSelectedSummary", { selected: selectedPlaylistUrls?.length ?? 0, total: inspection.entries.length })}
              {inspection.playlist_count > inspection.entries.length
                ? ` ${t("shellExt.providerShowingFirst", { shown: inspection.entries.length, total: inspection.playlist_count })}`
                : ""}
            </span>
            <div className="flex items-center gap-2">
              <button
                type="button"
                className="underline bg-transparent border-0 cursor-pointer p-0"
                style={{ fontSize: "10px", color: "var(--accent-light)" }}
                onClick={() => onSelectedPlaylistUrlsChange(inspection.entries!.map((e) => e.url))}
              >
                {t("shellExt.all")}
              </button>
              <button
                type="button"
                className="underline bg-transparent border-0 cursor-pointer p-0"
                style={{ fontSize: "10px", color: "var(--ink-50)" }}
                onClick={() => onSelectedPlaylistUrlsChange([])}
              >
                {t("shellExt.none")}
              </button>
            </div>
          </div>
          <div className="max-h-36 overflow-y-auto space-y-1 pr-1">
            {inspection.entries.map((entry, idx) => {
              const checked = (selectedPlaylistUrls || []).includes(entry.url);
              const dur = fmtDuration(entry.duration);
              return (
                <label
                  key={`${entry.id}-${idx}`}
                  className="flex items-center gap-2 px-2 py-1 rounded-md cursor-pointer hover:bg-[var(--surface-05)]"
                  style={{ fontSize: "11px", color: checked ? "var(--ink-85)" : "var(--ink-45)" }}
                >
                  <input
                    type="checkbox"
                    checked={checked}
                    onChange={(e) => {
                      const cur = new Set(selectedPlaylistUrls || []);
                      if (e.target.checked) cur.add(entry.url);
                      else cur.delete(entry.url);
                      onSelectedPlaylistUrlsChange([...cur]);
                    }}
                  />
                  <span className="truncate flex-1">{entry.title}</span>
                  {dur && <span className="shrink-0" style={{ fontSize: "10px", color: "var(--ink-40)" }}>{dur}</span>}
                </label>
              );
            })}
          </div>
        </div>
      ) : null}

      {/* Compact always-visible preset bar */}
      <div
        className="px-3 py-2 flex items-center justify-between gap-2"
        style={{ borderTop: "1px solid var(--line-06)", background: "var(--surface-02)" }}
      >
        <div className="flex items-center gap-2 min-w-0">
          <span style={{ color: "var(--accent-light)" }}>
            <Icon d={ic.sliders} size={13} />
          </span>
          <span className="truncate" style={{ fontSize: "11px", fontWeight: 500, color: "var(--ink-80)" }}>
            {summary}
          </span>
          {isPlaylistUrl && (
            <span
              className="px-1.5 py-0.5 rounded text-[9px] font-semibold shrink-0"
              style={{
                background:
                  inspection?.tree_items?.length || playlist === "all"
                    ? "var(--accent-soft)"
                    : "var(--surface-05)",
                color:
                  inspection?.tree_items?.length || playlist === "all"
                    ? "var(--accent-light)"
                    : "var(--ink-50)",
                border: `1px solid ${
                  inspection?.tree_items?.length || playlist === "all"
                    ? "var(--accent-line)"
                    : "var(--line-09)"
                }`,
              }}
            >
              {inspection?.tree_items?.length
                ? (isAudioCollection
                    ? t("shellExt.mediaAlbumRatio", { selected: selectedTreeIds.length, total: inspection.playlist_count || selectedTreeIds.length })
                    : t("shellExt.mediaPlaylistRatio", { selected: selectedTreeIds.length, total: inspection.playlist_count || selectedTreeIds.length }))
                : playlist === "all"
                ? (inspection?.playlist_count
                    ? t("shellExt.mediaPlaylistCount", { count: inspection.playlist_count })
                    : t("shellExt.mediaPlaylist"))
                : isAudioCollection
                ? t("shellExt.mediaSingleTrack")
                : t("shellExt.mediaSingleVideo")}
            </span>
          )}
          {caps && !caps.ffmpeg_available && (
            <span
              className="px-1.5 py-0.5 rounded text-[9px] font-semibold shrink-0"
              title={t("shellExt.mediaInstallFfmpegTitle")}
              style={{ background: "rgba(245,158,11,0.14)", color: "var(--warning)", border: "1px solid rgba(245,158,11,0.3)" }}
            >
              {t("shellExt.mediaNoFfmpeg")}
            </span>
          )}
        </div>
        <button
          type="button"
          className="ui-btn shrink-0 flex items-center gap-1"
          style={{ fontSize: "11px", padding: "3px 9px" }}
          onClick={() => setExpanded((v) => !v)}
          aria-expanded={expanded}
        >
          <span>{expanded ? t("shellExt.mediaHideOptions") : t("shellExt.mediaOptions")}</span>
          <span style={{ display: "inline-flex", transform: expanded ? "rotate(180deg)" : undefined, transition: "transform 150ms ease" }}>
            <Icon d={ic.chevronDown} size={11} />
          </span>
        </button>
      </div>

      {/* Collapsible inline options drawer */}
      {expanded && (
        <div
          className="px-3 pb-3 pt-2.5 space-y-3"
          style={{ borderTop: "1px solid var(--line-06)", background: "var(--surface-02)" }}
        >
          {/* Mode segmented control (hidden for inherently audio-only sites) */}
          {!isAudioCollection && (
            <div className="flex items-center justify-between gap-2">
              <div
                className="inline-flex rounded-lg p-0.5"
                style={{ background: "var(--surface-04)", border: "1px solid var(--line-07)" }}
                role="radiogroup"
                aria-label={t("shellExt.mediaModeAria")}
              >
                {(
                  [
                    ["video_audio", t("shellExt.mediaVideoAudio")],
                    ["audio_only", t("shellExt.mediaAudioOnly")],
                    ["video_only", t("shellExt.mediaVideoOnly")],
                  ] as Array<[MediaMode, string]>
                ).map(([value, label]) => {
                  const active = mode === value;
                  return (
                    <button
                      key={value}
                      type="button"
                      role="radio"
                      aria-checked={active}
                      onClick={() => patch({ mediaMode: value })}
                      className={`px-2.5 py-1 rounded-md transition-colors cursor-pointer ${
                        active ? "" : "hover:bg-[var(--surface-06)]"
                      }`}
                      style={{
                        fontSize: "11px",
                        fontWeight: active ? 600 : 500,
                        background: active ? "var(--accent-soft)" : undefined,
                        color: active ? "var(--accent-light)" : "var(--ink-50)",
                        border: active ? "1px solid var(--accent-line)" : "1px solid transparent",
                        cursor: "pointer",
                      }}
                    >
                      {label}
                    </button>
                  );
                })}
              </div>

              {inspection?.available_heights && inspection.available_heights.length > 0 && (
                <span className="truncate text-[10px]" style={{ color: "var(--ink-45)" }}>
                  {inspection.available_heights.slice(0, 5).map((h) => `${h}p`).join(" · ")}
                </span>
              )}
            </div>
          )}

          {/* Dynamic 2-column format controls */}
          {effectiveMode !== "audio_only" ? (
            <div className="grid grid-cols-2 gap-2.5">
              <label className="block">
                <span className="block mb-1" style={{ fontSize: "10px", fontWeight: 600, color: "var(--ink-50)" }}>
                  {t("shellExt.mediaMaxQuality")}
                </span>
                <select
                  className="win-select w-full"
                  style={{ fontSize: "11.5px" }}
                  value={maxRes}
                  onChange={(e) => patch({ mediaMaxResolution: e.target.value as MediaMaxResolution })}
                >
                  {RES_OPTIONS.map((opt) => {
                    const unavailable = maxAvailableHeight !== null && opt.height !== null && opt.height > maxAvailableHeight;
                    return (
                      <option key={opt.value} value={opt.value} disabled={unavailable && maxRes !== opt.value}>
                        {opt.label}{unavailable ? ` ${t("shellExt.mediaNotAvailable")}` : ""}
                      </option>
                    );
                  })}
                </select>
              </label>

              <label className="block">
                <span className="block mb-1" style={{ fontSize: "10px", fontWeight: 600, color: "var(--ink-50)" }}>
                  {t("shellExt.mediaContainer")}
                </span>
                <select
                  className="win-select w-full"
                  style={{ fontSize: "11.5px" }}
                  value={container}
                  onChange={(e) => patch({ mediaContainer: e.target.value as MediaContainer })}
                >
                  <option value="auto">{t("shellExt.mediaContainerAuto")}</option>
                  <option value="mp4" disabled={!ffOk && container !== "mp4"}>{t("shellExt.mediaContainerMp4")}{!ffOk ? ` ${t("shellExt.mediaNeedsFfmpegSuffix")}` : ""}</option>
                  <option value="mkv" disabled={!ffOk && container !== "mkv"}>{t("shellExt.mediaContainerMkv")}{!ffOk ? ` ${t("shellExt.mediaNeedsFfmpegSuffix")}` : ""}</option>
                  <option value="webm" disabled={!ffOk && container !== "webm"}>{t("shellExt.mediaContainerWebm")}{!ffOk ? ` ${t("shellExt.mediaNeedsFfmpegSuffix")}` : ""}</option>
                </select>
              </label>
            </div>
          ) : (
            <div className={`grid gap-2.5 ${showBitrate ? "grid-cols-2" : "grid-cols-1"}`}>
              <label className="block">
                <span className="block mb-1" style={{ fontSize: "10px", fontWeight: 600, color: "var(--ink-50)" }}>
                  {t("shellExt.mediaAudioFormat")}
                </span>
                <select
                  className="win-select w-full"
                  style={{ fontSize: "11.5px" }}
                  value={audioFmt}
                  onChange={(e) =>
                    patch({
                      mediaAudioFormat: e.target.value as MediaAudioFormat,
                      ...(isAudioCollection ? { mediaMode: "audio_only" } : {}),
                    })
                  }
                >
                  <option value="best">{t("shellExt.mediaAudioBest")}</option>
                  <option value="mp3" disabled={!ffOk && audioFmt !== "mp3"}>{t("shellExt.mediaAudioMp3")}{!ffOk ? ` ${t("shellExt.mediaNeedsFfmpegSuffix")}` : ""}</option>
                  <option value="m4a" disabled={!ffOk && audioFmt !== "m4a"}>{t("shellExt.mediaAudioM4a")}{!ffOk ? ` ${t("shellExt.mediaNeedsFfmpegSuffix")}` : ""}</option>
                  <option value="flac" disabled={!ffOk && audioFmt !== "flac"}>{t("shellExt.mediaAudioFlac")}{!ffOk ? ` ${t("shellExt.mediaNeedsFfmpegSuffix")}` : ""}</option>
                  <option value="opus" disabled={!ffOk && audioFmt !== "opus"}>{t("shellExt.mediaAudioOpus")}{!ffOk ? ` ${t("shellExt.mediaNeedsFfmpegSuffix")}` : ""}</option>
                </select>
              </label>

              {showBitrate && (
                <label className="block">
                  <span className="block mb-1" style={{ fontSize: "10px", fontWeight: 600, color: "var(--ink-50)" }}>
                    {t("shellExt.mediaBitrate")}
                  </span>
                  <select
                    className="win-select w-full"
                    style={{ fontSize: "11.5px" }}
                    value={audioBitrate}
                    onChange={(e) => patch({ mediaAudioBitrate: e.target.value as MediaAudioBitrate })}
                  >
                    <option value="320">{t("shellExt.mediaBitrateKbps", { rate: 320 })}</option>
                    <option value="192">{t("shellExt.mediaBitrateKbps", { rate: 192 })}</option>
                    <option value="128">{t("shellExt.mediaBitrateKbps", { rate: 128 })}</option>
                  </select>
                </label>
              )}
            </div>
          )}

          {/* Contextual toggles row */}
          <div className="flex flex-wrap items-center gap-x-4 gap-y-2 pt-0.5">
            {effectiveMode !== "audio_only" && (
              <label className="flex items-center gap-1.5" style={{ fontSize: "11px", color: "var(--ink-60)" }}>
                <span>{t("shellExt.mediaSubtitlesLabel")}</span>
                <select
                  className="win-select"
                  style={{ fontSize: "11px", padding: "2px 6px" }}
                  value={subtitles}
                  onChange={(e) => patch({ mediaSubtitles: e.target.value as MediaSubtitlesMode })}
                >
                  <option value="off">{t("shellExt.mediaSubtitlesOff")}</option>
                  <option value="embed" disabled={!ffOk && subtitles !== "embed"}>{t("shellExt.mediaSubtitlesEmbed")}</option>
                  <option value="sidecar">{t("shellExt.mediaSubtitlesSeparate")}</option>
                </select>
              </label>
            )}

            <label
              className="flex items-center gap-1.5 cursor-pointer"
              style={{ fontSize: "11px", color: ffOk ? "var(--ink-70)" : "var(--ink-35)" }}
              title={ffOk ? t("shellExt.mediaEmbedMetadataTitle") : t("shellExt.mediaRequiresFfmpeg")}
            >
              <input
                type="checkbox"
                checked={embedMeta && ffOk}
                disabled={!ffOk}
                onChange={(e) => patch({ mediaEmbedMetadata: e.target.checked })}
              />
              <span>{t("shellExt.mediaEmbedMetadata")}</span>
            </label>

            {/^(?:https?:\/\/)?(?:[\w-]+\.)*(?:youtube\.com|youtu\.be)\//i.test(url.trim()) && (
              <label
                className="flex items-center gap-1.5 cursor-pointer"
                style={{ fontSize: "11px", color: ffOk ? "var(--ink-70)" : "var(--ink-35)" }}
                title={ffOk ? t("settingsExt.mediaSkipSponsorsSub") : t("shellExt.mediaRequiresFfmpeg")}
              >
                <input
                  type="checkbox"
                  checked={(options.mediaSkipSponsors ?? false) && ffOk}
                  disabled={!ffOk}
                  onChange={(e) => patch({ mediaSkipSponsors: e.target.checked })}
                />
                <span>{t("settingsExt.mediaSkipSponsors")}</span>
              </label>
            )}

            <label
              className="flex items-center gap-1.5 cursor-pointer"
              style={{ fontSize: "11px", color: isPlaylistUrl ? "var(--accent-light)" : "var(--ink-70)" }}
            >
              <input
                type="checkbox"
                checked={playlist === "all"}
                onChange={(e) => patch({ mediaPlaylist: e.target.checked ? "all" : "single" })}
              />
              <span>{t("shellExt.mediaDownloadFullPlaylist")}</span>
            </label>
          </div>

          {caps && !caps.ffmpeg_available && (
            <MediaSetup compact caps={caps} refresh={refreshTools} />
          )}

          {/* Footer: Save as default + link to full Media Settings */}
          <div
            className="pt-2 flex items-center justify-between gap-2"
            style={{ borderTop: "1px solid var(--line-06)" }}
          >
            <label className="flex items-center gap-1.5 cursor-pointer" style={{ fontSize: "11px", color: "var(--ink-70)" }}>
              <input
                type="checkbox"
                checked={saveAsDefault}
                onChange={(e) => onSaveAsDefaultChange(e.target.checked)}
              />
              <span>{t("shellExt.mediaSaveAsDefault")}</span>
            </label>

            {onOpenMediaSettings && (
              <button
                type="button"
                className="underline bg-transparent border-0 cursor-pointer p-0"
                style={{ fontSize: "10.5px", color: "var(--accent-light)" }}
                onClick={onOpenMediaSettings}
              >
                {t("shellExt.mediaSettingsLink")}
              </button>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
