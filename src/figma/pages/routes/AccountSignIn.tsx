// Native VPN account sign-in for Tier A providers:
// - Mullvad (16-digit account number)
// - IVPN (Account ID + optional 2FA TOTP)
// - NordVPN (Manual Access Token)
// - PIA (Username + Password)
// - Cloudflare WARP (1-click free registration)
import React, { useState } from "react";
import { useTranslation } from "react-i18next";
import type { ProviderSignInPayload } from "../../../api";
import { Icon, ic } from "../../icons";

export type AuthKind = "account_number" | "account_id" | "access_token" | "credentials" | "one_click" | "conf_seed";

export function AccountSignIn({ providerName, authKind = "account_number", locations, onSignIn, onRefresh, onSignOut }: {
  providerName: string;
  authKind?: AuthKind;
  /** Locations already added from the account; 0 when not signed in. */
  locations: number;
  onSignIn: (payload: ProviderSignInPayload) => Promise<void>;
  onRefresh: () => Promise<void>;
  onSignOut: () => Promise<void>;
}) {
  const { t } = useTranslation();
  const [value, setValue] = useState("");
  const [secondary, setSecondary] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const digits = value.replace(/\D/g, "");

  const run = async (action: () => Promise<void>) => {
    setBusy(true);
    setError(null);
    try { await action(); setValue(""); setSecondary(""); }
    catch (e) { setError(e instanceof Error ? e.message : String(e)); }
    finally { setBusy(false); }
  };

  if (locations > 0) {
    return (
      <div className="cx-account">
        <p className="ui-note"><Icon d={ic.shield} size={13} />
          <span>{locations === 1 ? t("routesExt.signedInLocationsOne", { count: locations }) : t("routesExt.signedInLocationsOther", { count: locations })}</span></p>
        <div className="cx-side-row" style={{ marginTop: 10 }}>
          <button type="button" className="ui-btn" disabled={busy} onClick={() => void run(onRefresh)}>
            <Icon d={ic.refreshCw} size={12} /> {t("routesExt.updateServerList")}
          </button>
          <button type="button" className="ui-btn" disabled={busy} onClick={() => void run(onSignOut)}
            title={t("routesExt.signOutTitle", { providerName })}>
            <Icon d={ic.power} size={12} /> {t("routesExt.signOut")}
          </button>
        </div>
        <div role="status" aria-live="polite" className={`ui-verdict${error ? " bad" : ""}`}>{error}</div>
      </div>
    );
  }

  if (authKind === "conf_seed") {
    const canSubmit = value.trim().includes("[Interface]") && !busy;
    return (
      <div className="cx-account">
        <label className="ui-label" htmlFor="cx-seed-conf">{t("routesExt.pasteSingleWgConf", { providerName })}</label>
        <textarea id="cx-seed-conf" className="cx-textarea" spellCheck={false} value={value}
          onChange={(e) => setValue(e.target.value)}
          placeholder={"[Interface]\nPrivateKey = …\nAddress = …\n\n[Peer]\n…"} />
        <div className="ui-inline" style={{ marginTop: 6 }}>
          <button type="button" className="btn-accent ui-primary" disabled={!canSubmit}
            onClick={() => void run(() => onSignIn({ conf_text: value }))}>
            <Icon d={ic.shield} size={12} /> {busy ? t("routesExt.loadingAllServers") : t("routesExt.unlockAllServers", { providerName })}
          </button>
        </div>
        <p className="cx-drop-help">
          {t("routesExt.confSeedHelp", { providerName })}
        </p>
        <div role="status" aria-live="polite" className={`ui-verdict${error ? " bad" : ""}`}>{error}</div>
      </div>
    );
  }

  if (authKind === "one_click") {
    return (
      <div className="cx-account">
        <button type="button" className="btn-accent ui-primary" disabled={busy}
          onClick={() => void run(() => onSignIn({}))}>
          <Icon d={ic.shield} size={12} /> {busy ? t("routesExt.registeringWarp") : t("routesExt.enableFreeProvider", { providerName })}
        </button>
        <p className="cx-drop-help">
          {t("routesExt.warpHelp")}
        </p>
        <div role="status" aria-live="polite" className={`ui-verdict${error ? " bad" : ""}`}>{error}</div>
      </div>
    );
  }

  if (authKind === "credentials") {
    const canSubmit = value.trim().length > 0 && secondary.length > 0 && !busy;
    return (
      <div className="cx-account">
        <label className="ui-label" htmlFor="cx-vpn-user">{t("routesExt.username")}</label>
        <input id="cx-vpn-user" className="ui-input mono" autoComplete="off" spellCheck={false}
          value={value} onChange={(e) => setValue(e.target.value)} placeholder="p1234567" />
        <label className="ui-label" htmlFor="cx-vpn-pass" style={{ marginTop: 6 }}>{t("routesExt.password")}</label>
        <div className="ui-inline">
          <input id="cx-vpn-pass" type="password" className="ui-input" autoComplete="off"
            value={secondary} onChange={(e) => setSecondary(e.target.value)} placeholder={t("routesExt.accountPasswordPlaceholder")}
            onKeyDown={(e) => { if (e.key === "Enter" && canSubmit) void run(() => onSignIn({ username: value.trim(), password: secondary })); }} />
          <button type="button" className="btn-accent ui-primary" disabled={!canSubmit}
            onClick={() => void run(() => onSignIn({ username: value.trim(), password: secondary }))}>
            {busy ? t("routesExt.signingIn") : t("routesExt.signIn")}
          </button>
        </div>
        <p className="cx-drop-help">
          {t("routesExt.credentialsHelp", { providerName })}
        </p>
        <div role="status" aria-live="polite" className={`ui-verdict${error ? " bad" : ""}`}>{error}</div>
      </div>
    );
  }

  if (authKind === "account_id") {
    const canSubmit = value.trim().length >= 6 && !busy;
    return (
      <div className="cx-account">
        <label className="ui-label" htmlFor="cx-account-id">{t("routesExt.accountId")}</label>
        <div className="ui-inline">
          <input id="cx-account-id" className="ui-input mono" autoComplete="off" spellCheck={false}
            value={value} onChange={(e) => setValue(e.target.value)} placeholder="i-XXXX-XXXX-XXXX"
            onKeyDown={(e) => { if (e.key === "Enter" && canSubmit) void run(() => onSignIn({ account_id: value.trim(), totp: secondary.trim() || undefined })); }} />
          <input className="ui-input mono" style={{ maxWidth: 110 }} autoComplete="off" spellCheck={false}
            value={secondary} onChange={(e) => setSecondary(e.target.value)} placeholder={t("routesExt.twoFaPlaceholder")} aria-label={t("routesExt.twoFaAriaLabel")} />
          <button type="button" className="btn-accent ui-primary" disabled={!canSubmit}
            onClick={() => void run(() => onSignIn({ account_id: value.trim(), totp: secondary.trim() || undefined }))}>
            {busy ? t("routesExt.signingIn") : t("routesExt.signIn")}
          </button>
        </div>
        <p className="cx-drop-help">
          {t("routesExt.accountIdHelp", { providerName })}
        </p>
        <div role="status" aria-live="polite" className={`ui-verdict${error ? " bad" : ""}`}>{error}</div>
      </div>
    );
  }

  if (authKind === "access_token") {
    const canSubmit = value.trim().length >= 16 && !busy;
    return (
      <div className="cx-account">
        <label className="ui-label" htmlFor="cx-access-token">{t("routesExt.manualAccessToken")}</label>
        <div className="ui-inline">
          <input id="cx-access-token" type="password" className="ui-input mono" autoComplete="off" spellCheck={false}
            value={value} onChange={(e) => setValue(e.target.value)} placeholder={t("routesExt.nordAccessTokenPlaceholder")}
            onKeyDown={(e) => { if (e.key === "Enter" && canSubmit) void run(() => onSignIn({ access_token: value.trim() })); }} />
          <button type="button" className="btn-accent ui-primary" disabled={!canSubmit}
            onClick={() => void run(() => onSignIn({ access_token: value.trim() }))}>
            {busy ? t("routesExt.signingIn") : t("routesExt.signIn")}
          </button>
        </div>
        <p className="cx-drop-help">
          {t("routesExt.accessTokenHelp")}
        </p>
        <div role="status" aria-live="polite" className={`ui-verdict${error ? " bad" : ""}`}>{error}</div>
      </div>
    );
  }

  return (
    <div className="cx-account">
      <label className="ui-label" htmlFor="cx-account-number">{t("routesExt.accountNumber")}</label>
      <div className="ui-inline">
        <input id="cx-account-number" className="ui-input mono" inputMode="numeric" autoComplete="off" spellCheck={false}
          value={value} onChange={(e) => setValue(e.target.value)} placeholder="0000 0000 0000 0000"
          onKeyDown={(e) => { if (e.key === "Enter" && digits.length === 16) void run(() => onSignIn({ account_number: digits })); }} />
        <button type="button" className="btn-accent ui-primary" disabled={digits.length !== 16 || busy}
          onClick={() => void run(() => onSignIn({ account_number: digits }))}>
          {busy ? t("routesExt.signingIn") : t("routesExt.signIn")}
        </button>
      </div>
      <p className="cx-drop-help">
        {t("routesExt.accountNumberHelp", { providerName })}
      </p>
      <div role="status" aria-live="polite" className={`ui-verdict${error ? " bad" : ""}`}>{error}</div>
    </div>
  );
}
