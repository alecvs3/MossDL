// Optional, tucked-away Authentication dropdown for Explore (Username/Password + Cookies).
// Stays closed by default so the toolbar remains uncluttered.
import React, { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import type { ExploreAuthPayload } from "../../../api";
import { Icon, ic } from "../../icons";

export function ExploreAuthPopover({
  value,
  onChange,
}: {
  value: ExploreAuthPayload;
  onChange: (next: ExploreAuthPayload) => void;
}) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const wrapRef = useRef<HTMLDivElement | null>(null);
  const active = Boolean(value.username?.trim() || value.password || value.cookies?.trim());

  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => {
      if (wrapRef.current && !wrapRef.current.contains(e.target as Node)) setOpen(false);
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setOpen(false);
    };
    document.addEventListener("mousedown", onDown);
    window.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDown);
      window.removeEventListener("keydown", onKey);
    };
  }, [open]);

  return (
    <div className="xp-auth-wrap" ref={wrapRef}>
      <button
        type="button"
        className={`xp-auth-btn${open || active ? " on" : ""}`}
        aria-expanded={open}
        aria-haspopup="dialog"
        title={t("exploreExt.authButtonTitle")}
        onClick={() => setOpen((v) => !v)}
      >
        <Icon d={ic.key} size={13} />
        <span>{t("exploreExt.authButtonLabel")}</span>
        {active && <span className="xp-auth-dot" aria-label={t("exploreExt.authActiveAria")} />}
      </button>

      {open && (
        <div className="xp-auth-pop" role="dialog" aria-label={t("exploreExt.authDialogAria")}>
          <div className="xp-auth-head">
            <span>{t("exploreExt.authHeading")}</span>
            <button type="button" className="xp-banner-close" onClick={() => setOpen(false)} aria-label={t("exploreExt.authCloseAria")}>
              <Icon d={ic.close} size={12} />
            </button>
          </div>
          <label className="xp-auth-field">
            <span>{t("exploreExt.authUsernameLabel")}</span>
            <input
              type="text"
              value={value.username ?? ""}
              onChange={(e) => onChange({ ...value, username: e.target.value })}
              placeholder={t("exploreExt.authUsernamePlaceholder")}
              autoComplete="off"
              spellCheck={false}
            />
          </label>
          <label className="xp-auth-field">
            <span>{t("exploreExt.authPasswordLabel")}</span>
            <input
              type="password"
              value={value.password ?? ""}
              onChange={(e) => onChange({ ...value, password: e.target.value })}
              placeholder={t("exploreExt.authPasswordPlaceholder")}
              autoComplete="off"
            />
          </label>
          <label className="xp-auth-field">
            <span>{t("exploreExt.authCookiesLabel")}</span>
            <textarea
              rows={3}
              value={value.cookies ?? ""}
              onChange={(e) => onChange({ ...value, cookies: e.target.value })}
              placeholder={t("exploreExt.authCookiesPlaceholder")}
              spellCheck={false}
            />
          </label>
          <label className="xp-auth-check">
            <input
              type="checkbox"
              checked={Boolean(value.save_for_domain)}
              onChange={(e) => onChange({ ...value, save_for_domain: e.target.checked })}
            />
            <span>{t("exploreExt.authSaveForDomain")}</span>
          </label>
          <div className="xp-auth-foot">
            <button
              type="button"
              className="xp-bar-btn"
              disabled={!active && !value.save_for_domain}
              onClick={() => onChange({ username: "", password: "", cookies: "", save_for_domain: false, use_saved: true })}
            >
              {t("exploreExt.authClear")}
            </button>
            <button type="button" className="btn-accent xp-auth-done" onClick={() => setOpen(false)}>
              {t("exploreExt.authDone")}
            </button>
          </div>
        </div>
      )}
    </div>
  );
}
