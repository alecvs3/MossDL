// A modal makes everything outside its subtree inert, even a top-layer popover.
// Keep one portal target so moving it preserves the draft, pin and X-Ray state.
export function mountHudLayer(layer: HTMLDivElement): () => void {
  const modals = Array.from(document.querySelectorAll<HTMLDialogElement>("dialog:modal"));
  const supportsPopover = typeof layer.showPopover === "function";
  if (supportsPopover) layer.popover = "manual";
  layer.dataset.livewireHud = "true";
  Object.assign(layer.style, {
    position: "fixed", inset: "0", margin: "0", width: "100%", height: "100%",
    padding: "0", border: "0", background: "transparent", pointerEvents: "none",
    overflow: "visible", zIndex: "2147483647",
  });

  const attach = () => {
    const owner = modals.at(-1) ?? document.body;
    if (layer.parentElement !== owner) owner.appendChild(layer);
    if (supportsPopover && !layer.matches(":popover-open")) layer.showPopover();
  };
  attach();

  const observer = new MutationObserver((records) => {
    // Prefer opening order over DOM order for overlapping dialogs. Closed
    // dialogs may be unmounted without ever receiving an open-attribute change.
    let changed = false;
    for (const record of records) {
      const dialog = record.target;
      if (record.type !== "attributes" || !(dialog instanceof HTMLDialogElement)) continue;
      const index = modals.indexOf(dialog);
      if (index !== -1) modals.splice(index, 1);
      if (dialog.matches(":modal")) modals.push(dialog);
      changed = true;
    }
    for (let i = modals.length - 1; i >= 0; --i) {
      if (!modals[i].isConnected) {
        modals.splice(i, 1);
        changed = true;
      }
    }
    if (changed || !layer.isConnected) attach();
  });
  observer.observe(document.body, { subtree: true, childList: true, attributeFilter: ["open"] });
  return () => {
    observer.disconnect();
    layer.remove();
  };
}

export const LIVEWIRE_MARK_DRAFT_KEY = "mossdl.livewire.markDraft.v1";

export interface MarkDraft {
  note: string;
  open: boolean;
  savedAt: number;
}

export type DraftStorageLike = Pick<Storage, "getItem" | "setItem" | "removeItem">;

function getDefaultStorage(): DraftStorageLike | null {
  try {
    return typeof window !== "undefined" ? window.localStorage : null;
  } catch {
    return null; // Blocked storage (private mode / sandboxed webview) disables draft persistence
  }
}

export function readMarkDraft(storage: DraftStorageLike | null = getDefaultStorage()): MarkDraft | null {
  if (!storage) return null;
  try {
    const raw = storage.getItem(LIVEWIRE_MARK_DRAFT_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as unknown;
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) return null;
    const rec = parsed as Record<string, unknown>;
    if (typeof rec.note !== "string" || typeof rec.open !== "boolean") return null;
    if (typeof rec.savedAt !== "number" || !Number.isFinite(rec.savedAt)) return null;
    if (!rec.open && !rec.note.trim()) return null;
    return { note: rec.note, open: rec.open, savedAt: rec.savedAt };
  } catch {
    return null; // Corrupted or unreadable draft storage falls back to an empty composer
  }
}

export function writeMarkDraft(
  draft: MarkDraft,
  storage: DraftStorageLike | null = getDefaultStorage(),
): boolean {
  if (!storage) return false;
  if (!draft.open && !draft.note.trim()) {
    clearMarkDraft(storage);
    return false;
  }
  try {
    storage.setItem(LIVEWIRE_MARK_DRAFT_KEY, JSON.stringify(draft));
    return true;
  } catch {
    return false; // Quota/security errors must never break the LiveWire HUD
  }
}

export function clearMarkDraft(storage: DraftStorageLike | null = getDefaultStorage()): boolean {
  if (!storage) return false;
  try {
    storage.removeItem(LIVEWIRE_MARK_DRAFT_KEY);
    return true;
  } catch {
    return false; // Storage removal failure must not trap the composer open
  }
}

export function formatDraftSavedHint(savedAt: number, now: number = Date.now()): string {
  const secs = Math.max(0, Math.floor((now - savedAt) / 1000));
  if (secs < 5) return "just now";
  if (secs < 60) return `${secs}s ago`;
  const mins = Math.floor(secs / 60);
  if (mins < 60) return `${mins}m ago`;
  const hours = Math.floor(mins / 60);
  if (hours < 24) return `${hours}h ago`;
  return `${Math.floor(hours / 24)}d ago`;
}
