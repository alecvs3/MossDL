// Captchas waiting for the user: what asked, how long is left, and every way
// to answer it (type it, let the solver try, open it in the browser, skip).
import React, { useState } from "react";
import { useTranslation } from "react-i18next";
import type { CaptchaChallenge, CaptchaVendor } from "../../../api";
import { openCaptchaInBrowser, openPath } from "../../../api";
import { CaptchaVendorLogo } from "../../components/activity";
import { Icon, ic } from "../../icons";
import { ClickPicture, isClickPicture } from "./ClickPicture";

export function captchaVendorFor(captchaType: string): CaptchaVendor {
  const value = captchaType.toLowerCase();
  if (value === "turnstile" || value === "browser_session") return "cloudflare";
  if (value.startsWith("recaptcha")) return "google";
  if (value.startsWith("hcaptcha")) return "hcaptcha";
  return "image";
}

// The engine's lifecycle states, in words; the engine says what they are, the UI only names them.
const STATE_KEYS = {
  detected: "routesExt.captchaStateDetected",
  parked: "routesExt.captchaStateParked",
  routing: "routesExt.captchaStateRouting",
  solving: "routesExt.captchaStateSolving",
  manual_required: "routesExt.captchaStateManualRequired",
  verifying: "routesExt.captchaStateVerifying",
  rejected: "routesExt.captchaStateRejected",
} as const;

const message = (e: unknown, fallback: string) => (e instanceof Error ? e.message : fallback);

export function CaptchaQueue({ pending, solverProgress, onSolve, onSkip }: {
  pending: CaptchaChallenge[];
  solverProgress?: ReadonlyMap<string, string>;
  onSolve?: (id: string, solution: Record<string, unknown>, generation?: number) => Promise<void>;
  onSkip?: (id: string, generation?: number) => Promise<void>;
}) {
  const { t } = useTranslation();
  const [inputs, setInputs] = useState<Record<string, string>>({});
  const [busyId, setBusyId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const run = async (id: string, action: () => Promise<void>, fallback: string) => {
    setBusyId(id);
    setError(null);
    try { await action(); }
    catch (e) { setError(message(e, fallback)); }
    finally { setBusyId(null); }
  };

  const submit = (c: CaptchaChallenge) => {
    const value = inputs[c.id]?.trim();
    if (!value || !onSolve) return;
    const isUrl = /^https?:\/\//i.test(value);
    const solution = c.captcha_type === "image_text" ? { text: value } : isUrl ? { link: value, token: value, direct: value } : { token: value };
    void run(c.id, async () => {
      await onSolve(c.id, solution, c.lifecycle?.generation);
      setInputs(({ [c.id]: _done, ...rest }) => rest);
    }, t("routesExt.couldNotSubmitAnswer"));
  };

  if (!pending.length) {
    return (
      <div className="ui-empty-table">
        <Icon d={ic.shield} size={22} />
        <p>{t("routesExt.nothingWaiting")}</p>
        <p>{t("routesExt.nothingWaitingDesc")}</p>
      </div>
    );
  }
  return (
    <>
      {error && (
        <div role="alert" className="cp-error">
          <Icon d={ic.alertTriangle} size={13} /><span className="grow">{error}</span>
          <button type="button" className="ui-btn ghost sm" onClick={() => setError(null)} aria-label={t("routesExt.dismiss")}>{t("routesExt.dismiss")}</button>
        </div>
      )}
      {pending.map((c) => {
        const type = String(c.captcha_type || "");
        const isImage = type === "image_text";
        const progress = c.task_id ? solverProgress?.get(c.task_id) : undefined;
        const busy = Boolean(progress) || busyId === c.id || c.lifecycle?.next_action === "wait";
        const image = c.params?.image_data
          ? (c.params.image_data.startsWith("data:") ? c.params.image_data : `data:image/png;base64,${c.params.image_data}`)
          : c.params?.image_url;
        return (
          <article key={c.id} className="cp-item" aria-label={t("routesExt.siteCaptchaAria", { site: c.provider_id || t("routesExt.siteFallback") })}>
            <div className="cp-item-head">
              <span className="cp-vendor"><CaptchaVendorLogo vendor={captchaVendorFor(type)} size={18} /></span>
              <div className="grow">
                <div className="cp-item-title">
                  <span className="truncate">{t("routesExt.siteWantsCaptcha", { site: c.provider_id || t("routesExt.aSiteFallback") })}</span>
                  <span className="ui-chip">{type || t("routesExt.unknown")}</span>
                </div>
                <div className="cp-item-sub" title={c.id}>
                  {progress ?? (c.lifecycle
                    ? `${c.lifecycle.state in STATE_KEYS ? t(STATE_KEYS[c.lifecycle.state as keyof typeof STATE_KEYS]) : c.lifecycle.state}: ${c.lifecycle.reason}`
                    : c.task_id ? t("routesExt.downloadShortId", { id: c.task_id.slice(0, 8) }) : t("routesExt.notTiedToDownload"))}
                  {c.lifecycle && c.lifecycle.generation > 1 ? t("routesExt.attemptSuffix", { count: c.lifecycle.generation }) : ""}
                </div>
              </div>
              <span className="cp-timer">{t("routesExt.timeLeft")}<b>{Math.max(0, Math.round(c.time_remaining || 0))}s</b></span>
            </div>
            {isImage && image && (
              <div className="cp-image"><img src={image} alt={t("routesExt.captchaToRead")} /><span>{t("routesExt.typeCharactersShown")}</span></div>
            )}
            {isClickPicture(c) ? <ClickPicture challenge={c} onSolve={onSolve} onSkip={onSkip} /> : (
            <div className="cp-item-actions">
              <input className="ui-input" value={inputs[c.id] ?? ""} aria-label={t("routesExt.answer")}
                placeholder={isImage ? t("routesExt.charactersInImagePlaceholder") : t("routesExt.pasteTokenOrLinkPlaceholder")}
                onChange={(e) => setInputs((all) => ({ ...all, [c.id]: e.target.value }))}
                onKeyDown={(e) => { if (e.key === "Enter") submit(c); }} />
              <button type="button" className="btn-accent ui-primary" disabled={busy || !inputs[c.id]?.trim()} onClick={() => submit(c)}>
                {busy ? t("routesExt.sending") : t("routesExt.submit")}
              </button>
              {onSolve && (
                <button type="button" className="ui-btn" disabled={busy} title={t("routesExt.handToClearcoteTitle")}
                  onClick={() => void run(c.id, () => onSolve(c.id, {}, c.lifecycle?.generation), t("routesExt.couldNotStartSolver"))}>
                  <Icon d={ic.zap} size={12} /> {t("routesExt.solveAutomatically")}
                </button>
              )}
              <button type="button" className="ui-btn" disabled={busyId === c.id}
                title={t("routesExt.solveInBrowserTitle")}
                onClick={() => void run(c.id, () => openCaptchaInBrowser(c.id, c.lifecycle?.generation), t("routesExt.couldNotOpenBrowser"))}>
                <Icon d={ic.externalLink} size={12} /> {t("routesExt.solveInBrowser")}
              </button>
              {c.loopback_url && (
                <button type="button" className="ui-btn ghost" title={t("routesExt.helperPageTitle")} onClick={() => void openPath(c.loopback_url!)}>
                  {t("routesExt.helperPage")}
                </button>
              )}
              {onSkip && (
                <button type="button" className="ui-btn ghost" disabled={busy}
                  onClick={() => void run(c.id, () => onSkip(c.id, c.lifecycle?.generation), t("routesExt.couldNotSkip"))}>{t("routesExt.skip")}</button>
              )}
            </div>
            )}
          </article>
        );
      })}
    </>
  );
}
