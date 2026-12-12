import assert from "node:assert/strict";
import {
  SUPPORTED_LANGUAGES,
  isRtlLocale,
  matchSupportedLocale,
  normalizeLanguageSetting,
} from "../src/i18n/languages.ts";
import { pseudoLocalizeString } from "../src/i18n/pseudo.ts";
import { formatBytes, formatSpeed } from "../src/lib/format.ts";

assert.equal(SUPPORTED_LANGUAGES.length, 26, "26 languages supported across Tiers 1-3");

// Legacy display names & typos normalize cleanly to BCP-47 codes
assert.equal(normalizeLanguageSetting("auto"), "auto");
assert.equal(normalizeLanguageSetting(""), "auto");
assert.equal(normalizeLanguageSetting("English (US)"), "en");
assert.equal(normalizeLanguageSetting("Deutsch"), "de");
assert.equal(normalizeLanguageSetting("Español"), "es");
assert.equal(normalizeLanguageSetting("Français"), "fr");
assert.equal(normalizeLanguageSetting("日本語"), "ja");
assert.equal(normalizeLanguageSetting("日本詞"), "ja", "legacy Japanese typo migrates cleanly");

// Regional BCP-47 fallback
assert.equal(matchSupportedLocale("zh-CN"), "zh-Hans");
assert.equal(matchSupportedLocale("zh-TW"), "zh-Hant");
assert.equal(matchSupportedLocale("de-AT"), "de");
assert.equal(matchSupportedLocale("pt"), "pt-BR");

// RTL detection
assert.equal(isRtlLocale("ar"), true);
assert.equal(isRtlLocale("he"), true);
assert.equal(isRtlLocale("fa"), true);
assert.equal(isRtlLocale("qps-plocm"), true);
assert.equal(isRtlLocale("en"), false);
assert.equal(isRtlLocale("ja"), false);

// Pseudo-localization protects placeholders & DNT tokens and adds boundary markers
const pseudo = pseudoLocalizeString("Resume {{count}} MossDL files via Click'N'Load");
assert.ok(pseudo.startsWith("[!! ") && pseudo.endsWith(" !!]"), "pseudo wraps with boundary markers");
assert.ok(pseudo.includes("{{count}}"), "pseudo preserves interpolation placeholder");
assert.ok(pseudo.includes("MossDL"), "pseudo preserves DNT brand token");
assert.ok(pseudo.includes("Click'N'Load"), "pseudo preserves Click'N'Load");

// Locale-aware byte & speed formatting
assert.equal(formatBytes(1024 * 1024 * 12.4, "en"), "12.4 MB");
assert.ok(formatBytes(1024 * 1024 * 12.4, "fr").includes("Mo"), "French uses Mo");
assert.ok(formatSpeed(1024 * 1024 * 5, "ru").includes("МБ/с"), "Russian uses МБ/с");

console.log("i18n tests passed");
