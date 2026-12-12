/**
 * Lightweight, zero-dependency translation bridge for pure `.ts` modules
 * (e.g. `liveAdapters.ts`, `fileKinds.ts`, `hotkeys.ts`) that are also imported
 * directly by Node unit tests without Vite (`import.meta.glob`).
 *
 * In the browser/Tauri runtime, `src/i18n/index.ts` registers `i18next.t`.
 * In Node tests, `tr()` falls back to interpolating `defaultValue`.
 */

export type TranslatorFn = (
  key: string,
  defaultValue: string,
  params?: Record<string, unknown>,
) => string;

let activeTranslator: TranslatorFn = (_key, defaultValue, params) => {
  if (!params) return defaultValue;
  return defaultValue.replace(/\{\{\s*([a-zA-Z0-9_.-]+)\s*\}\}/g, (_, name: string) =>
    params[name] !== undefined && params[name] !== null ? String(params[name]) : "",
  );
};

export function registerTranslator(fn: TranslatorFn): void {
  activeTranslator = fn;
}

export function tr(
  key: string,
  defaultValue: string,
  params?: Record<string, unknown>,
): string {
  return activeTranslator(key, defaultValue, params);
}
