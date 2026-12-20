import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import {
  clearMarkDraft,
  formatDraftSavedHint,
  mountHudLayer,
  readMarkDraft,
  writeMarkDraft,
} from "./hudLayer";
import {
  captureFlightBundle,
  setFpsSamplingEnabled,
  setPinnedInspectedElement,
  subscribeLiveWireVitals,
  type LiveWireVitals,
} from "./tracker";
import { XRayOverlay } from "./XRayOverlay";
import type { InspectedElementRef } from "./xray";

export function DevHud() {
  const [layer] = useState(() => document.createElement("div"));
  useLayoutEffect(() => mountHudLayer(layer), [layer]);
  const [initialDraft] = useState(() => readMarkDraft());
  const [visible, setVisible] = useState(true);
  const [marking, setMarking] = useState(() => Boolean(initialDraft?.open));
  const [note, setNote] = useState(() => initialDraft?.note ?? "");
  const [savedAt, setSavedAt] = useState<number | null>(() => initialDraft?.savedAt ?? null);
  const [restoredDraft, setRestoredDraft] = useState(() => Boolean(initialDraft?.note.trim()));
  const [submitting, setSubmitting] = useState(false);
  const [xray, setXray] = useState(false);
  const [pinnedRef, setPinnedRef] = useState<InspectedElementRef | null>(null);
  const [toast, setToast] = useState<string | null>(null);
  const [vitals, setVitals] = useState<LiveWireVitals | null>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  const noteRef = useRef(note);
  noteRef.current = note;
  const shouldFocusRef = useRef(Boolean(initialDraft?.open));
  const toastTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => subscribeLiveWireVitals(setVitals), []);

  useEffect(() => {
    setFpsSamplingEnabled(visible);
    return () => setFpsSamplingEnabled(false);
  }, [visible]);

  useEffect(() => () => {
    if (toastTimerRef.current !== null) clearTimeout(toastTimerRef.current);
  }, []);

  useEffect(() => {
    if (!vitals || !visible || !marking || !shouldFocusRef.current) return;
    shouldFocusRef.current = false;
    const frame = requestAnimationFrame(() => {
      const el = inputRef.current;
      if (!el) return;
      el.focus();
      const len = el.value.length;
      el.setSelectionRange(len, len);
    });
    return () => cancelAnimationFrame(frame);
  }, [vitals, visible, marking]);

  const showToast = useCallback((message: string) => {
    if (toastTimerRef.current !== null) clearTimeout(toastTimerRef.current);
    setToast(message);
    toastTimerRef.current = setTimeout(() => {
      setToast(null);
      toastTimerRef.current = null;
    }, 2600);
  }, []);

  const persistDraft = useCallback((nextNote: string, open: boolean) => {
    const now = Date.now();
    const persisted = writeMarkDraft({ note: nextNote, open, savedAt: now });
    setSavedAt(persisted ? now : null);
  }, []);

  const clearDraftState = useCallback(() => {
    noteRef.current = "";
    setMarking(false);
    setNote("");
    setSavedAt(null);
    setRestoredDraft(false);
    clearMarkDraft();
  }, []);

  const toggleXray = useCallback(() => {
    setXray((prev) => {
      if (prev) {
        setPinnedRef(null);
        setPinnedInspectedElement(null);
      }
      return !prev;
    });
  }, []);

  const openMarkPrompt = useCallback(() => {
    setVisible(true);
    setMarking(true);
    shouldFocusRef.current = true;
    persistDraft(noteRef.current, true);
  }, [persistDraft]);

  const collapseMarkPrompt = useCallback(() => {
    setMarking(false);
    persistDraft(noteRef.current, false);
  }, [persistDraft]);

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (!(e.ctrlKey || e.metaKey) || !e.shiftKey) return;
      const k = e.key.toLowerCase();
      if (k === "l") {
        e.preventDefault();
        setVisible((v) => !v);
      } else if (k === "m") {
        e.preventDefault();
        openMarkPrompt();
      }
    };
    window.addEventListener("keydown", onKeyDown, true);
    return () => window.removeEventListener("keydown", onKeyDown, true);
  }, [openMarkPrompt]);

  if (!import.meta.env.DEV || !visible || !vitals) return null;

  const inp = vitals.lastInpMs;
  const inpColor = inp === null ? "#94a3b8" : inp < 16 ? "#34d399" : inp < 50 ? "#fbbf24" : "#f87171";
  const lastIxId = vitals.recent.length > 0 ? vitals.recent[vitals.recent.length - 1].id : null;
  const hasDraft = note.trim().length > 0;

  const submitMark = async () => {
    if (submitting) return;
    const text = note.trim();
    const attached = pinnedRef;
    setSubmitting(true);
    const res = await captureFlightBundle("manual", text || "Marked by user", attached);
    setSubmitting(false);
    if (res.ok) {
      clearDraftState();
      showToast(attached ? `Bundle sent with ${attached.label}` : "Bundle sent to LiveWire");
    } else {
      showToast(`Bundle failed: ${res.error ?? "unknown"} (draft kept)`);
    }
  };

  return createPortal(
    <>
      {xray && (
        <XRayOverlay
          lastInteractionId={lastIxId}
          pinnedRef={pinnedRef}
          onPinChange={setPinnedRef}
          onMarkPinned={openMarkPrompt}
          onToast={showToast}
          onClose={() => {
            setXray(false);
            setPinnedRef(null);
            setPinnedInspectedElement(null);
          }}
        />
      )}

      <div
        data-livewire-hud="true"
        data-tauri-drag-region="false"
        style={{
          position: "fixed",
          right: 12,
          bottom: 12,
          zIndex: 99999,
          display: "flex",
          flexDirection: "column",
          alignItems: "flex-end",
          gap: 6,
          fontFamily: "ui-monospace, SFMono-Regular, Menlo, Consolas, monospace",
          fontSize: 11,
          color: "#e2e8f0",
          pointerEvents: "auto",
        }}
      >
        {(toast || marking) && (
          <div
            style={{
              display: "flex",
              flexDirection: "column",
              alignItems: "flex-end",
              gap: 6,
              marginBottom: xray ? (pinnedRef ? 64 : 32) : 0,
            }}
          >
            {toast && (
              <div
                style={{
                  background: "rgba(15, 23, 42, 0.94)",
                  border: "1px solid rgba(52, 211, 153, 0.5)",
                  borderRadius: 8,
                  padding: "4px 10px",
                  color: "#6ee7b7",
                  boxShadow: "0 6px 20px rgba(0,0,0,0.35)",
                }}
              >
                {toast}
              </div>
            )}

            {marking && (
              <form
                onSubmit={(e) => {
                  e.preventDefault();
                  void submitMark();
                }}
                style={{
                  display: "flex",
                  flexDirection: "column",
                  alignItems: "stretch",
                  gap: 4,
                  background: "rgba(15, 23, 42, 0.96)",
                  border: "1px solid rgba(96, 165, 250, 0.6)",
                  borderRadius: 10,
                  padding: 6,
                  boxShadow: "0 10px 28px rgba(0,0,0,0.45)",
                }}
              >
                {restoredDraft && hasDraft && savedAt !== null && (
                  <div
                    style={{
                      display: "flex",
                      alignItems: "center",
                      justifyContent: "space-between",
                      fontSize: 10,
                      color: "#93c5fd",
                      padding: "0 2px",
                    }}
                  >
                    <span>Restored draft · {formatDraftSavedHint(savedAt)}</span>
                  </div>
                )}
                <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
                  {pinnedRef && (
                    <span
                      title={`Attached: ${pinnedRef.selector}`}
                      style={{
                        background: "rgba(16, 185, 129, 0.18)",
                        color: "#6ee7b7",
                        border: "1px solid rgba(52, 211, 153, 0.4)",
                        borderRadius: 6,
                        padding: "2px 6px",
                        fontSize: 10,
                        maxWidth: 140,
                        overflow: "hidden",
                        textOverflow: "ellipsis",
                        whiteSpace: "nowrap",
                      }}
                    >
                      {pinnedRef.label}
                    </span>
                  )}
                  <input
                    ref={inputRef}
                    value={note}
                    disabled={submitting}
                    onChange={(e) => {
                      const next = e.target.value;
                      noteRef.current = next;
                      setNote(next);
                      persistDraft(next, true);
                    }}
                    onKeyDown={(e) => {
                      if (e.key === "Escape") {
                        e.preventDefault();
                        e.stopPropagation();
                        if (!submitting) clearDraftState();
                      }
                    }}
                    placeholder="What felt slow or broken? (Enter)"
                    style={{
                      width: 240,
                      background: "rgba(30, 41, 59, 0.9)",
                      color: "#f8fafc",
                      border: "1px solid rgba(148, 163, 184, 0.3)",
                      borderRadius: 6,
                      padding: "4px 8px",
                      fontSize: 11,
                      outline: "none",
                      opacity: submitting ? 0.7 : 1,
                    }}
                  />
                  <button
                    type="button"
                    disabled={submitting}
                    onClick={clearDraftState}
                    title="Discard mark draft (Esc)"
                    style={{
                      background: "transparent",
                      color: "#94a3b8",
                      border: "1px solid rgba(148, 163, 184, 0.25)",
                      borderRadius: 6,
                      padding: "4px 7px",
                      cursor: submitting ? "default" : "pointer",
                      fontSize: 11,
                    }}
                  >
                    {hasDraft ? "Discard" : "Cancel"}
                  </button>
                  <button
                    type="submit"
                    disabled={submitting}
                    style={{
                      background: "#2563eb",
                      color: "#fff",
                      border: "none",
                      borderRadius: 6,
                      padding: "4px 8px",
                      cursor: submitting ? "default" : "pointer",
                      fontSize: 11,
                      opacity: submitting ? 0.7 : 1,
                    }}
                  >
                    {submitting ? "Sending..." : "Capture"}
                  </button>
                </div>
              </form>
            )}
          </div>
        )}

        <div
          style={{
            display: "flex",
            alignItems: "center",
            gap: 8,
            background: "rgba(15, 23, 42, 0.88)",
            border: "1px solid rgba(148, 163, 184, 0.25)",
            borderRadius: 999,
            padding: "4px 10px",
            backdropFilter: "blur(8px)",
            boxShadow: "0 6px 20px rgba(0,0,0,0.35)",
          }}
        >
          <span style={{ color: "#38bdf8", fontWeight: 700 }}>LW</span>
          <span title="Last Interaction to Next Paint" style={{ color: inpColor }}>
            INP {inp === null ? "--" : `${inp}ms`}
          </span>
          <span style={{ color: vitals.fps < 45 ? "#fbbf24" : "#94a3b8" }}>{vitals.fps}fps</span>
          {vitals.errorCount > 0 && (
            <span style={{ color: "#f87171", fontWeight: 700 }}>ERR {vitals.errorCount}</span>
          )}
          <button
            type="button"
            onClick={() => {
              if (marking) collapseMarkPrompt();
              else openMarkPrompt();
            }}
            title={
              !marking && hasDraft
                ? "Resume saved mark draft (Ctrl+Shift+M)"
                : "Capture 30s Flight Recorder Bundle (Ctrl+Shift+M)"
            }
            style={{
              background: !marking && hasDraft ? "rgba(59, 130, 246, 0.24)" : "rgba(56, 189, 248, 0.16)",
              color: !marking && hasDraft ? "#bfdbfe" : "#7dd3fc",
              border: !marking && hasDraft ? "1px solid rgba(96, 165, 250, 0.55)" : "1px solid rgba(56, 189, 248, 0.35)",
              borderRadius: 999,
              padding: "1px 7px",
              cursor: "pointer",
              fontSize: 10,
            }}
          >
            {!marking && hasDraft ? "Mark •" : "Mark"}
          </button>
          <button
            type="button"
            onClick={toggleXray}
            title="Inspect elements, copy refs & audit drag regions"
            style={{
              background: xray ? "rgba(244, 63, 94, 0.25)" : "transparent",
              color: xray ? "#fda4af" : "#94a3b8",
              border: "1px solid rgba(148, 163, 184, 0.25)",
              borderRadius: 999,
              padding: "1px 6px",
              cursor: "pointer",
              fontSize: 10,
            }}
          >
            X-Ray
          </button>
          <button
            type="button"
            onClick={() => setVisible(false)}
            title="Hide HUD (Ctrl+Shift+L)"
            style={{
              background: "transparent",
              color: "#64748b",
              border: "none",
              cursor: "pointer",
              padding: 0,
              fontSize: 11,
            }}
          >
            ×
          </button>
        </div>
      </div>
    </>,
    layer,
  );
}
