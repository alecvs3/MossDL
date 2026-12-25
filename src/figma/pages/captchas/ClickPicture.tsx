// A check answered by clicking in its picture ("tap inside the yellow circle").
// The engine presses the same place on the live page and says if the picture is out of date.
import React, { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import type { CaptchaChallenge } from "../../../api";
import { clickShare } from "../../../lib/clickPicture";
import { Icon, ic } from "../../icons";
import "./clickPicture.css";

type Answer = {
  onSolve?: (id: string, solution: Record<string, unknown>, generation?: number) => Promise<void>;
  onSkip?: (id: string, generation?: number) => Promise<void>;
};

export const isClickPicture = (c: CaptchaChallenge) => c.captcha_type === "positional_click" && Boolean(c.params?.image_data);

export function ClickPicture({ challenge: c, onSolve, onSkip }: Answer & { challenge: CaptchaChallenge }) {
  const { t } = useTranslation();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const run = async (action: Promise<void> | undefined, fallback: string) => {
    if (!action) return;
    setBusy(true);
    setError(null);
    try { await action; }
    catch (e) { setError(e instanceof Error ? e.message : fallback); }
    finally { setBusy(false); }
  };
  const press = (e: React.MouseEvent<HTMLImageElement>) => {
    const click = busy ? null : clickShare(e, e.currentTarget.getBoundingClientRect());
    if (click) void run(onSolve?.(c.id, { click }, c.lifecycle?.generation), t("routesExt.couldNotSubmitAnswer"));
  };
  const notice = c.params.notice === "changed" ? t("routesExt.clickPictureChanged")
    : c.params.notice === "again" ? t("routesExt.clickPictureAgain") : null;

  return (
    <div className="cp-click">
      {notice && <p role="status">{notice}</p>}
      <img src={c.params.image_data} alt={c.params.instruction || t("routesExt.captchaToRead")} draggable={false}
        onClick={press} aria-busy={busy} />
      <div className="cp-click-foot">
        <span className="grow">{busy ? t("routesExt.sending") : t("routesExt.clickPicture")}</span>
        <span>{t("routesExt.timeLeft")} <b>{Math.max(0, Math.round(c.time_remaining || 0))}s</b></span>
        <button type="button" className="ui-btn" disabled={busy || !onSkip}
          onClick={() => void run(onSkip?.(c.id, c.lifecycle?.generation), t("routesExt.couldNotSkip"))}>{t("routesExt.skip")}</button>
      </div>
      {error && <p role="alert" className="cp-error"><Icon d={ic.alertTriangle} size={13} /><span className="grow">{error}</span></p>}
    </div>
  );
}

/** Shown over any page: the site is waiting for this one, and only one waits at a time. */
export function ClickPictureDialog({ pending, ...answer }: Answer & { pending?: CaptchaChallenge[] }) {
  const { t } = useTranslation();
  const challenge = pending?.find(isClickPicture);
  const id = challenge?.id;
  useEffect(() => {
    if (id) document.querySelector<HTMLElement>("[data-click-check]")?.focus();
  }, [id]);
  if (!challenge) return null;
  const title = t("routesExt.siteWantsCaptcha", { site: challenge.provider_id || t("routesExt.aSiteFallback") });
  return (
    <div className="modal-overlay">
      <div className="modal-panel cp-click-dialog" role="dialog" aria-modal="true" aria-label={title} data-click-check tabIndex={-1}>
        <h2>{title}</h2>
        <ClickPicture key={challenge.id} challenge={challenge} {...answer} />
      </div>
    </div>
  );
}
