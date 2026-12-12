import React, { useCallback, useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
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
  const { t } = useTranslation();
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
  const needsFfmpegSuffix = !ffOk ? t("settingsExt.mediaNeedsFfmpegSuffix") : "";

  return (
    <div>
      <SectionLabel title={t("settingsExt.mediaSectionFormat")} />
      <p className="mb-3" style={{ fontSize: "11px", color: "var(--ink-40)" }}>
        {t("settingsExt.mediaFormatIntro")}
      </p>

      <SettingRow
        settingId="Default media mode"
        label={t("settingsExt.mediaDefaultMode")}
        sub={t("settingsExt.mediaDefaultModeSub")}
      >
        <select
          className="win-select"
          value={mode}
          onChange={(e) => set("mediaMode", e.target.value)}
        >
          <option value="video_audio">{t("settingsExt.mediaModeVideoAudio")}</option>
          <option value="audio_only">{t("settingsExt.mediaModeAudioOnly")}</option>
          <option value="video_only">{t("settingsExt.mediaModeVideoOnly")}</option>
        </select>
      </SettingRow>

      {mode !== "audio_only" && (
        <SettingRow
          settingId="Preferred max resolution"
          label={t("settingsExt.mediaMaxRes")}
          sub={ffOk ? t("settingsExt.mediaMaxResSub") : t("settingsExt.mediaMaxResSubNoFfmpeg")}
        >
          <select
            className="win-select"
            value={maxRes}
            onChange={(e) => set("mediaMaxResolution", e.target.value)}
          >
            <option value="best">{t("settingsExt.mediaResBest")}</option>
            <option value="2160">2160p (4K)</option>
            <option value="1440">1440p (2K)</option>
            <option value="1080">{t("settingsExt.mediaRes1080")}</option>
            <option value="720">{t("settingsExt.mediaRes720")}</option>
            <option value="480">480p</option>
            <option value="360">360p</option>
          </select>
        </SettingRow>
      )}

      {mode !== "audio_only" && (
        <SettingRow
          settingId="Preferred container"
          label={t("settingsExt.mediaContainer")}
          sub={t("settingsExt.mediaContainerSub")}
        >
          <select
            className="win-select"
            value={container}
            onChange={(e) => set("mediaContainer", e.target.value)}
          >
            <option value="auto">{t("settingsExt.mediaContainerAuto")}</option>
            <option value="mp4" disabled={!ffOk && container !== "mp4"}>{t("settingsExt.mediaContainerMp4")}{needsFfmpegSuffix}</option>
            <option value="mkv" disabled={!ffOk && container !== "mkv"}>{t("settingsExt.mediaContainerMkv")}{needsFfmpegSuffix}</option>
            <option value="webm" disabled={!ffOk && container !== "webm"}>WebM{needsFfmpegSuffix}</option>
          </select>
        </SettingRow>
      )}

      {mode === "audio_only" && (
        <SettingRow
          settingId="Audio format"
          label={t("settingsExt.mediaAudioFormat")}
          sub={t("settingsExt.mediaAudioFormatSub")}
        >
          <select
            className="win-select"
            value={audioFmt}
            onChange={(e) => set("mediaAudioFormat", e.target.value)}
          >
            <option value="best">{t("settingsExt.mediaAudioBest")}</option>
            <option value="mp3" disabled={!ffOk && audioFmt !== "mp3"}>MP3{needsFfmpegSuffix}</option>
            <option value="m4a" disabled={!ffOk && audioFmt !== "m4a"}>M4A (AAC){needsFfmpegSuffix}</option>
            <option value="flac" disabled={!ffOk && audioFmt !== "flac"}>{t("settingsExt.mediaAudioFlac")}{needsFfmpegSuffix}</option>
            <option value="opus" disabled={!ffOk && audioFmt !== "opus"}>Opus{needsFfmpegSuffix}</option>
          </select>
        </SettingRow>
      )}

      {showBitrate && (
        <SettingRow
          settingId="Audio bitrate"
          label={t("settingsExt.mediaAudioBitrate")}
          sub={t("settingsExt.mediaAudioBitrateSub")}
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

      <SectionLabel title={t("settingsExt.mediaSectionPackaging")} />

      <SettingRow
        settingId="Subtitles"
        label={t("settingsExt.mediaSubtitles")}
        sub={t("settingsExt.mediaSubtitlesSub")}
      >
        <select
          className="win-select"
          value={subtitles}
          onChange={(e) => set("mediaSubtitles", e.target.value)}
        >
          <option value="off">{t("common.off")}</option>
          <option value="embed" disabled={!ffOk && subtitles !== "embed"}>{t("settingsExt.mediaSubtitlesEmbed")}{needsFfmpegSuffix}</option>
          <option value="sidecar">{t("settingsExt.mediaSubtitlesSidecar")}</option>
        </select>
      </SettingRow>

      {subtitles !== "off" && (
        <SettingRow
          settingId="Subtitle languages"
          label={t("settingsExt.mediaSubtitleLangs")}
          sub={t("settingsExt.mediaSubtitleLangsSub")}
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
        settingId="Embed metadata & title"
        label={t("settingsExt.mediaEmbedMeta")}
        sub={ffOk ? t("settingsExt.mediaEmbedMetaSub") : t("settingsExt.mediaRequiresFfmpeg")}
      >
        <Toggle
          on={embedMeta && ffOk}
          disabled={!ffOk}
          onToggle={() => { if (ffOk) set("mediaEmbedMetadata", !embedMeta); }}
        />
      </SettingRow>

      <SettingRow
        settingId="Playlist links"
        label={t("settingsExt.mediaPlaylist")}
        sub={t("settingsExt.mediaPlaylistSub")}
      >
        <select
          className="win-select"
          value={playlist}
          onChange={(e) => set("mediaPlaylist", e.target.value)}
        >
          <option value="single">{t("settingsExt.mediaPlaylistSingle")}</option>
          <option value="all">{t("settingsExt.mediaPlaylistAll")}</option>
        </select>
      </SettingRow>

      <SectionLabel title={t("settingsExt.mediaSectionTools")} />

      <SettingRow
        label="FFmpeg"
        sub={
          caps?.ffmpeg_available
            ? t("settingsExt.mediaFfmpegDetected", { version: caps.ffmpeg_version || t("settingsExt.mediaFfmpegReadyWord") })
            : t("settingsExt.mediaFfmpegMissingSub")
        }
      >
        <div className="flex items-center gap-2">
          <span
            className="px-2 py-0.5 rounded-full"
            style={{
              fontSize: "10px",
              fontWeight: 600,
              background: caps?.ffmpeg_available ? "rgba(34,197,94,0.14)" : "rgba(245,158,11,0.15)",
              color: caps?.ffmpeg_available ? "var(--success)" : "var(--warning)",
              border: `1px solid ${caps?.ffmpeg_available ? "rgba(34,197,94,0.28)" : "rgba(245,158,11,0.3)"}`,
            }}
          >
            {checking ? t("common.checking") : caps?.ffmpeg_available ? t("settingsExt.mediaStatusReady") : t("settingsExt.mediaStatusMissing")}
          </span>
          <input
            className="win-input"
            style={{ width: "170px", fontSize: "11px" }}
            value={ffmpegPath}
            onChange={(e) => set("mediaFfmpegPath", e.target.value)}
            placeholder={t("settingsExt.mediaFfmpegPathPlaceholder")}
          />
          <button
            type="button"
            className="ui-btn"
            style={{ fontSize: "11px", padding: "4px 10px" }}
            onClick={() => void refreshCaps(ffmpegPath)}
            disabled={checking}
          >
            {t("settingsExt.mediaCheckBtn")}
          </button>
        </div>
      </SettingRow>

      <SettingRow
        settingId="yt-dlp extractor engine"
        label={t("settingsExt.mediaYtdlp")}
        sub={
          caps?.ytdlp_available
            ? caps.ytdlp_stale
              ? t("settingsExt.mediaYtdlpStale", { version: caps.ytdlp_version, days: caps.ytdlp_age_days })
              : t("settingsExt.mediaYtdlpOk", { version: caps.ytdlp_version || t("settingsExt.mediaYtdlpInstalled") })
            : t("settingsExt.mediaYtdlpMissing")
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
                ? "var(--danger)"
                : caps.ytdlp_stale
                ? "var(--warning)"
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
              ? t("common.unavailable")
              : caps.ytdlp_stale
              ? t("settingsExt.mediaYtdlpOutdatedBadge", { version: caps.ytdlp_version })
              : `v${caps.ytdlp_version || "OK"}`}
          </span>
          <button
            type="button"
            className="ui-btn"
            style={{ fontSize: "11px", padding: "4px 10px" }}
            disabled={updatingYtdlp}
            onClick={async () => {
              setUpdatingYtdlp(true);
              try {
                const res = await updateYtdlp();
                await refreshCaps(ffmpegPath);
                if (res.updated) {
                  toast(t("settingsExt.mediaYtdlpUpdatedToast", { version: res.version }), { tone: "ok" });
                } else {
                  toast(t("settingsExt.mediaYtdlpUpToDateToast", { version: res.version || t("settingsExt.mediaYtdlpLatest") }));
                }
              } catch (err) {
                toast(err instanceof Error ? err.message : t("settingsExt.mediaYtdlpUpdateError"), { tone: "danger" });
              } finally {
                setUpdatingYtdlp(false);
              }
            }}
          >
            {updatingYtdlp ? t("settingsExt.updating") : t("settingsExt.mediaUpdateYtdlpBtn")}
          </button>
        </div>
      </SettingRow>

      <SettingRow
        settingId="Browser cookies for media"
        label={t("settingsExt.mediaCookiesBrowser")}
        sub={t("settingsExt.mediaCookiesBrowserSub")}
      >
        <select
          className="win-select"
          value={cookiesBrowser}
          onChange={(e) => set("mediaCookiesBrowser", e.target.value)}
        >
          <option value="">{t("settingsExt.mediaCookiesNone")}</option>
          <option value="chrome">Google Chrome</option>
          <option value="edge">Microsoft Edge</option>
          <option value="firefox">Mozilla Firefox</option>
          <option value="brave">Brave</option>
        </select>
      </SettingRow>
    </div>
  );
}
