import {
  contrastRatio,
  extractSafeProps,
  findClippingAncestor,
  findStackingContext,
  parseBoxSides,
  parseRgba,
  probeOcclusion,
  resolveEffectiveBackground,
  type BoxSides,
  type ClippingInfo,
  type OcclusionInfo,
  type StackingInfo,
} from "./xrayAudit.ts";

export type DragRegionState = "drag" | "no-drag" | "none";
export type XRayCopyFormat = "ai" | "selector" | "json";
export type XRayViolation =
  | "interactive-in-drag"
  | "zero-size"
  | "occluded-control"
  | "clipped-overflow"
  | "missing-accessible-name"
  | "nested-interactive"
  | "pointer-events-none-control"
  | "low-contrast";

export interface ElementRect {
  x: number;
  y: number;
  width: number;
  height: number;
}

export interface ViolationOverlay {
  left: number;
  top: number;
  width: number;
  height: number;
  label: string;
}

export interface InspectedElementRef {
  label: string;
  selector: string;
  tag: string;
  role: string | null;
  name: string | null;
  col: string | null;
  testId: string | null;
  rect: ElementRect;
  viewport: { width: number; height: number; dpr: number };
  dragState: DragRegionState;
  dragSource: string | null;
  interactive: boolean;
  glass: boolean;
  violations: XRayViolation[];
  reactStack: string[];
  reactProps?: Record<string, string | number | boolean>;
  sourceHint: string | null;
  styles: Record<string, string>;
  boxModel?: { padding: BoxSides; margin: BoxSides };
  truncated?: boolean;
  contrast?: number | null;
  stacking?: StackingInfo | null;
  clipping?: ClippingInfo | null;
  occlusion?: OcclusionInfo | null;
  a11y?: { disabled?: boolean; tabIndex?: number | null; ariaHidden?: boolean };
  lastInteractionId: string | null;
  activeTab: string | null;
  openDialogs: number;
  capturedAt: string;
}

export const INTERACTIVE_SELECTOR =
  'button, a[href], input, select, textarea, summary, [contenteditable="true"], [draggable="true"], [role="button"], [role="tab"], [role="menuitem"], [role="checkbox"], [role="switch"], [role="option"], [role="listbox"], [role="slider"], [role="combobox"], [role="radio"], [tabindex]:not([tabindex="-1"]), [data-interactive-control="true"]';

export const XRAY_HUD_SELECTOR = '[data-livewire-hud="true"]';

export const XRAY_STYLE_CSS = `
  [data-tauri-drag-region]:not([data-tauri-drag-region="false"]) {
    box-shadow: inset 0 0 0 1.5px rgba(56, 189, 248, 0.72), inset 0 0 0 9999px rgba(56, 189, 248, 0.08) !important;
  }
  [data-tauri-drag-region="false"], [data-interactive-control="true"] {
    box-shadow: inset 0 0 0 1.5px rgba(244, 63, 94, 0.72) !important;
  }
  button, a, input, select, [role="tab"], [role="menuitem"] {
    outline: 1px dashed rgba(251, 191, 36, 0.55) !important;
    outline-offset: -1px !important;
  }
  [data-livewire-hud="true"], [data-livewire-hud="true"] * {
    outline: none !important;
    box-shadow: none !important;
  }
`;

export function describeElement(el: EventTarget | null): string {
  if (typeof Element === "undefined" || !(el instanceof Element)) return "window";
  if (el.closest(XRAY_HUD_SELECTOR)) return "__hud__";
  const interactive = el.closest("button, a, [role='tab'], [role='menuitem'], [role='button'], input, select, [data-testid]") ?? el;
  const testId = interactive.getAttribute("data-testid");
  if (testId) return `[data-testid=${testId}]`;
  const aria = interactive.getAttribute("aria-label") || interactive.getAttribute("title");
  if (aria) return `${interactive.tagName.toLowerCase()}[${aria.slice(0, 40)}]`;
  const text = (interactive.textContent || "").trim().replace(/\s+/g, " ").slice(0, 36);
  if (text) return `${interactive.tagName.toLowerCase()}("${text}")`;
  return interactive.tagName.toLowerCase();
}

export function parseDragAttr(value: string | null): DragRegionState {
  if (value === null) return "none";
  return value === "false" ? "no-drag" : "drag";
}

function escapeAttrValue(value: string): string {
  return value.replace(/\\/g, "\\\\").replace(/"/g, '\\"');
}

function firstStableClass(el: Element): string {
  const raw = typeof el.className === "string" ? el.className : "";
  const first = raw.trim().split(/\s+/).find((c) => c && !c.startsWith("hover:") && !c.startsWith("focus:"));
  return first ? `.${first}` : "";
}

function siblingIndexSuffix(el: Element): string {
  const parent = el.parentElement;
  if (!parent) return "";
  const sameTag = Array.from(parent.children).filter((child) => child.tagName === el.tagName);
  if (sameTag.length <= 1) return "";
  return `:nth-of-type(${sameTag.indexOf(el) + 1})`;
}

export function buildShortSelector(el: Element): string {
  const testId = el.getAttribute("data-testid");
  if (testId) return `[data-testid="${escapeAttrValue(testId)}"]`;
  if (el.id) return /^[a-zA-Z0-9_-]+$/.test(el.id) ? `#${el.id}` : `[id="${escapeAttrValue(el.id)}"]`;
  const col = el.getAttribute("data-col");
  if (col) return `${el.tagName.toLowerCase()}[data-col="${escapeAttrValue(col)}"]`;

  const parts: string[] = [];
  let cur: Element | null = el;
  for (let depth = 0; cur && depth < 4; depth += 1) {
    const tag = cur.tagName.toLowerCase();
    if (tag === "body" || tag === "html") break;
    const tid = cur.getAttribute("data-testid");
    if (tid) {
      parts.unshift(`[data-testid="${escapeAttrValue(tid)}"]`);
      break;
    }
    if (cur.id && /^[a-zA-Z0-9_-]+$/.test(cur.id)) {
      parts.unshift(`#${cur.id}`);
      break;
    }
    parts.unshift(`${tag}${firstStableClass(cur)}${siblingIndexSuffix(cur)}`);
    cur = cur.parentElement;
  }
  return parts.join(" > ") || el.tagName.toLowerCase();
}

export function resolveEffectiveDragState(el: Element): { state: DragRegionState; source: string | null } {
  const host = el.closest("[data-tauri-drag-region]");
  if (!host) return { state: "none", source: null };
  const state = parseDragAttr(host.getAttribute("data-tauri-drag-region"));
  const source = host === el ? null : buildShortSelector(host);
  return { state, source };
}

export function extractSourceHintFromStack(stack: string): string | null {
  const lines = stack.split("\n");
  for (const line of lines) {
    if (line.includes("node_modules") || line.includes("src/lib/livewire/")) continue;
    const match = /(?:https?:\/\/[^/\s)]+)?\/?(src\/[^\s:?#)]+?)(?:\?[^:\s)]*)?:(\d+):(\d+)/.exec(line);
    if (match) return `${match[1]}:${match[2]}:${match[3]}`;
  }
  return null;
}

function normalizeDebugSource(src: { fileName?: unknown; lineNumber?: unknown; columnNumber?: unknown }): string | null {
  if (typeof src.fileName !== "string" || typeof src.lineNumber !== "number") return null;
  const slash = src.fileName.replace(/\\/g, "/");
  const idx = slash.indexOf("src/");
  const rel = idx >= 0 ? slash.slice(idx) : slash;
  if (rel.includes("src/lib/livewire/")) return null;
  const col = typeof src.columnNumber === "number" ? `:${src.columnNumber}` : "";
  return `${rel}:${src.lineNumber}${col}`;
}

interface ReactFiberLike {
  type?: unknown;
  return?: ReactFiberLike | null;
  memoizedProps?: unknown;
  _debugStack?: { stack?: unknown } | null;
  _debugSource?: { fileName?: unknown; lineNumber?: unknown; columnNumber?: unknown } | null;
}

const MAX_REACT_STACK = 12;
const MAX_FIBER_WALK = 80;

function fiberComponentName(fiber: ReactFiberLike): string | null {
  const t = fiber.type;
  if (typeof t === "function") {
    const fn = t as { displayName?: unknown; name?: unknown };
    const name = typeof fn.displayName === "string" && fn.displayName ? fn.displayName : typeof fn.name === "string" ? fn.name : "";
    return name || null;
  }
  if (typeof t === "object" && t !== null) {
    const obj = t as { displayName?: unknown; render?: { displayName?: unknown; name?: unknown } };
    if (typeof obj.displayName === "string" && obj.displayName) return obj.displayName;
    if (typeof obj.render?.displayName === "string" && obj.render.displayName) return obj.render.displayName;
    if (typeof obj.render?.name === "string" && obj.render.name) return obj.render.name;
  }
  return null;
}

export function extractReactInfo(el: Element): {
  reactStack: string[];
  sourceHint: string | null;
  reactProps: Record<string, string | number | boolean>;
} {
  const record = el as unknown as Record<string, unknown>;
  const fiberKey = Object.keys(record).find(
    (k) => k.startsWith("__reactFiber$") || k.startsWith("__reactInternalInstance$"),
  );
  if (!fiberKey) return { reactStack: [], sourceHint: null, reactProps: {} };

  const reactStack: string[] = [];
  let sourceHint: string | null = null;
  let reactProps: Record<string, string | number | boolean> = {};
  let cur = record[fiberKey] as ReactFiberLike | null | undefined;
  for (let steps = 0; cur && steps < MAX_FIBER_WALK && reactStack.length < MAX_REACT_STACK; steps += 1) {
    const name = fiberComponentName(cur);
    if (name && name !== "DevHud" && name !== "XRayOverlay" && reactStack[reactStack.length - 1] !== name) {
      reactStack.push(name);
      if (Object.keys(reactProps).length === 0) {
        reactProps = extractSafeProps(cur.memoizedProps);
      }
    }
    if (!sourceHint) {
      if (typeof cur._debugStack?.stack === "string") {
        sourceHint = extractSourceHintFromStack(cur._debugStack.stack);
      } else if (cur._debugSource) {
        sourceHint = normalizeDebugSource(cur._debugSource);
      }
    }
    cur = cur.return;
  }
  return { reactStack, sourceHint, reactProps };
}

function collectKeyStyles(computed: CSSStyleDeclaration): { styles: Record<string, string>; glass: boolean } {
  const styles: Record<string, string> = {};
  const add = (key: string, value: string, skip: string) => {
    if (value && value !== skip) styles[key] = value;
  };
  add("display", computed.display, "block");
  add("position", computed.position, "static");
  add("zIndex", computed.zIndex, "auto");
  add("overflow", computed.overflow, "visible");
  add("pointerEvents", computed.pointerEvents, "auto");
  add("opacity", computed.opacity, "1");
  add("flexDirection", computed.flexDirection, "row");
  add("gap", computed.gap, "normal");
  add("alignItems", computed.alignItems, "normal");
  add("justifyContent", computed.justifyContent, "normal");
  add("flexShrink", computed.flexShrink, "1");
  add("boxSizing", computed.boxSizing, "content-box");
  const bg = computed.backgroundColor;
  if (bg && bg !== "transparent" && bg !== "rgba(0, 0, 0, 0)") styles.background = bg;
  const rawBackdrop = computed.backdropFilter || (computed as unknown as { webkitBackdropFilter?: string }).webkitBackdropFilter || "";
  const glass = Boolean(rawBackdrop && rawBackdrop !== "none");
  if (glass) styles.backdropFilter = rawBackdrop;
  if (computed.borderTopWidth && computed.borderTopWidth !== "0px" && computed.borderTopStyle !== "none") {
    styles.border = `${computed.borderTopWidth} ${computed.borderTopStyle} ${computed.borderTopColor}`;
  }
  if (computed.color) styles.color = computed.color;
  if (computed.fontSize) styles.fontSize = computed.fontSize;
  return { styles, glass };
}

export interface ExtraViolationInput {
  occluded?: boolean;
  clipped?: boolean;
  missingName?: boolean;
  nestedInteractive?: boolean;
  pointerEventsNone?: boolean;
  lowContrast?: boolean;
}

export function detectViolations(
  interactive: boolean,
  dragState: DragRegionState,
  rect: ElementRect,
  extra?: ExtraViolationInput,
): XRayViolation[] {
  const out: XRayViolation[] = [];
  if (interactive && dragState === "drag") out.push("interactive-in-drag");
  if (rect.width === 0 || rect.height === 0) out.push("zero-size");
  if (extra?.occluded) out.push("occluded-control");
  if (extra?.clipped) out.push("clipped-overflow");
  if (extra?.missingName) out.push("missing-accessible-name");
  if (extra?.nestedInteractive) out.push("nested-interactive");
  if (extra?.pointerEventsNone) out.push("pointer-events-none-control");
  if (extra?.lowContrast) out.push("low-contrast");
  return out;
}

export function inspectElement(el: Element, lastInteractionId: string | null = null): InspectedElementRef {
  const r = el.getBoundingClientRect();
  const rect: ElementRect = {
    x: Math.round(r.left),
    y: Math.round(r.top),
    width: Math.round(r.width),
    height: Math.round(r.height),
  };
  const computed = window.getComputedStyle(el);
  const { state: dragState, source: dragSource } = resolveEffectiveDragState(el);
  const interactive = el.matches(INTERACTIVE_SELECTOR);
  const { styles, glass } = collectKeyStyles(computed);
  const { reactStack, sourceHint, reactProps } = extractReactInfo(el);
  const aria = el.getAttribute("aria-label") || el.getAttribute("title");
  const ariaLabelledBy = el.getAttribute("aria-labelledby");
  const text = (el.textContent || "").trim().replace(/\s+/g, " ").slice(0, 48);
  const activeTab = document.querySelector("[role='tab'][aria-selected='true']")?.textContent?.trim() ?? null;
  const openDialogs = document.querySelectorAll("[role='dialog'], dialog[open]").length;
  const isDisabled = el.hasAttribute("disabled") || el.getAttribute("aria-disabled") === "true";
  const tabIndexAttr = el.getAttribute("tabindex");
  const tabIndex = tabIndexAttr !== null ? Number(tabIndexAttr) : null;
  const ariaHidden = Boolean(el.closest('[aria-hidden="true"]'));

  const boxModel = {
    padding: parseBoxSides(computed.paddingTop, computed.paddingRight, computed.paddingBottom, computed.paddingLeft),
    margin: parseBoxSides(computed.marginTop, computed.marginRight, computed.marginBottom, computed.marginLeft),
  };
  const truncated =
    el instanceof HTMLElement &&
    ((el.scrollWidth > el.clientWidth + 1 && computed.overflowX !== "visible") ||
      (el.scrollHeight > el.clientHeight + 1 && computed.overflowY !== "visible"));

  const fg = parseRgba(computed.color || "");
  const bg = !glass ? resolveEffectiveBackground(el) : null;
  const contrast = fg && bg && text.length > 0 ? contrastRatio(fg, bg) : null;
  const fontSizePx = parseFloat(computed.fontSize) || 12;
  const fontWeight = parseInt(computed.fontWeight, 10) || 400;
  const largeText = fontSizePx >= 18 || (fontSizePx >= 14 && fontWeight >= 700);
  const lowContrast = contrast !== null && contrast < (largeText ? 3.0 : 4.5);

  const stacking = findStackingContext(el, buildShortSelector);
  const clipping = findClippingAncestor(el, r, buildShortSelector);
  const occlusion = interactive ? probeOcclusion(el, r, XRAY_HUD_SELECTOR, describeElement) : null;
  const nestedInteractive =
    interactive && Boolean(el.parentElement?.closest("button, a[href], [role='button'], [role='tab']"));
  const tag = el.tagName.toLowerCase();
  const needsName = tag === "button" || tag === "a" || el.getAttribute("role") === "button" || el.getAttribute("role") === "tab";
  const missingName = needsName && !aria && !ariaLabelledBy && !text;
  const pointerEventsNone = interactive && !isDisabled && computed.pointerEvents === "none";

  return {
    label: describeElement(el),
    selector: buildShortSelector(el),
    tag,
    role: el.getAttribute("role"),
    name: aria ? aria.slice(0, 60) : text || null,
    col: el.getAttribute("data-col"),
    testId: el.getAttribute("data-testid"),
    rect,
    viewport: { width: window.innerWidth, height: window.innerHeight, dpr: window.devicePixelRatio },
    dragState,
    dragSource,
    interactive,
    glass,
    violations: detectViolations(interactive, dragState, rect, {
      occluded: Boolean(occlusion),
      clipped: Boolean(clipping),
      missingName,
      nestedInteractive,
      pointerEventsNone,
      lowContrast,
    }),
    reactStack,
    reactProps,
    sourceHint,
    styles,
    boxModel,
    truncated,
    contrast,
    stacking,
    clipping,
    occlusion,
    a11y: { disabled: isDisabled || undefined, tabIndex, ariaHidden: ariaHidden || undefined },
    lastInteractionId,
    activeTab,
    openDialogs,
    capturedAt: new Date().toISOString(),
  };
}

export function formatElementRef(ref: InspectedElementRef, mode: XRayCopyFormat = "ai"): string {
  if (mode === "selector") return ref.selector;
  if (mode === "json") return JSON.stringify(ref, null, 2);

  const meta: string[] = [];
  if (ref.role) meta.push(`role=${ref.role}`);
  if (ref.col) meta.push(`col=${ref.col}`);
  if (ref.testId) meta.push(`testid=${ref.testId}`);

  const lines = [
    `[UI Ref] ${ref.label}`,
    `Selector: ${ref.selector}${meta.length ? ` (${meta.join(", ")})` : ""}`,
  ];
  if (ref.reactStack.length || ref.sourceHint) {
    const chain = ref.reactStack.join(" > ");
    const src = ref.sourceHint ? (chain ? ` (${ref.sourceHint})` : ref.sourceHint) : "";
    lines.push(`React:    ${chain}${src}`);
  }
  if (ref.reactProps && Object.keys(ref.reactProps).length > 0) {
    lines.push(`Props:    ${Object.entries(ref.reactProps).map(([k, v]) => `${k}=${v}`).join(", ")}`);
  }
  const viewParts = [`viewport ${ref.viewport.width}×${ref.viewport.height} @${ref.viewport.dpr}x`];
  if (ref.activeTab) viewParts.push(`tab=${ref.activeTab}`);
  if (ref.openDialogs > 0) viewParts.push(`dialogs=${ref.openDialogs}`);
  lines.push(`Box:      ${ref.rect.x},${ref.rect.y} ${ref.rect.width}×${ref.rect.height}px (${viewParts.join(", ")})`);
  lines.push(`Drag:     ${ref.dragState}${ref.dragSource ? ` (from ${ref.dragSource})` : ""}`);

  const flags = [
    ...ref.violations.map((v) => `WARN:${v}`),
    ...(ref.glass ? ["glass"] : []),
    ...(ref.truncated ? ["truncated"] : []),
    ...(ref.contrast != null ? [`contrast=${ref.contrast}:1`] : []),
    ...(ref.a11y?.disabled ? ["disabled"] : []),
    ...(ref.a11y?.ariaHidden ? ["aria-hidden"] : []),
  ];
  if (flags.length) lines.push(`Flags:    ${flags.join(", ")}`);
  if (ref.occlusion) lines.push(`Covered:  ${ref.occlusion.coveredBy}`);
  if (ref.clipping) lines.push(`Clipped:  ${ref.clipping.selector} (${ref.clipping.clippedSides.join(",")})`);
  if (ref.stacking) lines.push(`Stack:    ${ref.stacking.selector} (${ref.stacking.reason})`);

  const styleEntries = Object.entries(ref.styles).map(([k, v]) => `${k}=${v}`);
  if (styleEntries.length) lines.push(`Styles:   ${styleEntries.join(", ")}`);
  if (ref.lastInteractionId) lines.push(`Last IX:  ${ref.lastInteractionId}`);
  return lines.join("\n");
}

export function clampTooltipPosition(
  rect: { left: number; top: number; height: number },
  tipWidth: number,
  tipHeight: number,
  viewportW: number,
  viewportH: number,
): { left: number; top: number } {
  const pad = 6;
  const above = rect.top - tipHeight - pad;
  const below = rect.top + rect.height + pad;
  const rawTop = above >= pad ? above : below;
  const top = Math.max(pad, Math.min(rawTop, Math.max(pad, viewportH - tipHeight - pad)));
  const left = Math.max(pad, Math.min(rect.left, Math.max(pad, viewportW - tipWidth - pad)));
  return { left, top };
}

export function scanDragViolations(root: ParentNode = document): ViolationOverlay[] {
  const out: ViolationOverlay[] = [];
  for (const node of root.querySelectorAll(INTERACTIVE_SELECTOR)) {
    if (node.closest(XRAY_HUD_SELECTOR)) continue;
    const { state } = resolveEffectiveDragState(node);
    if (state !== "drag") continue;
    const r = node.getBoundingClientRect();
    if (r.width === 0 || r.height === 0) continue;
    out.push({ left: r.left, top: r.top, width: r.width, height: r.height, label: describeElement(node) });
  }
  return out;
}

export async function copyTextToClipboard(text: string): Promise<boolean> {
  if (typeof navigator !== "undefined" && navigator.clipboard?.writeText) {
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch {
      // Fall through to execCommand copy when WebView focus restricts async clipboard API
    }
  }
  try {
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.setAttribute("readonly", "");
    ta.style.position = "fixed";
    ta.style.left = "-9999px";
    ta.style.top = "0";
    document.body.appendChild(ta);
    ta.select();
    const ok = document.execCommand("copy");
    ta.remove();
    return ok;
  } catch {
    return false;
  }
}
