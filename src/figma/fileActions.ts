// Unified UI file-action layer for opening, "Open with…", and revealing
// downloaded files and package folders across every view.
import { openPath, openWith, revealInFolder } from "../api";
import {
  canOpenDownloadedFile,
  resolveDownloadFilePath,
  resolveDownloadFolderPath,
  type FileLocationLike,
} from "../lib/filePaths";
import { toast } from "./ui/Toasts";
import { tr } from "../lib/i18nBridge";
import { browserPage } from "../lib/stopReason";
import type { Download } from "./types";

function formatError(err: unknown): string {
  if (err instanceof Error) return err.message;
  return typeof err === "string" ? err : "Unknown error";
}

/** Open the page of a download that has to continue in the user's own browser. */
export async function openDownloadPage(d: Download): Promise<void> {
  const page = browserPage(d);
  if (!page) return;
  try {
    await openPath(page);
  } catch (err) {
    toast(`${tr("wizard.extension.linkError", "Could not open the link in your browser.")} ${formatError(err)}`, { tone: "danger" });
  }
}

/** Open a completed download with the OS default application. */
export async function openDownloadedFile(
  item: FileLocationLike,
  fallbackDir?: string | null
): Promise<boolean> {
  if (item.extractedDirectory) return openDownloadFolder(item);
  if (!canOpenDownloadedFile(item, fallbackDir)) {
    toast("File is not finished yet", { tone: "danger" });
    return false;
  }
  const filePath = resolveDownloadFilePath(item, fallbackDir);
  if (!filePath) return false;
  try {
    await openPath(filePath);
    return true;
  } catch (err) {
    toast(`Couldn't open file: ${formatError(err)}`, { tone: "danger" });
    return false;
  }
}

/** Open the OS "Open with…" application picker for a completed download. */
export async function openDownloadedFileWith(
  item: FileLocationLike,
  fallbackDir?: string | null
): Promise<boolean> {
  if (!canOpenDownloadedFile(item, fallbackDir)) {
    toast("File is not finished yet", { tone: "danger" });
    return false;
  }
  const filePath = resolveDownloadFilePath(item, fallbackDir);
  if (!filePath) return false;
  try {
    await openWith(filePath);
    return true;
  } catch (err) {
    toast(`Couldn't open picker: ${formatError(err)}`, { tone: "danger" });
    return false;
  }
}

/**
 * Reveal a download in the OS file manager.
 * Completed single files are highlighted in Explorer/Finder; unfinished tasks
 * or missing files fall back to opening the containing folder.
 */
export async function revealDownloadedFile(
  item: FileLocationLike,
  fallbackDir?: string | null
): Promise<boolean> {
  const filePath = item.status === "completed" ? resolveDownloadFilePath(item, fallbackDir) : null;
  const folderPath = resolveDownloadFolderPath(item, fallbackDir);
  if (filePath) {
    try {
      await revealInFolder(filePath);
      return true;
    } catch {
      // File may have been moved or extracted; fall back to opening its folder.
    }
  }
  if (!folderPath) return false;
  try {
    await openPath(folderPath);
    return true;
  } catch (err) {
    toast(`Couldn't open folder: ${formatError(err)}`, { tone: "danger" });
    return false;
  }
}

/** Open a download or package folder directly. */
export async function openDownloadFolder(
  itemOrPath: FileLocationLike | string,
  fallbackDir?: string | null
): Promise<boolean> {
  const folderPath =
    typeof itemOrPath === "string"
      ? itemOrPath
      : resolveDownloadFolderPath(itemOrPath, fallbackDir);
  if (!folderPath) return false;
  try {
    await openPath(folderPath);
    return true;
  } catch (err) {
    toast(`Couldn't open folder: ${formatError(err)}`, { tone: "danger" });
    return false;
  }
}
