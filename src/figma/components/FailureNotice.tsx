import { useState } from "react";
import { useTranslation } from "react-i18next";
import { restartTask } from "../../api";
import { failureCode } from "../../lib/failureReason";
import { Icon, ic } from "../icons";
import { OtherHosts } from "./OtherHosts";
import type { DownloadWithHistory, SettingsTarget } from "../types";
import { toast } from "../ui/Toasts";

const BUTTON = { fontSize: "10.5px", color: "var(--ink-75)", background: "var(--surface-08)", border: "1px solid var(--line-12)" };

/** Why a download failed, what to do about it, and the button that does it. */
export function FailureNotice({ d, onClose, onOpenSettings, onNavigate }: {
  d: DownloadWithHistory;
  onClose: () => void;
  onOpenSettings?: (target?: Omit<SettingsTarget, "nonce">) => void;
  onNavigate?: (page: string) => void;
}) {
  const { t } = useTranslation();
  const [busy, setBusy] = useState(false);
  const code = failureCode(d.rawState, d.stageDetail);
  if (!code) return null;

  const go = (action: () => void) => () => { onClose(); action(); };
  const fix = code === "login" && onOpenSettings
    ? { label: t("shellExt.connectAccount"), run: go(() => onOpenSettings({ tab: "accounts", openAdd: true, anchor: "Provider & Hoster Accounts" })) }
    : code === "route" && onNavigate
      ? { label: t("routes.title"), run: go(() => onNavigate("routes")) }
      : code === "ffmpeg" && onOpenSettings
        ? { label: t("settings.tabs.media"), run: go(() => onOpenSettings({ tab: "media", anchor: "FFmpeg" })) }
        : null;
  // Retrying cannot bring back a deleted file, an expired link or an unsupported format.
  const canRetry = !["removed", "expired", "unsupported"].includes(code);
  const retry = async () => {
    setBusy(true);
    try {
      await restartTask({ id: d.id });
      onClose();
    } catch (error) {
      toast(error instanceof Error ? error.message : String(error), { tone: "danger" });
    } finally {
      setBusy(false);
    }
  };

  return (
    <div role="status" className="mx-4 mt-2.5 p-3 rounded-md flex items-start gap-2"
      style={{ background: "rgba(239,68,68,0.08)", border: "1px solid rgba(239,68,68,0.25)" }}>
      <Icon d={ic.alertTriangle} size={14} style={{ color: "var(--danger)", marginTop: "1px", flexShrink: 0 }} />
      <div className="flex-1 min-w-0">
        <div style={{ fontSize: "11px", fontWeight: 700, color: "var(--danger)" }}>{t(`errors.failure.${code}.title`)}</div>
        <div style={{ fontSize: "10.5px", color: "var(--ink-70)", marginTop: "2px", lineHeight: 1.4 }}>{t(`errors.failure.${code}.help`)}</div>
        {d.error && (
          <div className="truncate" title={d.error} style={{ fontSize: "10px", color: "var(--ink-45)", marginTop: "4px" }}>{d.error}</div>
        )}
        <OtherHosts tasks={[d]} />
      </div>
      {fix && <button type="button" className="shrink-0 px-2.5 py-1 rounded font-medium transition-colors cursor-pointer disabled:opacity-60" style={BUTTON} onClick={fix.run}>{fix.label}</button>}
      {canRetry && <button type="button" className="shrink-0 px-2.5 py-1 rounded font-medium transition-colors cursor-pointer disabled:opacity-60" style={BUTTON} disabled={busy} onClick={() => void retry()}>{t("common.retry")}</button>}
    </div>
  );
}
