import { useCallback, useEffect, useRef, useState } from "react";
import { setPinnedInspectedElement, setXRayPickActive } from "./tracker";
import {
  XRAY_HUD_SELECTOR,
  XRAY_STYLE_CSS,
  clampTooltipPosition,
  copyTextToClipboard,
  formatElementRef,
  inspectElement,
  scanDragViolations,
  type InspectedElementRef,
  type ViolationOverlay,
  type XRayCopyFormat,
} from "./xray";
import { computeDistanceSegments } from "./xrayAudit.ts";

const XRAY_STYLE_ID = "mossdl-livewire-xray-style";
const FORMAT_CYCLE: XRayCopyFormat[] = ["ai", "selector", "json"];
const FORMAT_LABEL: Record<XRayCopyFormat, string> = {
  ai: "AI",
  selector: "Sel",
  json: "JSON",
};

function setXRayStyleEnabled(enabled: boolean): void {
  const existing = document.getElementById(XRAY_STYLE_ID);
  if (enabled) {
    const el = existing ?? document.createElement("style");
    el.id = XRAY_STYLE_ID;
    el.textContent = XRAY_STYLE_CSS;
    if (!existing) document.head.appendChild(el);
  } else if (existing) {
    existing.remove();
  }
}

function isEditableTarget(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false;
  const tag = target.tagName;
  return tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || target.isContentEditable;
}

function isInspectableElement(target: EventTarget | null): target is Element {
  return target instanceof Element && !target.closest(XRAY_HUD_SELECTOR);
}

interface XRayOverlayProps {
  lastInteractionId: string | null;
  pinnedRef: InspectedElementRef | null;
  onPinChange: (ref: InspectedElementRef | null) => void;
  onMarkPinned: () => void;
  onToast: (message: string) => void;
  onClose: () => void;
}

function formatOverlayLabel(ref: InspectedElementRef): string {
  const comp = ref.reactStack[0] ? ` <${ref.reactStack[0]}>` : "";
  const drag = ref.dragState === "none" ? "" : ` [${ref.dragState}]`;
  const glass = ref.glass ? " [glass]" : "";
  const contrast = ref.contrast != null ? ` [${ref.contrast}:1]` : "";
  const trunc = ref.truncated ? " [trunc]" : "";
  const warns = ref.violations.length > 0 ? ` ⚠ ${ref.violations.join(",")}` : "";
  return `${ref.label}${comp} ${ref.rect.width}×${ref.rect.height}px${drag}${glass}${contrast}${trunc}${warns}`;
}

export function XRayOverlay({
  lastInteractionId,
  pinnedRef,
  onPinChange,
  onMarkPinned,
  onToast,
  onClose,
}: XRayOverlayProps) {
  const [pickMode, setPickMode] = useState(true);
  const [copyFormat, setCopyFormat] = useState<XRayCopyFormat>("ai");
  const [hoverRef, setHoverRef] = useState<InspectedElementRef | null>(null);
  const [violations, setViolations] = useState<ViolationOverlay[]>([]);
  const pinnedElRef = useRef<Element | null>(null);
  const lastHoverElRef = useRef<Element | null>(null);
  const childStackRef = useRef<Element[]>([]);
  const rafRef = useRef<number | null>(null);
  const lastIxRef = useRef<string | null>(lastInteractionId);
  const formatRef = useRef<XRayCopyFormat>(copyFormat);
  const pinnedStateRef = useRef<InspectedElementRef | null>(pinnedRef);

  lastIxRef.current = lastInteractionId;
  formatRef.current = copyFormat;
  pinnedStateRef.current = pinnedRef;

  const copyRef = useCallback(
    async (ref: InspectedElementRef, fmt: XRayCopyFormat = formatRef.current) => {
      const ok = await copyTextToClipboard(formatElementRef(ref, fmt));
      onToast(
        ok
          ? `Copied ${FORMAT_LABEL[fmt]} ref: ${ref.label}`
          : "Clipboard copy failed — use Mark to attach",
      );
    },
    [onToast],
  );

  const pinElement = useCallback(
    (el: Element, resetChildStack: boolean, shouldCopy: boolean) => {
      if (resetChildStack) childStackRef.current = [];
      pinnedElRef.current = el;
      const ref = inspectElement(el, lastIxRef.current);
      setPinnedInspectedElement(ref);
      onPinChange(ref);
      if (shouldCopy) void copyRef(ref);
    },
    [copyRef, onPinChange],
  );

  const unpin = useCallback(() => {
    pinnedElRef.current = null;
    childStackRef.current = [];
    setPinnedInspectedElement(null);
    onPinChange(null);
  }, [onPinChange]);

  const stepParent = useCallback(() => {
    const cur = pinnedElRef.current;
    if (!cur) return;
    const parent = cur.parentElement;
    if (!parent || parent === document.documentElement || parent.closest(XRAY_HUD_SELECTOR)) return;
    childStackRef.current.push(cur);
    pinElement(parent, false, true);
  }, [pinElement]);

  const stepChild = useCallback(() => {
    const cur = pinnedElRef.current;
    if (!cur) return;
    const popped = childStackRef.current.pop();
    if (popped && popped.isConnected) {
      pinElement(popped, false, true);
      return;
    }
    const first = Array.from(cur.children).find(
      (c) => !c.closest(XRAY_HUD_SELECTOR) && c.tagName !== "STYLE" && c.tagName !== "SCRIPT",
    );
    if (first) pinElement(first, false, true);
  }, [pinElement]);

  const refreshOverlays = useCallback(() => {
    setViolations(scanDragViolations(document));
    const el = pinnedElRef.current;
    if (el && el.isConnected) {
      const updated = inspectElement(el, lastIxRef.current);
      setPinnedInspectedElement(updated);
      onPinChange(updated);
    } else if (el && !el.isConnected) {
      unpin();
    }
  }, [onPinChange, unpin]);

  useEffect(() => {
    setXRayStyleEnabled(true);
    setViolations(scanDragViolations(document));
    return () => {
      setXRayStyleEnabled(false);
      setXRayPickActive(false);
      setPinnedInspectedElement(null);
      if (rafRef.current !== null) cancelAnimationFrame(rafRef.current);
    };
  }, []);

  useEffect(() => {
    setXRayPickActive(pickMode);
  }, [pickMode]);

  useEffect(() => {
    const scheduleRefresh = () => {
      if (rafRef.current !== null) return;
      rafRef.current = requestAnimationFrame(() => {
        rafRef.current = null;
        refreshOverlays();
      });
    };
    window.addEventListener("scroll", scheduleRefresh, { capture: true, passive: true });
    window.addEventListener("resize", scheduleRefresh, { passive: true });
    return () => {
      window.removeEventListener("scroll", scheduleRefresh, true);
      window.removeEventListener("resize", scheduleRefresh);
    };
  }, [refreshOverlays]);

  useEffect(() => {
    const onMove = (e: MouseEvent) => {
      if (!isInspectableElement(e.target)) {
        lastHoverElRef.current = null;
        setHoverRef(null);
        return;
      }
      if (e.target === lastHoverElRef.current) return;
      lastHoverElRef.current = e.target;
      setHoverRef(inspectElement(e.target, lastIxRef.current));
    };

    const intercept = (e: Event) => {
      if (!pickMode || !isInspectableElement(e.target)) return;
      if ("altKey" in e && (e as MouseEvent).altKey) return;
      if (e.type === "pointerdown" && (e as PointerEvent).button !== 0) return;
      e.preventDefault();
      e.stopPropagation();
      if (e.type === "pointerdown") {
        pinElement(e.target, true, true);
      }
    };

    const onKeyDown = (e: KeyboardEvent) => {
      if (isEditableTarget(e.target)) return;
      if (e.key === "Escape") {
        e.preventDefault();
        e.stopPropagation();
        if (pinnedElRef.current) unpin();
        else onClose();
        return;
      }
      if (!pinnedElRef.current) return;
      if (e.key === "ArrowUp") {
        e.preventDefault();
        stepParent();
      } else if (e.key === "ArrowDown") {
        e.preventDefault();
        stepChild();
      } else if (e.key.toLowerCase() === "c" && !e.altKey && !e.shiftKey) {
        if ((e.ctrlKey || e.metaKey) && String(window.getSelection() ?? "").length > 0) return;
        e.preventDefault();
        if (pinnedStateRef.current) void copyRef(pinnedStateRef.current);
      }
    };

    window.addEventListener("mousemove", onMove, { passive: true });
    window.addEventListener("pointerdown", intercept, true);
    window.addEventListener("mousedown", intercept, true);
    window.addEventListener("mouseup", intercept, true);
    window.addEventListener("click", intercept, true);
    window.addEventListener("keydown", onKeyDown, true);
    return () => {
      window.removeEventListener("mousemove", onMove);
      window.removeEventListener("pointerdown", intercept, true);
      window.removeEventListener("mousedown", intercept, true);
      window.removeEventListener("mouseup", intercept, true);
      window.removeEventListener("click", intercept, true);
      window.removeEventListener("keydown", onKeyDown, true);
    };
  }, [copyRef, onClose, pickMode, pinElement, stepChild, stepParent, unpin]);

  const activeBox = pinnedRef ?? hoverRef;
  const activeIsPinned = Boolean(pinnedRef);
  const vpW = typeof window !== "undefined" ? window.innerWidth : 1280;
  const vpH = typeof window !== "undefined" ? window.innerHeight : 720;

  return (
    <>
      {violations.map((v, idx) => (
        <div
          key={`${v.label}-${idx}`}
          data-livewire-hud="true"
          style={{
            position: "fixed",
            left: v.left,
            top: v.top,
            width: v.width,
            height: v.height,
            zIndex: 99997,
            pointerEvents: "none",
            border: "2px dashed #f43f5e",
            background: "rgba(244, 63, 94, 0.16)",
            boxSizing: "border-box",
          }}
        />
      ))}

      {pinnedRef?.boxModel && (
        <>
          <div
            data-livewire-hud="true"
            style={{
              position: "fixed",
              left: pinnedRef.rect.x - pinnedRef.boxModel.margin.left,
              top: pinnedRef.rect.y - pinnedRef.boxModel.margin.top,
              width: pinnedRef.rect.width + pinnedRef.boxModel.margin.left + pinnedRef.boxModel.margin.right,
              height: pinnedRef.rect.height + pinnedRef.boxModel.margin.top + pinnedRef.boxModel.margin.bottom,
              zIndex: 99996,
              pointerEvents: "none",
              borderTop: `${pinnedRef.boxModel.margin.top}px solid rgba(251, 191, 36, 0.24)`,
              borderRight: `${pinnedRef.boxModel.margin.right}px solid rgba(251, 191, 36, 0.24)`,
              borderBottom: `${pinnedRef.boxModel.margin.bottom}px solid rgba(251, 191, 36, 0.24)`,
              borderLeft: `${pinnedRef.boxModel.margin.left}px solid rgba(251, 191, 36, 0.24)`,
              boxSizing: "border-box",
            }}
          />
          <div
            data-livewire-hud="true"
            style={{
              position: "fixed",
              left: pinnedRef.rect.x,
              top: pinnedRef.rect.y,
              width: pinnedRef.rect.width,
              height: pinnedRef.rect.height,
              zIndex: 99997,
              pointerEvents: "none",
              borderTop: `${pinnedRef.boxModel.padding.top}px solid rgba(52, 211, 153, 0.25)`,
              borderRight: `${pinnedRef.boxModel.padding.right}px solid rgba(52, 211, 153, 0.25)`,
              borderBottom: `${pinnedRef.boxModel.padding.bottom}px solid rgba(52, 211, 153, 0.25)`,
              borderLeft: `${pinnedRef.boxModel.padding.left}px solid rgba(52, 211, 153, 0.25)`,
              boxSizing: "border-box",
            }}
          />
        </>
      )}

      {pinnedRef && hoverRef && hoverRef.selector !== pinnedRef.selector && (
        computeDistanceSegments(pinnedRef.rect, hoverRef.rect).map((seg, idx) => (
          <div
            key={`ruler-${idx}`}
            data-livewire-hud="true"
            style={{
              position: "fixed",
              left: Math.min(seg.x1, seg.x2),
              top: Math.min(seg.y1, seg.y2),
              width: seg.axis === "h" ? Math.max(1, Math.abs(seg.x2 - seg.x1)) : 1,
              height: seg.axis === "v" ? Math.max(1, Math.abs(seg.y2 - seg.y1)) : 1,
              background: "#f43f5e",
              zIndex: 99998,
              pointerEvents: "none",
            }}
          >
            <span
              style={{
                position: "absolute",
                left: seg.axis === "h" ? "50%" : 4,
                top: seg.axis === "v" ? "50%" : -14,
                transform: seg.axis === "h" ? "translateX(-50%)" : "translateY(-50%)",
                background: "#f43f5e",
                color: "#fff",
                borderRadius: 3,
                padding: "0 3px",
                fontSize: 9,
                fontFamily: "ui-monospace, monospace",
                whiteSpace: "nowrap",
              }}
            >
              {seg.px}px
            </span>
          </div>
        ))
      )}

      {activeBox && (
        <>
          <div
            data-livewire-hud="true"
            style={{
              position: "fixed",
              left: activeBox.rect.x,
              top: activeBox.rect.y,
              width: activeBox.rect.width,
              height: activeBox.rect.height,
              zIndex: 99998,
              pointerEvents: "none",
              border: activeIsPinned
                ? "2px solid #34d399"
                : activeBox.violations.includes("interactive-in-drag")
                  ? "2px solid #f43f5e"
                  : "2px solid #38bdf8",
              background: activeIsPinned ? "rgba(52, 211, 153, 0.12)" : "rgba(56, 189, 248, 0.12)",
              boxSizing: "border-box",
            }}
          />
          {(() => {
            const text = formatOverlayLabel(activeBox);
            const estW = Math.min(460, Math.max(180, text.length * 6.2 + 16));
            const pos = clampTooltipPosition(
              { left: activeBox.rect.x, top: activeBox.rect.y, height: activeBox.rect.height },
              estW,
              20,
              vpW,
              vpH,
            );
            return (
              <div
                data-livewire-hud="true"
                style={{
                  position: "fixed",
                  left: pos.left,
                  top: pos.top,
                  maxWidth: Math.max(160, vpW - 12),
                  overflow: "hidden",
                  textOverflow: "ellipsis",
                  zIndex: 99998,
                  background: "#0f172a",
                  color: activeIsPinned ? "#6ee7b7" : "#7dd3fc",
                  border: `1px solid ${activeIsPinned ? "rgba(52,211,153,0.65)" : "rgba(56,189,248,0.6)"}`,
                  borderRadius: 4,
                  padding: "1px 6px",
                  fontFamily: "ui-monospace, SFMono-Regular, Menlo, Consolas, monospace",
                  fontSize: 10,
                  whiteSpace: "nowrap",
                  pointerEvents: "none",
                }}
              >
                {activeIsPinned ? "PIN " : ""}
                {text}
              </div>
            );
          })()}
        </>
      )}

      <div
        data-livewire-hud="true"
        data-tauri-drag-region="false"
        style={{
          position: "fixed",
          right: 12,
          bottom: 46,
          zIndex: 99999,
          display: "flex",
          flexDirection: "column",
          alignItems: "flex-end",
          gap: 5,
          fontFamily: "ui-monospace, SFMono-Regular, Menlo, Consolas, monospace",
          fontSize: 10,
          color: "#e2e8f0",
          pointerEvents: "auto",
        }}
      >
        {pinnedRef && (
          <div
            style={{
              display: "flex",
              alignItems: "center",
              gap: 6,
              maxWidth: "min(680px, calc(100vw - 24px))",
              background: "rgba(15, 23, 42, 0.96)",
              border: "1px solid rgba(52, 211, 153, 0.45)",
              borderRadius: 8,
              padding: "4px 8px",
              boxShadow: "0 8px 24px rgba(0,0,0,0.4)",
            }}
          >
            <span style={{ color: "#6ee7b7", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
              {pinnedRef.label}
              {pinnedRef.reactStack[0] ? ` · ${pinnedRef.reactStack[0]}` : ""}
              {pinnedRef.sourceHint ? ` (${pinnedRef.sourceHint})` : ""}
            </span>
            <button type="button" onClick={stepParent} title="Select parent (↑)" style={miniBtnStyle}>↑</button>
            <button type="button" onClick={stepChild} title="Select child (↓)" style={miniBtnStyle}>↓</button>
            <button type="button" onClick={() => void copyRef(pinnedRef)} title="Copy element ref (C)" style={accentBtnStyle}>
              Copy
            </button>
            <button type="button" onClick={onMarkPinned} title="Mark Flight Recorder bundle with this element" style={accentBtnStyle}>
              Mark
            </button>
            <button type="button" onClick={unpin} title="Unpin (Esc)" style={miniBtnStyle}>×</button>
          </div>
        )}

        <div
          style={{
            display: "flex",
            alignItems: "center",
            gap: 8,
            background: "rgba(15, 23, 42, 0.94)",
            border: "1px solid rgba(148, 163, 184, 0.3)",
            borderRadius: 8,
            padding: "3px 9px",
            boxShadow: "0 6px 20px rgba(0,0,0,0.35)",
          }}
        >
          <button
            type="button"
            onClick={() => setPickMode((p) => !p)}
            title="Pick intercepts clicks to pin & copy (Alt+Click always passes through)"
            style={{
              ...miniBtnStyle,
              color: pickMode ? "#6ee7b7" : "#fbbf24",
              borderColor: pickMode ? "rgba(52,211,153,0.45)" : "rgba(251,191,36,0.45)",
            }}
          >
            {pickMode ? "Pick" : "Pass"}
          </button>
          <button
            type="button"
            onClick={() => setCopyFormat((f) => FORMAT_CYCLE[(FORMAT_CYCLE.indexOf(f) + 1) % FORMAT_CYCLE.length])}
            title="Cycle clipboard copy format: AI / Selector / JSON"
            style={miniBtnStyle}
          >
            {FORMAT_LABEL[copyFormat]}
          </button>
          <span style={{ color: "#38bdf8" }}>■ Drag</span>
          <span style={{ color: "#fb7185" }}>■ No-Drag</span>
          <span style={{ color: "#fbbf24" }}>■ Controls</span>
          {violations.length > 0 && (
            <span style={{ color: "#fda4af", fontWeight: 700 }}>⚠ {violations.length} drag bug{violations.length === 1 ? "" : "s"}</span>
          )}
        </div>
      </div>
    </>
  );
}

const miniBtnStyle = {
  background: "rgba(30, 41, 59, 0.9)",
  color: "#cbd5e1",
  border: "1px solid rgba(148, 163, 184, 0.3)",
  borderRadius: 4,
  padding: "1px 5px",
  cursor: "pointer",
  fontSize: 10,
  fontFamily: "inherit",
} as const;

const accentBtnStyle = {
  ...miniBtnStyle,
  background: "rgba(16, 185, 129, 0.18)",
  color: "#6ee7b7",
  border: "1px solid rgba(52, 211, 153, 0.45)",
} as const;
