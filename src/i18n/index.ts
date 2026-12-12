import i18n from "i18next";
import { initReactI18next } from "react-i18next";
import en from "./locales/en.json";
import { isRtlLocale, resolveActiveLocale } from "./languages";
import { pseudoLocalizeBundle } from "./pseudo";
import { setFormatLocale } from "../lib/format";
import { registerTranslator } from "../lib/i18nBridge";
import { setTrayLabels } from "../api";

// Lazy Vite code-splitting: every non-English locale is loaded on demand as its own chunk.
const localeLoaders = import.meta.glob<{ default: Record<string, unknown> }>("./locales/*.json");

const loadedLocales = new Set<string>(["en"]);

async function ensureLocaleLoaded(code: string): Promise<void> {
  if (loadedLocales.has(code)) return;

  if (code === "qps-ploc" || code === "qps-plocm") {
    const pseudo = pseudoLocalizeBundle(en);
    i18n.addResourceBundle(code, "translation", pseudo, true, true);
    loadedLocales.add(code);
    return;
  }

  const path = `./locales/${code}.json`;
  const loader = localeLoaders[path];
  if (!loader) {
    console.warn(`[i18n] No locale bundle found for "${code}", falling back to English.`);
    return;
  }

  try {
    const mod = await loader();
    i18n.addResourceBundle(code, "translation", mod.default, true, true);
    loadedLocales.add(code);
  } catch (error) {
    console.warn(`[i18n] Failed to load locale "${code}":`, error);
  }
}

void i18n.use(initReactI18next).init({
  resources: {
    en: { translation: en },
  },
  lng: "en",
  fallbackLng: "en",
  interpolation: {
    escapeValue: false,
  },
  returnNull: false,
  returnEmptyString: false,
});

registerTranslator((key, defaultValue, params) =>
  String(i18n.t(key as never, { defaultValue, ...(params ?? {}) })),
);

function syncDocumentAndTray(code: string): void {
  setFormatLocale(code);
  if (typeof document !== "undefined") {
    document.documentElement.lang = code === "qps-ploc" || code === "qps-plocm" ? "en" : code;
    document.documentElement.dir = isRtlLocale(code) ? "rtl" : "ltr";
  }

  const t = i18n.getFixedT(code);
  void setTrayLabels({
    show: t("nav.tray.show"),
    "add-url": t("nav.tray.addUrl"),
    "pause-all": t("nav.tray.pauseAll"),
    "resume-all": t("nav.tray.resumeAll"),
    "open-folder": t("nav.tray.openFolder"),
    "go-grabber": t("nav.tray.explore"),
    "go-history": t("nav.tray.history"),
    settings: t("nav.tray.settings"),
    quit: t("nav.tray.quit"),
  });
}

/**
 * Resolves a persisted language setting (`"auto"`, BCP-47 tag, or legacy display name),
 * lazy-loads its translation catalog, switches i18next live, updates `<html lang dir>`,
 * updates locale-aware formatters, and relabels the native OS system tray.
 */
export async function applyLanguage(settingValue?: string | null): Promise<string> {
  const resolved = resolveActiveLocale(settingValue);
  await ensureLocaleLoaded(resolved);
  if (i18n.language !== resolved) {
    await i18n.changeLanguage(resolved);
  }
  syncDocumentAndTray(resolved);
  return resolved;
}

export function getActiveLocale(): string {
  return i18n.language || "en";
}

export { i18n };
export default i18n;
