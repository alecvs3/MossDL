// The right-click menu for a download, a multi-part package or a selection.
// Items are data for ActionMenu; labels say how many downloads they act on.
import { ic } from "../icons";
import type { DownloadWithHistory } from "../types";
import type { MenuEntry } from "../ui/ActionMenu";

export type DownloadMenuAction =
  | "open" | "copy" | "directory" | "folder" | "rename" | "prioritize" | "toggle" | "retry" | "remove";

export function downloadMenu(
  targets: DownloadWithHistory[],
  isPackage: boolean,
  act: (action: DownloadMenuAction) => void
): MenuEntry[] {
  const many = targets.length > 1;
  const scope = isPackage ? `all parts (${targets.length})` : `${targets.length} downloads`;
  const label = (one: string) => (many ? `${one} ${scope}` : one);
  const running = targets.some((d) => d.status === "downloading");
  const unfinished = targets.some((d) => d.status !== "completed");

  return [
    ...(many && !isPackage ? [] : [{ label: "Open details", icon: ic.externalLink, onSelect: () => act("open") }]),
    { label: many ? `Copy ${targets.length} addresses` : "Copy address", icon: ic.clipboardList, onSelect: () => act("copy") },
    { label: "Open download folder", icon: ic.folder, disabled: !targets[0]?.destination, onSelect: () => act("folder") },
    { label: "Set save directory…", icon: ic.settings, onSelect: () => act("directory") },
    "-",
    ...(many ? [] : [{ label: "Rename…", icon: ic.pencil, onSelect: () => act("rename") }]),
    { label: many ? `Move ${scope} to top` : "Move to top", icon: ic.zap, disabled: !unfinished, onSelect: () => act("prioritize") },
    { label: label(running ? "Pause" : "Resume"), icon: running ? ic.pause : ic.play, disabled: !unfinished, onSelect: () => act("toggle") },
    { label: label("Retry"), icon: ic.refreshCw, onSelect: () => act("retry") },
    "-",
    { label: `${label("Remove")}…`, icon: ic.trash, kbd: "Del", danger: true, onSelect: () => act("remove") },
  ];
}
