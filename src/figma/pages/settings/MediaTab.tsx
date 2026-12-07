import React, { useCallback, useEffect, useState } from "react";
import { getMediaCapabilities, updateYtdlp, type MediaCapabilities } from "../../../api";
import type { AppSettings, SettingsTab } from "../../types";
import { SectionLabel, SettingRow, Toggle } from "../../ui/SettingsControls";
import { toast } from "../../ui/Toasts";

export function MediaTab({
  settings,
  onSettingChange,
}: {
  settings: AppSettings;
  onSettingChange?: (tab: SettingsTab, key: string, value: string | boolean) => void;
}) {
  const mode = settings.mediaMode ?? "video_audio";
  const maxRes = settings.mediaMaxResolution ?? "best";
  const container = settings.mediaContainer ?? "auto";
  const audioFmt = settings.mediaAudioFormat ?? "best";
  const audioBitrate = settings.mediaAudioBitrate ?? "192";
  const subtitles = settings.mediaSubtitles ?? "off";
  const subLang = settings.mediaSubtitleLang ?? "en";
  const embedMeta = settings.mediaEmbedMetadata ?? true;
  const playlist = settings.mediaPlaylist ?? "single";
  const ffmpegPath = settings.mediaFfmpegPath ?? "";
  const cookiesBrowser = settings.mediaCookiesBrowser ?? "";

  const [caps, setCaps] = useState<MediaCapabilities | null>(null);
  const [checking, setChecking] = useState(false);
  const [updatingYtdlp, setUpdatingYtdlp] = useState(false);

  const refreshCaps = useCallback(async (customPath?: string) => {
    setChecking(true);
    try {
      const next = await getMediaCapabilities(customPath ?? ffmpegPath);
      setCaps(next);
    } catch {
      setCaps(null);
    } finally {
      setChecking(false);
    }
  }, [ffmpegPath]);

  useEffect(() => {
    void refreshCaps(ffmpegPath);
  }, [ffmpegPath, refreshCaps]);

  const set = (key: string, value: string | boolean) => onSettingChange?.("media", key, value);
  const ffOk = caps?.ffmpeg_available ?? true;
  const showBitrate = mode === "audio_only" && ["mp3", "m4a", "opus"].includes(audioFmt);

  return (
    <div>
      <SectionLabel title="Default Format & Quality" />
      <p className="mb-3" style={{ fontSize: "11px", color: "var(--ink-40)" }}>
        Applied automatically to YouTube and 1,800+ video &amp; audio sites. Override any of these per download inside the Add Download dialog.
      </p>

      <SettingRow
        label="Default media mode"
        sub="Download full video with audio, audio track only, or video only"
      >
        <select
          className="win-select"
          value={mode}
          onChange={(e) => set("mediaMode", e.target.value)}
        >
          <option value="video_audio">Video + Audio</option>
          <option value="audio_only">Audio only</option>
          <option value="video_only">Video only</option>
        </select>
      </SettingRow>

      {mode !== "audio_only" && (
        <SettingRow
          label="Preferred max resolution"
          sub={ffOk ? "Highest available stream up to this resolution" : "Single-file streams only until FFmpeg is installed (up to 360p on YouTube)"}
        >
          <select
            className="win-select"
            value={maxRes}
            onChange={(e) => set("mediaMaxResolution", e.target.value)}
          >
            <option value="best">Best available</option>
            <option value="2160">2160p (4K)</option>
            <option value="1440">1440p (2K)</option>
            <option value="1080">1080p (Full HD)</option>
            <option value="720">720p (HD)</option>
            <option value="480">480p</option>
            <option value="360">360p</option>
          </select>
        </SettingRow>
      )}

      {mode !== "audio_only" && (
        <SettingRow
          label="Preferred container"
          sub="Auto keeps the highest-quality native container; MP4 maximizes device compatibility"
        >
          <select
            className="win-select"
            value={container}
            onChange={(e) => set("mediaContainer", e.target.value)}
          >
            <option value="auto">Auto (best)</option>
            <option value="mp4" disabled={!ffOk && container !== "mp4"}>MP4 (compatible){!ffOk ? " — needs FFmpeg" : ""}</option>
            <option value="mkv" disabled={!ffOk && container !== "mkv"}>MKV (lossless){!ffOk ? " — needs FFmpeg" : ""}</option>
            <option value="webm" disabled={!ffOk && container !== "webm"}>WebM{!ffOk ? " — needs FFmpeg" : ""}</option>
          </select>
        </SettingRow>
      )}

      {mode === "audio_only" && (
        <SettingRow
          label="Audio format"
          sub="Best downloads the original stream with zero re-encoding"
        >
          <select
            className="win-select"
            value={audioFmt}
            onChange={(e) => set("mediaAudioFormat", e.target.value)}
          >
            <option value="best">Best (original)</option>
            <option value="mp3" disabled={!ffOk && audioFmt !== "mp3"}>MP3{!ffOk ? " — needs FFmpeg" : ""}</option>
            <option value="m4a" disabled={!ffOk && audioFmt !== "m4a"}>M4A (AAC){!ffOk ? " — needs FFmpeg" : ""}</option>
            <option value="flac" disabled={!ffOk && audioFmt !== "flac"}>FLAC (lossless){!ffOk ? " — needs FFmpeg" : ""}</option>
            <option value="opus" disabled={!ffOk && audioFmt !== "opus"}>Opus{!ffOk ? " — needs FFmpeg" : ""}</option>
          </select>
        </SettingRow>
      )}

      {showBitrate && (
        <SettingRow
          label="Audio bitrate"
          sub="Target bitrate when transcoding audio with FFmpeg"
        >
          <select
            className="win-select"
            value={audioBitrate}
            onChange={(e) => set("mediaAudioBitrate", e.target.value)}
          >
            <option value="320">320 kbps</option>
            <option value="192">192 kbps</option>
            <option value="128">128 kbps</option>
          </select>
        </SettingRow>
      )}

      <SectionLabel title="Packaging & Playlists" />

      <SettingRow
        label="Subtitles"
        sub="Download captions when available on the video"
      >
        <select
          className="win-select"
          value={subtitles}
          onChange={(e) => set("mediaSubtitles", e.target.value)}
        >
          <option value="off">Off</option>
          <option value="embed" disabled={!ffOk && subtitles !== "embed"}>Embed in video{!ffOk ? " — needs FFmpeg" : ""}</option>
          <option value="sidecar">Save alongside video</option>
        </select>
      </SettingRow>

      {subtitles !== "off" && (
        <SettingRow
          label="Subtitle languages"
          sub="Comma-separated language codes (for example: en, es, ja)"
        >
          <input
            className="win-input"
            style={{ width: "140px", fontSize: "12px" }}
            value={subLang}
            onChange={(e) => set("mediaSubtitleLang", e.target.value)}
            placeholder="en"
          />
        </SettingRow>
      )}

      <SettingRow
        label="Embed metadata & title"
        sub={ffOk ? "Write video title and creator tags into the muxed file" : "Requires FFmpeg"}
      >
        <Toggle
          on={embedMeta && ffOk}
          onToggle={() => { if (ffOk) set("mediaEmbedMetadata", !embedMeta); }}
        />
      </SettingRow>

      <SettingRow
        label="Playlist links"
        sub="Whether a video URL with a playlist parameter downloads only that video or the whole list"
      >
        <select
          className="win-select"
          value={playlist}
          onChange={(e) => set("mediaPlaylist", e.target.value)}
        >
          <option value="single">Single video only</option>
          <option value="all">Full playlist</option>
        </select>
      </SettingRow>

      <SectionLabel title="Tools & Authentication" />

      <SettingRow
        label="FFmpeg"
        sub={
          caps?.ffmpeg_available
            ? `Detected (${caps.ffmpeg_version || "ready"}) — HD/4K DASH muxing and audio conversion enabled`
            : "Not found on PATH — install FFmpeg or enter its path to unlock 1080p/4K muxing and audio conversion"
        }
      >
        <div className="flex items-center gap-2">
          <span
            className="px-2 py-0.5 rounded-full"
            style={{
              fontSize: "10px",
              fontWeight: 600,
              background: caps?.ffmpeg_available ? "rgba(34,197,94,0.14)" : "rgba(245,158,11,0.15)",
              color: caps?.ffmpeg_available ? "#4ade80" : "#fbbf24",
              border: `1px solid ${caps?.ffmpeg_available ? "rgba(34,197,94,0.28)" : "rgba(245,158,11,0.3)"}`,
            }}
          >
            {checking ? "Checking…" : caps?.ffmpeg_available ? "Ready" : "Missing"}
          </span>
          <input
            className="win-input"
            style={{ width: "170px", fontSize: "11px" }}
            value={ffmpegPath}
            onChange={(e) => set("mediaFfmpegPath", e.target.value)}
            placeholder="Auto-detect on PATH"
          />
          <button
            type="button"
            className="win-btn"
            style={{ fontSize: "11px", padding: "4px 10px" }}
            onClick={() => void refreshCaps(ffmpegPath)}
            disabled={checking}
          >
            Check
          </button>
        </div>
      </SettingRow>

      <SettingRow
        label="yt-dlp extractor engine"
        sub={
          caps?.ytdlp_available
            ? caps.ytdlp_stale
              ? `Version ${caps.ytdlp_version} (${caps.ytdlp_age_days} days old) — update recommended for YouTube & streaming sites`
              : `Version ${caps.ytdlp_version || "installed"} · 1,800+ streaming sites supported`
            : "yt-dlp Python module not found"
        }
      >
        <div className="flex items-center gap-2">
          <span
            className="px-2 py-0.5 rounded-full"
            style={{
              fontSize: "10px",
              fontWeight: 600,
              background: !caps?.ytdlp_available
                ? "rgba(239,68,68,0.14)"
                : caps.ytdlp_stale
                ? "rgba(245,158,11,0.15)"
                : "var(--accent-soft)",
              color: !caps?.ytdlp_available
                ? "#f87171"
                : caps.ytdlp_stale
                ? "#fbbf24"
                : "var(--accent-light)",
              border: `1px solid ${
                !caps?.ytdlp_available
                  ? "rgba(239,68,68,0.28)"
                  : caps.ytdlp_stale
                  ? "rgba(245,158,11,0.3)"
                  : "var(--accent-line)"
              }`,
            }}
          >
            {!caps?.ytdlp_available
              ? "Unavailable"
              : caps.ytdlp_stale
              ? `v${caps.ytdlp_version} (Outdated)`
              : `v${caps.ytdlp_version || "OK"}`}
          </span>
          <button
            type="button"
            className="win-btn"
            style={{ fontSize: "11px", padding: "4px 10px" }}
            disabled={updatingYtdlp}
            onClick={async () => {
              setUpdatingYtdlp(true);
              try {
                const res = await updateYtdlp();
                await refreshCaps(ffmpegPath);
                if (res.updated) {
                  toast(`Updated yt-dlp to v${res.version}. Restart MossDL to apply.`, { tone: "ok" });
                } else {
                  toast(`yt-dlp is already up to date (v${res.version || "latest"}).`);
                }
              } catch (err) {
                toast(err instanceof Error ? err.message : "Could not update yt-dlp", { tone: "danger" });
              } finally {
                setUpdatingYtdlp(false);
              }
            }}
          >
            {updatingYtdlp ? "Updating…" : "Update yt-dlp"}
          </button>
        </div>
      </SettingRow>

      <SettingRow
        label="Browser cookies for media"
        sub="Optional browser profile for age-gated, private, or member-only videos"
      >
        <select
          className="win-select"
          value={cookiesBrowser}
          onChange={(e) => set("mediaCookiesBrowser", e.target.value)}
        >
          <option value="">None (anonymous)</option>
          <option value="chrome">Google Chrome</option>
          <option value="edge">Microsoft Edge</option>
          <option value="firefox">Mozilla Firefox</option>
          <option value="brave">Brave</option>
        </select>
      </SettingRow>
    </div>
  );
}
