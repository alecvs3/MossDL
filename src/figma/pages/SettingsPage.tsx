import React, { useState, useCallback, useContext, useEffect, useMemo } from "react";
import { useTranslation } from "react-i18next";
import type { AppSettings, Page, SettingsTab } from "../types";
import { LanguagePicker } from "../components/LanguagePicker";
import type { RouteProfile, CaptchaChallenge, ProviderAccount, CnlStatus, BrowserBridgeStatus, BrowserSessionRecord, SitePasswordOrigins } from "../../api";
import {
  listAccounts,
  createAccount,
  deleteAccount,
  getGoogleOAuthUrl,
  getCnlStatus,
  retryCnlBind,
  getBrowserBridgeStatus,
  repairBrowserBridge,
  listBrowserSessions,
  clearBrowserSession,
  listSitePasswordOrigins,
  forgetSitePassword,
  openPath,
} from "../../api";
import { Icon, ic, ProviderPresentationContext } from "../icons";
import { EXTENSION_STORES } from "../extensionLinks";
import { Toggle, SettingRow, SectionLabel } from "../ui/SettingsControls";
import { DownloadFolderField } from "./settings/DownloadFolderField";
import { ProxySettings } from "./settings/ProxySettings";
import { toast } from "../ui/Toasts";
import { AdblockSettings } from "./AdblockSettings";
import { UpdateSettings } from "./UpdateSettings";
import { SettingsPortabilityCard } from "./settings/SettingsPortabilityCard";
import { ShortcutsSettings } from "./ShortcutsSettings";
import { parseHotkeyMap, type HotkeyMap } from "../../lib/hotkeys";

import { THEMES } from "../themes";
import { PluginsTab } from "./settings/PluginsTab";
import { MediaTab } from "./settings/MediaTab";
import { SettingsResults, SettingsSearchBox } from "./settings/SettingsSearch";
import { allEntries, searchSettings, type SettingEntry, type SettingsView } from "./settings/settingsIndex";

/** Choices plus the saved value, so a value set elsewhere never shows as another one. */
const choices = (values: string[], current: string) =>
  !current || values.includes(String(current)) ? values : [...values, String(current)].sort((a, b) => Number(a) - Number(b));

export function SettingsPage({
  settings,
  onSettingChange,
  routes = [],
  captchaPending = [],
  onPickDirectory,
  onSaveSecret,
  onCaptchaSolve,
  onCaptchaSkip,
  onNavigate,
  target,
}: {
  settings: AppSettings;
  onSettingChange?: (tab: SettingsTab, key: string, value: string | boolean) => void;
  routes?: RouteProfile[];
  captchaPending?: CaptchaChallenge[];
  onPickDirectory?: () => Promise<string | null>;
  onSaveSecret?: (name: string, value: string) => Promise<void>;
  onCaptchaSolve?: (id: string, solution: Record<string, unknown>, generation?: number) => Promise<void>;
  onCaptchaSkip?: (id: string, generation?: number) => Promise<void>;
  onNavigate?: (page: Page) => void;
  target?: import("../types").SettingsTarget | null;
}) {
  const { t } = useTranslation();
  // "plugins" is a view, not a settings section: nothing in it is a setting.
  const [tab, setTab] = useState<SettingsView>("general");
  const [query, setQuery] = useState("");
  const [pluginQuery, setPluginQuery] = useState("");
  // The row a search result opened; a new object each time, so reopening it flashes again.
  const [found, setFound] = useState<SettingEntry | null>(null);
  const plugins = useContext(ProviderPresentationContext);
  const entries = useMemo(() => allEntries(plugins), [plugins]);

  useEffect(() => {
    if (!found) return;
    let cleanup: (() => void) | undefined;
    const frame = requestAnimationFrame(() => {
      const row = (name?: string) => name ? document.querySelector<HTMLElement>(`[data-setting="${CSS.escape(name)}"]`) : null;
      const el = row(found.anchor) ?? row(found.label) ?? row(found.under);
      if (!el) return;
      el.scrollIntoView({ block: "center" });
      el.classList.add("setting-found");
      const done = () => el.classList.remove("setting-found");
      el.addEventListener("animationend", done, { once: true });
      cleanup = () => { el.removeEventListener("animationend", done); done(); };
    });
    return () => {
      cancelAnimationFrame(frame);
      cleanup?.();
    };
  }, [found]);
  const [captchaConfirm, setCaptchaConfirm] = useState(false);
  const [connectingTo, setConnectingTo] = useState<string | null>(null);
  const [captchaKey, setCaptchaKey] = useState("");
  const [captchaSolutions, setCaptchaSolutions] = useState<Record<string, string>>({});
  const [captchaBusy, setCaptchaBusy] = useState<string | null>(null);
  const [captchaError, setCaptchaError] = useState<string | null>(null);

  const [accountsList, setAccountsList] = useState<ProviderAccount[]>([]);
  const [loadingAccounts, setLoadingAccounts] = useState(false);
  const [showAddAccount, setShowAddAccount] = useState(false);
  const [newAccProvider, setNewAccProvider] = useState("google-drive");
  const [newAccLabel, setNewAccLabel] = useState("");
  const [newAccUsername, setNewAccUsername] = useState("");
  const [newAccSecret, setNewAccSecret] = useState("");
  const [newAccType, setNewAccType] = useState<string>("oauth");
  const [googleAuthUrl, setGoogleAuthUrl] = useState<string | null>(null);
  const [accountError, setAccountError] = useState<string | null>(null);
  const [accountSuccess, setAccountSuccess] = useState<string | null>(null);
  const [sitePasswords, setSitePasswords] = useState<SitePasswordOrigins | null>(null);
  const [cnlStatus, setCnlStatus] = useState<CnlStatus | null>(null);
  const [cnlBusy, setCnlBusy] = useState(false);
  const [bridgeStatus, setBridgeStatus] = useState<BrowserBridgeStatus | null>(null);
  const [bridgeBusy, setBridgeBusy] = useState(false);
  const [sharedSessions, setSharedSessions] = useState<BrowserSessionRecord[]>([]);

  const refreshCnlStatus = useCallback(async () => {
    try {
      const status = await getCnlStatus();
      setCnlStatus(status);
    } catch (error) {
      console.warn("[Settings] Failed to read Click'N'Load status", error);
    }
  }, []);

  const refreshBridgeStatus = useCallback(async () => {
    try {
      const [status, sessions] = await Promise.all([
        getBrowserBridgeStatus().catch(() => null),
        listBrowserSessions().catch(() => []),
      ]);
      if (status) setBridgeStatus(status);
      setSharedSessions(sessions);
    } catch (error) {
      console.warn("[Settings] Failed to read browser bridge status", error);
    }
  }, []);

  useEffect(() => {
    if (tab !== "general") return;
    void refreshCnlStatus();
    void refreshBridgeStatus();
  }, [tab, settings.clickNLoad, refreshCnlStatus, refreshBridgeStatus]);

  const openLink = (url: string) => void openPath(url).catch((error: unknown) => toast(t("settingsExt.openLinkError", { error: String(error) }), { tone: "danger" }));

  const refreshAccounts = useCallback(async () => {
    setLoadingAccounts(true);
    try {
      const data = await listAccounts();
      setAccountsList(data);
    } catch (error) {
      setAccountError(t("settingsExt.accountsLoadError", { error: error instanceof Error ? error.message : String(error) }));
    } finally {
      setLoadingAccounts(false);
    }
  }, [t]);

  useEffect(() => {
    if (tab === "accounts") {
      void refreshAccounts();
      void listSitePasswordOrigins().then(setSitePasswords, () => { /* optional */ });
      void getGoogleOAuthUrl()
        .then((res) => setGoogleAuthUrl(res.auth_url))
        .catch((err) => console.warn("[SettingsPage] getGoogleOAuthUrl failed", err));
    }
  }, [refreshAccounts, tab]);

  useEffect(() => {
    if (!target) return;
    setQuery("");
    setPluginQuery("");
    setTab(target.tab);
    if (target.tab === "accounts") {
      setAccountError(null);
      setAccountSuccess(null);
      if (target.openAdd) setShowAddAccount(true);
      const supported = new Set([
        "google-drive", "mega", "real-debrid", "alldebrid", "premiumize",
        "torbox", "mega-debrid", "1fichier", "rapidgator", "mediafire", "webshare", "generic",
      ]);
      if (target.provider && supported.has(target.provider)) {
        setNewAccProvider(target.provider);
      }
    }
    const anchor = target.anchor ?? (target.tab === "accounts" && target.openAdd ? "Provider & Hoster Accounts" : undefined);
    if (anchor) {
      setFound({ tab: target.tab, section: "", label: anchor, anchor });
    } else {
      setFound(null);
    }
  }, [target?.nonce]); // eslint-disable-line react-hooks/exhaustive-deps

  const handleCreateAccount = async (e: React.FormEvent) => {
    e.preventDefault();
    const isWebshare = newAccProvider === "webshare";
    if (!newAccLabel.trim() || !newAccSecret.trim() || (isWebshare && !newAccUsername.trim())) return;
    setAccountError(null);
    setAccountSuccess(null);
    try {
      const inferredType =
        newAccProvider === "google-drive"
          ? (newAccSecret.includes("=") ? "cookie" : newAccType)
          : isWebshare
            ? "credentials"
            : ["real-debrid", "alldebrid", "premiumize", "torbox", "mega-debrid", "1fichier"].includes(newAccProvider)
              ? "api_key"
              : newAccProvider === "mega"
                ? "session"
                : "cookie";
      const secretPayload = isWebshare
        ? JSON.stringify({ username: newAccUsername.trim(), account_password: newAccSecret })
        : newAccSecret.trim();
      const created = await createAccount({
        provider_id: newAccProvider,
        label: newAccLabel.trim(),
        account_type: inferredType,
        secret_value: secretPayload,
        verify: isWebshare,
      });
      const state = created.state || "unverified";
      const label = newAccLabel.trim();
      setAccountSuccess(
        state === "verified" || state === "healthy"
          ? t("settingsExt.accountSaved", { label })
          : `Saved '${label}' (unverified — credentials are stored locally and not yet validated against ${newAccProvider}).`
      );
      setNewAccLabel("");
      setNewAccUsername("");
      setNewAccSecret("");
      setShowAddAccount(false);
      void refreshAccounts();
    } catch (err) {
      setAccountError(err instanceof Error ? err.message : t("settingsExt.accountSaveError"));
    }
  };

  const handleDeleteAccount = async (accountId: string) => {
    try {
      await deleteAccount(accountId);
      void refreshAccounts();
    } catch (err) {
      setAccountError(err instanceof Error ? err.message : t("settingsExt.accountDeleteError"));
    }
  };

  const solvePendingCaptcha = async (id: string, value: string, type: string) => {
    if (!onCaptchaSolve || !value.trim()) return;
    setCaptchaBusy(id);
    setCaptchaError(null);
    const solution = type === "image_text" ? { text: value.trim() } : { token: value.trim() };
    try {
      await onCaptchaSolve(id, solution);
    } catch (error) {
      setCaptchaError(error instanceof Error ? error.message : t("settingsExt.captchaSolveError"));
    } finally {
      setCaptchaBusy(null);
    }
  };
  const skipPendingCaptcha = async (id: string) => {
    if (!onCaptchaSkip) return;
    setCaptchaBusy(id);
    setCaptchaError(null);
    try {
      await onCaptchaSkip(id);
    } catch (error) {
      setCaptchaError(error instanceof Error ? error.message : t("settingsExt.captchaSkipError"));
    } finally {
      setCaptchaBusy(null);
    }
  };

  const tog = useCallback(
    (k: keyof AppSettings) => tab !== "plugins" && onSettingChange?.(tab, String(k), !settings[k]),
    [onSettingChange, settings, tab]
  );
  const set = useCallback(
    (k: keyof AppSettings, v: string | boolean) => tab !== "plugins" && onSettingChange?.(tab, String(k), v),
    [onSettingChange, tab]
  );

  const tabs: { id: SettingsView; icon: string; label: string }[] = [
    { id: "general", icon: ic.settings, label: t("settings.tabs.general") },
    { id: "media", icon: ic.play, label: t("settings.tabs.media") },
    { id: "network", icon: ic.network, label: t("settings.tabs.network") },
    { id: "appearance", icon: ic.eye, label: t("settings.tabs.appearance") },
    { id: "notifications", icon: ic.bell, label: t("settings.tabs.notifications") },
    { id: "captcha", icon: ic.shield, label: t("settings.tabs.captcha") },
    { id: "shortcuts", icon: ic.terminal, label: t("settings.tabs.shortcuts") },
    { id: "routes", icon: ic.wifi, label: t("routes.title") },
    { id: "accounts", icon: ic.userCheck, label: t("settings.tabs.accounts") },
    { id: "plugins", icon: ic.layers, label: t("settings.tabs.plugins") },
  ];

  const results = searchSettings(entries, query, (id) => tabs.find((t) => t.id === id)?.label ?? id);
  const showTab = (id: SettingsView) => {
    setQuery("");
    setPluginQuery("");
    setFound(null);
    setTab(id);
  };
  const openResult = (entry: SettingEntry) => {
    if (entry.page) { onNavigate?.(entry.page); return; }
    showTab(entry.tab);
    setPluginQuery(entry.plugin ?? "");
    setFound({ ...entry });
  };

  const switchLocation = (id: string) => {
    if (id === settings.activeLocation || connectingTo) return;
    setConnectingTo(id);
    set("activeLocation", id);
    setConnectingTo(null);
  };

  const routeLocations = routes.map((route) => ({
    id: route.id,
    flag: "↗",
    name: route.id,
    country: route.region || "",
    // The engine does not yet expose per-route ping/server/health metrics; do
    // not invent them. Unknown health renders as a neutral indicator.
    servers: 0,
    ping: 0,
    health: "unknown",
  }));
  const routeKinds: Record<string, string> = {
    Direct: "direct",
    SOCKS5: "socks5",
    "HTTP Proxy": "http_proxy",
    "System VPN": "system_vpn",
    WireGuard: "wireguard",
  };
  const activeLoc =
    routeLocations.find((l) => l.id === settings.activeLocation) ??
    routeLocations[0] ?? { id: "direct", flag: "↗", name: "Direct", country: "", servers: 0, ping: 0, health: "unknown" };

  return (
    <div className="flex h-full min-h-0">
      {/* subnav */}
      <div
        className="w-44 shrink-0 overflow-y-auto pt-1 px-2 space-y-0.5"
        style={{ borderInlineEnd: "1px solid var(--line-06)" }}
      >
        <p
          style={{
            fontSize: "12.5px",
            fontWeight: 700,
            color: "var(--ink-90)",
            padding: "10px 6px 8px",
          }}
        >
          {t("settings.title")}
        </p>
        <SettingsSearchBox query={query} onChange={setQuery} onOpenFirst={() => { if (results[0]) openResult(results[0]); }} />
        {tabs.map((item) => (
          <button
            key={item.id}
            onClick={() => showTab(item.id)}
            className="w-full flex items-center gap-2 px-2.5 py-2 rounded-md transition-all text-start cursor-pointer"
            style={{
              background: tab === item.id ? "var(--accent-soft)" : "transparent",
              color: tab === item.id ? "var(--accent-light)" : "var(--ink-60)",
              fontSize: "11px",
              fontWeight: 500,
              border: tab === item.id ? "1px solid var(--accent-line)" : "1px solid transparent",
            }}
            onMouseEnter={(e) => {
              if (tab !== item.id) e.currentTarget.style.background = "var(--surface-05)";
            }}
            onMouseLeave={(e) => {
              if (tab !== item.id) e.currentTarget.style.background = "transparent";
            }}
          >
            <Icon d={item.icon} size={12} />
            {item.label}
          </button>
        ))}
      </div>

      {/* content */}
      <div className="flex-1 min-h-0 overflow-y-auto px-5 pt-4 pb-6">
        {query.trim() && (
          <SettingsResults
            query={query}
            results={results}
            tabs={tabs}
            settings={settings}
            onOpen={openResult}
            onToggle={(section, key, value) => onSettingChange?.(section, String(key), value)}
          />
        )}
        {/* Kept mounted while searching, so half-typed forms survive it. */}
        <div className={query.trim() ? "hidden" : undefined}>
        {tab === "plugins" && <PluginsTab key={pluginQuery} initialQuery={pluginQuery} />}
        {tab === "media" && <MediaTab settings={settings} onSettingChange={onSettingChange} />}

        {/* ── GENERAL ─────────────────────────────────────────── */}
        {tab === "general" && (
          <>
            <SectionLabel title={t("settings.sections.language")} />
            <SettingRow
              settingId="Display language"
              label={t("settings.rows.displayLanguage")}
              sub={t("settings.rows.displayLanguageSub")}
            >
              <LanguagePicker
                value={settings.language}
                onChange={(code) => onSettingChange?.("appearance", "language", code)}
              />
            </SettingRow>
            <SectionLabel title={t("settingsExt.sectionStartup")} />
            <SettingRow settingId="Launch on startup" label={t("settingsExt.launchOnStartup")} sub={t("settingsExt.launchOnStartupSub")}>
              <Toggle on={settings.startWithWindows} onToggle={() => tog("startWithWindows")} />
            </SettingRow>
            <SettingRow settingId="Minimize to tray" label={t("settingsExt.minimizeToTray")} sub={t("settingsExt.minimizeToTraySub")}>
              <Toggle on={settings.systemTray} onToggle={() => tog("systemTray")} />
            </SettingRow>
            <SettingRow settingId="Resume on launch" label={t("settingsExt.resumeOnLaunch")} sub={t("settingsExt.resumeOnLaunchSub")}>
              <Toggle on={settings.autoStart} onToggle={() => tog("autoStart")} />
            </SettingRow>
            <SettingRow settingId="Clipboard watcher" label={t("settingsExt.clipboardWatcher")} sub={t("settingsExt.clipboardWatcherSub")}>
              <Toggle on={settings.clipboardWatcher} onToggle={() => tog("clipboardWatcher")} />
            </SettingRow>
            <SettingRow
              settingId="Click'N'Load (CNL2)"
              label={t("settingsExt.clickNLoad")}
              sub={
                cnlStatus?.state === "port_in_use"
                  ? t("settingsExt.cnlPortInUseSub")
                  : cnlStatus?.state === "error" && cnlStatus.error
                    ? t("settingsExt.cnlListenerError", { error: cnlStatus.error })
                    : t("settingsExt.cnlSub")
              }
            >
              <div className="flex items-center gap-2">
                {Boolean(settings.clickNLoad) && cnlStatus && (
                  <span
                    className={`px-2 py-0.5 rounded text-[11px] font-medium border ${
                      cnlStatus.state === "listening"
                        ? "text-[var(--success)] bg-emerald-500/10 border-emerald-500/25"
                        : cnlStatus.state === "port_in_use" || cnlStatus.state === "error"
                          ? "text-[var(--warning)] bg-amber-500/10 border-amber-500/25"
                          : "text-[var(--ink-60)] bg-[var(--surface-06)] border-[var(--line-09)]"
                    }`}
                  >
                    {cnlStatus.state === "listening"
                      ? t("settingsExt.cnlListening", { port: cnlStatus.port })
                      : cnlStatus.state === "port_in_use"
                        ? t("settingsExt.cnlPortInUseBadge")
                        : cnlStatus.state === "error"
                          ? t("settingsExt.cnlBindErrorBadge")
                          : t("settingsExt.cnlStoppedBadge")}
                  </span>
                )}
                {Boolean(settings.clickNLoad) && (cnlStatus?.state === "port_in_use" || cnlStatus?.state === "error") && (
                  <button
                    type="button"
                    disabled={cnlBusy}
                    className="px-2 py-0.5 rounded text-[11px] font-medium text-[var(--ink-85)] bg-[var(--surface-08)] hover:bg-[var(--surface-12)] border border-[var(--line-09)] transition-colors disabled:opacity-50 cursor-pointer"
                    onClick={async () => {
                      setCnlBusy(true);
                      try {
                        setCnlStatus(await retryCnlBind());
                      } catch (error) {
                        toast(t("settingsExt.cnlRetryFailed", { error: String(error) }), { tone: "danger" });
                      } finally {
                        setCnlBusy(false);
                      }
                    }}
                  >
                    {t("common.retry")}
                  </button>
                )}
                <Toggle
                  on={Boolean(settings.clickNLoad)}
                  onToggle={() => {
                    void Promise.resolve(onSettingChange?.("general", "clickNLoad", !settings.clickNLoad)).finally(() => {
                      void refreshCnlStatus();
                    });
                  }}
                />
              </div>
            </SettingRow>
            <SettingRow settingId="Setup Wizard" label={t("wizard.title")} sub={t("settingsExt.setupWizardSub")}>
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  className="px-2.5 py-1 rounded text-xs font-semibold text-white bg-blue-600 hover:bg-blue-500 transition-colors cursor-pointer"
                  onClick={() => {
                    try {
                      localStorage.removeItem("onboarding_dismissed");
                    } catch {}
                    onSettingChange?.("general", "onboardingCompleted", false);
                  }}
                >
                  {t("settingsExt.launchWizard")}
                </button>
                {import.meta.env.DEV && (
                  <button
                    type="button"
                    title={t("settingsExt.testFreshSandboxTitle")}
                    className="px-2.5 py-1 rounded text-xs font-medium text-[var(--warning)] bg-amber-500/15 hover:bg-amber-500/25 border border-amber-400/35 transition-colors cursor-pointer"
                    onClick={() => {
                      window.dispatchEvent(new CustomEvent("mossdl:open-fresh-sandbox-wizard"));
                    }}
                  >
                    {t("settingsExt.testFreshSandbox")}
                  </button>
                )}
              </div>
            </SettingRow>
            <SettingRow
              settingId="Browser Extension"
              label={t("wizard.steps.extension.label")}
              sub={
                bridgeStatus?.issues?.length
                  ? t("settingsExt.bridgeNeedsRepairSub", { issue: bridgeStatus.issues[0] })
                  : bridgeStatus?.installed
                    ? t("settingsExt.bridgeConnectedSub", {
                        browsers: Object.entries(bridgeStatus.browsers || {}).filter(([, ok]) => ok).map(([name]) => name).join(", "),
                      })
                    : t("settingsExt.bridgeDefaultSub")
              }
            >
              <div className="flex flex-wrap items-center justify-end gap-2">
                {bridgeStatus && (
                  <span
                    className={`px-2 py-0.5 rounded text-[11px] font-medium border ${
                      bridgeStatus.installed && bridgeStatus.host_exists !== false
                        ? "text-[var(--success)] bg-emerald-500/10 border-emerald-500/25"
                        : "text-[var(--warning)] bg-amber-500/10 border-amber-500/25"
                    }`}
                    title={
                      bridgeStatus.issues?.length
                        ? bridgeStatus.issues.join("\n")
                        : Object.entries(bridgeStatus.browsers || {})
                            .map(([b, ok]) => `${b}: ${ok ? t("settingsExt.mediaFfmpegReadyWord") : t("settingsExt.bridgeMissingWord")}`)
                            .join(", ")
                    }
                  >
                    {bridgeStatus.installed && bridgeStatus.host_exists !== false
                      ? (bridgeStatus.bridge_active ? t("settingsExt.statusConnected") : t("settingsExt.statusRegistered"))
                      : t("settingsExt.statusNeedsRepair")}
                  </span>
                )}
                {bridgeStatus && (
                  <button
                    type="button"
                    disabled={bridgeBusy}
                    className="px-2.5 py-1 rounded text-xs font-medium text-[var(--ink-85)] bg-[var(--surface-08)] hover:bg-[var(--surface-12)] border border-[var(--line-09)] transition-colors disabled:opacity-50 cursor-pointer"
                    onClick={async () => {
                      setBridgeBusy(true);
                      try {
                        const updated = await repairBrowserBridge();
                        if (updated) setBridgeStatus(updated);
                        if (updated?.installed) {
                          toast(t("settingsExt.bridgeRepairedToast"), { tone: "ok" });
                        } else {
                          toast(t("settingsExt.bridgeRepairIncompleteToast", { issue: updated?.issues?.[0] || t("settingsExt.bridgeCheckRegistration") }), { tone: "danger" });
                        }
                      } catch (error) {
                        toast(t("settingsExt.bridgeRepairFailedToast", { error: String(error) }), { tone: "danger" });
                      } finally {
                        setBridgeBusy(false);
                      }
                    }}
                  >
                    {bridgeBusy ? t("settingsExt.bridgeRepairing") : t("settingsExt.bridgeRepairBtn")}
                  </button>
                )}
                <button
                  type="button"
                  className="px-2.5 py-1 rounded text-xs font-medium text-[var(--ink-85)] bg-[var(--surface-08)] hover:bg-[var(--surface-12)] border border-[var(--line-09)] transition-colors flex items-center gap-1.5 cursor-pointer"
                  onClick={() => openLink(EXTENSION_STORES.chrome.url)}
                >
                  {t("settingsExt.chromeStore")} <Icon d={ic.externalLink} size={11} />
                </button>
                <button
                  type="button"
                  className="px-2.5 py-1 rounded text-xs font-medium text-[var(--ink-85)] bg-[var(--surface-08)] hover:bg-[var(--surface-12)] border border-[var(--line-09)] transition-colors flex items-center gap-1.5 cursor-pointer"
                  onClick={() => openLink(EXTENSION_STORES.firefox.url)}
                >
                  {t("settingsExt.firefoxAmo")} <Icon d={ic.externalLink} size={11} />
                </button>
              </div>
            </SettingRow>
            {sharedSessions.length > 0 && (
              <SettingRow
                settingId="Shared site logins"
                label={t("settingsExt.sharedLogins")}
                sub={t("settingsExt.sharedLoginsSub")}
              >
                <div className="flex flex-wrap items-center justify-end gap-1.5">
                  {sharedSessions.map((session) => (
                    <span
                      key={session.domain}
                      className="inline-flex items-center gap-1.5 px-2 py-0.5 rounded text-[11px] bg-[var(--surface-06)] border border-[var(--line-09)] text-[var(--ink-85)]"
                    >
                      <span>{session.domain} · {session.cookie_count}</span>
                      <button
                        type="button"
                        className="text-[var(--ink-60)] hover:text-[var(--ink-90)] transition-colors cursor-pointer"
                        title={t("settingsExt.clearSharedLoginTitle", { domain: session.domain })}
                        onClick={async () => {
                          try {
                            await clearBrowserSession(session.domain);
                            setSharedSessions((prev) => prev.filter((item) => item.domain !== session.domain));
                            toast(t("settingsExt.clearedSharedLoginToast", { domain: session.domain }), { tone: "ok" });
                          } catch (error) {
                            toast(t("settingsExt.clearSessionError", { error: String(error) }), { tone: "danger" });
                          }
                        }}
                      >
                        ×
                      </button>
                    </span>
                  ))}
                </div>
              </SettingRow>
            )}
            <SectionLabel title={t("settings.sections.storage")} />
            <SettingRow settingId="Default save location" label={t("settingsExt.defaultSaveLocation")} sub={t("settingsExt.defaultSaveLocationSub")}>
              <DownloadFolderField folder={settings.savePath} onPick={onPickDirectory} onSave={(path) => set("savePath", path)} />
            </SettingRow>
            <SettingRow settingId="Clear history on exit" label={t("settingsExt.clearHistoryOnExit")} sub={t("settingsExt.clearHistoryOnExitSub")}>
              <Toggle on={settings.clearOnExit} onToggle={() => tog("clearOnExit")} />
            </SettingRow>
            <SettingRow settingId="Clear downloads on startup" label={t("settingsExt.clearDownloadsOnStartup")} sub={t("settingsExt.clearDownloadsOnStartupSub")}>
              <Toggle on={settings.clearOnStartup ?? false} onToggle={() => set("clearOnStartup", !(settings.clearOnStartup ?? false))} />
            </SettingRow>
            <SettingRow settingId="Confirm before clearing" label={t("settingsExt.confirmBeforeClearing")} sub={t("settingsExt.confirmBeforeClearingSub")}>
              <Toggle on={settings.confirmClear ?? true} onToggle={() => set("confirmClear", !(settings.confirmClear ?? true))} />
            </SettingRow>
            <UpdateSettings />
            <SettingsPortabilityCard />
            <SectionLabel title={t("settings.tabs.downloads")} />
            <SettingRow settingId="Max concurrent downloads" label={t("settingsExt.maxConcurrent")} sub={t("settingsExt.maxConcurrentSub")}>
              <select
                className="win-select"
                value={settings.maxConcurrent}
                onChange={(e) => set("maxConcurrent", e.target.value)}
              >
                {choices(["1", "2", "3", "4", "5", "8", "10"], settings.maxConcurrent).map((n) => (
                  <option key={n}>{n}</option>
                ))}
              </select>
            </SettingRow>
            <SettingRow settingId="Retry failed downloads" label={t("settingsExt.retryFailed")} sub={t("settingsExt.retryFailedSub")}>
              <Toggle on={settings.retryFailed} onToggle={() => tog("retryFailed")} />
            </SettingRow>
            {settings.retryFailed && (
              <SettingRow settingId="Retry attempts" label={t("settingsExt.retryAttempts")} sub={t("settingsExt.retryAttemptsSub")} indent>
                <select
                  className="win-select"
                  value={settings.retryCount}
                  onChange={(e) => set("retryCount", e.target.value)}
                >
                  {choices(["1", "2", "3", "5", "10"], settings.retryCount).map((n) => (
                    <option key={n}>{n}</option>
                  ))}
                </select>
              </SettingRow>
            )}
            <SettingRow
              settingId="Auto-extract downloaded archives"
              label={t("settingsExt.autoExtractArchives", "Auto-extract downloaded archives")}
              sub={t("settingsExt.autoExtractArchivesSub", "Automatically extract .rar, .zip, .7z, .tar, and multi-part archives when downloads finish")}
            >
              <Toggle
                on={settings.autoExtractArchives ?? true}
                onToggle={() => set("autoExtractArchives", !(settings.autoExtractArchives ?? true))}
              />
            </SettingRow>
            <SettingRow
              settingId="Extract destination"
              label="Extract to separate folder"
              sub="Leave blank to extract next to the download; pick another drive to avoid same-drive I/O contention"
            >
              <div className="flex items-center gap-1.5">
                <input
                  type="text"
                  className="win-input"
                  placeholder="Same as download folder"
                  value={settings.extractPath ?? ""}
                  onChange={(e) => set("extractPath", e.target.value)}
                  style={{ width: "220px" }}
                />
                <button
                  type="button"
                  title="Choose extract folder"
                  aria-label="Choose extract folder"
                  className="w-7 h-7 rounded-md flex items-center justify-center cursor-pointer transition-colors hover:bg-[var(--surface-12)] hover:text-[var(--ink-90)]"
                  onClick={() => {
                    const pick = onPickDirectory?.();
                    if (pick)
                      void pick.then((path) => {
                        if (path) set("extractPath", path);
                      });
                  }}
                  style={{
                    background: "var(--surface-08)",
                    color: "var(--ink-50)",
                    border: "1px solid var(--line-09)",
                  }}
                >
                  <Icon d={ic.folder} size={12} />
                </button>
              </div>
            </SettingRow>
            <SettingRow
              settingId="Direct unpack policy"
              label="Unpack while downloading"
              sub="Auto enables direct unpack on separate drives or SSDs and skips network shares and single HDDs"
            >
              <select
                className="win-select"
                value={settings.directUnpackMode ?? "auto"}
                onChange={(e) => set("directUnpackMode", e.target.value as "auto" | "always" | "never")}
              >
                <option value="auto">Auto (drive-aware)</option>
                <option value="always">Always</option>
                <option value="never">Never</option>
              </select>
            </SettingRow>
            <SettingRow
              settingId="Keep multi-part archives in their own folder"
              label={t("settingsExt.packageSubfolder")}
              sub={t("settingsExt.packageSubfolderSub")}
            >
              <Toggle
                on={settings.packageSubfolder ?? true}
                onToggle={() => set("packageSubfolder", !(settings.packageSubfolder ?? true))}
              />
            </SettingRow>
            <SettingRow
              settingId="Delete archive parts after extraction"
              label={t("settingsExt.deleteArchivesAfterExtract")}
              sub={t("settingsExt.deleteArchivesAfterExtractSub")}
            >
              <Toggle
                on={settings.deleteArchivesAfterExtract ?? true}
                onToggle={() => set("deleteArchivesAfterExtract", !(settings.deleteArchivesAfterExtract ?? true))}
              />
            </SettingRow>
            <SettingRow
              settingId="Auto-try saved & hinted archive passwords"
              label="Auto-try saved & hinted archive passwords"
              sub="Header-encrypted archives only; tries up to 5 candidates once with no external 7-Zip fallback."
            >
              <Toggle
                on={settings.autoTrySitePasswords ?? false}
                onToggle={() => set("autoTrySitePasswords", !(settings.autoTrySitePasswords ?? false))}
              />
            </SettingRow>
            <SettingRow
              settingId="Host cooldown decisions"
              label={t("settingsExt.hostCooldownDecisions")}
              sub={t("settingsExt.hostCooldownDecisionsSub")}
            >
              <select
                className="win-select"
                value={settings.hostControl ?? "rust"}
                onChange={(e) => set("hostControl", e.target.value)}
              >
                <option value="python">Python</option>
                <option value="shadow">{t("settingsExt.hostControlShadow")}</option>
                <option value="rust">Rust</option>
              </select>
            </SettingRow>
          </>
        )}

        {/* ── NETWORK ─────────────────────────────────────────── */}
        {tab === "network" && (
          <>
            <SectionLabel title={t("downloads.columns.speed")} />
            <SettingRow settingId="Limit download speed" label={t("settingsExt.limitDownloadSpeed")} sub={t("settingsExt.limitDownloadSpeedSub")}>
              <Toggle on={settings.speedLimit} onToggle={() => tog("speedLimit")} />
            </SettingRow>
            {settings.speedLimit && (
              <SettingRow settingId="Speed cap" label={t("settingsExt.speedCap")} sub={t("settingsExt.speedCapSub")} indent>
                <div className="flex items-center gap-1.5">
                  <input
                    type="number"
                    className="win-input"
                    value={settings.speedLimitVal}
                    onChange={(e) => set("speedLimitVal", e.target.value)}
                    style={{ width: "60px", textAlign: "right" }}
                  />
                  <span style={{ fontSize: "10px", color: "var(--ink-35)" }}>MB/s</span>
                </div>
              </SettingRow>
            )}
            <SectionLabel title={t("settingsExt.sectionProxy")} />
            <ProxySettings on={settings.proxy} address={settings.proxyAddr} onChange={set} />
            <SectionLabel title={t("routes.title")} />
            <SettingRow settingId="Connections per file" label={t("settingsExt.connectionsPerFile")} sub={t("settingsExt.connectionsPerFileSub")}>
              <select
                className="win-select"
                value={settings.connectionsPerFile}
                onChange={(e) => set("connectionsPerFile", e.target.value)}
              >
                {choices(["1", "2", "4", "8", "16", "32"], settings.connectionsPerFile).map((n) => (
                  <option key={n}>{n}</option>
                ))}
              </select>
            </SettingRow>
            <SettingRow settingId="Timeout" label={t("settingsExt.timeout")} sub={t("settingsExt.timeoutSub")}>
              <select
                className="win-select"
                value={settings.timeoutSeconds}
                onChange={(e) => set("timeoutSeconds", e.target.value)}
              >
                {choices(["10", "30", "60", "120"], settings.timeoutSeconds).map((n) => (
                  <option key={n} value={n}>{n}s</option>
                ))}
              </select>
            </SettingRow>
            <AdblockSettings on={settings.adblock} fullLists={settings.adblockFullLists} onToggle={tog} />
          </>
        )}

        {/* ── SHORTCUTS ───────────────────────────────────────── */}
        {tab === "shortcuts" && (
          <ShortcutsSettings
            map={parseHotkeyMap(settings.hotkeys)}
            onChange={(next: HotkeyMap) =>
              // Bindings live with the rest of the settings, under General.
              onSettingChange?.("general", "hotkeys", JSON.stringify(next))
            }
          />
        )}

        {/* ── APPEARANCE ──────────────────────────────────────── */}
        {tab === "appearance" && (
          <>
            <SectionLabel title={t("settings.sections.theme")} />
            <div className="theme-gallery">
              {THEMES.map((theme) => {
                const active = (settings.themeName || "midnight") === theme.id;
                const themeName = t(`themes.${theme.id}.name`, { defaultValue: theme.name });
                const themeDesc = t(`themes.${theme.id}.description`, { defaultValue: theme.description });
                return (
                  <button
                    key={theme.id}
                    type="button"
                    data-setting={`theme:${theme.id}`}
                    onClick={() => {
                      set("themeName", theme.id);
                      set("colorAccent", theme.accent);
                    }}
                    className={`theme-card${active ? " active" : ""}`}
                    aria-pressed={active}
                    title={themeDesc}
                  >
                    <span className="theme-swatch" style={{ background: theme.preview.base }}>
                      <span style={{ background: theme.preview.surface }} />
                      <span style={{ background: theme.preview.accent }} />
                      <span style={{ background: theme.preview.success }} />
                      <span style={{ background: theme.preview.warning }} />
                    </span>
                    <span className="theme-name">{themeName}</span>
                    <span className="theme-sub">{themeDesc}</span>
                  </button>
                );
              })}
            </div>

            <SectionLabel title={t("settingsExt.sectionWindow")} />
            <SettingRow settingId="Frosted glass window" label={t("settingsExt.frostedGlassWindow")} sub={t("settingsExt.frostedGlassWindowSub")}>
              <Toggle on={settings.acrylic} onToggle={() => tog("acrylic")} />
            </SettingRow>
            <SettingRow settingId="Row size" label={t("settingsExt.rowSize")} sub={t("settingsExt.rowSizeSub")}>
              <div className="segmented">
                {(["small", "medium", "large"] as const).map((s) => (
                  <button
                    key={s}
                    type="button"
                    className={`segmented-btn${settings.rowSize === s ? " active" : ""}`}
                    onClick={() => set("rowSize", s)}
                  >
                    {t(`settingsExt.rowSize_${s}`)}
                  </button>
                ))}
              </div>
            </SettingRow>
            <SettingRow settingId="Show speed indicators" label={t("settingsExt.showSpeedIndicators")} sub={t("settingsExt.showSpeedIndicatorsSub")}>
              <Toggle on={settings.showSpeeds} onToggle={() => tog("showSpeeds")} />
            </SettingRow>
            <SectionLabel title={t("settingsExt.sectionDisplayScaling")} />
            <SettingRow
              settingId="Interface scale"
              label={t("settings.sections.layout")}
              sub={t("settingsExt.interfaceScaleSub")}
            >
              <div className="segmented">
                {(["100%", "110%", "125%", "150%", "Auto"] as const).map((sc) => {
                  const active = (settings.uiScale || "Auto") === sc;
                  return (
                    <button
                      key={sc}
                      type="button"
                      className={`segmented-btn${active ? " active" : ""}`}
                      onClick={() => set("uiScale", sc)}
                    >
                      {sc === "Auto" ? t("common.auto") : sc}
                    </button>
                  );
                })}
              </div>
            </SettingRow>
            <SettingRow
              settingId="Auto-enlarge on Fullscreen / Ultrawide"
              label={t("settingsExt.autoEnlargeFullscreen")}
              sub={t("settingsExt.autoEnlargeFullscreenSub")}
            >
              <Toggle
                on={settings.autoFullscreenScale ?? true}
                onToggle={() => tog("autoFullscreenScale")}
              />
            </SettingRow>
            <SectionLabel title={t("settings.sections.color")} />
            <SettingRow settingId="Color mode" label={t("settings.rows.colorMode")}>
              <select
                className="win-select"
                value={String(settings.colorMode || "dark").toLowerCase()}
                onChange={(e) => set("colorMode", e.target.value)}
              >
                <option value="dark">{t("settings.colorModes.dark")}</option>
                <option value="light">{t("settings.colorModes.light")}</option>
                <option value="system">{t("settings.colorModes.system")}</option>
              </select>
            </SettingRow>
            <SettingRow settingId="Accent color" label={t("settings.rows.accentColor")} sub={t("settings.rows.accentColorSub")}>
              <div className="flex items-center gap-1.5">
                {([
                  ["var(--accent)", t("settingsExt.accentDefault")],
                  ["#107C10", t("settingsExt.accentGreen")],
                  ["#E81123", t("settingsExt.accentRed")],
                  ["#9333ea", t("settingsExt.accentPurple")],
                  ["#ea580c", t("settingsExt.accentOrange")],
                ] as const).map(([c, label]) => (
                  <button
                    key={c}
                    type="button"
                    aria-label={label}
                    title={label}
                    onClick={() => set("colorAccent", c)}
                    className="w-5 h-5 rounded-full transition-all cursor-pointer"
                    style={{
                      background: c,
                      boxShadow: settings.colorAccent === c ? `0 0 0 2px var(--text-primary), 0 0 0 4px ${c}` : "none",
                    }}
                  />
                ))}
              </div>
            </SettingRow>
            <SectionLabel title={t("settings.sections.language")} />
            <SettingRow
              settingId="Display language"
              label={t("settings.rows.displayLanguage")}
              sub={t("settings.rows.displayLanguageSub")}
            >
              <LanguagePicker
                value={settings.language}
                onChange={(code) => set("language", code)}
              />
            </SettingRow>
            <SectionLabel title={t("settings.sections.typography")} />
            <SettingRow settingId="Interface font" label={t("settings.rows.interfaceFont")} sub={t("settings.rows.interfaceFontSub")}>
              <select
                className="win-select"
                value={settings.fontFamily || "Inter"}
                onChange={(e) => set("fontFamily", e.target.value)}
              >
                <option value="Inter">{t("settingsExt.fontInterDefault")}</option>
                <option value="Segoe UI">{t("settingsExt.fontSegoeSystem")}</option>
                <option value="Roboto">Roboto</option>
                <option value="JetBrains Mono">{t("settingsExt.fontJetBrainsMono")}</option>
                <option value="system-ui">{t("settingsExt.fontSystemDefault")}</option>
              </select>
            </SettingRow>
          </>
        )}

        {/* ── NOTIFICATIONS ───────────────────────────────────── */}
        {tab === "notifications" && (
          <>
            <SectionLabel title={t("settings.sections.alerts")} />
            <SettingRow settingId="Download complete" label={t("settings.rows.notifComplete")} sub={t("settings.rows.notifCompleteSub")}>
              <Toggle on={settings.notifComplete} onToggle={() => tog("notifComplete")} />
            </SettingRow>
            <SettingRow settingId="Download failed" label={t("settings.rows.notifFailed")} sub={t("settings.rows.notifFailedSub")}>
              <Toggle on={settings.notifFailed} onToggle={() => tog("notifFailed")} />
            </SettingRow>
            <SettingRow settingId="Download paused" label={t("settings.rows.notifPause")} sub={t("settings.rows.notifPauseSub")}>
              <Toggle on={settings.notifPause} onToggle={() => tog("notifPause")} />
            </SettingRow>
            <SectionLabel title={t("settings.sections.sound")} />
            <SettingRow settingId="Play sound on complete" label={t("settings.rows.notifSound")} sub={t("settings.rows.notifSoundSub")}>
              <Toggle on={settings.notifSound} onToggle={() => tog("notifSound")} />
            </SettingRow>
            {settings.notifSound && (
              <SettingRow settingId="Sound preset" label={t("settings.rows.soundPreset")} indent>
                <select
                  className="win-select"
                  value={
                    settings.soundPreset === "Windows Notify"
                      ? "windows_notify"
                      : settings.soundPreset === "Chime"
                        ? "chime"
                        : settings.soundPreset === "Ding"
                          ? "ding"
                          : settings.soundPreset === "Custom…"
                            ? "custom"
                            : settings.soundPreset
                  }
                  onChange={(e) => set("soundPreset", e.target.value)}
                >
                  <option value="windows_notify">{t("settings.soundPresets.windows_notify")}</option>
                  <option value="chime">{t("settings.soundPresets.chime")}</option>
                  <option value="ding">{t("settings.soundPresets.ding")}</option>
                  <option value="custom">{t("settings.soundPresets.custom")}</option>
                </select>
              </SettingRow>
            )}
          </>
        )}

        {/* ── CAPTCHA & SOLVERS ───────────────────────────────── */}
        {tab === "captcha" && (
          <>
            {/* consent warning */}
            <div className="captcha-warning mt-4">
              <div className="flex items-start gap-3">
                <Icon
                  d={ic.alertTriangle}
                  size={18}
                  style={{ color: "var(--warning)", flexShrink: 0, marginTop: "1px" }}
                />
                <div className="flex-1">
                  <p
                    style={{
                      fontSize: "11.5px",
                      fontWeight: 600,
                      color: "var(--warning)",
                      marginBottom: "4px",
                    }}
                  >
                    {t("settingsExt.captchaTosTitle")}
                  </p>
                  <p style={{ fontSize: "10.5px", color: "var(--ink-50)", lineHeight: 1.6 }}>
                    {t("settingsExt.captchaTosBody")}
                  </p>
                </div>
              </div>
              <div
                className="flex items-center justify-between mt-3 pt-3"
                style={{ borderTop: "1px solid rgba(245,158,11,0.2)" }}
              >
                <span style={{ fontSize: "10.5px", color: "var(--ink-60)" }}>
                  {t("settingsExt.captchaAcknowledge")}
                </span>
                <Toggle
                  on={settings.captchaAcknowledged}
                  onToggle={() => {
                    const nextAck = !settings.captchaAcknowledged;
                    if (!nextAck) setCaptchaConfirm(false);
                    tog("captchaAcknowledged");
                    if (!nextAck && settings.captchaMaster) set("captchaMaster", false);
                  }}
                />
              </div>
            </div>

            {/* master toggle + inline confirm */}
            <SectionLabel title={t("settingsExt.sectionSolverEngine")} />
            <SettingRow
              settingId="Enable automated CAPTCHA solving"
              label={t("settingsExt.captchaMaster")}
              sub={t("settingsExt.captchaMasterSub")}
            >
              <Toggle
                on={settings.captchaMaster}
                onToggle={() => {
                  if (!settings.captchaAcknowledged) return;
                  if (!settings.captchaMaster) setCaptchaConfirm(true);
                  else set("captchaMaster", false);
                }}
                disabled={!settings.captchaAcknowledged}
              />
            </SettingRow>

            {captchaConfirm && settings.captchaAcknowledged && !settings.captchaMaster && (
              <div className="captcha-danger mb-2">
                <div className="flex items-start gap-3">
                  <Icon d={ic.shield} size={16} style={{ color: "var(--danger)", flexShrink: 0 }} />
                  <div className="flex-1">
                    <p style={{ fontSize: "11px", fontWeight: 600, color: "var(--danger)", marginBottom: "3px" }}>
                      {t("settingsExt.captchaConfirmTitle")}
                    </p>
                    <p style={{ fontSize: "10px", color: "var(--ink-45)", lineHeight: 1.5 }}>
                      {t("settingsExt.captchaConfirmBody")}
                    </p>
                  </div>
                </div>
                <div className="flex items-center gap-2 mt-3">
                  <button
                    type="button"
                    onClick={() => {
                      set("captchaMaster", true);
                      setCaptchaConfirm(false);
                    }}
                    className="px-3 py-1.5 rounded-md text-white transition-colors cursor-pointer"
                    style={{
                      fontSize: "11px",
                      fontWeight: 600,
                      background: "#dc2626",
                      border: "1px solid rgba(239,68,68,0.4)",
                    }}
                    onMouseEnter={(e) => (e.currentTarget.style.background = "#ef4444")}
                    onMouseLeave={(e) => (e.currentTarget.style.background = "#dc2626")}
                  >
                    {t("settingsExt.captchaConfirmBtn")}
                  </button>
                  <button
                    type="button"
                    className="ui-btn ghost"
                    onClick={() => setCaptchaConfirm(false)}
                  >
                    {t("common.cancel")}
                  </button>
                </div>
              </div>
            )}

            {/* sub-toggles */}
            <div
              style={{
                opacity: settings.captchaMaster ? 1 : 0.4,
                pointerEvents: settings.captchaMaster ? "auto" : "none",
                transition: "opacity 0.2s",
              }}
            >
              <SectionLabel title={t("settingsExt.sectionBuiltInSolvers")} />
              <SettingRow
                settingId="Audio solver / speech-to-text"
                label={t("settingsExt.captchaAudio")}
                sub={t("settingsExt.captchaAudioSub")}
              >
                <Toggle on={settings.captchaAudio} onToggle={() => tog("captchaAudio")} />
              </SettingRow>
              <SettingRow settingId="hCaptcha support" label={t("settingsExt.captchaHcaptcha")} sub={t("settingsExt.captchaHcaptchaSub")}>
                <Toggle on={settings.captchaHcaptcha} onToggle={() => tog("captchaHcaptcha")} />
              </SettingRow>
              <SettingRow settingId="reCAPTCHA v2 / v3" label={t("settingsExt.captchaRecaptcha")} sub={t("settingsExt.captchaRecaptchaSub")}>
                <Toggle on={settings.captchaRecaptcha} onToggle={() => tog("captchaRecaptcha")} />
              </SettingRow>
              <SettingRow settingId="Image / positional click" label={t("settingsExt.captchaPositional")} sub={t("settingsExt.captchaPositionalSub")}>
                <Toggle on={settings.captchaPositional} onToggle={() => tog("captchaPositional")} />
              </SettingRow>
              <SettingRow settingId="Auto-skip after timeout" label={t("settingsExt.captchaAutoSkip")} sub={t("settingsExt.captchaAutoSkipSub")}>
                <div className="flex items-center gap-2">
                  <Toggle on={settings.captchaAutoSkip} onToggle={() => tog("captchaAutoSkip")} />
                  {settings.captchaAutoSkip && (
                    <input
                      type="number"
                      className="win-input"
                      value={settings.captchaAutoSkipSecs}
                      onChange={(e) => set("captchaAutoSkipSecs", e.target.value)}
                      style={{ width: "52px", textAlign: "right" }}
                    />
                  )}
                  {settings.captchaAutoSkip && (
                    <span style={{ fontSize: "10px", color: "var(--ink-35)" }}>s</span>
                  )}
                </div>
              </SettingRow>
              <SettingRow settingId="CAPTCHA sound alert" label={t("settingsExt.captchaSound")} sub={t("settingsExt.captchaSoundSub")}>
                <Toggle on={settings.captchaSound} onToggle={() => tog("captchaSound")} />
              </SettingRow>

              <SectionLabel title={t("settingsExt.sectionExternalSolvers")} />
              <div className="captcha-warning mb-2" style={{ padding: "8px 12px" }}>
                <div className="flex items-center gap-2">
                  <Icon d={ic.alertTriangle} size={12} style={{ color: "var(--warning)" }} />
                  <span style={{ fontSize: "10px", color: "var(--warning)" }}>
                    {t("settingsExt.externalSolversWarning")}
                  </span>
                </div>
              </div>
              <SettingRow settingId="2captcha / Anti-Captcha" label={t("settingsExt.captcha2captcha")} sub={t("settingsExt.captcha2captchaSub")}>
                <Toggle on={settings.captcha2captcha} onToggle={() => tog("captcha2captcha")} />
              </SettingRow>
              {settings.captcha2captcha && (
                <SettingRow settingId="API key" label={t("settingsExt.captchaApiKey")} sub={t("settingsExt.captchaApiKeySub")} indent>
                  <div className="flex items-center gap-1.5">
                    <Icon d={ic.key} size={12} style={{ color: "var(--ink-30)" }} />
                    <input
                      type="password"
                      className="win-input"
                      placeholder="••••••••••••••••••••"
                      style={{ width: "150px" }}
                      value={captchaKey}
                      onChange={(e) => setCaptchaKey(e.target.value)}
                      onBlur={() => {
                        if (captchaKey.trim()) {
                          const save = onSaveSecret?.("captcha-2captcha", captchaKey.trim());
                          if (save) void save.then(() => setCaptchaKey(""));
                        }
                      }}
                    />
                  </div>
                </SettingRow>
              )}
              <SettingRow settingId="FlareSolverr" label="FlareSolverr" sub={t("settingsExt.captchaFlareSub")}>
                <Toggle on={settings.captchaFlare} onToggle={() => tog("captchaFlare")} />
              </SettingRow>
              {settings.captchaFlare && (
                <SettingRow settingId="FlareSolverr endpoint" label={t("settingsExt.captchaFlareEndpoint")} indent>
                  <div className="flex items-center gap-1.5">
                    <input
                      type="text"
                      className="win-input"
                      value={settings.captchaFlareEndpoint}
                      onChange={(e) => set("captchaFlareEndpoint", e.target.value)}
                      placeholder="http://localhost:8191"
                      style={{ width: "180px" }}
                    />
                    <span
                      className="w-2 h-2 rounded-full shrink-0"
                      style={{
                        background: settings.captchaFlareEndpoint ? "var(--success)" : "rgba(255,255,255,0.2)",
                      }}
                    />
                  </div>
                </SettingRow>
              )}
              <SettingRow
                settingId="Auto-solve every CAPTCHA"
                label={t("settingsExt.captchaAutoSolve")}
                sub={t("settingsExt.captchaAutoSolveSub")}
              >
                <Toggle
                  on={settings.captchaAutoSolve ?? false}
                  onToggle={() => set("captchaAutoSolve", !(settings.captchaAutoSolve ?? false))}
                />
              </SettingRow>
              <div style={{ paddingLeft: 24, opacity: settings.captchaAutoSolve ? 1 : 0.5 }}>
                <SettingRow
                  settingId="Auto-solve CAPTCHAs in Explore"
                  label={t("exploreCaptcha.label")}
                  sub={t("exploreCaptcha.description")}
                >
                  <Toggle
                    label={t("exploreCaptcha.label")}
                    disabled={!settings.captchaMaster || !settings.captchaAutoSolve}
                    on={Boolean(settings.captchaMaster && settings.captchaAutoSolve && (settings.captchaAutoSolveExplore ?? true))}
                    onToggle={() => set("captchaAutoSolveExplore", !(settings.captchaAutoSolveExplore ?? true))}
                  />
                </SettingRow>
              </div>
              <SettingRow
                settingId="Auto-open Cloudflare Turnstile in browser"
                label={t("settingsExt.captchaAutoOpenTurnstile")}
                sub={t("settingsExt.captchaAutoOpenTurnstileSub")}
              >
                <Toggle
                  on={settings.captchaAutoOpenManual ?? false}
                  onToggle={() => set("captchaAutoOpenManual", !(settings.captchaAutoOpenManual ?? false))}
                />
              </SettingRow>
            </div>

            {/* pending queue */}
            <div data-setting="Pending Challenges">
              <SectionLabel title={t("settingsExt.sectionPendingChallenges")} />
            </div>
            {captchaError && (
              <p role="alert" style={{ fontSize: "10px", color: "var(--danger)", marginBottom: "8px" }}>
                {captchaError}
              </p>
            )}
            {captchaPending.length === 0 && (
              <p className="figma-empty-state" style={{ fontSize: "10px", padding: "12px 0" }}>
                {t("settingsExt.noPendingChallenges")}
              </p>
            )}
            {captchaPending.map((ch) => {
              const solution = captchaSolutions[ch.id] || "";
              const busy = captchaBusy === ch.id;
              return (
                <div
                  key={ch.id}
                  className="flex items-center gap-3 px-3 py-2.5 rounded-lg mb-1"
                  style={{ background: "var(--surface-03)", border: "1px solid var(--line-07)" }}
                >
                  <Icon d={ic.shield} size={14} style={{ color: "var(--warning)", flexShrink: 0 }} />
                  <div className="flex-1 min-w-0">
                    <p style={{ fontSize: "11px", fontWeight: 500, color: "var(--ink-80)" }}>
                      {ch.provider_id}
                    </p>
                    <p style={{ fontSize: "9.5px", color: "var(--ink-35)" }}>
                      {ch.captcha_type} · {ch.task_id || t("settingsExt.captchaTransferFallback")}
                    </p>
                  </div>
                  <span
                    style={{
                      fontSize: "9.5px",
                      color: "var(--warning)",
                      fontFamily: "'JetBrains Mono',monospace",
                    }}
                  >
                    {Math.ceil(ch.time_remaining)}s
                  </span>
                  <input
                    className="win-input"
                    value={solution}
                    disabled={busy}
                    placeholder={ch.captcha_type === "image_text" ? t("settingsExt.captchaPlaceholderText") : t("settingsExt.captchaPlaceholderToken")}
                    aria-label={t("settingsExt.captchaSolutionAria", { provider: ch.provider_id })}
                    style={{ width: "110px" }}
                    onChange={(e) =>
                      setCaptchaSolutions((current) => ({ ...current, [ch.id]: e.target.value }))
                    }
                  />
                  <button
                    type="button"
                    disabled={!solution.trim() || busy || !onCaptchaSolve}
                    onClick={() => void solvePendingCaptcha(ch.id, solution, ch.captcha_type)}
                    className="px-2 py-1 rounded transition-colors cursor-pointer disabled:opacity-50"
                    style={{
                      fontSize: "10px",
                      fontWeight: 600,
                      color: "var(--accent-light)",
                      background: "var(--accent-soft)",
                      border: "1px solid var(--accent-line)",
                    }}
                  >
                    {busy ? "…" : t("captchas.solve")}
                  </button>
                  <button
                    type="button"
                    className="ui-btn ghost"
                    disabled={busy || !onCaptchaSkip}
                    onClick={() => void skipPendingCaptcha(ch.id)}
                    style={{ fontSize: "10px", padding: "3px 8px" }}
                  >
                    {t("captchas.skip")}
                  </button>
                </div>
              );
            })}
          </>
        )}

        {/* ── VPN & ROUTES ────────────────────────────────────── */}
        {tab === "routes" && (
          <>
            {/* active route card */}
            <div className="route-card p-4 mt-4 mb-4">
              <div className="flex items-center justify-between mb-3">
                <div className="flex items-center gap-2">
                  {connectingTo ? (
                    <Icon d={ic.refreshCw} size={14} className="spin" style={{ color: "var(--warning)" }} />
                  ) : (
                    <span
                      className="w-2 h-2 rounded-full"
                      style={{
                        background: settings.activeLocation === "" ? "var(--danger)" : "var(--success)",
                        boxShadow: `0 0 6px ${settings.activeLocation === "" ? "var(--danger)" : "var(--success)"}`,
                      }}
                    />
                  )}
                  <span style={{ fontSize: "11px", fontWeight: 600, color: "var(--ink-85)" }}>
                    {connectingTo ? t("settingsExt.routeConnecting") : activeLoc.id === "direct" ? t("routes.routeTypes.direct") : activeLoc.name}
                  </span>
                </div>
                <span
                  style={{
                    fontSize: "9.5px",
                    color: "var(--ink-35)",
                    fontFamily: "'JetBrains Mono',monospace",
                  }}
                >
                    {/* No fabricated documentation IP: show the real endpoint host when known. */}
                    {(routes.find((r) => r.id === activeLoc.id)?.endpoint || "").replace(/^[^@/]*@/, "") || "—"}
                </span>
              </div>
              <div className="flex items-center gap-4">
                <div>
                  <p
                    style={{
                      fontSize: "10px",
                      color: "var(--ink-40)",
                      letterSpacing: "0.08em",
                      textTransform: "uppercase",
                    }}
                  >
                    {t("routes.columns.latency")}
                  </p>
                  <p
                    style={{
                      fontSize: "13px",
                      fontWeight: 700,
                      color: "var(--success)",
                      fontFamily: "'JetBrains Mono',monospace",
                    }}
                  >
                    {/* Not measured by the engine yet: no number rather than a made-up 0. */}
                    {activeLoc.ping > 0 ? activeLoc.ping : "—"}
                    {activeLoc.ping > 0 && <span style={{ fontSize: "9px", fontWeight: 400 }}>ms</span>}
                  </p>
                </div>
                <div>
                  <p
                    style={{
                      fontSize: "10px",
                      color: "var(--ink-40)",
                      letterSpacing: "0.08em",
                      textTransform: "uppercase",
                    }}
                  >
                    {t("settingsExt.routeTypeLabel")}
                  </p>
                  <p style={{ fontSize: "11px", fontWeight: 500, color: "var(--ink-70)" }}>
                    {t(`routes.routeTypes.${routeKinds[settings.routeType] ?? "direct"}`, { defaultValue: settings.routeType })}
                  </p>
                </div>
                <div>
                  <p
                    style={{
                      fontSize: "10px",
                      color: "var(--ink-40)",
                      letterSpacing: "0.08em",
                      textTransform: "uppercase",
                    }}
                  >
                    {t("routes.columns.status")}
                  </p>
                  <p
                    style={{
                      fontSize: "11px",
                      fontWeight: 500,
                      color: connectingTo ? "var(--warning)" : "var(--success)",
                    }}
                  >
                    {connectingTo ? t("settingsExt.routeSwitching") : t("settingsExt.statusConnected")}
                  </p>
                </div>
              </div>
            </div>

            {/* warning */}
            <div
              className="flex items-start gap-2 px-3 py-2.5 rounded-lg mb-4"
              style={{ background: "rgba(245,158,11,0.08)", border: "1px solid rgba(245,158,11,0.2)" }}
            >
              <Icon
                d={ic.alertTriangle}
                size={13}
                style={{ color: "var(--warning)", flexShrink: 0, marginTop: "1px" }}
              />
              <p style={{ fontSize: "10px", color: "var(--ink-45)", lineHeight: 1.6 }}>
                {t("settingsExt.routeRotationWarning")}
              </p>
            </div>

            {/* route type selector */}
            <div data-setting="Route Type">
              <SectionLabel title={t("settingsExt.sectionRouteType")} />
            </div>
            <div className="segmented mb-4">
              {["Direct", "SOCKS5", "HTTP Proxy", "System VPN", "WireGuard"].map((r) => {
                const available =
                  r === "Direct" ||
                  routes.some((route) => route.enabled !== false && route.kind === routeKinds[r]);
                return (
                  <button
                    key={r}
                    disabled={!available}
                    onClick={() => set("routeType", r)}
                    className={`segmented-btn ${settings.routeType === r ? "active" : ""}`}
                    title={available ? undefined : t("settingsExt.routeConfigureFirst")}
                  >
                    {t(`routes.routeTypes.${routeKinds[r]}`, { defaultValue: r })}
                  </button>
                );
              })}
            </div>

            {/* locations */}
            {settings.routeType !== "Direct" && (
              <>
                <SectionLabel title={t("settingsExt.sectionServerLocation")} />
                <div className="space-y-0.5 mb-4">
                  {routeLocations.map((loc) => {
                    const isActive = settings.activeLocation === loc.id;
                    const isConnecting = connectingTo === loc.id;
                    const healthColor =
                      loc.health === "good"
                        ? "var(--success)"
                        : loc.health === "ok"
                          ? "var(--warning)"
                          : loc.health === "unknown"
                            ? "var(--ink-35)"
                            : "var(--danger)";
                    return (
                      <div
                        key={loc.id}
                        onClick={() => !isActive && !connectingTo && switchLocation(loc.id)}
                        className={`route-location-row ${isActive ? "active" : ""}`}
                        style={{ cursor: isActive || connectingTo ? "default" : "pointer" }}
                      >
                        <span style={{ fontSize: "16px", lineHeight: 1, flexShrink: 0 }}>{loc.flag}</span>
                        <span
                          style={{
                            flex: 1,
                            fontSize: "11.5px",
                            fontWeight: isActive ? 600 : 400,
                            color: isActive ? "var(--accent-light)" : "var(--ink-80)",
                          }}
                        >
                          {loc.name}
                        </span>
                        {loc.servers > 0 && (
                          <span style={{ fontSize: "9px", color: "var(--ink-30)" }}>
                            {t("settingsExt.routeServersCount", { count: loc.servers })}
                          </span>
                        )}
                        {isConnecting ? (
                          <Icon d={ic.refreshCw} size={12} className="spin" style={{ color: "var(--warning)" }} />
                        ) : isActive ? (
                          <Icon d={ic.check} size={12} style={{ color: "var(--accent-light)" }} />
                        ) : (
                          <div className="flex items-center gap-1.5">
                            <span
                              style={{
                                fontSize: "9.5px",
                                color: "var(--ink-35)",
                                fontFamily: "'JetBrains Mono',monospace",
                              }}
                            >
                              {loc.ping > 0 ? `${loc.ping}ms` : "—"}
                            </span>
                            <span className="w-1.5 h-1.5 rounded-full" style={{ background: healthColor }} />
                          </div>
                        )}
                      </div>
                    );
                  })}
                </div>
              </>
            )}

            {/* route history */}
            <SectionLabel title={t("settingsExt.sectionRecentRouteHistory")} />
            <div className="space-y-1">
              {([] as Array<{ time: string; route: string; result: string }>).map((r, i) => {
                const rc = r.result === "success" ? "var(--success)" : r.result === "rotated" ? "var(--warning)" : "var(--danger)";
                return (
                  <div
                    key={i}
                    className="flex items-center gap-3 px-3 py-1.5"
                    style={{ background: "var(--surface-02)", borderRadius: "6px" }}
                  >
                    <span
                      style={{
                        fontSize: "9.5px",
                        color: "var(--ink-30)",
                        fontFamily: "'JetBrains Mono',monospace",
                        width: "48px",
                      }}
                    >
                      {r.time}
                    </span>
                    <span
                      style={{
                        fontSize: "10px",
                        color: "var(--ink-60)",
                        fontFamily: "'JetBrains Mono',monospace",
                        flex: 1,
                      }}
                    >
                      {r.route}
                    </span>
                    <span style={{ fontSize: "9.5px", color: rc, fontWeight: 600, textTransform: "capitalize" }}>
                      {r.result}
                    </span>
                  </div>
                );
              })}
            </div>
          </>
        )}

        {tab === "accounts" && (
          <div className="space-y-6">
            <div className="flex items-center justify-between">
              <div>
                <p data-setting="Provider & Hoster Accounts" style={{ fontSize: "12px", fontWeight: 700, color: "var(--ink-90)" }}>
                  {t("settingsExt.accountsHeading")}
                </p>
                <p style={{ fontSize: "10px", color: "var(--ink-40)", marginTop: "2px" }}>
                  {t("settingsExt.accountsSub")}
                </p>
              </div>

              <button
                onClick={() => setShowAddAccount((v) => !v)}
                className="px-3 py-1.5 bg-blue-600 hover:bg-blue-500 rounded text-xs font-medium text-white transition-colors flex items-center gap-1.5"
              >
                <Icon d={ic.plus} size={12} />
                <span>{showAddAccount ? t("common.cancel") : t("settingsExt.addAccountBtn")}</span>
              </button>
            </div>

            {accountSuccess && (
              <div className="p-2.5 bg-emerald-500/10 border border-emerald-500/20 text-[var(--success)] text-xs rounded">
                {accountSuccess}
              </div>
            )}

            {accountError && (
              <div className="p-2.5 bg-red-500/10 border border-red-500/20 text-[var(--danger)] text-xs rounded">
                {accountError}
              </div>
            )}

            {/* Add Account Drawer / Form */}
            {showAddAccount && (
              <form
                onSubmit={handleCreateAccount}
                className="p-4 rounded-xl bg-[var(--surface-03)] border border-[var(--line-09)] space-y-3.5"
              >
                <p style={{ fontSize: "11px", fontWeight: 600, color: "var(--ink-85)" }}>
                  {t("settingsExt.configureNewAccount")}
                </p>

                <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                  <div>
                    <label className="text-[10px] text-[var(--ink-50)] block mb-1">{t("settingsExt.providerServiceLabel")}</label>
                    <select
                      value={newAccProvider}
                      onChange={(e) => setNewAccProvider(e.target.value)}
                      className="win-select w-full text-xs"
                    >
                      <option value="google-drive">{t("settingsExt.providerGoogleDrive")}</option>
                      <option value="mega">Mega</option>
                      <option value="real-debrid">Real-Debrid</option>
                      <option value="alldebrid">AllDebrid</option>
                      <option value="premiumize">Premiumize</option>
                      <option value="torbox">TorBox</option>
                      <option value="mega-debrid">Mega-Debrid</option>
                      <option value="1fichier">1Fichier</option>
                      <option value="rapidgator">Rapidgator</option>
                      <option value="mediafire">MediaFire</option>
                      <option value="webshare">Webshare.cz</option>
                      <option value="generic">{t("settingsExt.providerGeneric")}</option>
                    </select>
                  </div>

                  <div>
                    <label className="text-[10px] text-[var(--ink-50)] block mb-1">{t("settingsExt.accountLabelField")}</label>
                    <input
                      type="text"
                      value={newAccLabel}
                      onChange={(e) => setNewAccLabel(e.target.value)}
                      placeholder={t("settingsExt.accountLabelPlaceholder")}
                      className="win-input w-full text-xs"
                      required
                    />
                  </div>
                </div>

                {newAccProvider === "google-drive" && (
                  <div className="p-3 bg-blue-500/10 border border-blue-500/20 rounded-lg space-y-2">
                    <div className="flex items-center justify-between">
                      <span className="text-[11px] font-semibold text-[var(--accent-light)]">
                        {t("settingsExt.googleDriveAuthTitle")}
                      </span>
                      {googleAuthUrl && (
                        <button
                          type="button"
                          onClick={() => openLink(googleAuthUrl)}
                          className="text-[10px] text-[var(--accent-light)] hover:underline flex items-center gap-1 cursor-pointer"
                        >
                          <Icon d={ic.externalLink} size={11} />
                          <span>{t("settingsExt.googleDriveAuthBtn")}</span>
                        </button>
                      )}
                    </div>
                    <p className="text-[10px] text-[var(--ink-50)]">
                      {t("settingsExt.googleDriveAuthHelp")} (<code>SID=...</code>).
                    </p>
                  </div>
                )}

                {["mega", "1fichier", "mediafire", "rapidgator"].includes(newAccProvider) && (
                  <div className="p-2.5 bg-amber-500/10 border border-amber-500/25 rounded-lg text-[10.5px] text-[var(--warning)] leading-relaxed">
                    {newAccProvider === "mega"
                      ? "Authenticated MEGA downloads are not supported yet. Saving a key stores it securely but will not bypass MEGA IP quotas — use Rotate IP & Retry or a debrid account instead."
                      : `Live verification and authenticated downloads for ${newAccProvider} are not yet implemented; saved credentials are stored as unverified.`}
                  </div>
                )}

                {newAccProvider === "webshare" && (
                  <div>
                    <label className="text-[10px] text-[var(--ink-50)] block mb-1">
                      Webshare.cz Username or Email
                    </label>
                    <input
                      type="text"
                      value={newAccUsername}
                      onChange={(e) => setNewAccUsername(e.target.value)}
                      autoComplete="off"
                      spellCheck={false}
                      placeholder="username or email"
                      className="win-input w-full text-xs"
                      required
                    />
                  </div>
                )}

                <div>
                  <label className="text-[10px] text-[var(--ink-50)] block mb-1">
                    {newAccProvider === "google-drive"
                      ? t("settingsExt.secretLabelGoogle")
                      : newAccProvider === "webshare"
                        ? "Webshare.cz Password"
                        : t("settingsExt.secretLabelGeneric")}
                  </label>
                  {newAccProvider === "google-drive" || newAccProvider === "generic" ? (
                    <textarea
                      value={newAccSecret}
                      onChange={(e) => setNewAccSecret(e.target.value)}
                      rows={3}
                      autoComplete="off"
                      spellCheck={false}
                      placeholder={
                        newAccProvider === "google-drive"
                          ? t("settingsExt.secretPlaceholderGoogle")
                          : t("settingsExt.secretPlaceholderGeneric")
                      }
                      className="win-input w-full p-2.5 text-xs font-mono"
                      required
                    />
                  ) : (
                    <input
                      type="password"
                      value={newAccSecret}
                      onChange={(e) => setNewAccSecret(e.target.value)}
                      autoComplete="off"
                      spellCheck={false}
                      placeholder={
                        ["real-debrid", "alldebrid", "premiumize", "torbox", "mega-debrid"].includes(newAccProvider)
                          ? "Enter API token (stored in OS keychain, unverified until tested)"
                          : t("settingsExt.secretPlaceholderGeneric")
                      }
                      className="win-input w-full text-xs font-mono"
                      required
                    />
                  )}
                </div>

                <div className="flex justify-end gap-2 pt-1">
                  <button
                    type="button"
                    onClick={() => setShowAddAccount(false)}
                    className="ui-btn ghost"
                  >
                    {t("common.cancel")}
                  </button>
                  <button
                    type="submit"
                    className="px-4 py-1.5 bg-blue-600 hover:bg-blue-500 text-white rounded text-xs font-medium cursor-pointer"
                  >
                    {t("settingsExt.saveAccountBtn")}
                  </button>
                </div>
              </form>
            )}

            {/* List of Configured Accounts */}
            <div className="space-y-2">
              <SectionLabel title={t("settingsExt.configuredAccountsTitle", { count: accountsList.length })} />

              {accountsList.length === 0 ? (
                <div className="p-8 rounded-xl bg-[var(--surface-02)] border border-[var(--line-05)] text-center text-[11.5px] text-[var(--ink-40)]">
                  {t("settingsExt.noAccountsConfigured")}
                </div>
              ) : (
                <div className="space-y-2">
                  {accountsList.map((acc) => (
                    <div
                      key={acc.id}
                      className="p-3.5 rounded-lg bg-[var(--surface-03)] border border-[var(--line-05)] flex items-center justify-between"
                    >
                      <div className="space-y-0.5">
                        <div className="flex items-center gap-2">
                          <span className="text-xs font-semibold text-[var(--text-primary)]">{acc.label}</span>
                          <span className="px-1.5 py-0.5 rounded bg-[var(--surface-10)] text-[9.5px] text-[var(--ink-60)] uppercase font-mono">
                            {acc.provider_id}
                          </span>
                        </div>
                        <span className="text-[10px] text-[var(--ink-40)] font-mono">
                          {t("settingsExt.accountIdState", { id: acc.id.slice(0, 8), state: acc.state || "unverified" })}
                        </span>
                      </div>

                      <div className="flex items-center gap-3">
                        <button
                          type="button"
                          onClick={() => handleDeleteAccount(acc.id)}
                          className="text-[11px] text-[var(--danger)] opacity-80 hover:opacity-100 hover:underline cursor-pointer"
                        >
                          {t("common.remove")}
                        </button>
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </div>

            {sitePasswords && (
              <div className="space-y-2 pt-2">
                <SectionLabel title={`Saved site archive passwords (${sitePasswords.origins.length})`} />
                {!sitePasswords.persistent && (
                  <p className="text-[10.5px] text-[var(--warning)]">
                    OS keyring unavailable — saved passwords last for this session only.
                  </p>
                )}
                {sitePasswords.origins.length === 0 ? (
                  <div className="p-4 rounded-lg bg-[var(--surface-02)] border border-[var(--line-05)] text-[11px] text-[var(--ink-40)]">
                    No saved site archive passwords yet. Check “Remember for site” when entering an archive password.
                  </div>
                ) : (
                  <div className="space-y-1.5">
                    {sitePasswords.origins.map((entry) => (
                      <div key={entry.origin} className="p-2.5 rounded-lg bg-[var(--surface-03)] border border-[var(--line-05)] flex items-center justify-between">
                        <span className="text-xs font-mono text-[var(--text-primary)]">{entry.origin}</span>
                        <button
                          type="button"
                          onClick={() => void forgetSitePassword(entry.origin).then(() =>
                            listSitePasswordOrigins().then(setSitePasswords)
                          )}
                          className="text-[11px] text-[var(--danger)] opacity-80 hover:opacity-100 hover:underline cursor-pointer"
                        >
                          Forget
                        </button>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            )}
          </div>
        )}
        </div>
      </div>
    </div>
  );
}
