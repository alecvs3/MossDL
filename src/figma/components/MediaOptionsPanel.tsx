import React, { useEffect, useMemo, useState } from "react";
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
} from "../../api";
import { Icon, ic } from "../icons";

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
  return lower.includes("list=") || lower.includes("/playlist") || lower.includes("/sets/");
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

function summarizeOptions(opts: MediaOptions, ffOk: boolean): string {
  const mode = opts.mediaMode ?? "video_audio";
  if (mode === "audio_only") {
    const fmt = (opts.mediaAudioFormat ?? "best").toUpperCase();
    const label = fmt === "BEST" ? "Best audio" : fmt;
    const br = ["MP3", "M4A", "OPUS"].includes(fmt) && ffOk ? ` · ${opts.mediaAudioBitrate ?? "192"}k` : "";
    return `Audio only · ${label}${br}`;
  }
  const res = opts.mediaMaxResolution ?? "best";
  const resLabel = res === "best" ? "Best available" : `${res}p`;
  const cont = opts.mediaContainer ?? "auto";
  const contLabel = cont === "auto" ? "Auto" : cont.toUpperCase();
  const modeLabel = mode === "video_only" ? "Video only" : "Video + Audio";
  return `${resLabel} · ${contLabel} · ${modeLabel}`;
}

export function MediaOptionsPanel({
  url,
  name,
  onNameChange,
  options,
  onChange,
  saveAsDefault,
  onSaveAsDefaultChange,
  selectedPlaylistUrls,
  onSelectedPlaylistUrlsChange,
  onDiscoveredTitle,
  onOpenMediaSettings,
}: {
  url: string;
  name: string;
  onNameChange: (value: string) => void;
  options: MediaOptions;
  onChange: (next: MediaOptions) => void;
  saveAsDefault: boolean;
  onSaveAsDefaultChange: (value: boolean) => void;
  selectedPlaylistUrls?: string[] | null;
  onSelectedPlaylistUrlsChange?: (urls: string[] | null) => void;
  onDiscoveredTitle?: (title: string) => void;
  onOpenMediaSettings?: () => void;
}) {
  const [expanded, setExpanded] = useState(false);
  const [caps, setCaps] = useState<MediaCapabilities | null>(null);
  const [preview, setPreview] = useState<MediaPreview | null>(null);
  const [previewLoading, setPreviewLoading] = useState(false);
  const [inspecting, setInspecting] = useState(false);
  const [inspection, setInspection] = useState<MediaInspection | null>(null);

  useEffect(() => {
    let alive = true;
    getMediaCapabilities(options.mediaFfmpegPath)
      .then((res) => { if (alive) setCaps(res); })
      .catch(() => { if (alive) setCaps(null); });
    return () => { alive = false; };
  }, [options.mediaFfmpegPath]);

  // 2-stage progressive hydration (strictly sequential so media_inspect never
  // blocks media_preview in Python's single-threaded JSON-RPC loop):
  // Stage 1 (~150-350ms): fast oEmbed preview (thumbnail, title, author, description)
  // Stage 2 (~1.5-2.5s): background yt-dlp stream inspection (cached for Download click)
  useEffect(() => {
    let alive = true;
    setPreview(null);
    setInspection(null);
    setPreviewLoading(true);
    setInspecting(false);

    (async () => {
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

      if (!alive) return;
      setInspecting(true);
      try {
        const res = await inspectMedia(url, options);
        if (alive && res) {
          setInspection(res);
          if (res.title && onDiscoveredTitle) onDiscoveredTitle(res.title);
          if (res.is_playlist && res.entries && res.entries.length > 0 && onSelectedPlaylistUrlsChange) {
            const initial = res.entries.slice(0, res.entries.length <= 30 ? res.entries.length : 10).map((e) => e.url);
            onSelectedPlaylistUrlsChange(initial);
          } else if (onSelectedPlaylistUrlsChange) {
            onSelectedPlaylistUrlsChange(null);
          }
        }
      } catch {
        // Non-fatal: Download still resolves fresh if needed.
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
  const showBitrate = mode === "audio_only" && ["mp3", "m4a", "opus"].includes(audioFmt) && ffOk;
  const summary = useMemo(() => summarizeOptions(options, ffOk), [options, ffOk]);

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
            border: "1px solid var(--line-08)",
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
            placeholder={previewLoading ? "Fetching video title…" : "Name is picked up automatically when the download starts"}
            style={{ fontSize: "12.5px", fontWeight: 600, padding: "4px 8px" }}
            aria-label="Video title"
          />
          <div className="flex items-center gap-1.5 min-w-0 flex-wrap" style={{ fontSize: "10.5px", color: "var(--ink-55)" }}>
            {author && (
              <span className="truncate font-medium" style={{ color: "var(--ink-75)", maxWidth: 200 }}>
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
                Up to {maxAvailableHeight}p
              </span>
            ) : inspecting ? (
              <span className="flex items-center gap-1" style={{ fontSize: "10px", color: "var(--ink-40)" }}>
                <span className="spin"><Icon d={ic.refreshCw} size={9} /></span>
                Checking streams…
              </span>
            ) : null}
          </div>
          {description && (
            <p className="truncate" style={{ fontSize: "10px", color: "var(--ink-40)" }} title={description}>
              {description}
            </p>
          )}
        </div>
      </div>

      {/* Selectable track/video list when yt-dlp detects a playlist, set, or artist profile */}
      {inspection?.is_playlist && inspection.entries && inspection.entries.length > 0 && onSelectedPlaylistUrlsChange && (
        <div
          className="px-3 py-2 space-y-1.5"
          style={{ borderTop: "1px solid var(--line-06)", background: "var(--surface-02)" }}
        >
          <div className="flex items-center justify-between gap-2">
            <span style={{ fontSize: "10.5px", fontWeight: 600, color: "var(--ink-75)" }}>
              {selectedPlaylistUrls?.length ?? 0} of {inspection.entries.length}
              {inspection.playlist_count > inspection.entries.length ? ` (showing first ${inspection.entries.length} of ${inspection.playlist_count})` : ""} items selected
            </span>
            <div className="flex items-center gap-2">
              <button
                type="button"
                className="underline bg-transparent border-0 cursor-pointer p-0"
                style={{ fontSize: "10px", color: "var(--accent-light)" }}
                onClick={() => onSelectedPlaylistUrlsChange(inspection.entries!.map((e) => e.url))}
              >
                All
              </button>
              <button
                type="button"
                className="underline bg-transparent border-0 cursor-pointer p-0"
                style={{ fontSize: "10px", color: "var(--ink-50)" }}
                onClick={() => onSelectedPlaylistUrlsChange([])}
              >
                None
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
      )}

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
                background: playlist === "all" ? "var(--accent-soft)" : "var(--surface-05)",
                color: playlist === "all" ? "var(--accent-light)" : "var(--ink-50)",
                border: `1px solid ${playlist === "all" ? "var(--accent-line)" : "var(--line-08)"}`,
              }}
            >
              {playlist === "all"
                ? `Playlist${inspection?.playlist_count ? ` (${inspection.playlist_count})` : ""}`
                : "Single video"}
            </span>
          )}
          {caps && !caps.ffmpeg_available && (
            <span
              className="px-1.5 py-0.5 rounded text-[9px] font-semibold shrink-0"
              title="Install FFmpeg to unlock HD/4K DASH muxing and audio conversion"
              style={{ background: "rgba(245,158,11,0.14)", color: "#fbbf24", border: "1px solid rgba(245,158,11,0.3)" }}
            >
              No FFmpeg
            </span>
          )}
        </div>
        <button
          type="button"
          className="win-btn shrink-0 flex items-center gap-1"
          style={{ fontSize: "11px", padding: "3px 9px" }}
          onClick={() => setExpanded((v) => !v)}
          aria-expanded={expanded}
        >
          <span>{expanded ? "Hide options" : "Options"}</span>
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
          {/* Mode segmented control */}
          <div className="flex items-center justify-between gap-2">
            <div
              className="inline-flex rounded-lg p-0.5"
              style={{ background: "var(--surface-04)", border: "1px solid var(--line-07)" }}
              role="radiogroup"
              aria-label="Media mode"
            >
              {(
                [
                  ["video_audio", "Video + Audio"],
                  ["audio_only", "Audio only"],
                  ["video_only", "Video only"],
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
                    className="px-2.5 py-1 rounded-md transition-colors"
                    style={{
                      fontSize: "11px",
                      fontWeight: active ? 600 : 500,
                      background: active ? "var(--accent-soft)" : "transparent",
                      color: active ? "var(--accent-light)" : "var(--ink-55)",
                      border: active ? "1px solid var(--accent-line)" : "1px solid transparent",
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

          {/* Dynamic 2-column format controls */}
          {mode !== "audio_only" ? (
            <div className="grid grid-cols-2 gap-2.5">
              <label className="block">
                <span className="block mb-1" style={{ fontSize: "10px", fontWeight: 600, color: "var(--ink-50)" }}>
                  Max quality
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
                        {opt.label}{unavailable ? " (not available)" : ""}
                      </option>
                    );
                  })}
                </select>
              </label>

              <label className="block">
                <span className="block mb-1" style={{ fontSize: "10px", fontWeight: 600, color: "var(--ink-50)" }}>
                  Container
                </span>
                <select
                  className="win-select w-full"
                  style={{ fontSize: "11.5px" }}
                  value={container}
                  onChange={(e) => patch({ mediaContainer: e.target.value as MediaContainer })}
                >
                  <option value="auto">Auto (best)</option>
                  <option value="mp4" disabled={!ffOk && container !== "mp4"}>MP4 (compatible){!ffOk ? " — needs FFmpeg" : ""}</option>
                  <option value="mkv" disabled={!ffOk && container !== "mkv"}>MKV (lossless){!ffOk ? " — needs FFmpeg" : ""}</option>
                  <option value="webm" disabled={!ffOk && container !== "webm"}>WebM{!ffOk ? " — needs FFmpeg" : ""}</option>
                </select>
              </label>
            </div>
          ) : (
            <div className={`grid gap-2.5 ${showBitrate ? "grid-cols-2" : "grid-cols-1"}`}>
              <label className="block">
                <span className="block mb-1" style={{ fontSize: "10px", fontWeight: 600, color: "var(--ink-50)" }}>
                  Audio format
                </span>
                <select
                  className="win-select w-full"
                  style={{ fontSize: "11.5px" }}
                  value={audioFmt}
                  onChange={(e) => patch({ mediaAudioFormat: e.target.value as MediaAudioFormat })}
                >
                  <option value="best">Best (original stream)</option>
                  <option value="mp3" disabled={!ffOk && audioFmt !== "mp3"}>MP3{!ffOk ? " — needs FFmpeg" : ""}</option>
                  <option value="m4a" disabled={!ffOk && audioFmt !== "m4a"}>M4A (AAC){!ffOk ? " — needs FFmpeg" : ""}</option>
                  <option value="flac" disabled={!ffOk && audioFmt !== "flac"}>FLAC (lossless){!ffOk ? " — needs FFmpeg" : ""}</option>
                  <option value="opus" disabled={!ffOk && audioFmt !== "opus"}>Opus{!ffOk ? " — needs FFmpeg" : ""}</option>
                </select>
              </label>

              {showBitrate && (
                <label className="block">
                  <span className="block mb-1" style={{ fontSize: "10px", fontWeight: 600, color: "var(--ink-50)" }}>
                    Bitrate
                  </span>
                  <select
                    className="win-select w-full"
                    style={{ fontSize: "11.5px" }}
                    value={audioBitrate}
                    onChange={(e) => patch({ mediaAudioBitrate: e.target.value as MediaAudioBitrate })}
                  >
                    <option value="320">320 kbps</option>
                    <option value="192">192 kbps</option>
                    <option value="128">128 kbps</option>
                  </select>
                </label>
              )}
            </div>
          )}

          {/* Contextual toggles row */}
          <div className="flex flex-wrap items-center gap-x-4 gap-y-2 pt-0.5">
            {mode !== "audio_only" && (
              <label className="flex items-center gap-1.5" style={{ fontSize: "11px", color: "var(--ink-65)" }}>
                <span>Subtitles:</span>
                <select
                  className="win-select"
                  style={{ fontSize: "11px", padding: "2px 6px" }}
                  value={subtitles}
                  onChange={(e) => patch({ mediaSubtitles: e.target.value as MediaSubtitlesMode })}
                >
                  <option value="off">Off</option>
                  <option value="embed" disabled={!ffOk && subtitles !== "embed"}>Embed</option>
                  <option value="sidecar">Separate</option>
                </select>
              </label>
            )}

            <label
              className="flex items-center gap-1.5 cursor-pointer"
              style={{ fontSize: "11px", color: ffOk ? "var(--ink-70)" : "var(--ink-35)" }}
              title={ffOk ? "Write title & creator tags into the muxed file" : "Requires FFmpeg"}
            >
              <input
                type="checkbox"
                checked={embedMeta && ffOk}
                disabled={!ffOk}
                onChange={(e) => patch({ mediaEmbedMetadata: e.target.checked })}
              />
              <span>Embed metadata</span>
            </label>

            <label
              className="flex items-center gap-1.5 cursor-pointer"
              style={{ fontSize: "11px", color: isPlaylistUrl ? "var(--accent-light)" : "var(--ink-70)" }}
            >
              <input
                type="checkbox"
                checked={playlist === "all"}
                onChange={(e) => patch({ mediaPlaylist: e.target.checked ? "all" : "single" })}
              />
              <span>Download full playlist</span>
            </label>
          </div>

          {caps && !caps.ffmpeg_available && (
            <div
              className="rounded-lg px-2.5 py-1.5"
              style={{ fontSize: "10.5px", background: "rgba(245,158,11,0.1)", border: "1px solid rgba(245,158,11,0.28)", color: "#fbbf24" }}
            >
              FFmpeg wasn&apos;t found — downloads use single-file streams (up to 360p on YouTube). Install FFmpeg or set its path in Media settings to unlock 1080p/4K and audio conversion.
            </div>
          )}

          {/* Footer: Save as default + link to full Media Settings */}
          <div
            className="pt-2 flex items-center justify-between gap-2"
            style={{ borderTop: "1px solid var(--line-06)" }}
          >
            <label className="flex items-center gap-1.5 cursor-pointer" style={{ fontSize: "11px", color: "var(--ink-75)" }}>
              <input
                type="checkbox"
                checked={saveAsDefault}
                onChange={(e) => onSaveAsDefaultChange(e.target.checked)}
              />
              <span>Save as default for future videos</span>
            </label>

            {onOpenMediaSettings && (
              <button
                type="button"
                className="underline bg-transparent border-0 cursor-pointer p-0"
                style={{ fontSize: "10.5px", color: "var(--accent-light)" }}
                onClick={onOpenMediaSettings}
              >
                Media settings…
              </button>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
