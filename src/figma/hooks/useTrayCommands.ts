// Runs system tray menu items that need the UI. The ids and the event name
// match src-tauri/src/tray.rs; the tray handles the rest itself.
import { useEffect, useRef } from "react";
import { listen } from "@tauri-apps/api/event";

export type TrayHandlers = Record<string, () => void>;

export function useTrayCommands(handlers: TrayHandlers): void {
  // Handlers change on every render; a ref keeps one stable listener.
  const handlersRef = useRef(handlers);
  handlersRef.current = handlers;

  useEffect(() => {
    if (!("__TAURI_INTERNALS__" in window)) return;
    let disposed = false;
    let unlisten: (() => void) | undefined;
    listen<string>("tray-command", ({ payload }) => {
      const handler = handlersRef.current[payload];
      if (handler) handler();
      else console.warn("[Tray] No handler for command", payload);
    })
      .then((dispose) => {
        if (disposed) dispose();
        else unlisten = dispose;
      })
      .catch((error) => console.error("[Tray] Could not listen for commands", error));
    return () => {
      disposed = true;
      unlisten?.();
    };
  }, []);
}
