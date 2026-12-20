// Single source of truth for resolving local file and folder paths for
// downloads, packages, and history items across the UI.

export interface FileLocationLike {
  extractedDirectory?: string;
  name?: string | null;
  destination?: string | null;
  status?: string | null;
}

function normalizeDirPath(raw: string): string {
  const trimmed = raw.trim();
  if (!trimmed) return "";
  if (/^[a-zA-Z]:[/\\]*$/.test(trimmed)) return `${trimmed[0]}:\\`;
  if (trimmed === "/") return "/";
  return trimmed.replace(/[/\\]+$/, "");
}

function endsWithFileName(dest: string, name: string): boolean {
  const lowerDest = dest.toLowerCase();
  const lowerName = name.toLowerCase();
  return (
    lowerDest === lowerName ||
    lowerDest.endsWith(`\\${lowerName}`) ||
    lowerDest.endsWith(`/${lowerName}`)
  );
}

/**
 * Resolve the concrete file path on disk for a download task.
 *
 * `destination` may be either the containing folder (common for multi-part
 * packages and directory-targeted tasks) or the full file path itself.
 */
export function resolveDownloadFilePath(
  item: FileLocationLike | null | undefined,
  fallbackDir?: string | null
): string | null {
  if (!item || item.extractedDirectory) return null;
  const dest = normalizeDirPath(item.destination || fallbackDir || "");
  if (!dest) return null;

  const name = (item.name || "").trim();
  if (!name) return dest;
  if (endsWithFileName(dest, name)) return dest;

  const sep = dest.includes("\\") ? "\\" : "/";
  return dest.endsWith("\\") || dest.endsWith("/") ? `${dest}${name}` : `${dest}${sep}${name}`;
}

/**
 * Resolve the containing folder path for a download or multi-file package.
 */
export function resolveDownloadFolderPath(
  item: FileLocationLike | null | undefined,
  fallbackDir?: string | null
): string | null {
  if (item?.extractedDirectory) return item.extractedDirectory;
  if (!item) return fallbackDir ? normalizeDirPath(fallbackDir) || null : null;
  const dest = normalizeDirPath(item.destination || fallbackDir || "");
  if (!dest) return null;

  const name = (item.name || "").trim();
  if (name && endsWithFileName(dest, name)) {
    const parent = dest.slice(0, dest.length - name.length - 1);
    if (!parent) return dest;
    return /^[a-zA-Z]:$/.test(parent) ? `${parent}\\` : parent;
  }
  return dest;
}

/** Whether a single download item can be opened directly as a finished file. */
export function canOpenDownloadedFile(
  item: FileLocationLike | null | undefined,
  fallbackDir?: string | null
): boolean {
  if (!item || item.status !== "completed") return false;
  return Boolean(resolveDownloadFilePath(item, fallbackDir));
}
