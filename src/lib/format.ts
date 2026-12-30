/**
 * Canonical formatting utilities for bytes, transfer rates, durations, and dates.
 * Single source of truth across the MossDL frontend.
 */

let currentLocale = "en";

export function setFormatLocale(locale: string): void {
  currentLocale = locale || "en";
}

export function getFormatLocale(): string {
  return currentLocale;
}

const BYTE_UNITS_BY_LANG: Record<string, readonly [string, string, string, string, string, string]> = {
  fr: ["o", "Ko", "Mo", "Go", "To", "Po"],
  ru: ["Б", "КБ", "МБ", "ГБ", "ТБ", "ПБ"],
  uk: ["Б", "КБ", "МБ", "ГБ", "ТБ", "ПБ"],
};

const DEFAULT_BYTE_UNITS: readonly [string, string, string, string, string, string] = [
  "B", "KB", "MB", "GB", "TB", "PB",
];

const PER_SEC_BY_LANG: Record<string, string> = {
  ru: "/с",
  uk: "/с",
};

const UNKNOWN_SIZE_BY_LANG: Record<string, string> = {
  en: "Unknown size",
  de: "Unbekannte Größe",
  es: "Tamaño desconocido",
  fr: "Taille inconnue",
  "pt-BR": "Tamanho desconhecido",
  ru: "Неизвестный размер",
  uk: "Невідомий розмір",
  ja: "サイズ不明",
  ko: "알 수 없는 크기",
  "zh-Hans": "未知大小",
  "zh-Hant": "未知大小",
  it: "Dimensione sconosciuta",
  pl: "Nieznany rozmiar",
  tr: "Bilinmeyen boyut",
  nl: "Onbekende grootte",
  vi: "Không rõ dung lượng",
  id: "Ukuran tidak diketahui",
  th: "ไม่ทราบขนาด",
  cs: "Neznámá velikost",
  sv: "Okänd storlek",
  fi: "Tuntematon koko",
  el: "Άγνωστο μέγεθος",
  ar: "حجم غير معروف",
  he: "גודל לא ידוע",
  fa: "حجم نامشخص",
  hi: "अज्ञात आकार",
};

function intlLocale(locale: string): string {
  if (!locale || locale.startsWith("qps-")) return "en";
  return locale;
}

function byteUnitsFor(locale: string): readonly [string, string, string, string, string, string] {
  const base = locale.split("-")[0];
  return BYTE_UNITS_BY_LANG[locale] ?? BYTE_UNITS_BY_LANG[base] ?? DEFAULT_BYTE_UNITS;
}

function formatNumber(val: number, dec: number, locale: string): string {
  const loc = intlLocale(locale);
  if (loc === "en") return val.toFixed(dec);
  try {
    return new Intl.NumberFormat(loc, {
      minimumFractionDigits: dec,
      maximumFractionDigits: dec,
    }).format(val);
  } catch {
    return val.toFixed(dec);
  }
}

export function formatBytes(bytes?: number | null, locale = currentLocale): string {
  const units = byteUnitsFor(locale);
  if (bytes === undefined || bytes === null || isNaN(bytes)) {
    const base = locale.split("-")[0];
    return UNKNOWN_SIZE_BY_LANG[locale] ?? UNKNOWN_SIZE_BY_LANG[base] ?? "Unknown size";
  }
  if (bytes <= 0) return `0 ${units[0]}`;
  if (bytes < 1024) return `${Math.round(bytes)} ${units[0]}`;

  let val = bytes;
  let idx = 0;
  while (val >= 1024 && idx < units.length - 1) {
    val /= 1024;
    idx += 1;
  }

  const dec = val >= 100 ? 0 : 1;
  return `${formatNumber(val, dec, locale)} ${units[idx]}`;
}

export function formatSpeed(bytesPerSec?: number | null, locale = currentLocale): string {
  const base = locale.split("-")[0];
  const suffix = PER_SEC_BY_LANG[locale] ?? PER_SEC_BY_LANG[base] ?? "/s";
  const units = byteUnitsFor(locale);
  if (!bytesPerSec || bytesPerSec <= 0 || isNaN(bytesPerSec)) {
    return `0 ${units[0]}${suffix}`;
  }
  return `${formatBytes(bytesPerSec, locale)}${suffix}`;
}

export function formatPercent(current: number, total: number): number {
  if (!total || total <= 0 || isNaN(total)) return 0;
  return Math.min(100, Math.max(0, Math.round((Math.min(current, total) / total) * 100)));
}

/**
 * Splits a filename into `[prefix, suffix]` so CSS truncation (`prefix…` + `suffix`)
 * always keeps multi-part suffixes (`.part01.rar`, `.7z.001`, `.r01`) and file extensions visible.
 * Returns `null` for short strings that don't benefit from middle truncation.
 */
export function splitMiddleEllipsis(text: string): [string, string] | null {
  if (!text || text.length < 18) return null;

  const compoundMatch = text.match(
    /(\.part\d+\.[a-z0-9]{2,5}|\.(?:tar|7z|zip|rar)\.(?:gz|bz2|xz|zst|lz4|\d{2,4})|\.[rR]\d{2,3}|\.[a-zA-Z0-9]{1,6})$/
  );
  const extLen = compoundMatch ? compoundMatch[1].length : 0;
  const desiredTail = Math.max(extLen + 5, 11);
  const maxTail = Math.floor(text.length * 0.48);
  const tailLen = Math.min(desiredTail, maxTail);
  if (tailLen < 5 || text.length - tailLen < 6) return null;

  return [text.slice(0, text.length - tailLen), text.slice(text.length - tailLen)];
}

export function formatDuration(seconds?: number | null, locale = currentLocale): string {
  if (!seconds || seconds <= 0 || !isFinite(seconds)) return "--";
  const s = Math.round(seconds);
  const loc = intlLocale(locale);
  const isJaZhKo = loc.startsWith("ja") || loc.startsWith("zh") || loc.startsWith("ko");
  const uS = loc.startsWith("ru") || loc.startsWith("uk") ? "с" : isJaZhKo ? (loc.startsWith("ko") ? "초" : "秒") : "s";
  const uM = loc.startsWith("ru") || loc.startsWith("uk") ? "м" : isJaZhKo ? (loc.startsWith("ko") ? "분" : "分") : "m";
  const uH = loc.startsWith("ru") || loc.startsWith("uk") ? "ч" : loc.startsWith("zh") ? "时" : loc.startsWith("ja") ? "時間" : loc.startsWith("ko") ? "시간" : "h";

  if (s < 60) return `${s}${uS}`;
  const m = Math.floor(s / 60);
  const remS = s % 60;
  if (m < 60) return `${m}${uM} ${remS}${uS}`;
  const h = Math.floor(m / 60);
  const remM = m % 60;
  return `${h}${uH} ${remM}${uM}`;
}

export function formatRelativeTime(timestampMs: number, locale = currentLocale): string {
  if (!timestampMs || !isFinite(timestampMs)) return "";
  const diffSec = Math.round((timestampMs - Date.now()) / 1000);
  const absSec = Math.abs(diffSec);
  const loc = intlLocale(locale);
  try {
    const rtf = new Intl.RelativeTimeFormat(loc, { numeric: "auto", style: "short" });
    if (absSec < 45) return rtf.format(0, "second");
    if (absSec < 3600) return rtf.format(Math.round(diffSec / 60), "minute");
    if (absSec < 86400) return rtf.format(Math.round(diffSec / 3600), "hour");
    return rtf.format(Math.round(diffSec / 86400), "day");
  } catch {
    if (absSec < 45) return "just now";
    if (absSec < 3600) return `${Math.round(absSec / 60)}m ago`;
    if (absSec < 86400) return `${Math.round(absSec / 3600)}h ago`;
    return `${Math.round(absSec / 86400)}d ago`;
  }
}

export function formatShortDate(timestampMs: number, locale = currentLocale): string {
  if (!timestampMs || !isFinite(timestampMs)) return "";
  try {
    return new Date(timestampMs).toLocaleDateString(intlLocale(locale), {
      month: "short",
      day: "numeric",
    });
  } catch {
    return new Date(timestampMs).toLocaleDateString();
  }
}

export function formatShortTime(timestampMs: number, locale = currentLocale): string {
  if (!timestampMs || !isFinite(timestampMs)) return "";
  try {
    return new Date(timestampMs).toLocaleTimeString(intlLocale(locale), {
      hour: "2-digit",
      minute: "2-digit",
    });
  } catch {
    return new Date(timestampMs).toLocaleTimeString();
  }
}
