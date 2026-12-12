import { useContext, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { openPath, setPluginEnabled } from "../../../api";
import { Icon, ic, ProviderIcon, ProviderPresentationContext } from "../../icons";
import { Toggle } from "../../ui/SettingsControls";
import "./plugins.css";

// Where "Request a plugin" goes: the repo's plugin-request issue form.
export const PLUGIN_REQUEST_URL = "https://github.com/alecvs3/MossDL/issues/new?template=plugin_request.yml";

const CATEGORIES = [
  { id: "all", labelKey: "common.all" },
  { id: "cloud", labelKey: "settingsExt.pluginCatCloud" },
  { id: "file-host", labelKey: "settingsExt.pluginCatFileHost" },
  { id: "video", labelKey: "settingsExt.pluginCatVideo" },
  { id: "images", labelKey: "settingsExt.pluginCatImages" },
  { id: "audio", labelKey: "settingsExt.pluginCatAudio" },
  { id: "social", labelKey: "settingsExt.pluginCatSocial" },
  { id: "any-site", labelKey: "settingsExt.pluginCatAnySite" },
] as const;

// Manifest capabilities worth telling a user about, in plain words.
const FEATURE_KEYS: Record<string, string> = {
  folders: "settingsExt.pluginFeatFolders",
  ranges: "settingsExt.pluginFeatRanges",
  accounts: "settingsExt.pluginFeatAccounts",
  encrypted: "settingsExt.pluginFeatEncrypted",
  passwords: "settingsExt.pluginFeatPasswords",
  browser: "settingsExt.pluginFeatBrowser",
};

export function PluginsTab({ initialQuery = "" }: { initialQuery?: string }) {
  const { t } = useTranslation();
  const providers = useContext(ProviderPresentationContext);
  const [query, setQuery] = useState(initialQuery);
  const [category, setCategory] = useState<(typeof CATEGORIES)[number]["id"]>("all");
  // The engine's answer to a toggle, shown until the next snapshot carries it.
  const [answered, setAnswered] = useState<Record<string, boolean>>({});
  const [error, setError] = useState<string | null>(null);

  /** "mega.nz", "bunkr.cr +7", or "Any site" for pattern-only plugins like the direct-link resolver. */
  const hostSummary = (hosts: string[]): string => {
    const named = hosts.filter((h) => !h.includes("*"));
    if (named.length === 0) {
      return hosts.some((h) => h !== "*") ? t("settingsExt.pluginHostsSoftware") : t("settingsExt.pluginHostsAny");
    }
    return named.length > 1 ? `${named[0]} +${named.length - 1}` : named[0];
  };

  const visible = useMemo(() => {
    const q = query.trim().toLowerCase();
    return providers
      .filter((p) => category === "all" || p.category === category)
      .filter((p) => !q || p.display_name.toLowerCase().includes(q) || p.hosts.some((h) => h.includes(q)))
      .sort((a, b) => a.display_name.localeCompare(b.display_name));
  }, [providers, query, category]);

  const toggle = async (id: string, enabled: boolean) => {
    setError(null);
    try {
      const result = await setPluginEnabled(id, enabled);
      setAnswered((prev) => ({ ...prev, [id]: result.enabled ?? enabled }));
    } catch (err) {
      setError(t("settingsExt.pluginToggleError", { id, error: err instanceof Error ? err.message : String(err) }));
    }
  };

  return (
    <div className="pl-page">
      <header className="pl-head">
        <div>
          <h2>{t("settings.tabs.plugins")}</h2>
          <p>{t("settingsExt.pluginsDescription", { count: providers.length })}</p>
        </div>
        <label className="pl-search">
          <Icon d={ic.search} size={12} />
          <input value={query} onChange={(e) => setQuery(e.target.value)} placeholder={t("settingsExt.pluginsSearchPlaceholder")} aria-label={t("settingsExt.pluginsSearchAria")} />
        </label>
      </header>

      <div className="pl-cats" role="tablist" aria-label={t("settingsExt.pluginsCategoryAria")}>
        {CATEGORIES.map((c) => (
          <button key={c.id} type="button" role="tab" aria-selected={category === c.id}
            className={`pl-cat ${category === c.id ? "on" : ""}`} onClick={() => setCategory(c.id)}>
            {t(c.labelKey)}
          </button>
        ))}
      </div>

      {error && <p className="pl-error" role="alert">{error}</p>}

      <div className="pl-grid">
        {visible.map((p) => {
          const enabled = answered[p.id] ?? p.enabled;
          const features = (p.capabilities ?? []).filter((c) => FEATURE_KEYS[c]);
          return (
            <article key={p.id} className={`pl-card ${enabled ? "" : "off"}`}>
              <div className="pl-tile"><ProviderIcon provider={p.id} size={24} /></div>
              <div className="pl-body">
                <div className="pl-name">{p.display_name}</div>
                <div className="pl-hosts" title={p.hosts.join(", ")}>{hostSummary(p.hosts)}</div>
                {features.length > 0 && (
                  <div className="pl-chips">{features.map((c) => <span key={c}>{t(FEATURE_KEYS[c] as never)}</span>)}</div>
                )}
              </div>
              <Toggle on={enabled} onToggle={() => void toggle(p.id, !enabled)} />
            </article>
          );
        })}
        <button type="button" className="pl-card pl-request" onClick={() => void openPath(PLUGIN_REQUEST_URL)
          .catch((err: unknown) => setError(t("settingsExt.pluginOpenGithubError", { error: String(err) })))}>
          <div className="pl-tile"><Icon d={ic.plus} size={18} /></div>
          <div className="pl-body">
            <div className="pl-name">{t("settingsExt.pluginRequestTitle")}</div>
            <div className="pl-hosts">{t("settingsExt.pluginRequestSub")}</div>
          </div>
          <Icon d={ic.externalLink} size={12} />
        </button>
      </div>
      {visible.length === 0 && query.trim() && <p className="pl-empty">{t("settingsExt.pluginsNoMatches", { query })}</p>}
    </div>
  );
}
