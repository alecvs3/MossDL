import React, { useRef } from "react";
import { useTranslation } from "react-i18next";

interface Props {
  url: string;
  gate?: string;
  open: (url: string) => void;
  retry: () => Promise<void>;
}

/** Keep passwords, passkeys and verification codes on the site's own page. */
export function ExploreVerification({ url, gate, open, retry }: Props) {
  const { t } = useTranslation();
  const dialog = useRef<HTMLDialogElement>(null);
  let site: URL;
  try { site = new URL(url); } catch { return null; }
  if (!["https:", "http:"].includes(site.protocol) || site.username || site.password) return null;
  const login = gate === "login_gate";
  const siteStep = gate === "monetized_ad_gate" || gate === "countdown_gate";
  const action = login
    ? t("exploreExt.verifySignIn")
    : siteStep
      ? t("exploreExt.verifyContinueOnSite")
      : t("exploreExt.verifyInBrowser");
  return (
    <>
      <button type="button" className="ui-btn sm" aria-haspopup="dialog"
        onClick={() => dialog.current?.showModal()}>{action}</button>
      <dialog className="xp-verification" ref={dialog} aria-labelledby="xp-verify-title">
        <h2 id="xp-verify-title">{action}</h2>
        <strong>{site.origin}</strong>
        <p>{login ? t("exploreExt.verifyLoginInstruction") : t("exploreExt.verifySiteStepInstruction")}</p>
        {siteStep ? <p>{t("exploreExt.verifySiteStepCapture")}</p>
          : <p>{t("exploreExt.verifyTrustCapture")}</p>}
        <p className="xp-verify-help">{siteStep ? t("exploreExt.verifySiteStepHelp") : t("exploreExt.verifyNoCaptureHelp")}</p>
        <div className="xp-verify-actions">
          <button className="ui-btn sm" type="button" onClick={() => dialog.current?.close()}>{t("exploreExt.verifyCancel")}</button>
          <button className="ui-btn sm" type="button"
            onClick={() => { dialog.current?.close(); void retry(); }}>{t("exploreExt.verifyRetryExplore")}</button>
          <button className="btn-accent" type="button" onClick={() => open(url)}>{t("exploreExt.verifyOpenSite")}</button>
        </div>
      </dialog>
    </>
  );
}
