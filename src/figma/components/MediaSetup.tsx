import React, { useCallback, useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { engine, getMediaCapabilities, type MediaCapabilities } from "../../api";
import { ArchiveSetup } from "./ArchiveSetup";
import { Toggle } from "../ui/SettingsControls";

type Status = {
  running: boolean;
  action?: "ffmpeg" | "update";
  percent: number;
  message: string;
  error: string;
  auto: boolean;
  restart: boolean;
  gallery: string | null;
};

export function MediaSetup({ caps, refresh, compact = false }: {
  compact?: boolean;
  caps?: MediaCapabilities | null;
  refresh?: () => Promise<void>;
}) {
  const { t } = useTranslation();
  const [local, setLocal] = useState<MediaCapabilities | null>(null);
  const [status, setStatus] = useState<Status>();
  const [error, setError] = useState("");
  const [pending, setPending] = useState(false);
  const tools = caps === undefined ? local : caps;
  const check = useCallback(async () => {
    if (refresh) await refresh();
    else setLocal(await getMediaCapabilities());
  }, [refresh]);

  const request = useCallback(async (action = "status", enabled?: boolean) => {
    setPending(true);
    try {
      const next = await engine<Status>("media_components", { action, enabled });
      setStatus(next);
      setError("");
      if (!next.running && ((!refresh && action === "status") || (next.action === "ffmpeg" && !next.error))) {
        await check();
      }
    } catch (e) {
      setError(String(e));
    } finally {
      setPending(false);
    }
  }, [check, refresh]);

  useEffect(() => {
    void request();
  }, [request]);

  useEffect(() => {
    if (!status?.running || pending || error) return;
    const timer = window.setInterval(() => void request(), 600);
    return () => window.clearInterval(timer);
  }, [status?.running, error, pending, request]);

  const busy = pending || status?.running;
  const ready = t("settingsExt.mediaStatusReady");
  const missing = t("settingsExt.mediaStatusMissing");
  return (
    <div className="grid gap-3 text-xs">
      {!compact && <section className="setup-card setup-option flex-wrap">
        <div className="flex-1">
          <strong>{t("mediaSetup.title")}</strong>
          <p>{tools ? `yt-dlp ${tools.ytdlp_version || (tools.ytdlp_available ? ready : missing)} · gallery-dl ${status?.gallery || (tools.gallery_dl_available ? ready : missing)}` : t("common.checking")}</p>
          <p>{t("mediaSetup.extractors")}</p>
        </div>
        <button className="ui-btn" type="button" disabled={busy || !status} onClick={() => void request("update")}>
          {t(status?.action === "update" && status.error ? "common.retry" : "settingsExt.updateCheckNow")}
        </button>
      </section>}
      {(!refresh || !tools?.ffmpeg_available) && <section className="setup-card setup-option flex-wrap">
        <div className="flex-1">
          <strong>FFmpeg{tools?.ffmpeg_available && ` · ${tools.ffmpeg_version || ready}`}</strong>
          <p>{t(tools?.ffmpeg_available ? "mediaSetup.ready" : "mediaSetup.ffmpeg")}</p>
        </div>
        {tools && !tools.ffmpeg_available && <button className="btn-accent ui-primary" type="button"
          disabled={busy || !status} onClick={() => void request("ffmpeg")}>{t(status?.action === "ffmpeg" && status.error ? "common.retry" : "mediaSetup.install")}</button>}
      </section>}
      {!compact && <ArchiveSetup />}
      {!compact && <section className="setup-card setup-option">
        <div><strong>{t("mediaSetup.auto")}</strong><p>{t("mediaSetup.autoSub")}</p></div>
        {status && <Toggle label={t("mediaSetup.auto")} on={status.auto} disabled={busy}
          onToggle={() => void request("auto", !status.auto)} />}
      </section>}
      <div aria-live="polite">
        {status?.running && <><p>{status.message || t("common.checking")}</p>
          <progress className="w-full" max={100} value={status.percent || undefined} /></>}
        {(error || status?.error) && <p className="setup-error" role="alert">{error || status?.error}</p>}
        {error && <button type="button" className="ui-btn" onClick={() => void request()}>{t("common.retry")}</button>}
        {status?.restart && <p>{t("mediaSetup.restart")}</p>}
        {status?.action === "update" && !status.running && !status.restart && !status.error && <p>{t("mediaSetup.current")}</p>}
      </div>
    </div>
  );
}
