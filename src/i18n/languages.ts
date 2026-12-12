export type TextDirection = "ltr" | "rtl";

export interface LanguageOption {
  code: string;
  nativeName: string;
  englishName: string;
  dir: TextDirection;
  tier: 1 | 2 | 3;
  /** Extra native/English search tokens so users can always find their language. */
  searchTerms?: string[];
  /** True for dev/QA pseudo-locales (not shown in production builds). */
  devOnly?: boolean;
}

export const SUPPORTED_LANGUAGES: readonly LanguageOption[] = [
  // Tier 1 — Launch Core (10 locales)
  { code: "en", nativeName: "English", englishName: "English (US)", dir: "ltr", tier: 1, searchTerms: ["us", "american", "default"] },
  { code: "zh-Hans", nativeName: "简体中文", englishName: "Chinese (Simplified)", dir: "ltr", tier: 1, searchTerms: ["chinese", "mandarin", "zh-cn", "zhongwen", "中文"] },
  { code: "zh-Hant", nativeName: "繁體中文", englishName: "Chinese (Traditional)", dir: "ltr", tier: 1, searchTerms: ["chinese", "taiwan", "hong kong", "zh-tw", "中文"] },
  { code: "es", nativeName: "Español", englishName: "Spanish", dir: "ltr", tier: 1, searchTerms: ["espanol", "castellano"] },
  { code: "de", nativeName: "Deutsch", englishName: "German", dir: "ltr", tier: 1, searchTerms: ["sprache", "deutschland"] },
  { code: "fr", nativeName: "Français", englishName: "French", dir: "ltr", tier: 1, searchTerms: ["francais", "langue"] },
  { code: "pt-BR", nativeName: "Português (Brasil)", englishName: "Portuguese (Brazil)", dir: "ltr", tier: 1, searchTerms: ["portugues", "brazil", "brasil"] },
  { code: "ru", nativeName: "Русский", englishName: "Russian", dir: "ltr", tier: 1, searchTerms: ["russkiy", "язык"] },
  { code: "ja", nativeName: "日本語", englishName: "Japanese", dir: "ltr", tier: 1, searchTerms: ["nihongo", "言語", "japan"] },
  { code: "ko", nativeName: "한국어", englishName: "Korean", dir: "ltr", tier: 1, searchTerms: ["hangugeo", "언어", "korea"] },

  // Tier 2 — Broad Global Reach (12 locales)
  { code: "it", nativeName: "Italiano", englishName: "Italian", dir: "ltr", tier: 2, searchTerms: ["lingua"] },
  { code: "pl", nativeName: "Polski", englishName: "Polish", dir: "ltr", tier: 2, searchTerms: ["jezyk"] },
  { code: "tr", nativeName: "Türkçe", englishName: "Turkish", dir: "ltr", tier: 2, searchTerms: ["turkce", "dil"] },
  { code: "nl", nativeName: "Nederlands", englishName: "Dutch", dir: "ltr", tier: 2, searchTerms: ["taal"] },
  { code: "uk", nativeName: "Українська", englishName: "Ukrainian", dir: "ltr", tier: 2, searchTerms: ["ukrainska", "мова"] },
  { code: "vi", nativeName: "Tiếng Việt", englishName: "Vietnamese", dir: "ltr", tier: 2, searchTerms: ["tieng viet", "vietnam"] },
  { code: "id", nativeName: "Bahasa Indonesia", englishName: "Indonesian", dir: "ltr", tier: 2, searchTerms: ["bahasa"] },
  { code: "th", nativeName: "ไทย", englishName: "Thai", dir: "ltr", tier: 2, searchTerms: ["ภาษาไทย"] },
  { code: "cs", nativeName: "Čeština", englishName: "Czech", dir: "ltr", tier: 2, searchTerms: ["cestina", "jazyk"] },
  { code: "sv", nativeName: "Svenska", englishName: "Swedish", dir: "ltr", tier: 2, searchTerms: ["sprak"] },
  { code: "fi", nativeName: "Suomi", englishName: "Finnish", dir: "ltr", tier: 2, searchTerms: ["kieli"] },
  { code: "el", nativeName: "Ελληνικά", englishName: "Greek", dir: "ltr", tier: 2, searchTerms: ["ellinika", "γλώσσα"] },

  // Tier 3 — RTL & Complex Scripts (4 locales)
  { code: "ar", nativeName: "العربية", englishName: "Arabic", dir: "rtl", tier: 3, searchTerms: ["arabic", "rtl", "اللغة"] },
  { code: "he", nativeName: "עברית", englishName: "Hebrew", dir: "rtl", tier: 3, searchTerms: ["hebrew", "ivrit", "rtl"] },
  { code: "fa", nativeName: "فارسی", englishName: "Persian", dir: "rtl", tier: 3, searchTerms: ["farsi", "persian", "rtl"] },
  { code: "hi", nativeName: "हिन्दी", englishName: "Hindi", dir: "ltr", tier: 3, searchTerms: ["hindi", "भाषा"] },
] as const;

export const DEV_PSEUDO_LANGUAGES: readonly LanguageOption[] = [
  { code: "qps-ploc", nativeName: "[!! Pseudo-Locale (+40%) !!]", englishName: "QA Pseudo-Locale", dir: "ltr", tier: 3, devOnly: true },
  { code: "qps-plocm", nativeName: "[!! Pseudo-RTL (Mirror) !!]", englishName: "QA Pseudo-RTL", dir: "rtl", tier: 3, devOnly: true },
] as const;

export const SUPPORTED_CODES = new Set<string>(SUPPORTED_LANGUAGES.map((l) => l.code));

const LEGACY_MAP: Record<string, string> = {
  "english (us)": "en",
  "english": "en",
  "en-us": "en",
  "en-gb": "en",
  "deutsch": "de",
  "español": "es",
  "espanol": "es",
  "français": "fr",
  "francais": "fr",
  "日本語": "ja",
  "日本詞": "ja", // Legacy typo in useFigmaShellState.ts
  "zh-cn": "zh-Hans",
  "zh-sg": "zh-Hans",
  "zh-tw": "zh-Hant",
  "zh-hk": "zh-Hant",
  "zh-mo": "zh-Hant",
  "zh": "zh-Hans",
  "pt": "pt-BR",
  "pt-pt": "pt-BR",
};

/**
 * Resolves a raw BCP-47 tag or legacy display string to a supported MossDL locale code.
 * Returns null if unrecognized.
 */
export function matchSupportedLocale(raw?: string | null): string | null {
  if (!raw) return null;
  const trimmed = raw.trim();
  if (!trimmed) return null;
  if (trimmed === "qps-ploc" || trimmed === "qps-plocm") return trimmed;
  if (SUPPORTED_CODES.has(trimmed)) return trimmed;

  const lower = trimmed.toLowerCase().replace(/_/g, "-");
  if (LEGACY_MAP[lower]) return LEGACY_MAP[lower];

  // Exact case-insensitive match
  const exact = SUPPORTED_LANGUAGES.find((l) => l.code.toLowerCase() === lower);
  if (exact) return exact.code;

  // Match Chinese scripts explicitly
  if (lower.startsWith("zh-")) {
    if (lower.includes("hant") || lower.includes("tw") || lower.includes("hk") || lower.includes("mo")) {
      return "zh-Hant";
    }
    return "zh-Hans";
  }

  // Primary subtag match (e.g. "de-AT" -> "de", "es-MX" -> "es", "fr-CA" -> "fr")
  const primary = lower.split("-")[0];
  if (LEGACY_MAP[primary]) return LEGACY_MAP[primary];
  const byPrimary = SUPPORTED_LANGUAGES.find((l) => l.code.toLowerCase() === primary);
  return byPrimary ? byPrimary.code : null;
}

/** Detects the best supported MossDL locale from the browser/OS preferences. */
export function detectSystemLocale(): string {
  if (typeof navigator === "undefined") return "en";
  const candidates = [
    ...(Array.isArray(navigator.languages) ? navigator.languages : []),
    navigator.language,
  ];
  for (const candidate of candidates) {
    const matched = matchSupportedLocale(candidate);
    if (matched) return matched;
  }
  return "en";
}

/**
 * Normalizes a persisted `settings.language` value:
 * - `"auto"` or empty -> `"auto"` (will resolve via OS locale at runtime)
 * - Legacy display names (`"English (US)"`, `"Deutsch"`, etc.) -> BCP-47 code
 * - Unknown strings -> `"en"`
 */
export function normalizeLanguageSetting(raw?: string | null): string {
  if (!raw || raw.trim().toLowerCase() === "auto") return "auto";
  return matchSupportedLocale(raw) ?? "en";
}

/** Resolves a persisted `settings.language` value to a concrete active locale code. */
export function resolveActiveLocale(raw?: string | null): string {
  const normalized = normalizeLanguageSetting(raw);
  if (normalized === "auto") return detectSystemLocale();
  return normalized;
}

export function getLanguageMeta(code: string): LanguageOption {
  const found =
    SUPPORTED_LANGUAGES.find((l) => l.code === code) ??
    DEV_PSEUDO_LANGUAGES.find((l) => l.code === code);
  return found ?? SUPPORTED_LANGUAGES[0];
}

export function isRtlLocale(code: string): boolean {
  return getLanguageMeta(code).dir === "rtl";
}
