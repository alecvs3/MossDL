// The right-click menu for a download, a multi-part package or a selection.
// Items are data for ActionMenu; labels say how many downloads they act on.
import { ic } from "../icons";
import { archiveTargets } from "../archiveTargets";
import { type DownloadWithHistory } from "../types";
import type { MenuEntry } from "../ui/ActionMenu";
import { isFailedPart, isRunningPart } from "../packageActions";
import { canOpenDownloadedFile } from "../../lib/filePaths";

export type DownloadMenuAction =
  | "open-file" | "open-with" | "open" | "copy" | "directory" | "folder" | "rename" | "prioritize" | "toggle" | "retry" | "remove"
  | "archive-password" | "retry-extract" | "extract-elsewhere";

export function downloadMenu(
  targets: DownloadWithHistory[],
  isPackage: boolean,
  act: (action: DownloadMenuAction) => void,
  defaultSavePath?: string,
  jobs = archiveTargets(targets)
): MenuEntry[] {
  const many = targets.length > 1;
  const scope = isPackage ? `all parts (${targets.length})` : `${targets.length} downloads`;
  const label = (one: string) => (many ? `${one} ${scope}` : one);
  const running = targets.some(isRunningPart);
  const unfinished = targets.some((d) => d.status !== "completed");
  const single = !many && !isPackage ? targets[0] : undefined;
  const canOpenFile = canOpenDownloadedFile(single, defaultSavePath);
  const hasLocation = Boolean(targets[0]?.destination || defaultSavePath);
  // Retrying several downloads only restarts the failed ones; finished parts are kept.
  const failed = targets.filter(isFailedPart).length;
  const retryLabel = !many ? "Retry" : isPackage ? `Retry failed parts (${failed})` : `Retry ${failed} failed`;
  // A package's extraction runs on one part (the engine's archive job owner).
  const passwords = jobs.filter(job => job.password).length;

  return [
    ...(canOpenFile
      ? [
          { label: "Open", icon: ic.externalLink, onSelect: () => act("open-file") },
          { label: "Open with…", icon: ic.layers, onSelect: () => act("open-with") },
        ]
      : []),
    ...(many && !isPackage ? [] : [{ label: "Open details", icon: ic.info, onSelect: () => act("open") }]),
    { label: many ? `Copy ${targets.length} addresses` : "Copy address", icon: ic.clipboardList, onSelect: () => act("copy") },
    { label: targets.some(d => d.extractedDirectory) ? "Open extracted folder" : canOpenFile ? "Show in folder" : "Open download folder", icon: ic.folder, disabled: !hasLocation, onSelect: () => act("folder") },
    { label: "Set save directory…", icon: ic.settings, onSelect: () => act("directory") },
    "-",
    ...(many ? [] : [{ label: "Rename…", icon: ic.pencil, onSelect: () => act("rename") }]),
    { label: many ? `Move ${scope} to top` : "Move to top", icon: ic.zap, disabled: !unfinished, onSelect: () => act("prioritize") },
    { label: label(running ? "Pause" : "Resume"), icon: running ? ic.pause : ic.play, disabled: !unfinished, onSelect: () => act("toggle") },
    { label: retryLabel, icon: ic.refreshCw, disabled: many && failed === 0, onSelect: () => act("retry") },
    ...(passwords ? [{
      label: passwords > 1 ? `Enter archive passwords (${passwords})…` : "Enter archive password…",
      icon: ic.key, onSelect: () => act("archive-password"),
    }] : []),
    ...(jobs.length
      ? [
          { label: "Retry extraction", icon: ic.refreshCw, onSelect: () => act("retry-extract") },
          { label: "Extract to another folder…", icon: ic.folder, onSelect: () => act("extract-elsewhere") },
        ]
      : []),
    "-",
    { label: `${label("Remove")}…`, icon: ic.trash, kbd: "Del", danger: true, onSelect: () => act("remove") },
  ];
}
