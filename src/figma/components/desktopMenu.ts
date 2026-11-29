// The menu for right-clicking empty space on a page. Rows bring their own menu.
import { bindingsFor, formatBinding, HOTKEY_COMMANDS, type HotkeyMap } from "../../lib/hotkeys";
import { ic } from "../icons";
import type { Page } from "../types";
import type { MenuEntry } from "../ui/ActionMenu";

export function desktopMenu(p: {
  page: Page;
  hotkeys: HotkeyMap;
  addUrl: () => void;
  pasteUrl: () => void;
  openFolder?: () => void;
  goTo: (page: Page) => void;
  selectAll?: () => void;
  clearFinished?: () => void;
}): MenuEntry[] {
  // Shown keys follow the user's own bindings.
  const kbd = (id: string) => {
    const command = HOTKEY_COMMANDS.find((item) => item.id === id);
    const binding = command && bindingsFor(command, p.hotkeys)[0];
    return binding ? formatBinding(binding).replace(/ \+ /g, "+") : undefined;
  };
  return [
    { label: "Add link…", icon: ic.plus, kbd: kbd("add-url"), onSelect: p.addUrl },
    { label: "Add link from clipboard", icon: ic.clipboardList, kbd: kbd("add-from-clipboard"), onSelect: p.pasteUrl },
    ...(p.openFolder ? [{ label: "Open download folder", icon: ic.folder, onSelect: p.openFolder }] : []),
    "-",
    ...(p.page !== "downloads" ? [{ label: "Go to Downloads", icon: ic.download, kbd: kbd("go-downloads"), onSelect: () => p.goTo("downloads") }] : []),
    ...(p.page !== "explore" ? [{ label: "Go to Explore", icon: ic.globe, kbd: kbd("go-grabber"), onSelect: () => p.goTo("explore") }] : []),
    ...(p.selectAll ? ["-" as const, { label: "Select all", icon: ic.checkSquare, kbd: kbd("select-all"), onSelect: p.selectAll }] : []),
    ...(p.clearFinished ? ["-" as const, { label: "Clear finished…", icon: ic.clearDone, danger: true, kbd: kbd("clear-finished"), onSelect: p.clearFinished }] : []),
  ];
}
