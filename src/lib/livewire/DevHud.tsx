import { useEffect, useRef, useState } from "react";
import { captureFlightBundle, subscribeLiveWireVitals, type LiveWireVitals } from "./tracker";

const XRAY_STYLE_ID = "mossdl-livewire-xray-style";

function toggleDragXRay(enabled: boolean): void {
  let el = document.getElementById(XRAY_STYLE_ID);
  if (enabled) {
    if (!el) {
      el = document.createElement("style");
      el.id = XRAY_STYLE_ID;
      document.head.appendChild(el);
    }
    el.textContent = `
      [data-tauri-drag-region]:not([data-tauri-drag-region="false"]) {
        box-shadow: inset 0 0 0 2px rgba(56, 189, 248, 0.9), inset 0 0 0 9999px rgba(56, 189, 248, 0.14) !important;
      }
      [data-tauri-drag-region="false"], [data-interactive-control="true"] {
        box-shadow: inset 0 0 0 1.5px rgba(244, 63, 94, 0.85) !important;
      }
      button, a, input, select, [role="tab"], [role="menuitem"] {
        outline: 1px solid rgba(251, 191, 36, 0.65) !important;
        outline-offset: -1px !important;
      }
      [data-livewire-hud="true"], [data-livewire-hud="true"] * {
        outline: none !important;
        box-shadow: none !important;
      }
    `;
  } else if (el) {
    el.remove();
  }
}

export function DevHud() {
  const [visible, setVisible] = useState(true);
  const [marking, setMarking] = useState(false);
  const [note, setNote] = useState("");
  const [xray, setXray] = useState(false);
  const [hoverBox, setHoverBox] = useState<{ left: number; top: number; width: number; height: number; label: string } | null>(null);
  const [toast, setToast] = useState<string | null>(null);
  const [vitals, setVitals] = useState<LiveWireVitals | null>(null);
  const inputRef = useRef<HTMLInputElement>(null);

  useEffect(() => subscribeLiveWireVitals(setVitals), []);

  useEffect(() => {
    toggleDragXRay(xray);
    if (!xray) {
      setHoverBox(null);
      return;
    }
    const onMove = (e: MouseEvent) => {
      const target = e.target;
      if (!(target instanceof Element) || target.closest("[data-livewire-hud='true']")) {
        setHoverBox(null);
        return;
      }
      const rect = target.getBoundingClientRect();
      const cls = typeof target.className === "string"
        ? target.className.trim().split(/\s+/).filter(Boolean).slice(0, 2).map((c) => `.${c}`).join("")
        : "";
      const col = target.getAttribute("data-col") ? `[col=${target.getAttribute("data-col")}]` : "";
      const dragAttr = target.getAttribute("data-tauri-drag-region");
      const dragTag = dragAttr !== null ? (dragAttr === "false" ? " [no-drag]" : " [drag]") : "";
      setHoverBox({
        left: rect.left,
        top: rect.top,
        width: rect.width,
        height: rect.height,
        label: `${target.tagName.toLowerCase()}${cls}${col} ${Math.round(rect.width)}×${Math.round(rect.height)}px${dragTag}`,
      });
    };
    window.addEventListener("mousemove", onMove, { passive: true });
    return () => {
      window.removeEventListener("mousemove", onMove);
      toggleDragXRay(false);
    };
  }, [xray]);

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (!(e.ctrlKey || e.metaKey) || !e.shiftKey) return;
      const k = e.key.toLowerCase();
      if (k === "l") {
        e.preventDefault();
        setVisible((v) => !v);
      } else if (k === "m") {
        e.preventDefault();
        setVisible(true);
        setMarking(true);
        setTimeout(() => inputRef.current?.focus(), 0);
      }
    };
    window.addEventListener("keydown", onKeyDown, true);
    return () => window.removeEventListener("keydown", onKeyDown, true);
  }, []);

  if (!import.meta.env.DEV || !visible || !vitals) return null;

  const inp = vitals.lastInpMs;
  const inpColor = inp === null ? "#94a3b8" : inp < 16 ? "#34d399" : inp < 50 ? "#fbbf24" : "#f87171";

  const submitMark = async () => {
    const text = note.trim();
    setMarking(false);
    setNote("");
    const res = await captureFlightBundle("manual", text || "Marked by user");
    setToast(res.ok ? "Bundle sent to LiveWire" : `Bundle failed: ${res.error ?? "unknown"}`);
    setTimeout(() => setToast(null), 2600);
  };

  return (
    <>
      {xray && hoverBox && (
        <div
          data-livewire-hud="true"
          style={{
            position: "fixed",
            left: hoverBox.left,
            top: hoverBox.top,
            width: hoverBox.width,
            height: hoverBox.height,
            zIndex: 99998,
            pointerEvents: "none",
            border: "2px solid #38bdf8",
            background: "rgba(56, 189, 248, 0.14)",
            boxSizing: "border-box",
          }}
        >
          <div
            style={{
              position: "absolute",
              left: 0,
              top: hoverBox.top > 24 ? -22 : hoverBox.height + 2,
              background: "#0f172a",
              color: "#7dd3fc",
              border: "1px solid rgba(56, 189, 248, 0.6)",
              borderRadius: 4,
              padding: "1px 6px",
              fontFamily: "ui-monospace, SFMono-Regular, Menlo, Consolas, monospace",
              fontSize: 10,
              whiteSpace: "nowrap",
              pointerEvents: "none",
            }}
          >
            {hoverBox.label}
          </div>
        </div>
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
      {xray && (
        <div
          style={{
            display: "flex",
            alignItems: "center",
            gap: 8,
            background: "rgba(15, 23, 42, 0.94)",
            border: "1px solid rgba(148, 163, 184, 0.3)",
            borderRadius: 8,
            padding: "3px 9px",
            fontSize: 10,
            boxShadow: "0 6px 20px rgba(0,0,0,0.35)",
          }}
        >
          <span style={{ color: "#38bdf8" }}>■ Drag</span>
          <span style={{ color: "#fb7185" }}>■ No-Drag</span>
          <span style={{ color: "#fbbf24" }}>■ Controls</span>
          {hoverBox && <span style={{ color: "#e2e8f0", borderLeft: "1px solid rgba(148,163,184,0.25)", paddingLeft: 8 }}>{hoverBox.label}</span>}
        </div>
      )}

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
            gap: 6,
            background: "rgba(15, 23, 42, 0.96)",
            border: "1px solid rgba(96, 165, 250, 0.6)",
            borderRadius: 10,
            padding: 6,
            boxShadow: "0 10px 28px rgba(0,0,0,0.45)",
          }}
        >
          <input
            ref={inputRef}
            value={note}
            onChange={(e) => setNote(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Escape") {
                setMarking(false);
                setNote("");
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
            }}
          />
          <button
            type="submit"
            style={{
              background: "#2563eb",
              color: "#fff",
              border: "none",
              borderRadius: 6,
              padding: "4px 8px",
              cursor: "pointer",
              fontSize: 11,
            }}
          >
            Capture
          </button>
        </form>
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
            setMarking((m) => !m);
            setTimeout(() => inputRef.current?.focus(), 0);
          }}
          title="Capture 30s Flight Recorder Bundle (Ctrl+Shift+M)"
          style={{
            background: "rgba(56, 189, 248, 0.16)",
            color: "#7dd3fc",
            border: "1px solid rgba(56, 189, 248, 0.35)",
            borderRadius: 999,
            padding: "1px 7px",
            cursor: "pointer",
            fontSize: 10,
          }}
        >
          Mark
        </button>
        <button
          type="button"
          onClick={() => setXray((x) => !x)}
          title="Highlight drag regions"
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
    </>
  );
}
