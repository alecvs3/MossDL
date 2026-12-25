/** True only for valid http:// or https:// URLs (case-insensitive). */
export const isHttpUrl = (url?: string | null): url is string => {
  if (!url) return false;
  try {
    const parsed = new URL(url.trim());
    return parsed.protocol === "http:" || parsed.protocol === "https:";
  } catch {
    return false;
  }
};
