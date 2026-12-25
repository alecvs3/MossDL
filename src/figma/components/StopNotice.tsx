import { useState } from "react";
import { useTranslation } from "react-i18next";
import { restartTask, resumeTask } from "../../api";
import { browserPage, explorablePage, isWaitingForUser, needsUserKind, stopReason } from "../../lib/stopReason";
import { openInExplore } from "../exploreDoor";
import { openDownloadPage } from "../fileActions";
import { Icon, ic } from "../icons";
import { OtherHosts } from "./OtherHosts";
import type { DownloadWithHistory, SettingsTarget } from "../types";
import { toast } from "../ui/Toasts";

const BUTTON = { fontSize: "10.5px", color: "var(--ink-75)", background: "var(--surface-08)", border: "1px solid var(--line-12)" };
const BUTTON_CLASS = "shrink-0 px-2.5 py-1 rounded font-medium transition-colors cursor-pointer disabled:opacity-60";

/** Why a download waits for the user or is paused, and the buttons that move it on. */
export function StopNotice({ d, onClose, onOpenSettings, onNavigate }: {
  d: DownloadWithHistory;
  onClose: () => void;
  onOpenSettings?: (target?: Omit<SettingsTarget, "nonce">) => void;
  onNavigate?: (page: string) => void;
}) {
  const { t } = useTranslation();
  const [busy, setBusy] = useState(false);
  const waiting = isWaitingForUser(d);
  const reason = stopReason(d);
  if (!waiting && !reason) return null;

  const kind = waiting ? needsUserKind(d) : null;
  const go = (action: () => void) => () => { onClose(); action(); };
  const page = explorablePage(d);
  const fix = page
    ? { label: t("shellExt.openInExplore"), run: go(() => openInExplore(page)) }
    : browserPage(d) && kind !== "login"
    ? { label: t("routesExt.openInBrowser"), run: () => void openDownloadPage(d) }
    : kind === "login" && onOpenSettings
      ? { label: t("shellExt.connectAccount"), run: go(() => onOpenSettings({ tab: "accounts", openAdd: true, anchor: "Provider & Hoster Accounts" })) }
      : kind === "captcha" && onNavigate
        ? { label: t("captchas.title"), run: go(() => onNavigate("captchas")) }
        : null;
  const proceed = async () => {
    setBusy(true);
    try {
      await (waiting ? restartTask({ id: d.id }) : resumeTask({ id: d.id }));
      onClose();
    } catch (error) {
      toast(error instanceof Error ? error.message : String(error), { tone: "danger" });
    } finally {
      setBusy(false);
    }
  };

  return (
    <div role="status" className="mx-4 mt-2.5 p-3 rounded-md flex items-start gap-2"
      style={{ background: "rgba(245,158,11,0.08)", border: "1px solid rgba(245,158,11,0.25)" }}>
      <Icon d={ic.alertTriangle} size={14} style={{ color: "var(--warning)", marginTop: "1px", flexShrink: 0 }} />
      <div className="flex-1 min-w-0">
        <div style={{ fontSize: "11px", fontWeight: 700, color: "var(--warning)" }}>{waiting ? d.detailedStatus : t("downloads.status.paused")}</div>
        {reason && <div style={{ fontSize: "10.5px", color: "var(--ink-70)", marginTop: "2px", lineHeight: 1.4 }}>{reason}</div>}
        <OtherHosts tasks={[d]} />
      </div>
      {fix && <button type="button" className={BUTTON_CLASS} style={BUTTON} onClick={fix.run}>{fix.label}</button>}
      <button type="button" className={BUTTON_CLASS} style={BUTTON} disabled={busy} onClick={() => void proceed()}>{waiting ? t("common.retry") : t("shellExt.toolbarResume")}</button>
    </div>
  );
}
